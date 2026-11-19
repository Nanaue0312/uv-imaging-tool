import json

import cv2
import numpy as np
import pytest

from noise_detect.camera.frames import FramePacket
from noise_detect.detection.spot_detector import DetectionResult
from noise_detect.models import DetectionSettings
from noise_detect.recording.background import BackgroundRecorder
from noise_detect.recording.session import RecordingSession


def test_overflow_captures_busy_jpeg_stage_and_preserves_accepted_frames(tmp_path, monkeypatch):
    session = RecordingSession(tmp_path, DetectionSettings(), source_fps=30)
    recorder = BackgroundRecorder(session, device='test', resolution=(8, 8), capacity=8)
    frame = np.zeros((8, 8, 3), np.uint8)
    frame.setflags(write=False)
    detection = DetectionResult(1, ((1, 1, 2, 2),), frame)

    def packet(sequence):
        return FramePacket(sequence, session.started_monotonic + sequence / 30, frame, 30, detection)

    assert recorder.submit(packet(1), annotated=False)
    original_write = cv2.imwrite
    injected = False

    def busy_image_write(*args):
        nonlocal injected
        if not injected:
            injected = True
            # Deterministically model nine arrivals while this write is busy.
            # No sleeps, larger queue, fake dropped frames, or real camera.
            for sequence in range(2, 10):
                assert recorder.submit(packet(sequence), annotated=False)
            assert not recorder.submit(packet(10), annotated=False)
        return original_write(*args)

    monkeypatch.setattr(cv2, 'imwrite', busy_image_write)
    recorder.run()
    assert recorder.error and '队列已满' in recorder.error
    assert recorder.written_count == 9
    payload = json.loads(session.session_path.read_text(encoding='utf-8'))
    assert payload['status'] == 'failed'
    overflow = payload['source']['overflow']
    assert overflow['pending_frames'] == overflow['queue_capacity'] == 8
    assert overflow['written_frames'] == 0
    assert overflow['writer']['active']['stage'] == 'jpeg_write'
    assert overflow['writer']['active']['elapsed_ms'] >= 0
    assert payload['performance']['stages']['jpeg_write']['count'] == 9
    assert payload['performance']['stages']['append_total']['count'] == 9


def test_performance_aggregates_nested_stages_and_failed_calls(monkeypatch):
    from noise_detect.recording.performance import RecordingPerformance
    clock = [0.0]
    monkeypatch.setattr('noise_detect.recording.performance.perf_counter', lambda: clock[0])
    performance = RecordingPerformance()
    with performance.measure('append_total'):
        clock[0] = 0.01
        with pytest.raises(OSError):
            with performance.measure('jpeg_write'):
                clock[0] = 0.41
                snapshot = performance.snapshot()
                assert snapshot['active']['stage'] == 'jpeg_write'
                assert snapshot['active']['elapsed_ms'] == pytest.approx(400)
                raise OSError('test failure')
        assert performance.snapshot()['active']['stage'] == 'append_total'
        clock[0] = 0.5
    snapshot = performance.snapshot()
    assert snapshot['active'] is None
    assert snapshot['stages']['jpeg_write']['max_ms'] == pytest.approx(400)
    assert snapshot['stages']['append_total']['mean_ms'] == pytest.approx(500)


def test_performance_retains_aggregates_not_per_frame_history():
    from noise_detect.recording.performance import RecordingPerformance
    performance = RecordingPerformance()
    for _ in range(10000):
        with performance.measure('jpeg_write'):
            pass
    snapshot = performance.snapshot()
    assert len(snapshot['stages']) == 1
    stage = snapshot['stages']['jpeg_write']
    assert stage['count'] == 10000
    assert set(stage) == {'count', 'mean_ms', 'max_ms', 'total_ms'}


@pytest.mark.parametrize('raises', [False, True])
def test_disk_error_still_records_failed_phase_without_leaking_backend_error(tmp_path, monkeypatch, raises):
    session = RecordingSession(tmp_path, DetectionSettings(), source_fps=30)
    recorder = BackgroundRecorder(session, device='test', resolution=(8, 8))
    frame = np.zeros((8, 8, 3), np.uint8)
    detection = DetectionResult(1, ((1, 1, 2, 2),), frame)
    recorder.submit(FramePacket(1, session.started_monotonic, frame, 30, detection), annotated=False)
    def failed_write(*args):
        if raises:
            raise cv2.error('private-backend-detail')
        return False
    monkeypatch.setattr(cv2, 'imwrite', failed_write)
    recorder.finish()
    recorder.run()
    payload = json.loads(session.session_path.read_text(encoding='utf-8'))
    assert payload['status'] == 'failed'
    assert payload['total_frames'] == 0
    assert payload['performance']['stages']['jpeg_write']['count'] == 1
    assert payload['source']['overflow'] is None
    assert 'private-backend-detail' not in json.dumps(payload)
