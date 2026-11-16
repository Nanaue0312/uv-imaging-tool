"""Bounded, opt-in replay diagnostic. Never opens a camera or changes recordings.

Replays up to three images from the newest finished recording into a temporary
subdirectory on the configured output volume, then removes only that directory.
Prints timing aggregates, never device identity, paths, image pixels or URLs.
"""
from __future__ import annotations

import argparse
import itertools
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import cv2
import numpy as np

from noise_detect.camera.frames import FramePacket
from noise_detect.config import AppConfig
from noise_detect.detection.spot_detector import DetectionResult
from noise_detect.models import DetectionSettings
from noise_detect.recording.background import BackgroundRecorder
from noise_detect.recording.session import RecordingSession


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--seconds', type=float, default=4)
    parser.add_argument('--fps', type=float, default=30)
    args = parser.parse_args()
    if not 0 < args.seconds <= 10 or not 0 < args.fps <= 120:
        parser.error('Use at most 10 seconds and 120 FPS')
    cv2.setNumThreads(1)
    root = AppConfig.load().output_directory
    manifests = sorted(root.glob('*/session.json'), key=lambda p: p.stat().st_mtime, reverse=True)
    if not manifests:
        raise SystemExit('No saved recording is available for replay')
    source = manifests[0].parent
    images = []
    for path in itertools.islice((source / 'frames').glob('*.jpg'), 3):
        frame = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        if frame is not None:
            images.append(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    if not images:
        raise SystemExit('No readable saved frames are available')
    samples = {'jpeg_ms': [], 'video_ms': [], 'append_ms': []}

    def timed(name, function):
        def run(*positional, **keywords):
            started = time.perf_counter()
            try:
                return function(*positional, **keywords)
            finally:
                samples[name].append((time.perf_counter() - started) * 1000)
        return run

    with tempfile.TemporaryDirectory(prefix='.recording-replay-', dir=root) as temporary:
        session = RecordingSession(Path(temporary), DetectionSettings(), source_fps=args.fps, record_video=True)
        session._write_video_frame = timed('video_ms', session._write_video_frame)
        session.append = timed('append_ms', session.append)
        recorder = BackgroundRecorder(session, device='replay', resolution=(images[0].shape[1], images[0].shape[0]))
        accepted = 0
        with patch.object(cv2, 'imwrite', timed('jpeg_ms', cv2.imwrite)):
            recorder.start()
            try:
                started = time.monotonic()
                for index in range(round(args.seconds * args.fps)):
                    time.sleep(max(0, started + index / args.fps - time.monotonic()))
                    plain = images[index % len(images)].copy()
                    plain.setflags(write=False)
                    detection = DetectionResult(0, (), plain)
                    packet = FramePacket(index + 1, time.monotonic(), plain, args.fps, detection)
                    if not recorder.submit(packet, annotated=True):
                        break
                    accepted += 1
            finally:
                recorder.finish()
                if not recorder.wait(30000):
                    raise SystemExit('Replay writer did not finish in 30 seconds')
        result = {'resolution': [images[0].shape[1], images[0].shape[0]],
                  'fps': args.fps, 'accepted': accepted, 'saved': recorder.written_count,
                  'max_queue_depth': recorder.max_queue_depth, 'error': recorder.error}
        for name, values in samples.items():
            result[name] = {'mean': round(float(np.mean(values)), 3),
                            'p95': round(float(np.percentile(values, 95)), 3),
                            'max': round(max(values), 3)} if values else None
        print(json.dumps(result, ensure_ascii=False))
        return 1 if recorder.error or accepted != round(args.seconds * args.fps) else 0


if __name__ == '__main__':
    raise SystemExit(main())
