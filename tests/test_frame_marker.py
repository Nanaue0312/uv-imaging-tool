import numpy as np
import pytest

from noise_detect.camera.frames import FramePacket
from noise_detect.detection.frame_marker import (
    MARKER_COLS,
    MARKER_ROWS,
    decode_frame_marker,
    encode_frame_marker,
    marker_region,
)
from noise_detect.detection.spot_detector import SpotDetector
from noise_detect.models import DetectionSettings
from noise_detect.recording.background import BackgroundRecorder
from noise_detect.recording.result_loader import load_recording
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
    assert result.annotated_frame is result.plain_frame
    assert not result.annotated_frame.flags.writeable
    assert result.device_marker is not None
    assert result.device_marker_checked is True


def test_detector_caches_marker_for_recorder_even_when_annotations_overlap_corner(tmp_path) -> None:
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    x0, y0, cell = marker_region(1280, 720)
    marker_width = MARKER_COLS * cell
    marker_height = MARKER_ROWS * cell
    # Surround the marker corner with a bright border so the detected box spans over it.
    frame[y0 - 4 : y0 + marker_height + 4, x0 - 4 : x0 + marker_width + 4] = 255
    marked = encode_frame_marker(frame, 123, stream_id=456, camera_id=2)

    settings = DetectionSettings(
        white_threshold=100,
        min_spot_area=1,
        max_spot_area=50000,
        blur_kernel_size=1,
        morphology_kernel_size=1,
    )
    result = SpotDetector().detect(marked, settings)
    assert result.spot_count == 1
    assert result.device_marker is not None
    assert result.device_marker.stream_id == 456
    assert result.device_marker.frame_seq == 123

    session = RecordingSession(tmp_path, settings, source_fps=30.0)
    recorder = BackgroundRecorder(session, device="test", resolution=(1280, 720))
    recorder.submit(
        FramePacket(1, session.started_monotonic, result.plain_frame, 30.0, result),
        annotated=True,
    )
    recorder.finish()
    recorder.run()
    assert recorder.error is None
    records, _, _, _ = load_recording(session.csv_path)
    assert len(records) == 1
    assert records[0].device_stream_id == 456
    assert records[0].device_frame_seq == 123


def test_decode_marker_handles_540p_and_rejects_too_small_cells() -> None:
    frame_540p = encode_frame_marker(np.zeros((540, 960, 3), dtype=np.uint8), 77, stream_id=88)
    marker = decode_frame_marker(frame_540p)
    assert marker is not None
    assert marker.stream_id == 88
    assert marker.frame_seq == 77

    # 640x360 yields cell=2 and inset=1, leaving no interior pixels.
    assert decode_frame_marker(np.zeros((360, 640, 3), dtype=np.uint8)) is None
    with pytest.raises(ValueError):
        decode_frame_marker(np.zeros((720, 1280, 2), dtype=np.uint8))
