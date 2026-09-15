from __future__ import annotations

import csv
import json
import math
import time
from datetime import datetime
from pathlib import Path
from typing import TextIO

import cv2  # type: ignore[import-not-found]
import numpy as np  # type: ignore[import-not-found]

from noise_detect.models import (
    DetectionSettings,
    FrameRecord,
    SessionSummary,
)
from noise_detect.recording.file_naming import (  # type: ignore[import-not-found]
    build_csv_filename,
)
from noise_detect.recording.metrics import (  # type: ignore[import-not-found]
    calculate_metrics,
)


class RecordingSession:
    def __init__(
        self,
        output_root: Path,
        settings: DetectionSettings,
        *,
        source_fps: float = 0.0,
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
            ]
        )
        self._file.flush()
        self._closed = False

    @property
    def elapsed_seconds(self) -> float:
        return max(0.0, time.monotonic() - self.started_monotonic)

    def append(
        self,
        spot_count: int,
        frame: np.ndarray,
        *,
        elapsed_seconds: float | None = None,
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
        frame_array = np.asarray(frame, dtype=np.uint8)
        if frame_array.ndim != 3 or frame_array.shape[2] != 3:
            raise ValueError("保存的检测帧必须是 RGB 三通道图像。")
        # OpenCV writes BGR images; the detector/UI frame is RGB.
        bgr_frame = cv2.cvtColor(frame_array, cv2.COLOR_RGB2BGR)
        if not cv2.imwrite(str(image_path), bgr_frame):
            raise OSError(f"无法保存检测帧：{image_path}")

        record = FrameRecord(
            frame_index=frame_index,
            timestamp=datetime.now().astimezone().isoformat(timespec="milliseconds"),
            elapsed_seconds=elapsed,
            spot_count=spot_count,
            image_path=relative_image_path.as_posix(),
        )
        self._writer.writerow(
            [
                record.frame_index,
                record.timestamp,
                f"{record.elapsed_seconds:.6f}",
                record.spot_count,
                record.image_path,
            ]
        )
        self.records.append(record)
        if record.frame_index % 30 == 0:
            self._file.flush()
        return record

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
            "metrics": metrics.to_dict(),
            "files": {
                "csv": self.csv_path.name,
                "frames": self.frames_directory.name,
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
            self._closed = True
