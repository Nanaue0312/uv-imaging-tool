from __future__ import annotations

from collections import deque
import json
import math
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from noise_detect.recording.background import BackgroundRecorder
    from noise_detect.defects.frame_capture import FrameCapture
from urllib.parse import urlparse

import cv2  # type: ignore[import-not-found]
import numpy as np  # type: ignore[import-not-found]
from PySide6.QtCore import QThread, Signal  # type: ignore[import-not-found]

from noise_detect.camera.frames import FramePacket
from noise_detect.camera.accelerated_capture import DecodeInfo
from noise_detect.camera.macos_uvc import ControlRange, MacOsUvcControls, UvcControlError
from noise_detect.detection.spot_detector import SpotDetector
from noise_detect.models import DetectionSettings, UsbPuControlSettings

RTSP_FFMPEG_CAPTURE_OPTIONS = "|".join(
    (
        "rtsp_transport;udp",
        "max_delay;0",
        "reorder_queue_size;0",
        "fflags;nobuffer",
        "flags;low_delay",
        "avioflags;direct",
        "probesize;32",
        "analyzeduration;0",
    )
)
RTSP_OPEN_TIMEOUT_MSEC = 3_000
RTSP_READ_TIMEOUT_MSEC = 1_000
FPS_PROBE_WARMUP_FRAMES = 2
FPS_PROBE_SAMPLE_FRAMES = 8
USB_PROBE_DEVICE_LIMIT = 16
MACOS_CAMERA_PROFILER_TIMEOUT_SECONDS = 5.0
USB_PU_CONTROL_PROPERTIES = {
    "brightness": "CAP_PROP_BRIGHTNESS",
    "contrast": "CAP_PROP_CONTRAST",
    "saturation": "CAP_PROP_SATURATION",
    "hue": "CAP_PROP_HUE",
    "sharpness": "CAP_PROP_SHARPNESS",
    "gamma": "CAP_PROP_GAMMA",
    "gain": "CAP_PROP_GAIN",
    "backlight_compensation": "CAP_PROP_BACKLIGHT",
    "white_balance_temperature": "CAP_PROP_WB_TEMPERATURE",
}


@dataclass(frozen=True)
class VideoDevice:
    """One local video input exposed by the operating system."""

    index: int
    name: str
    unique_id: str | None = None

    @property
    def label(self) -> str:
        return f"{self.name}（设备 {self.index}）"


@dataclass(frozen=True)
class VideoSource:
    """A local USB camera or an RTSP network stream.

    RTSP URLs are deliberately kept in memory only. ``label`` must be used for
    session metadata and UI text because it never includes credentials.
    """

    kind: str
    device_index: int | None = None
    device_name: str | None = None
    rtsp_url: str | None = None
    device_unique_id: str | None = None

    @classmethod
    def usb(
        cls, device_index: int, device_name: str | None = None,
        *, device_unique_id: str | None = None,
    ) -> VideoSource:
        normalized_name = device_name.strip() if device_name is not None else None
        return cls(
            kind="usb",
            device_index=device_index,
            device_name=normalized_name or None,
            device_unique_id=device_unique_id,
        )

    @classmethod
    def rtsp(cls, url: str) -> VideoSource:
        normalized_url = url.strip()
        parsed = urlparse(normalized_url)
        if parsed.scheme.lower() != "rtsp" or not parsed.hostname:
            raise ValueError("RTSP 地址必须以 rtsp:// 开头，并包含服务器地址。")
        try:
            _ = parsed.port
        except ValueError as error:
            raise ValueError("RTSP 地址中的端口无效。") from error
        return cls(kind="rtsp", rtsp_url=normalized_url)

    @property
    def label(self) -> str:
        if self.kind == "usb":
            return self.device_name or f"USB 视频设备 {self.device_index}"
        if self.kind == "rtsp" and self.rtsp_url is not None:
            parsed = urlparse(self.rtsp_url)
            host = parsed.hostname or "未知主机"
            try:
                port = parsed.port
            except ValueError:
                port = None
            return f"RTSP {host}{f':{port}' if port is not None else ''}"
        return "未知视频源"


