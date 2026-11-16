"""Keep master recording features working through the toolkit's background path."""
import csv
import json

import cv2
import numpy as np

from noise_detect.camera.frames import FramePacket
from noise_detect.detection.frame_marker import encode_frame_marker
from noise_detect.detection.spot_detector import SpotDetector
from noise_detect.models import DetectionSettings
from noise_detect.recording.background import BackgroundRecorder
from noise_detect.recording.session import RecordingSession


def test_background_recording_preserves_coordinates_marker_and_video(tmp_path):
    settings = DetectionSettings(
        white_threshold=100, min_spot_area=1,
        blur_kernel_size=1, morphology_kernel_size=1,
    )
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[100:110, 100:110] = 255
    frame = encode_frame_marker(frame, 123, stream_id=456)
    detection = SpotDetector().detect(frame, settings)
    assert detection.spot_coordinates == ((104.5, 104.5),)
    session = RecordingSession(
        tmp_path, settings, source_fps=30,
        export_spot_coordinates=True, record_video=True,
    )
    recorder = BackgroundRecorder(session, device='test', resolution=(1280, 720))
    assert recorder.submit(
        FramePacket(1, session.started_monotonic, detection.plain_frame, 30, detection),
        annotated=True,
    )
    recorder.finish()
    recorder.start()
    assert recorder.wait(3000)
    assert recorder.error is None
    assert recorder.summary.total_frames == 1
    with session.csv_path.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    assert json.loads(rows[0]['spot_coordinates']) == [[104.5, 104.5]]
    assert rows[0]['device_stream_id'] == '456'
    assert rows[0]['device_frame_seq'] == '123'
    metadata = json.loads(session.session_path.read_text(encoding='utf-8'))
    assert metadata['files']['video'] == session.video_path.name
    video = cv2.VideoCapture(str(session.video_path))
    try:
        assert video.isOpened()
        assert round(video.get(cv2.CAP_PROP_FRAME_COUNT)) == 1
    finally:
        video.release()
