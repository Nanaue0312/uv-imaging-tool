from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
from PySide6.QtCore import QThread

from noise_detect.detection.spot_detector import DetectionResult, SpotDetector
from noise_detect.models import DetectionSettings, FrameRecord, SessionSummary
from noise_detect.recording.session import RecordingSession


@dataclass(frozen=True)
class VideoAnalysisProgress:
    processed_frames: int
    total_frames: int
    elapsed_seconds: float
    processing_fps: float
    detection: DetectionResult


@dataclass(frozen=True)
class VideoAnalysisResult:
    summary: SessionSummary
    records: list[FrameRecord]
    source_fps: float
    status: str


class VideoAnalysisWorker(QThread):
    """Decode every frame and write results off the UI thread, without playback pacing.

    Preview uses a single latest-result slot; recording is not throttled. Read ``result`` and ``error``
    only after QThread.finished so the UI never owns a running recording session.
    """

    def __init__(
        self,
        video_path: Path,
        output_root: Path,
        settings: DetectionSettings,
        *,
        show_marker_boxes: bool = True,
        export_spot_coordinates: bool = False,
    ) -> None:
        super().__init__()
        self.video_path = video_path
        self.output_root = output_root
        self.settings = settings
        self.show_marker_boxes = show_marker_boxes
        self.export_spot_coordinates = export_spot_coordinates
        self.result: VideoAnalysisResult | None = None
        self.error: str | None = None
        self._stop_event = threading.Event()
        self._preview_lock = threading.Lock()
        self._latest: VideoAnalysisProgress | None = None

    def take_latest(self) -> VideoAnalysisProgress | None:
        with self._preview_lock:
            progress, self._latest = self._latest, None
            return progress

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        capture = None
        session = None
        resolution = None
        total_frames = 0
        frame_count_verified = True
        source_fps = 0.0
        status = "completed"
        last_progress = None
        try:
            self.settings.validate()
            if not self.video_path.is_file():
                raise ValueError("视频文件不存在，请重新选择。")
            capture = cv2.VideoCapture(str(self.video_path), cv2.CAP_FFMPEG)
            if not capture.isOpened():
                capture.release()
                capture = cv2.VideoCapture(str(self.video_path))
            if not capture.isOpened():
                raise ValueError("无法打开视频文件，请检查文件是否损坏或编码是否受支持。")
            # Never use live-capture FPS probing: it consumes frames and measures
            # decoding throughput rather than the video's source frame rate.
            source_fps = capture.get(cv2.CAP_PROP_FPS)
            if not math.isfinite(source_fps) or source_fps <= 0:
                raise ValueError("视频未提供有效帧率，无法生成准确的时间记录；请先转码后重试。")
            reported_count = capture.get(cv2.CAP_PROP_FRAME_COUNT)
            if not math.isfinite(reported_count) or reported_count < 0:
                raise ValueError("视频容器元数据异常或文件已截断，请先修复或转码后重试。")
            frame_count_verified = reported_count > 0
            if frame_count_verified:
                total_frames = round(reported_count)
            session = RecordingSession(
                self.output_root,
                self.settings,
                source_fps=source_fps,
                export_spot_coordinates=self.export_spot_coordinates,
                device_name=f"视频文件_{self.video_path.stem or self.video_path.name}",
            )
            detector = SpotDetector()
            started = time.monotonic()
            while not self._stop_event.is_set():
                ok, frame = capture.read()
                if not ok or frame is None:
                    if not session.records:
                        raise ValueError("视频中没有可读取的画面。")
                    if total_frames and len(session.records) < total_frames:
                        raise ValueError(
                            f"视频提前结束或解码失败：预计 {total_frames} 帧，"
                            f"仅读取 {len(session.records)} 帧。"
                        )
                    break
                resolution = (frame.shape[1], frame.shape[0])
                # File decoders return BGR, including real color videos. Convert
                # luminance explicitly; keep the USB grayscale-channel policy intact.
                if frame.ndim == 3 and frame.shape[2] in (3, 4):
                    conversion = (
                        cv2.COLOR_BGR2GRAY if frame.shape[2] == 3 else cv2.COLOR_BGRA2GRAY
                    )
                    frame = cv2.cvtColor(frame, conversion)
                detection = detector.detect(frame, self.settings)
                frame_to_save = (
                    detection.annotated_frame
                    if self.show_marker_boxes
                    else detection.plain_frame
                )
                marker = detection.device_marker
                record = session.append(
                    detection.spot_count,
                    frame_to_save,
                    elapsed_seconds=len(session.records) / source_fps,
                    spot_coordinates=detection.spot_coordinates,
                    device_stream_id=marker.stream_id if marker is not None else None,
                    device_frame_seq=marker.frame_seq if marker is not None else None,
                    device_marker_checked=detection.device_marker_checked,
                )
                now = time.monotonic()
                last_progress = VideoAnalysisProgress(
                    processed_frames=record.frame_index,
                    total_frames=total_frames,
                    elapsed_seconds=record.frame_index / source_fps,
                    processing_fps=record.frame_index / max(now - started, 1e-9),
                    detection=detection,
                )
                with self._preview_lock:
                    self._latest = last_progress
            if self._stop_event.is_set():
                status = "cancelled"
        except (OSError, ValueError, RuntimeError, cv2.error) as error:
            status = "failed"
            self.error = str(error)
        finally:
            if capture is not None:
                capture.release()
            if session is not None:
                try:
                    summary = session.stop(
                        device=f"视频文件 {self.video_path.name}",
                        resolution=resolution,
                        duration_seconds=len(session.records) / source_fps,
                        source_metadata={
                            "kind": "video_file",
                            "path": str(self.video_path.resolve()),
                            "reported_total_frames": total_frames,
                            "frame_count_verified": frame_count_verified,
                            "time_basis": "frame_index / source_fps (first frame at 0)",
                            "error": self.error,
                        },
                        status=status,
                    )
                    self.result = VideoAnalysisResult(
                        summary, session.records, source_fps, status
                    )
                except (OSError, ValueError, RuntimeError) as error:
                    self.error = (
                        f"{self.error + '；' if self.error else ''}导出失败：{error}。"
                        f"已写入的数据位于 {session.output_directory}"
                    )
                finally:
                    session.abort()
