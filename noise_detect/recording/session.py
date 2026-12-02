from __future__ import annotations

import csv
import json
import math
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal, Sequence, TextIO

import cv2  # type: ignore[import-not-found]
import numpy as np  # type: ignore[import-not-found]

from noise_detect.detection.frame_marker import decode_frame_marker
from noise_detect.models import (
    DetectionSettings,
    FrameRecord,
    SessionSummary,
)
from noise_detect.recording.file_naming import (  # type: ignore[import-not-found]
    build_csv_filename,
    build_session_directory_name,
)
from noise_detect.recording.performance import RecordingPerformance, recording_stage
from noise_detect.recording.metrics import (  # type: ignore[import-not-found]
    calculate_metrics,
)
from noise_detect.recording.video_encoder import (
    OPENCV_CODEC_CANDIDATES,
    VIDEO_FILENAME_STEM,
    open_video_writer,
)

VIDEO_CODEC_CANDIDATES = OPENCV_CODEC_CANDIDATES
FrameImagePolicy = Literal["spots_only", "all"]


class RecordingSession:
    def __init__(
        self,
        output_root: Path,
        settings: DetectionSettings,
        *,
        source_fps: float = 0.0,
        export_spot_coordinates: bool = False,
        record_video: bool = False,
        frame_image_policy: FrameImagePolicy = "spots_only",
        video_encoder_factory: Callable[..., Any] | None = None,
        device_name: str | None = None,
    ) -> None:
        settings.validate()
        if frame_image_policy not in ("spots_only", "all"):
            raise ValueError("frame_image_policy 必须是 'spots_only' 或 'all'。")
        now = datetime.now()
        self.source_fps = max(0.0, source_fps)
        csv_filename = build_csv_filename(self.source_fps)
        self.output_directory = output_root / build_session_directory_name(
            now, device_name=device_name
        )
        self.output_directory.mkdir(parents=True, exist_ok=False)
        self.csv_path = self.output_directory / csv_filename
        self.frames_directory = self.output_directory / "frames"
        self.frames_directory.mkdir()
        self.session_path = self.output_directory / "session.json"
        self.settings = settings
        self.performance = RecordingPerformance()
        self.export_spot_coordinates = export_spot_coordinates
        self.frame_image_policy: FrameImagePolicy = frame_image_policy
        self.saved_frame_images = 0
        self.started_at = now
        self.started_monotonic = time.monotonic()
        self.records: list[FrameRecord] = []
        self._file: TextIO = self.csv_path.open("w", encoding="utf-8-sig", newline="")
        self._writer = csv.writer(self._file)
        self._writer.writerow(
            [
                "frame_index",
                "timestamp",
                "elapsed_seconds",
                "spot_count",
                "image_path",
                "device_stream_id",
                "device_frame_seq",
                *(["spot_coordinates"] if self.export_spot_coordinates else []),
            ]
        )
        self._file.flush()
        self._closed = False
        self.record_video = record_video
        self.video_path: Path | None = None
        self._video_encoder_factory = video_encoder_factory
        self._video_writer: Any = None
        self._video_frame_size: tuple[int, int] | None = None
        self.encode_info: Any = None

    @property
    def elapsed_seconds(self) -> float:
        return max(0.0, time.monotonic() - self.started_monotonic)

    @recording_stage('append_total')
    def append(
        self,
        spot_count: int,
        frame: np.ndarray,
        *,
        elapsed_seconds: float | None = None,
        spot_coordinates: Sequence[Sequence[float]] | None = None,
        device_stream_id: int | None = None,
        device_frame_seq: int | None = None,
        device_marker_checked: bool = False,
    ) -> FrameRecord:
        if self._closed:
            raise RuntimeError("记录会话已经结束。")
        elapsed = self.elapsed_seconds if elapsed_seconds is None else elapsed_seconds
        if not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError("帧时间必须是非负有限数字。")
        if self.records and elapsed < self.records[-1].elapsed_seconds:
            raise ValueError("帧时间不能早于上一帧。")
        frame_index = len(self.records) + 1
        save_image = (self.frame_image_policy == "all") or (spot_count > 0)
        relative_image_path = Path("frames") / f"frame_{frame_index:06d}.jpg"
        image_path = self.output_directory / relative_image_path
        bgr_frame: np.ndarray | None = None
        with self.performance.measure('prepare'):
            frame_array = np.asarray(frame, dtype=np.uint8)
            if frame_array.ndim != 3 or frame_array.shape[2] != 3:
                raise ValueError("保存的检测帧必须是 RGB 三通道图像。")
            if not device_marker_checked and (device_stream_id is None or device_frame_seq is None):
                marker = decode_frame_marker(frame_array)
                if device_stream_id is None and marker is not None:
                    device_stream_id = marker.stream_id
                if device_frame_seq is None and marker is not None:
                    device_frame_seq = marker.frame_seq
            if device_stream_id is not None and not 1 <= device_stream_id <= 0xFFFFFFFFFFFFFFFF:
                raise ValueError("设备流编号必须在 1 到 0xffffffffffffffff 之间。")
            if device_frame_seq is not None and not 1 <= device_frame_seq <= 0xFFFFFFFF:
                raise ValueError("设备帧编号必须在 1 到 0xffffffff 之间。")
            if save_image:
                # OpenCV writes BGR images; the detector/UI frame is RGB.
                bgr_frame = cv2.cvtColor(frame_array, cv2.COLOR_RGB2BGR)
        if save_image:
            assert bgr_frame is not None
            with self.performance.measure('jpeg_write'):
                if not cv2.imwrite(str(image_path), bgr_frame):
                    raise OSError(f"无法保存检测帧：{image_path}")
            self.saved_frame_images += 1
            record_image_path = relative_image_path.as_posix()
        else:
            record_image_path = ""
        if self.record_video:
            self._write_video_frame(frame_array, bgr_frame=bgr_frame)

        normalized_coordinates = (
            self._normalize_spot_coordinates(spot_coordinates)
            if self.export_spot_coordinates
            else ()
        )
        record = FrameRecord(
            frame_index=frame_index,
            timestamp=datetime.now().astimezone().isoformat(timespec="milliseconds"),
            elapsed_seconds=elapsed,
            spot_count=spot_count,
            image_path=record_image_path,
            spot_coordinates=normalized_coordinates,
            device_stream_id=device_stream_id,
            device_frame_seq=device_frame_seq,
        )
        with self.performance.measure('csv_write'):
            self._writer.writerow(
                [
                    record.frame_index,
                    record.timestamp,
                    f"{record.elapsed_seconds:.6f}",
                    record.spot_count,
                    record.image_path,
                    record.device_stream_id if record.device_stream_id is not None else "",
                    record.device_frame_seq if record.device_frame_seq is not None else "",
                    *(
                        [
                            json.dumps(
                                record.spot_coordinates,
                                ensure_ascii=False,
                                separators=(",", ":"),
                            )
                        ]
                        if self.export_spot_coordinates
                        else []
                    ),
                ]
            )
            self.records.append(record)
            if record.frame_index % 30 == 0:
                self._file.flush()
        return record

    @recording_stage('video_write')
    def _write_video_frame(
        self,
        rgb_frame: np.ndarray,
        *,
        bgr_frame: np.ndarray | None = None,
    ) -> None:
        height, width = rgb_frame.shape[:2]
        if self._video_writer is None:
            self._open_video_writer(width, height)
        elif self._video_frame_size != (width, height):
            # VideoWriter requires a fixed frame size; resize to keep the stream valid.
            rgb_frame = cv2.resize(rgb_frame, self._video_frame_size)
            bgr_frame = None
        assert self._video_writer is not None
        if getattr(self._video_writer, "accepts_rgb", False):
            self._video_writer.write(rgb_frame)
        else:
            if bgr_frame is None:
                bgr_frame = cv2.cvtColor(rgb_frame, cv2.COLOR_RGB2BGR)
            self._video_writer.write(bgr_frame)

    def prepare_video_writer(self, width: int, height: int) -> None:
        """Pre-open the video encoder before frame capture starts."""
        if self._closed or not self.record_video or self._video_writer is not None:
            return
        if width <= 0 or height <= 0:
            return
        self._open_video_writer(width, height)
        if not self.records:
            self.started_monotonic = time.monotonic()

    @recording_stage('video_open')
    def _open_video_writer(self, width: int, height: int) -> None:
        fps = self.source_fps if self.source_fps > 0 else 30.0
        factory = self._video_encoder_factory or open_video_writer
        writer = factory(self.output_directory, width, height, fps)
        self._video_writer = writer
        self._video_frame_size = (width, height)
        self.video_path = writer.path
        self.encode_info = getattr(writer, "encode_info", None)

    @recording_stage('video_finalize')
    def _release_video_writer(self, *, finalize_faststart: bool = True) -> None:
        writer = self._video_writer
        self._video_writer = None
        if writer is not None:
            # Releasing finalizes the container so the file is truncated to the
            # frames written so far and is playable.
            if hasattr(writer, "close"):
                writer.close(finalize_faststart=finalize_faststart)
            else:
                writer.release()

    def _close_csv_file(self) -> None:
        if not self._file.closed:
            self._file.flush()
            self._file.close()

    @staticmethod
    def _normalize_spot_coordinates(
        spot_coordinates: Sequence[Sequence[float]] | None,
    ) -> tuple[tuple[float, float], ...]:
        if spot_coordinates is None:
            return ()
        normalized: list[tuple[float, float]] = []
        try:
            for coordinate in spot_coordinates:
                if len(coordinate) != 2:
                    raise ValueError("每个光斑坐标必须包含 x 和 y 两个值。")
                x = float(coordinate[0])
                y = float(coordinate[1])
                if not math.isfinite(x) or not math.isfinite(y):
                    raise ValueError("光斑坐标必须是有限数字。")
                normalized.append((x, y))
        except TypeError as error:
            raise ValueError("光斑坐标必须是 (x, y) 数组。") from error
        return tuple(normalized)

    def stop(
        self,
        *,
        device: str,
        resolution: tuple[int, int] | None,
        duration_seconds: float | None = None,
        source_metadata: dict[str, object] | None = None,
        status: str = "completed",
    ) -> SessionSummary:
        if self._closed:
            raise RuntimeError("记录会话已经结束。")

        duration = self.elapsed_seconds if duration_seconds is None else duration_seconds
        if not math.isfinite(duration) or duration < 0:
            raise ValueError("记录时长必须是非负有限数字。")
        if self.records and duration < self.records[-1].elapsed_seconds:
            raise ValueError("记录时长不能小于最后一帧的时间。")
        ended_at = datetime.now().astimezone()
        self._close_csv_file()
        if status == "failed":
            try:
                self._release_video_writer(finalize_faststart=False)
            except (OSError, RuntimeError, cv2.error):
                pass
        else:
            self._release_video_writer(finalize_faststart=True)
        self._closed = True

        metrics = calculate_metrics(
            self.records,
            duration_seconds=duration,
            source_fps=self.source_fps,
        )
        payload = {
            "started_at": self.started_at.astimezone().isoformat(
                timespec="milliseconds"
            ),
            "ended_at": ended_at.isoformat(timespec="milliseconds"),
            "duration_seconds": round(duration, 6),
            "calculation_duration_seconds": round(metrics.duration_seconds, 6),
            "source_fps": round(self.source_fps, 6),
            "total_frames": len(self.records),
            "frame_image_policy": self.frame_image_policy,
            "saved_frame_images": self.saved_frame_images,
            "device": device,
            "resolution": list(resolution) if resolution else None,
            "detection": self.settings.to_dict(),
            "export_spot_coordinates": self.export_spot_coordinates,
            "metrics": metrics.to_dict(),
            "performance": self.performance.snapshot(),
            "files": {
                "csv": self.csv_path.name,
                "frames": self.frames_directory.name,
                **(
                    {"video": self.video_path.name}
                    if self.video_path is not None
                    else {}
                ),
            },
            "frame_identity": {
                "csv_fields": ["device_stream_id", "device_frame_seq"],
                "marker": "lower_left_16x10_crc16_v1",
            },
        }
        if self.encode_info is not None:
            payload["encoding"] = (
                self.encode_info.to_dict()
                if hasattr(self.encode_info, "to_dict")
                else self.encode_info
            )
        if source_metadata is not None:
            payload["source"] = source_metadata
            payload["status"] = status
        self.session_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return SessionSummary(
            output_directory=self.output_directory,
            csv_path=self.csv_path,
            chart_path=None,
            session_path=self.session_path,
            total_frames=len(self.records),
            duration_seconds=duration,
        )

    def abort(self) -> None:
        if not self._closed:
            try:
                self._close_csv_file()
            finally:
                try:
                    self._release_video_writer(finalize_faststart=False)
                except (OSError, RuntimeError, cv2.error):
                    pass
                self._closed = True
