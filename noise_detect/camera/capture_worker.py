from __future__ import annotations

import math
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import cv2  # type: ignore[import-not-found]
from PySide6.QtCore import QThread, Signal  # type: ignore[import-not-found]

from noise_detect.detection.spot_detector import SpotDetector
from noise_detect.models import DetectionSettings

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


@dataclass(frozen=True)
class VideoSource:
    """A local USB camera or an RTSP network stream.

    RTSP URLs are deliberately kept in memory only. ``label`` must be used for
    session metadata and UI text because it never includes credentials.
    """

    kind: str
    device_index: int | None = None
    rtsp_url: str | None = None

    @classmethod
    def usb(cls, device_index: int) -> VideoSource:
        return cls(kind="usb", device_index=device_index)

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
            return f"相机 {self.device_index}"
        if self.kind == "rtsp" and self.rtsp_url is not None:
            parsed = urlparse(self.rtsp_url)
            host = parsed.hostname or "未知主机"
            try:
                port = parsed.port
            except ValueError:
                port = None
            return f"RTSP {host}{f':{port}' if port is not None else ''}"
        return "未知视频源"


class CaptureWorker(QThread):
    frame_ready = Signal(object, int, float)
    camera_opened = Signal(int, int, float)
    camera_error = Signal(str)

    def __init__(self, source: VideoSource, settings: DetectionSettings) -> None:
        super().__init__()
        self.source = source
        self._settings = settings
        self._settings_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._detector = SpotDetector()

    def update_settings(self, settings: DetectionSettings) -> None:
        settings.validate()
        with self._settings_lock:
            self._settings = settings

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        capture: cv2.VideoCapture | None = None
        try:
            try:
                capture = open_capture(self.source)
            except cv2.error as error:
                # Do not expose backend details because they can include the RTSP URL.
                _ = error
                self.camera_error.emit(self._open_error_message())
                return

            if capture is None or not capture.isOpened():
                self.camera_error.emit(self._open_error_message())
                return

            width = round(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = round(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
            source_fps = capture.get(cv2.CAP_PROP_FPS)
            if not math.isfinite(source_fps) or source_fps <= 0:
                source_fps = 0.0
            self.camera_opened.emit(width, height, source_fps)

            last_frame_at: float | None = None
            failed_reads = 0
            while not self._stop_event.is_set():
                ok, frame = capture.read()
                captured_at = time.monotonic_ns()
                if not ok or frame is None:
                    failed_reads += 1
                    if failed_reads >= 10:
                        self.camera_error.emit(self._read_error_message())
                        break
                    self._stop_event.wait(0.02)
                    continue

                failed_reads = 0
                with self._settings_lock:
                    settings = self._settings
                try:
                    result = self._detector.detect(frame, settings)
                except (ValueError, cv2.error) as error:
                    self.camera_error.emit(f"处理视频画面失败：{error}")
                    break

                now = captured_at / 1_000_000_000
                fps = (
                    0.0
                    if last_frame_at is None
                    else 1.0 / max(now - last_frame_at, 1e-9)
                )
                last_frame_at = now
                self.frame_ready.emit(
                    result.annotated_frame,
                    result.spot_count,
                    fps,
                )
        finally:
            if capture is not None:
                capture.release()

    def _open_error_message(self) -> str:
        if self.source.kind == "rtsp":
            return "无法连接 RTSP 流，请检查地址、网络、认证信息和服务端状态。"
        message = f"无法打开 USB 相机 {self.source.device_index}。"
        if sys.platform == "darwin":
            message += (
                " 请在“系统设置 → 隐私与安全性 → 相机”中允许当前终端或 "
                "Python 访问相机。"
            )
        return message

    def _read_error_message(self) -> str:
        if self.source.kind == "rtsp":
            return "RTSP 流已中断，已停止记录并保留已有结果。"
        return "连续读取相机画面失败，请检查设备连接。"


def open_capture(source: VideoSource) -> cv2.VideoCapture:
    if source.kind == "rtsp" and source.rtsp_url is not None:
        return open_rtsp_capture(source.rtsp_url)
    if source.kind == "usb" and source.device_index is not None:
        return open_video_capture(source.device_index)
    raise ValueError("无效的视频源。")


def open_rtsp_capture(url: str) -> cv2.VideoCapture:
    """Open one RTSP stream with the application's fixed low-latency policy."""
    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = RTSP_FFMPEG_CAPTURE_OPTIONS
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


def open_video_capture(device_index: int) -> cv2.VideoCapture:
    if sys.platform == "darwin":
        return cv2.VideoCapture(device_index, cv2.CAP_AVFOUNDATION)
    return cv2.VideoCapture(device_index)


def probe_camera_indices(max_devices: int = 8) -> list[int]:
    # Linux exposes UVC cameras as /dev/videoN. macOS is also POSIX, but uses
    # AVFoundation and has no /dev/video* entries, so it must be probed by index.
    if sys.platform.startswith("linux"):
        indices: list[int] = []
        for path in sorted(Path("/dev").glob("video*")):
            suffix = path.name.removeprefix("video")
            if suffix.isdigit():
                try:
                    indices.append(int(suffix))
                except ValueError:
                    continue
        return indices

    available: list[int] = []
    for index in range(max_devices):
        capture = open_video_capture(index)
        try:
            if capture.isOpened():
                available.append(index)
        finally:
            capture.release()
    return available
