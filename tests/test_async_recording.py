import json
import numpy as np

from noise_detect.camera.frames import FramePacket
from noise_detect.detection.spot_detector import SpotDetector
from noise_detect.models import DetectionSettings
from noise_detect.recording.session import RecordingSession
from noise_detect.recording.background import BackgroundRecorder
from noise_detect.recording.result_loader import load_recording


def test_recorder_drains_accepted_frames_without_ui_preview(tmp_path):
    settings = DetectionSettings(white_threshold=20, min_spot_area=1, blur_kernel_size=1, morphology_kernel_size=1)
    session = RecordingSession(tmp_path, settings, source_fps=30)
    recorder = BackgroundRecorder(session, device='test', resolution=(8, 8))
    recorder.start()
    for index in range(3):
        detection = SpotDetector().detect(np.full((8, 8, 3), index * 40, np.uint8), settings)
        packet = FramePacket(index + 1, session.started_monotonic + index / 30, detection.plain_frame, 30, detection)
        assert recorder.submit(packet, annotated=False)
    recorder.finish()
    assert recorder.wait(3000)
    assert recorder.error is None
    assert recorder.summary.total_frames == 3
    records, _, _, _ = load_recording(session.csv_path)
    assert [r.frame_index for r in records] == [1, 2, 3]
    assert [r.spot_count for r in records] == [0, 1, 1]
    metadata = json.loads(session.session_path.read_text())
    assert metadata['status'] == 'completed'
    assert metadata['source']['first_capture_sequence'] == 1
    assert metadata['source']['last_capture_sequence'] == 3


def test_overflow_is_explicit_and_drains_previously_accepted_frames(tmp_path):
    session = RecordingSession(tmp_path, DetectionSettings(), source_fps=30)
    recorder = BackgroundRecorder(session, device='test', resolution=(8, 8), capacity=1)
    detection = SpotDetector().detect(np.zeros((8, 8, 3), np.uint8), DetectionSettings())
    first = FramePacket(10, session.started_monotonic, detection.plain_frame, 30, detection)
    second = FramePacket(11, session.started_monotonic + 0.01, detection.plain_frame, 30, detection)
    assert recorder.submit(first, annotated=False)
    assert not recorder.submit(second, annotated=False)
    assert recorder.error
    recorder.start()
    assert recorder.wait(3000)
    assert recorder.summary.total_frames == 1
    metadata = json.loads(session.session_path.read_text())
    assert metadata['status'] == 'failed'
    assert metadata['source']['last_capture_sequence'] == 10


def test_disk_failure_finishes_and_preserves_session_artifacts(tmp_path, monkeypatch):
    import cv2
    session = RecordingSession(tmp_path, DetectionSettings(), source_fps=30)
    recorder = BackgroundRecorder(session, device='test', resolution=(8, 8))
    settings = DetectionSettings(white_threshold=100, min_spot_area=1, blur_kernel_size=1, morphology_kernel_size=1)
    frame = np.full((8, 8, 3), 255, np.uint8)
    detection = SpotDetector().detect(frame, settings)
    assert detection.spot_count == 1
    recorder.submit(FramePacket(1, session.started_monotonic, detection.plain_frame, 30, detection), annotated=True)
    monkeypatch.setattr(cv2, 'imwrite', lambda *args: False)
    recorder.start()
    recorder.finish()
    assert recorder.wait(3000)
    assert recorder.error
    assert recorder.summary.total_frames == 0
    assert json.loads(session.session_path.read_text())['status'] == 'failed'


def test_zero_spot_frames_do_not_invoke_jpeg_write(tmp_path, monkeypatch):
    import cv2
    session = RecordingSession(tmp_path, DetectionSettings(), source_fps=30)
    recorder = BackgroundRecorder(session, device='test', resolution=(8, 8))
    detection = SpotDetector().detect(np.zeros((8, 8, 3), np.uint8), DetectionSettings())
    assert detection.spot_count == 0
    monkeypatch.setattr(cv2, 'imwrite', lambda *args: (_ for _ in ()).throw(AssertionError('should not write zero-spot jpg')))
    recorder.submit(FramePacket(1, session.started_monotonic, detection.plain_frame, 30, detection), annotated=False)
    recorder.start()
    recorder.finish()
    assert recorder.wait(3000)
    assert recorder.error is None
    assert recorder.summary.total_frames == 1
    assert session.records[0].image_path == ''
