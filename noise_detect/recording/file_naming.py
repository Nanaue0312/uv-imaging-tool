from __future__ import annotations

from datetime import datetime
import math
import re
from pathlib import Path

CSV_NAME_PREFIX = "spot_counts"
MAX_DEVICE_NAME_LENGTH = 64
_FPS_PATTERN = re.compile(
    rf"^{CSV_NAME_PREFIX}_fps_(?P<fps>\d+)\.csv$",
    re.IGNORECASE,
)
_INVALID_DIR_CHARS_PATTERN = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f\s]+')
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def sanitize_device_name(device_name: str | None) -> str:
    """Normalize a device name into a cross-platform directory prefix."""
    if device_name is None:
        return ""
    sanitized = _INVALID_DIR_CHARS_PATTERN.sub("_", device_name)
    sanitized = re.sub(r"_+", "_", sanitized).strip("._")
    sanitized = sanitized[:MAX_DEVICE_NAME_LENGTH].rstrip("._")
    if not sanitized:
        return ""
    if sanitized.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        sanitized = f"device_{sanitized}"[:MAX_DEVICE_NAME_LENGTH].rstrip("._")
    return sanitized


def build_session_directory_name(
    started_at: datetime,
    device_name: str | None = None,
) -> str:
    """Build a session output folder name from device name and start time."""
    timestamp = started_at.strftime("%Y%m%d_%H%M%S_%f")
    safe_device = sanitize_device_name(device_name)
    return f"{safe_device}_{timestamp}" if safe_device else timestamp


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
