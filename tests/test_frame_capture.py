import json
import time

import numpy as np
import pytest

from noise_detect.camera.frames import FramePacket
from noise_detect.defects.frame_capture import FrameCapture, read_frame


def packet(sequence, when, shape=(1080, 1920, 3)):
    frame = np.full(shape, sequence, np.uint8)
    frame.setflags(write=False)
    return FramePacket(sequence, when, frame, 60)


def test_capture_keeps_every_submitted_frame_and_lossless_rgb(tmp_path):
    capture = FrameCapture(tmp_path / 'frames', 0.1, source_kind='usb', source_identity=None)
    for index in range(1, 6):
        assert capture.submit(packet(index, capture.started_at + index * 0.001))
    assert not capture.submit(packet(6, capture.deadline))
    capture.run()
    payload = json.loads((capture.directory / 'capture.json').read_text())
    assert payload['error'] is None
    assert payload['stats']['accepted_frames'] == 5
    assert payload['stats']['saved_frames'] == 5
    assert payload['stats']['pending_frames'] == 0
    assert payload['stats']['max_queue_depth'] == 5
    assert payload['stats']['image_fsync'] is False
    assert payload['stats']['mean_encode_ms'] >= 0
    assert payload['stats']['mean_write_ms'] >= 0
    assert payload['stats']['written_mib'] > 29
    assert [row['sequence'] for row in payload['frames']] == list(range(1, 6))
    assert read_frame(capture.directory / 'frame-000005.bmp')[0, 0].tolist() == [5, 5, 5]


def test_capture_overflow_reports_incomplete_and_drains_accepted_frames(tmp_path):
    capture = FrameCapture(tmp_path / 'frames', 10, source_kind='usb', source_identity=None, capacity=1)
    assert capture.submit(packet(1, capture.started_at))
    assert not capture.submit(packet(2, capture.started_at + 0.01))
    capture.run()
    assert len(capture.frames) == 1
    assert '队列已满' in capture.error


def test_capture_rejects_prestart_and_wrong_resolution(tmp_path):
    capture = FrameCapture(tmp_path / 'frames', 10, source_kind='usb', source_identity=None)
    assert not capture.submit(packet(1, capture.started_at - 0.1))
    assert not capture.submit(packet(2, capture.started_at, (720, 1280, 3)))
    capture.run()
    assert not capture.frames
    assert '1920×1080' in capture.error


def test_capture_finishes_without_new_frames(tmp_path):
    capture = FrameCapture(tmp_path / 'frames', 0.03, source_kind='usb', source_identity=None)
    capture.start()
    assert capture.wait(2000)
    assert '未收到' in capture.error


def test_capture_disk_failure_preserves_error(tmp_path, monkeypatch):
    capture = FrameCapture(tmp_path / 'frames', 10, source_kind='usb', source_identity=None)
    capture.submit(packet(1, capture.started_at))
    monkeypatch.setattr('noise_detect.defects.frame_capture.atomic_write',
                        lambda *args, **kwargs: (_ for _ in ()).throw(OSError('disk full')))
    capture.run()
    assert capture.error
    assert not capture.frames


def test_worker_capture_does_not_depend_on_preview_polling(tmp_path, monkeypatch):
    import cv2
    from noise_detect.camera.capture_worker import CaptureWorker, VideoSource
    from noise_detect.models import DetectionSettings

    class Camera:
        released = False
        def isOpened(self): return True
        def get(self, prop):
            return 60 if prop == cv2.CAP_PROP_FPS else 1920
        def read(self):
            time.sleep(0.01)
            return True, np.zeros((1080, 1920, 3), np.uint8)
        def release(self): self.released = True

    camera = Camera()
    monkeypatch.setattr('noise_detect.camera.capture_worker.open_capture', lambda source: camera)
    capture = FrameCapture(tmp_path / 'frames', 0.15, source_kind='rtsp', source_identity='example.test')
    worker = CaptureWorker(VideoSource.rtsp('rtsp://example.test/live'), DetectionSettings(), preview_only=True)
    worker.set_frame_capture(capture)
    capture.start()
    worker.start()
    try:
        assert capture.wait(3000)
    finally:
        worker.stop()
        assert worker.wait(3000)
    assert camera.released
    assert capture.error is None
    assert len(capture.frames) >= 2
    sequences = [row['sequence'] for row in capture.frames]
    assert sequences == list(range(sequences[0], sequences[-1] + 1))
    assert worker.take_latest() is not None  # UI has not consumed any preview until now.


def test_frame_flush_stall_does_not_overflow_capture_queue(tmp_path, monkeypatch):
    """Model camera arrivals during a slow per-image fsync, without timing races."""
    from noise_detect.defects.storage import atomic_write

    capture = FrameCapture(tmp_path / 'frames', 10, source_kind='usb', source_identity=None, capacity=2)
    first = packet(1, capture.started_at)
    capture.submit(first)
    capture.submit(packet(2, capture.started_at))
    active_path = None
    synced = []

    def tracking_write(path, data, **kwargs):
        nonlocal active_path
        active_path = path
        return atomic_write(path, data, **kwargs)

    def slow_image_sync(descriptor):
        synced.append(active_path.name)
        if active_path.suffix == '.bmp':
            # Two frames arrive while the first write waits for a disk flush.
            capture.submit(first)
            capture.submit(first)
        else:
            # Manifest is still durably committed, after image writes finish.
            assert active_path.name == 'capture.json'

    monkeypatch.setattr('noise_detect.defects.frame_capture.atomic_write', tracking_write)
    monkeypatch.setattr('noise_detect.defects.storage.os.fsync', slow_image_sync)
    # Advance past the deadline only after the first image has been written.
    # Before that, simulated camera arrivals must still be accepted.
    ticks = iter([capture.started_at, capture.deadline])
    monkeypatch.setattr('noise_detect.defects.frame_capture.time.monotonic',
                        lambda: next(ticks, capture.deadline))
    capture.run()
    assert capture.error is None, capture.error
    assert len(capture.frames) == 2
    assert synced == ['capture.json']


def test_capture_refuses_existing_directory(tmp_path):
    with pytest.raises(FileExistsError):
        FrameCapture(tmp_path, 10, source_kind='usb', source_identity=None)
