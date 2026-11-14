from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Tuple, TypeAlias

import cv2  # type: ignore[import-not-found]
import numpy as np  # type: ignore[import-not-found]
from numpy.typing import NDArray  # type: ignore[import-not-found]

from noise_detect.detection.frame_marker import decode_frame_marker
from noise_detect.models import DetectionSettings

GrayFrame: TypeAlias = NDArray[np.uint8]
ColorFrame: TypeAlias = NDArray[np.uint8]
BoundingBox: TypeAlias = Tuple[int, int, int, int]

# Temporal denoising can attenuate short asynchronous flashes far below the
# configured absolute white level.  Only on an almost completely dark frame do
# we cap the threshold, preserving the configured value for normal pictures.
DARK_FRAME_QUANTILE = 0.999
DARK_FRAME_BACKGROUND_MAX = 8
DARK_FRAME_WHITE_THRESHOLD = 10


@dataclass(frozen=True)
class DetectionResult:
    spot_count: int
    bounding_boxes: tuple[BoundingBox, ...]
    plain_frame: ColorFrame

    @cached_property
    def annotated_frame(self) -> ColorFrame:
        """Render only when a preview/recorder actually needs annotations."""
        annotated = self.plain_frame.copy()
        for index, (x, y, width, height) in enumerate(self.bounding_boxes, 1):
            cv2.rectangle(annotated, (x, y), (x + width - 1, y + height - 1), (255, 0, 0), 2)
            cv2.putText(annotated, str(index), (x, max(14, y - 4)), cv2.FONT_HERSHEY_SIMPLEX,
                        0.45, (255, 0, 0), 1, cv2.LINE_AA)
        annotated.setflags(write=False)
        return annotated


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

        # The optional device frame marker is written after denoising. Remove
        # its reserved corner before morphology so its white cells cannot be
        # reported as noise spots.
        device_marker = decode_frame_marker(gray)
        if device_marker is not None:
            mask[
                device_marker.y : device_marker.y + device_marker.height,
                device_marker.x : device_marker.x + device_marker.width,
            ] = 0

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

        plain = self.color_frame(frame)
        plain.setflags(write=False)

        return DetectionResult(
            spot_count=len(boxes),
            bounding_boxes=tuple(boxes),
            plain_frame=plain,
        )

    @staticmethod
    def _effective_white_threshold(gray: GrayFrame, configured_threshold: int) -> int:
        if configured_threshold <= DARK_FRAME_WHITE_THRESHOLD:
            return configured_threshold

        histogram = cv2.calcHist([gray], [0], None, [256], [0, 256]).ravel()
        cumulative = np.cumsum(histogram)
        quantile_count = gray.size * DARK_FRAME_QUANTILE
        background_level = int(np.searchsorted(cumulative, quantile_count))
        if background_level <= DARK_FRAME_BACKGROUND_MAX:
            return DARK_FRAME_WHITE_THRESHOLD
        return configured_threshold

    @classmethod
    def _normalize_grayscale(cls, frame: NDArray[np.generic]) -> GrayFrame:
        if frame.size == 0:
            raise ValueError("相机返回了空画面。")
        if frame.ndim == 2:
            gray = frame
        elif frame.ndim == 3 and frame.shape[2] == 1:
            gray = frame[:, :, 0]
        elif frame.ndim == 3 and frame.shape[2] == 3:
            # OpenCV returns color capture frames in BGR order.  Convert to a
            # luminance image only for detection so the UI/recording can still
            # use the original color frame.
            gray = cv2.cvtColor(cls._normalize_uint8(frame), cv2.COLOR_BGR2GRAY)
        elif frame.ndim == 3 and frame.shape[2] == 4:
            gray = cv2.cvtColor(cls._normalize_uint8(frame), cv2.COLOR_BGRA2GRAY)
        else:
            raise ValueError(f"不支持的相机画面形状：{frame.shape}")

        return cls._normalize_uint8(gray)

    @classmethod
    def color_frame(cls, frame: NDArray[np.generic]) -> ColorFrame:
        if frame.size == 0:
            raise ValueError("相机返回了空画面。")
        if frame.ndim == 2:
            rgb = np.repeat(cls._normalize_uint8(frame)[:, :, np.newaxis], 3, axis=2)
        elif frame.ndim == 3 and frame.shape[2] == 1:
            gray = cls._normalize_uint8(frame[:, :, 0])
            rgb = np.repeat(gray[:, :, np.newaxis], 3, axis=2)
        elif frame.ndim == 3 and frame.shape[2] == 3:
            # Capture frames come from OpenCV as BGR; the Qt UI and recorder
            # expect RGB, so preserve the original picture while swapping order.
            rgb = cv2.cvtColor(cls._normalize_uint8(frame), cv2.COLOR_BGR2RGB)
        elif frame.ndim == 3 and frame.shape[2] == 4:
            rgb = cv2.cvtColor(cls._normalize_uint8(frame), cv2.COLOR_BGRA2RGB)
        else:
            raise ValueError(f"不支持的相机画面形状：{frame.shape}")
        return np.ascontiguousarray(rgb, dtype=np.uint8)

    @staticmethod
    def _normalize_uint8(frame: NDArray[np.generic]) -> NDArray[np.uint8]:
        if frame.dtype == np.uint8:
            frame_uint8 = frame.astype(np.uint8, copy=False)
        else:
            frame_float = np.asarray(frame, dtype=np.float64)
            minimum = np.min(frame_float).item()
            maximum = np.max(frame_float).item()
            if maximum <= minimum:
                frame_uint8 = np.zeros(frame_float.shape, dtype=np.uint8)
            else:
                scaled = (frame_float - minimum) * (255.0 / (maximum - minimum))
                frame_uint8 = np.clip(scaled, 0, 255).astype(np.uint8)
        return np.ascontiguousarray(frame_uint8, dtype=np.uint8)
