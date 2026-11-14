from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields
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
class UsbPuControlSettings:
    """Optional USB UVC Processing Unit control values.

    Values are stored as floats for OpenCV's platform-dependent ranges. On macOS,
    the uvc-util transport additionally validates raw integers and device ranges.
    """

    brightness: float | None = None
    contrast: float | None = None
    saturation: float | None = None
    hue: float | None = None
    sharpness: float | None = None
    gamma: float | None = None
    gain: float | None = None
    backlight_compensation: float | None = None
    white_balance_temperature: float | None = None

    @staticmethod
    def _validated_float(key: str, raw_value: Any) -> float:
        try:
            value = float(raw_value)
        except (TypeError, ValueError) as error:
            raise ValueError(f"USB PU 参数 {key} 必须是数字。") from error
        if not math.isfinite(value):
            raise ValueError(f"USB PU 参数 {key} 必须是有限数字。")
        return value

    def _validated_values(self) -> dict[str, float]:
        payload: dict[str, float] = {}
        for field in fields(self):
            value = getattr(self, field.name)
            if value is not None:
                payload[field.name] = self._validated_float(field.name, value)
        return payload

    def validate(self) -> None:
        self._validated_values()

    def to_dict(self) -> dict[str, float]:
        return self._validated_values()

    def active_values(self) -> dict[str, float]:
        return self.to_dict()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UsbPuControlSettings:
        valid_keys = {field.name for field in fields(cls)}

        def read_optional_float(key: str) -> float | None:
            if key not in data or data[key] in (None, ""):
                return None
            return cls._validated_float(key, data[key])

        settings = cls(
            **{key: read_optional_float(key) for key in valid_keys},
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
    # Pixel-center coordinates (x, y) for the detected spots in this frame.
    # Older CSV files do not contain this field, so it defaults to no points.
    spot_coordinates: tuple[tuple[float, float], ...] = ()
    # Device-side binary marker identity. None means marker disabled or invalid.
    device_stream_id: int | None = None
    device_frame_seq: int | None = None


@dataclass(frozen=True, slots=True)
class SessionSummary:
    output_directory: Path
    csv_path: Path
    chart_path: Path | None
    session_path: Path
    total_frames: int
    duration_seconds: float
