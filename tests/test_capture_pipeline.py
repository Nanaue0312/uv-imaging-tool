import cv2
import numpy as np
import pytest


@pytest.fixture(autouse=True)
def opencv_external_device_boundary(monkeypatch):
    monkeypatch.setenv('NOISE_DETECT_RTSP_DECODER', 'opencv')

from noise_detect.camera.capture_worker import CaptureWorker, VideoSource
from noise_detect.models import DetectionSettings


class FakeCapture:
    def __init__(self, worker):
        self.worker = worker
        self.frame = np.zeros((8, 8, 3), np.uint8)
        self.index = 0
        self.released = False

    def isOpened(self):
        return True

    def get(self, prop):
        return 30.0 if prop == cv2.CAP_PROP_FPS else 8.0

    def read(self):
        self.index += 1
        if self.index > 3:
            self.worker.stop()
            return False, None
        self.frame[:] = self.index * 60
        return True, self.frame

    def release(self):
        self.released = True
        self.frame[:] = 0


def test_preview_only_latest_frame_is_owned_and_has_no_detection(monkeypatch):
    worker = CaptureWorker(VideoSource.rtsp('rtsp://example.test/live'), DetectionSettings(), preview_only=True)
    capture = FakeCapture(worker)
    monkeypatch.setattr(cv2, 'VideoCapture', lambda *args: capture)
    worker.run()
    packet = worker.take_latest()
    assert packet.sequence == 3
    assert packet.plain_frame[0, 0].tolist() == [180, 180, 180]
    assert packet.detection is None
    assert worker.take_latest() is None
    assert capture.released


def test_recording_receives_all_frames_even_when_preview_is_not_polled(tmp_path, monkeypatch):
    from noise_detect.recording.session import RecordingSession
    from noise_detect.recording.background import BackgroundRecorder
    session = RecordingSession(tmp_path, DetectionSettings(), source_fps=30)
    recorder = BackgroundRecorder(session, device='test', resolution=(8, 8))
    worker = CaptureWorker(VideoSource.rtsp('rtsp://example.test/live'), DetectionSettings())
    worker.set_recorder(recorder, annotated=False)
    capture = FakeCapture(worker)
    monkeypatch.setattr(cv2, 'VideoCapture', lambda *args: capture)
    recorder.start()
    worker.run()
    recorder.finish()
    assert recorder.wait(3000)
    assert recorder.summary.total_frames == 3
    assert worker.take_latest().sequence == 3
    assert recorder.error is None


def test_detection_plain_pixels_are_independent_of_annotation_and_source():
    from noise_detect.detection.spot_detector import SpotDetector
    frame = np.zeros((32, 32, 3), np.uint8)
    frame[10:20, 10:20] = 255
    result = SpotDetector().detect(frame, DetectionSettings(min_spot_area=1, blur_kernel_size=1, morphology_kernel_size=1))
    frame[:] = 123
    assert result.plain_frame[0, 0].tolist() == [0, 0, 0]
    assert result.plain_frame[10, 10].tolist() == [255, 255, 255]
    assert result.annotated_frame[10, 10].tolist() == [255, 0, 0]
    assert not result.plain_frame.flags.writeable
    assert not result.annotated_frame.flags.writeable


def test_read_exception_releases_device_and_reports_safe_error(monkeypatch):
    worker = CaptureWorker(VideoSource.rtsp('rtsp://user:secret@example.test/live'), DetectionSettings())
    capture = FakeCapture(worker)
    def fail():
        raise cv2.error('rtsp://user:secret@example.test/live')
    capture.read = fail
    monkeypatch.setattr(cv2, 'VideoCapture', lambda *args: capture)
    errors = []
    worker.camera_error.connect(errors.append)
    worker.run()
    assert capture.released
    assert len(errors) == 1
    assert 'secret' not in errors[0]


def test_source_failure_marks_recording_incomplete_and_preserves_accepted_frames(tmp_path, monkeypatch):
    import json
    from noise_detect.recording.session import RecordingSession
    from noise_detect.recording.background import BackgroundRecorder
    session = RecordingSession(tmp_path, DetectionSettings(), source_fps=30)
    recorder = BackgroundRecorder(session, device='test', resolution=(8, 8))
    worker = CaptureWorker(VideoSource.rtsp('rtsp://example.test/live'), DetectionSettings())
    worker.set_recorder(recorder)
    class Disconnected(FakeCapture):
        def read(self):
            if self.index == 3:
                raise cv2.error('connection lost')
            return super().read()
    monkeypatch.setattr(cv2, 'VideoCapture', lambda *args: Disconnected(worker))
    recorder.start()
    worker.run()
    recorder.finish()
    assert recorder.wait(3000)
    assert recorder.summary.total_frames == 3
    assert recorder.error
    assert json.loads(session.session_path.read_text())['status'] == 'failed'


