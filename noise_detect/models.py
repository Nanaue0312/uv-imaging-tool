from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class DetectionSettings:
    white_threshold: int = 220
    min_spot_area: int = 5
    max_spot_area: int = 500
    blur_kernel_size: int = 3
    morphology_kernel_size: int = 3

    def validate(self) -> None:
        if not 0 <= self.white_threshold <= 255:
            raise ValueError("白色阈值必须在 0 到 255 之间。")
        if self.min_spot_area < 1:
            raise ValueError("最小光斑面积必须大于 0。")
        if self.max_spot_area < self.min_spot_area:
            raise ValueError("最大光斑面积不能小于最小光斑面积。")
        for name, value in (
            ("模糊核大小", self.blur_kernel_size),
            ("形态学核大小", self.morphology_kernel_size),
        ):
            if value < 1 or value % 2 == 0:
                raise ValueError(f"{name}必须是大于 0 的奇数。")

    def to_dict(self) -> dict[str, int]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DetectionSettings:
        defaults = cls()

        def read_int(key: str, default: int) -> int:
            value = data.get(key, default)
            try:
                return int(value)
            except (TypeError, ValueError) as error:
                raise ValueError(f"检测参数 {key} 必须是整数。") from error

        settings = cls(
            white_threshold=read_int("white_threshold", defaults.white_threshold),
            min_spot_area=read_int("min_spot_area", defaults.min_spot_area),
            max_spot_area=read_int("max_spot_area", defaults.max_spot_area),
            blur_kernel_size=read_int(
                "blur_kernel_size", defaults.blur_kernel_size
            ),
            morphology_kernel_size=read_int(
                "morphology_kernel_size", defaults.morphology_kernel_size
            ),
        )
        settings.validate()
        return settings


@dataclass(frozen=True, slots=True)
class FrameRecord:
    frame_index: int
    timestamp: str
    elapsed_seconds: float
    spot_count: int
    image_path: str


@dataclass(frozen=True, slots=True)
class SessionSummary:
    output_directory: Path
    csv_path: Path
    chart_path: Path | None
    session_path: Path
    total_frames: int
    duration_seconds: float
