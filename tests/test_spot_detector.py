import numpy as np

from noise_detect.detection.spot_detector import SpotDetector
from noise_detect.models import DetectionSettings


def test_detects_separate_white_spots() -> None:
    frame = np.zeros((100, 120), dtype=np.uint8)
    frame[10:15, 20:25] = 255
    frame[50:58, 70:78] = 250

    result = SpotDetector().detect(
        frame,
        DetectionSettings(
            white_threshold=220,
            min_spot_area=4,
            max_spot_area=100,
            blur_kernel_size=1,
            morphology_kernel_size=1,
        ),
    )

    assert result.spot_count == 2
    assert result.bounding_boxes == ((20, 10, 5, 5), (70, 50, 8, 8))
    assert result.plain_frame.shape == (100, 120, 3)
    assert result.annotated_frame.shape == (100, 120, 3)
    assert result.plain_frame[10, 20].tolist() == [255, 255, 255]
    assert not np.array_equal(result.plain_frame, result.annotated_frame)


def test_filters_spots_by_area() -> None:
    frame = np.zeros((50, 50), dtype=np.uint8)
    frame[2:3, 2:3] = 255
    frame[10:20, 10:20] = 255

    result = SpotDetector().detect(
        frame,
        DetectionSettings(
            white_threshold=200,
            min_spot_area=4,
            max_spot_area=50,
            blur_kernel_size=1,
            morphology_kernel_size=1,
        ),
    )

    assert result.spot_count == 0
