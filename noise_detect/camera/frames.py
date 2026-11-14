from __future__ import annotations

from dataclasses import dataclass
import numpy as np

from noise_detect.detection.spot_detector import DetectionResult


@dataclass(frozen=True)
class FramePacket:
    sequence: int
    captured_at: float
    plain_frame: np.ndarray
    fps: float
    detection: DetectionResult | None = None