def test_capture_and_detect_run_concurrently_while_recording(tmp_path, monkeypatch):
    import threading
    import time
    from noise_detect.recording.session import RecordingSession
    from noise_detect.recording.background import BackgroundRecorder

    session = RecordingSession(tmp_path, DetectionSettings(), source_fps=30)
    recorder = BackgroundRecorder(session, device='test', resolution=(16, 16))
    worker = CaptureWorker(VideoSource.rtsp('rtsp://example.test/live'), DetectionSettings())
    worker.set_recorder(recorder, annotated=False)

    thread_ids = {'read': set(), 'detect': set()}
    original_detect = worker._detector.detect

    def tracked_detect(frame, settings):
        thread_ids['detect'].add(threading.get_ident())
        time.sleep(0.005)
        return original_detect(frame, settings)

    monkeypatch.setattr(worker._detector, 'detect', tracked_detect)

    class PacedCapture:
        def __init__(self):
            self.index = 0
            self.released = False

        def isOpened(self):
            return True

        def get(self, prop):
            return 30.0 if prop == cv2.CAP_PROP_FPS else 16.0

        def read(self):
            thread_ids['read'].add(threading.get_ident())
            self.index += 1
            if self.index > 6:
                worker.stop()
                return False, None
            time.sleep(0.005)
            return True, np.zeros((16, 16, 3), np.uint8)

        def release(self):
            self.released = True

    capture = PacedCapture()
    monkeypatch.setattr(cv2, 'VideoCapture', lambda *args: capture)
    recorder.start()
    worker.run()
    recorder.finish()
    assert recorder.wait(3000)
    assert recorder.error is None
    assert recorder.summary.total_frames == 6
    assert capture.released
    assert thread_ids['read'] and thread_ids['detect']
    assert thread_ids['read'] != thread_ids['detect']


def test_capture_detect_queue_overflow_reports_explicit_error_while_recording(tmp_path, monkeypatch):
    import threading
    from noise_detect.recording.session import RecordingSession
    from noise_detect.recording.background import BackgroundRecorder

    session = RecordingSession(tmp_path, DetectionSettings(), source_fps=30)
    recorder = BackgroundRecorder(session, device='test', resolution=(16, 16))
    worker = CaptureWorker(VideoSource.rtsp('rtsp://example.test/live'), DetectionSettings())
    worker.set_recorder(recorder, annotated=False)

    detect_started = threading.Event()
    release_detect = threading.Event()
    original_detect = worker._detector.detect
    first_call = True

    def blocking_detect(frame, settings):
        nonlocal first_call
        if first_call:
            first_call = False
            detect_started.set()
            release_detect.wait(timeout=0.15)
        return original_detect(frame, settings)

    monkeypatch.setattr(worker._detector, 'detect', blocking_detect)

    class BurstCapture:
        def __init__(self):
            self.index = 0

        def isOpened(self):
            return True

        def get(self, prop):
            return 30.0 if prop == cv2.CAP_PROP_FPS else 16.0

        def read(self):
            self.index += 1
            if self.index == 2:
                detect_started.wait(timeout=2.0)
            if self.index > 25:
                worker.stop()
                return False, None
            return True, np.zeros((16, 16, 3), np.uint8)

        def release(self):
            release_detect.set()

    errors = []
    worker.camera_error.connect(errors.append)
    monkeypatch.setattr(cv2, 'VideoCapture', lambda *args: BurstCapture())
    recorder.start()
    worker.run()
    assert recorder.wait(3000)
    assert any('队列已满' in err for err in errors)
    assert recorder.error is not None and '队列已满' in recorder.error


def test_usb_fourcc_and_fps_optional_negotiation_and_readback(monkeypatch):
    source = VideoSource.usb(0)
    worker = CaptureWorker(
        source,
        DetectionSettings(),
        usb_resolution=(1920, 1080),
        usb_fourcc='MJPG',
        usb_fps=60.0,
    )
    mjpg_code = float(cv2.VideoWriter_fourcc(*'MJPG'))

    class FakeUsbCapture:
        def __init__(self):
            self.sets = []

        def isOpened(self):
            return True

        def set(self, prop, value):
            self.sets.append((prop, value))
            return True

        def get(self, prop):
            if prop == cv2.CAP_PROP_FOURCC:
                return mjpg_code
            if prop == cv2.CAP_PROP_FPS:
                return 60.0
            if prop == cv2.CAP_PROP_FRAME_WIDTH:
                return 1920.0
            if prop == cv2.CAP_PROP_FRAME_HEIGHT:
                return 1080.0
            return 0.0

        def read(self):
            worker.stop()
            return False, None

        def release(self):
            pass

    capture = FakeUsbCapture()
    monkeypatch.setattr('noise_detect.camera.capture_worker.open_capture', lambda _s: capture)
    worker.run()
    assert (cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG')) in capture.sets
    assert (cv2.CAP_PROP_FPS, 60.0) in capture.sets
    assert worker.actual_fourcc == 'MJPG'
