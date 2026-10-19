import numpy as np

from noise_detect.detection.frame_marker import (
    decode_frame_marker,
    encode_frame_marker,
)
from noise_detect.detection.spot_detector import SpotDetector
from noise_detect.models import DetectionSettings
from noise_detect.recording.session import RecordingSession


def test_frame_marker_round_trip() -> None:
    frame = np.full((720, 1280, 3), 12, dtype=np.uint8)
    marked = encode_frame_marker(
        frame,
        0x12345678,
        stream_id=0x1122334455667788,
        camera_id=2,
    )

    marker = decode_frame_marker(marked)

    assert marker is not None
    assert marker.camera_id == 2
    assert marker.stream_id == 0x1122334455667788
    assert marker.frame_seq == 0x12345678


def test_corrupt_marker_is_not_accepted() -> None:
    frame = np.full((720, 1280, 3), 12, dtype=np.uint8)
    marked = encode_frame_marker(frame, 123, stream_id=456)
    marked[672:676, 16:20] = 235

    assert decode_frame_marker(marked) is None


def test_recording_persists_device_marker_identity(tmp_path) -> None:
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    frame = encode_frame_marker(frame, 123, stream_id=456)
    session = RecordingSession(tmp_path, DetectionSettings(), source_fps=30.0)
    record = session.append(0, frame)
    summary = session.stop(device="test", resolution=(1280, 720))

    assert record.device_stream_id == 456
    assert record.device_frame_seq == 123
    row = summary.csv_path.read_text(encoding="utf-8-sig").splitlines()[1]
    assert ",456,123," in f",{row},"


def test_detector_excludes_valid_marker_region() -> None:
    frame = np.zeros((720, 1280), dtype=np.uint8)
    marked = encode_frame_marker(frame, 123, stream_id=456)

    result = SpotDetector().detect(
        marked,
        DetectionSettings(
            white_threshold=100,
            min_spot_area=1,
            max_spot_area=50000,
            blur_kernel_size=1,
            morphology_kernel_size=1,
        ),
    )

    assert result.spot_count == 0
