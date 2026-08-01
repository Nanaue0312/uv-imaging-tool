from __future__ import annotations

import math
import re
from pathlib import Path

CSV_NAME_PREFIX = "spot_counts"
_FPS_PATTERN = re.compile(
    rf"^{CSV_NAME_PREFIX}_fps_(?P<fps>\d+)\.csv$",
    re.IGNORECASE,
)


def build_csv_filename(source_fps: float) -> str:
    """Build a CSV filename containing the camera-reported frame rate."""
    if not math.isfinite(source_fps) or source_fps <= 0:
        raise ValueError("相机没有提供有效帧率，无法生成带帧率的 CSV 文件名。")
    rounded_fps = round(source_fps)
    if rounded_fps <= 0:
        raise ValueError("相机帧率四舍五入后无效。")
    return f"{CSV_NAME_PREFIX}_fps_{rounded_fps}.csv"


def parse_fps_from_csv_filename(path: Path) -> float:
    """Read the source frame rate encoded in a recording CSV filename."""
    match = _FPS_PATTERN.fullmatch(path.name)
    if match is None:
        raise ValueError(
            "CSV 文件名中缺少帧率信息。应使用类似 spot_counts_fps_30.csv 的文件名。"
        )
    try:
        fps = int(match.group("fps")) * 1.0
    except (TypeError, ValueError) as error:
        raise ValueError(f"CSV 文件名中的帧率无效：{path.name}") from error
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError(f"CSV 文件名中的帧率无效：{path.name}")
    return fps
