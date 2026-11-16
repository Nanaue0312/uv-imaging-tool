from __future__ import annotations

import csv
import json
import math
import time
from datetime import datetime
from pathlib import Path
from typing import Sequence, TextIO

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
)
from noise_detect.recording.performance import RecordingPerformance, recording_stage
from noise_detect.recording.metrics import (  # type: ignore[import-not-found]
    calculate_metrics,
)

VIDEO_FILENAME_STEM = "recording"
# Try MP4 first; fall back to MJPG/AVI when the OpenCV build lacks an MP4 encoder.
VIDEO_CODEC_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("mp4v", ".mp4"),
    ("MJPG", ".avi"),
)


class RecordingSession:
    def __init__(
        self,
        output_root: Path,
        settings: DetectionSettings,
        *,
        source_fps: float = 0.0,
        export_spot_coordinates: bool = False,
        record_video: bool = False,
    ) -> None:
        settings.validate()
        now = datetime.now()
        self.source_fps = max(0.0, source_fps)
        csv_filename = build_csv_filename(self.source_fps)
        self.output_directory = output_root / now.strftime("%Y%m%d_%H%M%S_%f")
        self.output_directory.mkdir(parents=True, exist_ok=False)
        self.csv_path = self.output_directory / csv_filename
        self.frames_directory = self.output_directory / "frames"
        self.frames_directory.mkdir()
        self.session_path = self.output_directory / "session.json"
        self.settings = settings
        self.performance = RecordingPerformance()
        self.export_spot_coordinates = export_spot_coordinates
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
        self._video_writer: cv2.VideoWriter | None = None
        self._video_frame_size: tuple[int, int] | None = None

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
        relative_image_path = Path("frames") / f"frame_{frame_index:06d}.jpg"
        image_path = self.output_directory / relative_image_path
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
            # OpenCV writes BGR images; the detector/UI frame is RGB.
            bgr_frame = cv2.cvtColor(frame_array, cv2.COLOR_RGB2BGR)
        with self.performance.measure('jpeg_write'):
            if not cv2.imwrite(str(image_path), bgr_frame):
                raise OSError(f"无法保存检测帧：{image_path}")
        if self.record_video:
            self._write_video_frame(bgr_frame)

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
            image_path=relative_image_path.as_posix(),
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
    def _write_video_frame(self, bgr_frame: np.ndarray) -> None:
        height, width = bgr_frame.shape[:2]
        if self._video_writer is None:
            self._open_video_writer(width, height)
        elif self._video_frame_size != (width, height):
            # VideoWriter requires a fixed frame size; resize to keep the stream valid.
            bgr_frame = cv2.resize(bgr_frame, self._video_frame_size)
        assert self._video_writer is not None
        self._video_writer.write(bgr_frame)

    @recording_stage('video_open')
    def _open_video_writer(self, width: int, height: int) -> None:
        fps = self.source_fps if self.source_fps > 0 else 30.0
        last_error: str | None = None
        for codec, suffix in VIDEO_CODEC_CANDIDATES:
            path = self.output_directory / f"{VIDEO_FILENAME_STEM}{suffix}"
            writer = cv2.VideoWriter(
                str(path),
                cv2.VideoWriter_fourcc(*codec),
                fps,
                (width, height),
            )
            if writer.isOpened():
                self._video_writer = writer
                self._video_frame_size = (width, height)
                self.video_path = path
                return
            writer.release()
            if path.exists():
                path.unlink()
            last_error = f"编码器 {codec} 不可用"
        raise OSError(f"无法创建录像文件：{last_error}")

    @recording_stage('video_finalize')
    def _release_video_writer(self) -> None:
        if self._video_writer is not None:
            # Releasing finalizes the container so the file is truncated to the
            # frames written so far and is playable.
            self._video_writer.release()
            self._video_writer = None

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
        self._file.flush()
        self._file.close()
        self._release_video_writer()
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
            self._file.flush()
            self._file.close()
            self._release_video_writer()
            self._closed = True
