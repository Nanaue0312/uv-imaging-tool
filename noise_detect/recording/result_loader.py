from __future__ import annotations

import csv
import json
import math
import math
from pathlib import Path
from typing import Any

from noise_detect.models import FrameRecord
from noise_detect.recording.file_naming import (  # type: ignore[import-not-found]
    parse_fps_from_csv_filename,
)


def _find_recording_csv(output_directory: Path) -> Path:
    candidates = sorted(output_directory.glob("spot_counts_fps_*.csv"))
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise FileNotFoundError(f"记录目录中找不到带帧率的 CSV：{output_directory}")
    raise ValueError("记录目录中存在多个结果 CSV，请直接选择需要加载的 CSV 文件。")


def _parse_spot_coordinates(raw_value: str | None) -> tuple[tuple[float, float], ...]:
    if not raw_value:
        return ()
    value = json.loads(raw_value)
    if not isinstance(value, list):
        raise ValueError("光斑坐标必须是数组。")
    coordinates: list[tuple[float, float]] = []
    for coordinate in value:
        if not isinstance(coordinate, list) or len(coordinate) != 2:
            raise ValueError("每个光斑坐标必须是包含 x 和 y 的数组。")
        x, y = float(coordinate[0]), float(coordinate[1])
        if not math.isfinite(x) or not math.isfinite(y):
            raise ValueError("光斑坐标必须是有限数字。")
        coordinates.append((x, y))
    return tuple(coordinates)


def _parse_spot_coordinates(raw_value: str | None) -> tuple[tuple[float, float], ...]:
    if not raw_value:
        return ()
    value = json.loads(raw_value)
    if not isinstance(value, list):
        raise ValueError("光斑坐标必须是数组。")
    coordinates: list[tuple[float, float]] = []
    for coordinate in value:
        if not isinstance(coordinate, list) or len(coordinate) != 2:
            raise ValueError("每个光斑坐标必须是包含 x 和 y 的数组。")
        x, y = float(coordinate[0]), float(coordinate[1])
        if not math.isfinite(x) or not math.isfinite(y):
            raise ValueError("光斑坐标必须是有限数字。")
        coordinates.append((x, y))
    return tuple(coordinates)


def load_recording(
    path: Path,
) -> tuple[list[FrameRecord], Path, float | None, float]:
    """Load a recording and read source FPS from its CSV filename."""
    resolved = path.expanduser().resolve()
    session_payload: dict[str, Any] = {}

    if resolved.is_dir():
        output_directory = resolved
        session_path = output_directory / "session.json"
        csv_path = _find_recording_csv(output_directory)
    elif resolved.name == "session.json":
        output_directory = resolved.parent
        session_path = resolved
        csv_path = _find_recording_csv(output_directory)
    elif resolved.suffix.lower() == ".csv":
        output_directory = resolved.parent
        session_path = output_directory / "session.json"
        csv_path = resolved
    else:
        raise ValueError("请选择记录目录、session.json 或带帧率的 CSV 文件。")

    duration_seconds: float | None = None
    if session_path.exists():
        try:
            session_payload = json.loads(session_path.read_text(encoding="utf-8"))
            duration_raw = session_payload.get("duration_seconds")
            if duration_raw is not None:
                duration_seconds = max(0.0, float(duration_raw))
            files = session_payload.get("files", {})
            if resolved.suffix.lower() != ".csv" and isinstance(files, dict):
                csv_name = files.get("csv")
                if csv_name:
                    candidate = output_directory / str(csv_name)
                    if candidate.exists():
                        csv_path = candidate
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError(f"无法读取会话文件：{error}") from error

    if not csv_path.exists():
        raise FileNotFoundError(f"找不到逐帧结果文件：{csv_path}")

    source_fps = parse_fps_from_csv_filename(csv_path)
    records: list[FrameRecord] = []
    try:
        with csv_path.open(encoding="utf-8-sig", newline="") as file:
            for row_number, row in enumerate(csv.DictReader(file), start=2):
                try:
                    records.append(
                        FrameRecord(
                            frame_index=int(row["frame_index"]),
                            timestamp=row["timestamp"],
                            elapsed_seconds=float(row["elapsed_seconds"]),
                            spot_count=int(row["spot_count"]),
                            image_path=row.get("image_path", ""),
                            spot_coordinates=_parse_spot_coordinates(
                                row.get("spot_coordinates")
                            ),
                            device_stream_id=(
                                int(row["device_stream_id"])
                                if row.get("device_stream_id")
                                else None
                            ),
                            device_frame_seq=(
                                int(row["device_frame_seq"])
                                if row.get("device_frame_seq")
                                else None
                            ),
                        )
                    )
                except (KeyError, TypeError, ValueError) as error:
                    raise ValueError(
                        f"CSV 第 {row_number} 行格式不正确：{error}"
                    ) from error
    except OSError as error:
        raise OSError(f"无法读取逐帧结果：{error}") from error

    return records, output_directory, duration_seconds, source_fps