def _decode_fourcc(raw_value: object) -> str:
    try:
        numeric = float(raw_value)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(numeric) or numeric <= 0:
        return ""
    code = int(round(numeric))
    chars = bytes(
        (
            code & 0xFF,
            (code >> 8) & 0xFF,
            (code >> 16) & 0xFF,
            (code >> 24) & 0xFF,
        )
    )
    if all(32 <= b <= 126 for b in chars):
        return chars.decode("ascii").strip()
    return ""


class CaptureWorker(QThread):
    camera_opened = Signal(int, int, float)
    decode_info_ready = Signal(object)
    usb_pu_controls_ready = Signal(object)
    usb_pu_control_error = Signal(str)
    usb_pu_capabilities_ready = Signal(object)
    camera_error = Signal(str)

    def __init__(
        self,
        source: VideoSource,
        settings: DetectionSettings,
        *, preview_only: bool = False,
        usb_resolution: tuple[int, int] | None = None,
        usb_fourcc: str | None = None,
        usb_fps: float | None = None,
    ) -> None:
        """Initialize the capture thread for a USB camera or RTSP stream.

        For USB sources, an explicit ``usb_resolution`` ``(width, height)`` is
        requested via ``CAP_PROP_FRAME_WIDTH`` / ``CAP_PROP_FRAME_HEIGHT`` before
        reading frames or probing FPS in both monitoring (``preview_only=False``)
        and defect-marking preview (``preview_only=True``) modes. When
        ``usb_resolution is None`` ("设备默认"), ``preview_only=False`` leaves the
        driver default untouched, whereas ``preview_only=True`` defaults to
        requesting ``(1920, 1080)`` for the 1080p defect-marking pipeline.
        """
        super().__init__()
        if usb_resolution is not None and (
            len(usb_resolution) != 2
            or any(type(value) is not int or value <= 0 for value in usb_resolution)
        ):
            raise ValueError('USB 分辨率必须包含两个正整数。')
        if usb_fourcc is not None and (
            not isinstance(usb_fourcc, str)
            or len(usb_fourcc) != 4
            or not usb_fourcc.isascii()
        ):
            raise ValueError('USB FourCC 必须是 4 个 ASCII 字符。')
        if usb_fps is not None and (
            isinstance(usb_fps, bool)
            or not isinstance(usb_fps, (int, float))
            or not math.isfinite(usb_fps)
            or usb_fps <= 0
        ):
            raise ValueError('USB 帧率必须是正有限数字。')
        self.source = source
        self.preview_only = preview_only
        self.usb_resolution = usb_resolution
        self.usb_fourcc = usb_fourcc
        self.usb_fps = float(usb_fps) if usb_fps is not None else None
        self.actual_fourcc: str = ""
        self._latest_lock = threading.Lock()
        self._latest: FramePacket | None = None
        self._recorder_lock = threading.Lock()
        self._recorder: BackgroundRecorder | None = None
        self._record_annotations = True
        self._frame_capture: FrameCapture | None = None
        self._settings = settings
        self._settings_lock = threading.Lock()
        self._usb_pu_controls_lock = threading.Lock()
        # Opening a source is read-only for PU controls. Only an explicit
        # update_usb_pu_controls request may schedule a hardware write.
        self._pending_usb_pu_controls: UsbPuControlSettings | None = None
        self._refresh_usb_pu_controls_requested = False
        self._stop_event = threading.Event()
        self._detector = SpotDetector()
        self._macos_controls: MacOsUvcControls | None = None
        self._usb_control_error: str | None = None
        self._usb_pu_ranges: dict[str, ControlRange] = {}

    def update_settings(self, settings: DetectionSettings) -> None:
        settings.validate()
        with self._settings_lock:
            self._settings = settings

    def update_usb_pu_controls(self, settings: UsbPuControlSettings) -> None:
        settings.validate()
        with self._usb_pu_controls_lock:
            self._pending_usb_pu_controls = settings

    def refresh_usb_pu_controls(self) -> None:
        with self._usb_pu_controls_lock:
            self._refresh_usb_pu_controls_requested = True

    def stop(self) -> None:
        self._stop_event.set()

    def set_recorder(self, recorder: BackgroundRecorder | None, *, annotated: bool = True) -> None:
        with self._recorder_lock:
            self._recorder = recorder
            self._record_annotations = annotated

    def set_frame_capture(self, capture: FrameCapture | None) -> None:
        with self._recorder_lock:
            self._frame_capture = capture

    def take_latest(self) -> FramePacket | None:
        """Consume a single bounded preview slot, never an unbounded Qt queue."""
        with self._latest_lock:
            packet, self._latest = self._latest, None
            return packet

    def _report_error(self, message: str) -> None:
        with self._recorder_lock:
            if self._recorder is not None:
                self._recorder.finish(error=message)
            if self._frame_capture is not None:
                self._frame_capture.finish(error=message)
        self.camera_error.emit(message)

    def run(self) -> None:
        capture: cv2.VideoCapture | None = None
        try:
            try:
                capture = open_capture(self.source)
            except cv2.error as error:
                # Do not expose backend details because they can include the RTSP URL.
                _ = error
                self._report_error(self._open_error_message())
                return

            if capture is None or not capture.isOpened():
                self._report_error(self._open_error_message())
                return

            if self.source.kind == 'usb':
                # Explicit usb_resolution is requested before reading or FPS probing in
                # both monitoring and defect-marking preview modes. When usb_resolution is
                # None ('设备默认'), monitoring keeps the driver default while defect-marking
                # preview defaults to 1920x1080; frames are never resized to fake success.
                requested_size = (
                    self.usb_resolution
                    if self.usb_resolution is not None
                    else ((1920, 1080) if self.preview_only else None)
                )
                if requested_size is not None:
                    capture.set(cv2.CAP_PROP_FRAME_WIDTH, requested_size[0])
                    capture.set(cv2.CAP_PROP_FRAME_HEIGHT, requested_size[1])
                if self.usb_fourcc is not None:
                    fourcc_prop = getattr(cv2, "CAP_PROP_FOURCC", None)
                    if isinstance(fourcc_prop, int):
                        capture.set(fourcc_prop, cv2.VideoWriter_fourcc(*self.usb_fourcc))
                if self.usb_fps is not None:
                    capture.set(cv2.CAP_PROP_FPS, self.usb_fps)
            width = round(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = round(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
            source_fps = resolve_capture_fps(capture)
            if self.source.kind == 'usb':
                fourcc_prop = getattr(cv2, "CAP_PROP_FOURCC", None)
                if isinstance(fourcc_prop, int):
                    try:
                        self.actual_fourcc = _decode_fourcc(capture.get(fourcc_prop))
                    except (TypeError, ValueError, cv2.error):
                        self.actual_fourcc = ""
            self.camera_opened.emit(width, height, source_fps)
            decode_info = getattr(capture, 'decode_info', None)
            self.decode_info_ready.emit(decode_info if isinstance(decode_info, DecodeInfo) else DecodeInfo())
            if self.source.kind == "usb":
                self._initialize_usb_pu_controls()
                self._read_usb_pu_controls(capture)

            process_cond = threading.Condition()
            pending_frames: deque[tuple[int, float, float, np.ndarray]] = deque()
            capture_done = False
            process_error: str | None = None
            error_reported = False
            max_pending = 16

            def _process_loop() -> None:
                nonlocal process_error
                while True:
                    with process_cond:
                        while not pending_frames and not capture_done:
                            process_cond.wait(timeout=0.05)
                        if not pending_frames and capture_done:
                            return
                        seq, captured_sec, frame_fps, raw_frame = pending_frames.popleft()

                    with self._settings_lock:
                        settings = self._settings
                    try:
                        if self.preview_only:
                            result = None
                            plain = SpotDetector.color_frame(raw_frame)
                        else:
                            result = self._detector.detect(raw_frame, settings)
                            plain = result.plain_frame
                    except (ValueError, cv2.error):
                        with process_cond:
                            process_error = "处理视频画面失败；请检查输入格式。"
                            pending_frames.clear()
                            self._stop_event.set()
                            process_cond.notify_all()
                        return

                    plain.setflags(write=False)
                    packet = FramePacket(seq, captured_sec, plain, frame_fps, result)
                    with self._recorder_lock:
                        if self._frame_capture is not None:
                            self._frame_capture.submit(packet)
                        if self._recorder is not None:
                            self._recorder.submit(packet, annotated=self._record_annotations)
                    with self._latest_lock:
                        self._latest = packet

            process_thread = threading.Thread(
                target=_process_loop,
                name="capture-detect-worker",
                daemon=True,
            )
            process_thread.start()

            def _stop_and_drain_processor() -> None:
                nonlocal capture_done
                with process_cond:
                    capture_done = True
                    process_cond.notify_all()
                process_thread.join()

            last_frame_at: float | None = None
            sequence = 0
            failed_reads = 0
            overflow_error: str | None = None
            try:
                while not self._stop_event.is_set():
                    if self.source.kind == "usb":
                        self._apply_pending_usb_pu_controls(capture)
                        if self._take_usb_pu_refresh_request():
                            self._read_usb_pu_controls(capture)

                    ok, frame = capture.read()
                    captured_at = time.monotonic_ns()
                    if not ok or frame is None:
                        failed_reads += 1
                        if failed_reads >= 10:
                            _stop_and_drain_processor()
                            self._report_error(self._read_error_message())
                            error_reported = True
                            break
                        self._stop_event.wait(0.02)
                        continue

                    failed_reads = 0
                    if sys.getrefcount(frame) > 2 or (
                        not frame.flags.owndata and frame.flags.writeable
                    ):
                        frame = frame.copy()

                    now = captured_at / 1_000_000_000
                    fps = (
                        0.0
                        if last_frame_at is None
                        else 1.0 / max(now - last_frame_at, 1e-9)
                    )
                    last_frame_at = now
                    sequence += 1

                    with self._recorder_lock:
                        strict_delivery = (
                            self._recorder is not None or self._frame_capture is not None
                        )
                    overflowed = False
                    with process_cond:
                        if process_error is not None:
                            break
                        if not strict_delivery:
                            pending_frames.clear()
                            pending_frames.append((sequence, now, fps, frame))
                            process_cond.notify()
                        elif len(pending_frames) >= max_pending:
                            overflow_error = (
                                "采集检测队列已满，已停止接受新帧并保留已接受的记录；本次记录不完整。"
                            )
                            overflowed = True
                        else:
                            pending_frames.append((sequence, now, fps, frame))
                            process_cond.notify()
                    if overflowed:
                        break
            except (OSError, ValueError, RuntimeError, cv2.error):
                _stop_and_drain_processor()
                self._report_error('视频源读取失败；已停止采集。')
                error_reported = True
                return
            _stop_and_drain_processor()
            if not error_reported:
                if overflow_error is not None:
                    self._report_error(overflow_error)
                    error_reported = True
                elif process_error is not None:
                    self._report_error(process_error)
                    error_reported = True
        except (OSError, ValueError, RuntimeError, cv2.error):
            self._report_error('视频源读取失败；已停止采集。')
        finally:
            with self._recorder_lock:
                if self._frame_capture is not None:
                    self._frame_capture.finish(error='视频源已关闭；采集可能不完整。')
            if capture is not None:
                capture.release()

    def _take_pending_usb_pu_controls(self) -> UsbPuControlSettings | None:
        with self._usb_pu_controls_lock:
            settings = self._pending_usb_pu_controls
            self._pending_usb_pu_controls = None
        return settings

    def _take_usb_pu_refresh_request(self) -> bool:
        with self._usb_pu_controls_lock:
            requested = self._refresh_usb_pu_controls_requested
            self._refresh_usb_pu_controls_requested = False
        return requested

    def _apply_pending_usb_pu_controls(self, capture: cv2.VideoCapture) -> None:
        settings = self._take_pending_usb_pu_controls()
        if settings is None:
            return
        if not settings.active_values():
            return
        try:
            if sys.platform != "darwin":
                invalid = [key for key, value in settings.active_values().items()
                           if key not in self._usb_pu_ranges
                           or not self._usb_pu_ranges[key].accepts(value)]
                if invalid:
                    raise UvcControlError("参数范围未知、超出设备范围或步长：" + ", ".join(invalid))
            if sys.platform == "darwin":
                if self._macos_controls is None:
                    raise UvcControlError(self._usb_control_error or "macOS UVC 控制不可用。")
                results = self._macos_controls.apply(settings)
            else:
                results = apply_usb_pu_controls(capture, settings)
            failed = [key for key, success in results.items() if not success]
            if failed:
                raise UvcControlError("USB PU 参数写入失败或回读不一致：" + ", ".join(failed))
            self._read_usb_pu_controls(capture)
        except UvcControlError as error:
            self.usb_pu_control_error.emit(str(error))

    def _initialize_usb_pu_controls(self) -> None:
        self._usb_pu_ranges = {}
        self._usb_control_error = None
        try:
            if sys.platform == "darwin":
                self._macos_controls = MacOsUvcControls(
                    self.source.device_name, device_unique_id=self.source.device_unique_id,
                )
                self._usb_pu_ranges = self._macos_controls.ranges
            elif sys.platform == "win32":
                from noise_detect.camera.windows_devices import read_pu_control_ranges
                self._usb_pu_ranges = read_pu_control_ranges(self.source.device_unique_id)
            elif sys.platform.startswith("linux"):
                from noise_detect.camera.linux_controls import read_pu_control_ranges
                self._usb_pu_ranges = read_pu_control_ranges(self.source.device_unique_id)
            else:
                raise UvcControlError("当前平台尚不支持读取 USB PU 范围。")
            if not self._usb_pu_ranges:
                raise UvcControlError("相机未报告可用的 USB PU 范围，已禁用参数输入。")
        except (OSError, UvcControlError) as error:
            self._usb_control_error = str(error)
        self.usb_pu_capabilities_ready.emit(self._usb_pu_ranges)
        if self._usb_control_error and sys.platform != "darwin":
            self.usb_pu_control_error.emit(self._usb_control_error)

    def _read_usb_pu_controls(self, capture: cv2.VideoCapture) -> None:
        try:
            if sys.platform == "darwin":
                if self._macos_controls is None:
                    raise UvcControlError(self._usb_control_error or "macOS UVC 控制不可用。")
                values = self._macos_controls.read()
            else:
                values = read_usb_pu_controls(capture)
            self.usb_pu_controls_ready.emit(values)
        except UvcControlError as error:
            self.usb_pu_control_error.emit(str(error))

    def _open_error_message(self) -> str:
        if self.source.kind == "rtsp":
            return "无法连接 RTSP 流，请检查地址、网络、认证信息和服务端状态。"
        message = (
            f"无法打开 USB 相机 {self.source.label}。"
            "设备可能尚未就绪、被其他程序占用、已断开或缺少相机访问权限；"
            "请检查后重试，插拔设备后请先刷新列表。"
        )
        if sys.platform == "darwin":
            message += (
                " 请在“系统设置 → 隐私与安全性 → 相机”中允许当前终端或 "
                "Python 访问相机。"
            )
        return message

    def _read_error_message(self) -> str:
        if self.source.kind == "rtsp":
            return "RTSP 流已中断，已停止记录并保留已有结果。"
        return "连续读取 USB 视频设备画面失败，请检查设备连接和输入信号。"


def open_capture(source: VideoSource) -> cv2.VideoCapture:
    if source.kind == "rtsp" and source.rtsp_url is not None:
        return open_rtsp_capture(source.rtsp_url)
    if source.kind == "usb" and source.device_index is not None:
        return open_video_capture(source.device_index)
    raise ValueError("无效的视频源。")


def resolve_capture_fps(
    capture: cv2.VideoCapture,
    *,
    warmup_frames: int = FPS_PROBE_WARMUP_FRAMES,
    sample_frames: int = FPS_PROBE_SAMPLE_FRAMES,
) -> float:
    """Return backend FPS, measuring frame arrival when a driver reports zero."""
    reported_fps = capture.get(cv2.CAP_PROP_FPS)
    if math.isfinite(reported_fps) and reported_fps > 0:
        return reported_fps

    for _ in range(max(0, warmup_frames)):
        ok, frame = capture.read()
        if not ok or frame is None:
            break

    # Some USB drivers only populate CAP_PROP_FPS after streaming has started.
    reported_fps = capture.get(cv2.CAP_PROP_FPS)
    if math.isfinite(reported_fps) and reported_fps > 0:
        return reported_fps

    sample_count = max(2, sample_frames)
    timestamps: list[int] = []
    maximum_attempts = sample_count + 3
    for _ in range(maximum_attempts):
        ok, frame = capture.read()
        captured_at = time.monotonic_ns()
        if ok and frame is not None:
            timestamps.append(captured_at)
            if len(timestamps) >= sample_count:
                break

    if len(timestamps) < 2:
        return 0.0
    elapsed_seconds = (timestamps[-1] - timestamps[0]) / 1_000_000_000
    if elapsed_seconds <= 0:
        return 0.0
    measured_fps = (len(timestamps) - 1) / elapsed_seconds
    if not math.isfinite(measured_fps) or measured_fps <= 0:
        return 0.0
    return measured_fps


def _usb_pu_property_id(key: str) -> int | None:
    property_name = USB_PU_CONTROL_PROPERTIES.get(key)
    if property_name is None:
        return None
    property_id = getattr(cv2, property_name, None)
    return property_id if isinstance(property_id, int) else None


def apply_usb_pu_controls(
    capture: cv2.VideoCapture,
    settings: UsbPuControlSettings,
) -> dict[str, bool]:
    """Try to write active USB PU controls and report backend acceptance."""
    results: dict[str, bool] = {}
    for key, value in settings.active_values().items():
        property_id = _usb_pu_property_id(key)
        if property_id is None:
            results[key] = False
            continue
        try:
            results[key] = bool(capture.set(property_id, value))
        except cv2.error as error:
            _ = error
            results[key] = False
    return results


def read_usb_pu_controls(capture: cv2.VideoCapture) -> dict[str, float]:
    """Read known USB PU controls from OpenCV when the backend exposes them."""
    values: dict[str, float] = {}
    for key in USB_PU_CONTROL_PROPERTIES:
        property_id = _usb_pu_property_id(key)
        if property_id is None:
            continue
        try:
            value = float(capture.get(property_id))
        except (TypeError, ValueError, cv2.error):
            continue
        if math.isfinite(value):
            values[key] = value
    return values


def open_rtsp_capture(url: str):
    """Automatically prefer verified hardware on macOS, with safe startup fallback."""
    backend = os.environ.get('NOISE_DETECT_RTSP_DECODER', 'auto')
    if backend not in ('auto', 'opencv', 'videotoolbox', 'software'):
        raise ValueError('NOISE_DETECT_RTSP_DECODER 必须是 auto、opencv、videotoolbox 或 software。')
    if backend == 'auto' and sys.platform != 'darwin':
        return _open_opencv_rtsp_capture(url)
    if backend != 'opencv':
        from noise_detect.camera.accelerated_capture import IsolatedAvCapture, CaptureWithInfo
        if sys.platform == 'darwin':
            try:
                return IsolatedAvCapture(url, hardware=backend in ('auto', 'videotoolbox'))
            except RuntimeError:
                pass
        return CaptureWithInfo(_open_opencv_rtsp_capture(url), DecodeInfo(
            reason='隔离解码不可用，已回退 OpenCV；活动硬解状态未知',
        ))
    return _open_opencv_rtsp_capture(url)


def _open_opencv_rtsp_capture(url: str):
    key = "OPENCV_FFMPEG_CAPTURE_OPTIONS"
    previous = os.environ.get(key)
    try:
        os.environ[key] = RTSP_FFMPEG_CAPTURE_OPTIONS
        return cv2.VideoCapture(
            url,
            cv2.CAP_FFMPEG,
            [
                cv2.CAP_PROP_OPEN_TIMEOUT_MSEC,
                RTSP_OPEN_TIMEOUT_MSEC,
                cv2.CAP_PROP_READ_TIMEOUT_MSEC,
                RTSP_READ_TIMEOUT_MSEC,
            ],
        )
    finally:
        # Options are consumed at open. Never leak live-stream nobuffer policy
        # into a later file analysis (it can drop the first decoded frame).
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous


def open_video_capture(device_index: int) -> cv2.VideoCapture:
    if sys.platform == "darwin":
        return cv2.VideoCapture(device_index, cv2.CAP_AVFOUNDATION)
    if sys.platform == "win32":
        return cv2.VideoCapture(device_index, cv2.CAP_DSHOW)
    return cv2.VideoCapture(device_index)


def _macos_video_devices() -> list[VideoDevice]:
    """Preserve macOS names and identifiers together in reported order."""
    try:
        result = subprocess.run(
            ["system_profiler", "SPCameraDataType", "-json"],
            check=True,
            capture_output=True,
            text=True,
            timeout=MACOS_CAMERA_PROFILER_TIMEOUT_SECONDS,
        )
        payload = json.loads(result.stdout)
    except (
        FileNotFoundError,
        json.JSONDecodeError,
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
    ):
        return []

    devices = payload.get("SPCameraDataType")
    if not isinstance(devices, list):
        return []
    result_devices: list[VideoDevice] = []
    for index, device in enumerate(devices):
        if not isinstance(device, dict):
            continue
        name = device.get("_name")
        unique_id = device.get("spcamera_unique-id")
        result_devices.append(VideoDevice(
            index=index,
            name=name.strip() if isinstance(name, str) and name.strip() else f"USB 视频设备 {index}",
            unique_id=unique_id.strip() if isinstance(unique_id, str) and unique_id.strip() else None,
        ))
    return result_devices


def _windows_video_devices() -> list[VideoDevice]:
    """Use the same DirectShow enumeration order as OpenCV CAP_DSHOW."""
    from noise_detect.camera.windows_devices import enumerate_video_devices

    return [VideoDevice(index, name, device_path)
            for index, (name, device_path) in enumerate(enumerate_video_devices())]


def probe_video_devices(max_devices: int = USB_PROBE_DEVICE_LIMIT) -> list[VideoDevice]:
    """Discover local video inputs; Windows enumeration never opens streams.

    OSError means enumeration failed, not that no devices were found.
    """
    if sys.platform == "win32":
        return _windows_video_devices()[:max_devices]
    if sys.platform.startswith("linux"):
        devices: list[VideoDevice] = []
        for path in sorted(Path("/dev").glob("video*")):
            suffix = path.name.removeprefix("video")
            if suffix.isdigit():
                devices.append(
                    VideoDevice(index=int(suffix), name=f"USB 视频设备 {suffix}", unique_id=str(path))
                )
        return devices

    candidates = []
    if sys.platform == "darwin":
        candidates = _macos_video_devices()
    if not candidates:
        candidates = [VideoDevice(index, f"USB 视频设备 {index}") for index in range(max_devices)]
    devices = []
    for device in candidates:
        capture = open_video_capture(device.index)
        try:
            if capture.isOpened():
                devices.append(device)
        finally:
            capture.release()
    return devices


def probe_camera_indices(max_devices: int = USB_PROBE_DEVICE_LIMIT) -> list[int]:
    """Backward-compatible index-only view of local video devices."""
    return [device.index for device in probe_video_devices(max_devices)]
