from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from numpy.typing import NDArray

from noise_detect.models import DetectionSettings

GrayFrame = NDArray[np.uint8]
ColorFrame = NDArray[np.uint8]
BoundingBox = tuple[int, int, int, int]


@dataclass(frozen=True, slots=True)
class DetectionResult:
    spot_count: int
    bounding_boxes: tuple[BoundingBox, ...]
    plain_frame: ColorFrame
    annotated_frame: ColorFrame


class SpotDetector:
    def detect(
        self,
        frame: NDArray[np.generic],
        settings: DetectionSettings,
    ) -> DetectionResult:
        settings.validate()
        gray = self._normalize_grayscale(frame)

        if settings.blur_kernel_size > 1:
            gray_for_detection = cv2.GaussianBlur(
                gray,
                (settings.blur_kernel_size, settings.blur_kernel_size),
                0,
            )
        else:
            gray_for_detection = gray

        _, mask = cv2.threshold(
            gray_for_detection,
            settings.white_threshold,
            255,
            cv2.THRESH_BINARY,
        )

        if settings.morphology_kernel_size > 1:
            kernel = np.ones(
                (settings.morphology_kernel_size, settings.morphology_kernel_size),
                dtype=np.uint8,
            )
            mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)

        label_count, _, stats, _ = cv2.connectedComponentsWithStats(
            mask,
            connectivity=8,
        )

        boxes: list[BoundingBox] = []
        for label in range(1, label_count):
            row = stats[label]
            area = row[cv2.CC_STAT_AREA].item()
            if settings.min_spot_area <= area <= settings.max_spot_area:
                boxes.append(
                    (
                        row[cv2.CC_STAT_LEFT].item(),
                        row[cv2.CC_STAT_TOP].item(),
                        row[cv2.CC_STAT_WIDTH].item(),
                        row[cv2.CC_STAT_HEIGHT].item(),
                    )
                )

        plain: ColorFrame = np.repeat(gray[:, :, np.newaxis], 3, axis=2)
        annotated: ColorFrame = plain.copy()
        for index, (x, y, width, height) in enumerate(boxes, start=1):
            cv2.rectangle(
                annotated,
                (x, y),
                (x + width - 1, y + height - 1),
                (255, 0, 0),
                2,
            )
            cv2.putText(
                annotated,
                str(index),
                (x, max(14, y - 4)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.45,
                (255, 0, 0),
                1,
                cv2.LINE_AA,
            )

        return DetectionResult(
            spot_count=len(boxes),
            bounding_boxes=tuple(boxes),
            plain_frame=plain,
            annotated_frame=annotated,
        )

    @staticmethod
    def _normalize_grayscale(frame: NDArray[np.generic]) -> GrayFrame:
        if frame.size == 0:
            raise ValueError("相机返回了空画面。")
        if frame.ndim == 2:
            gray = frame
        elif frame.ndim == 3 and frame.shape[2] == 1:
            gray = frame[:, :, 0]
        elif frame.ndim == 3 and frame.shape[2] in (3, 4):
            # Some UVC drivers expose grayscale sensors as repeated BGR channels.
            gray = frame[:, :, 0]
        else:
            raise ValueError(f"不支持的相机画面形状：{frame.shape}")

        if gray.dtype == np.uint8:
            gray_uint8 = gray.astype(np.uint8, copy=False)
        else:
            gray_float = np.asarray(gray, dtype=np.float64)
            minimum = np.min(gray_float).item()
            maximum = np.max(gray_float).item()
            if maximum <= minimum:
                gray_uint8 = np.zeros(gray_float.shape, dtype=np.uint8)
            else:
                scaled = (gray_float - minimum) * (255.0 / (maximum - minimum))
                gray_uint8 = np.clip(scaled, 0, 255).astype(np.uint8)
        return np.ascontiguousarray(gray_uint8, dtype=np.uint8)
