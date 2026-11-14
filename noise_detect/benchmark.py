"""Headless stage benchmark. Does not claim to measure Qt rendering or hardware use.

Run: python -m noise_detect.benchmark --synthetic --frames 300
Real sources are opt-in: --usb INDEX or --rtsp-env ENVIRONMENT_VARIABLE_NAME.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

import cv2
import numpy as np

from noise_detect.camera.capture_worker import VideoSource, open_capture
from noise_detect.detection.spot_detector import SpotDetector
from noise_detect.models import DetectionSettings
from noise_detect.recording.session import RecordingSession


def _rss_bytes() -> int | None:
    try:
        if sys.platform.startswith('linux'):
            pages = int(Path('/proc/self/statm').read_text().split()[1])
            return pages * os.sysconf('SC_PAGE_SIZE')
        if sys.platform == 'darwin':
            value = subprocess.check_output(['ps', '-o', 'rss=', '-p', str(os.getpid())], timeout=2)
            return int(value.strip()) * 1024
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def benchmark_frames(frames, *, mode: str = 'monitor', output: Path | None = None,
                     source_fps: float = 30.0) -> dict:
    if mode not in ('preview', 'monitor', 'record'):
        raise ValueError('Unknown benchmark mode')
    if mode == 'record' and output is None:
        raise ValueError('Record benchmark requires an output directory')
    detector, settings = SpotDetector(), DetectionSettings()
    stages = {}
    rss = []
    count = 0
    dimensions = None
    session = RecordingSession(output, settings, source_fps=source_fps) if mode == 'record' else None
    started, cpu_started = time.perf_counter(), time.process_time()
    last_memory_sample = -float('inf')
    def measure(name, action):
        before = time.perf_counter()
        result = action()
        elapsed = time.perf_counter() - before
        stage = stages.setdefault(name, {'samples': 0, 'total_seconds': 0.0, 'max_seconds': 0.0})
        stage['samples'] += 1
        stage['total_seconds'] += elapsed
        stage['max_seconds'] = max(stage['max_seconds'], elapsed)
        return result
    iterator = iter(frames)
    failed = True
    try:
        while True:
            try:
                frame = measure('read', lambda: next(iterator))
            except StopIteration:
                break
            dimensions = [frame.shape[1], frame.shape[0]]
            if mode == 'preview':
                measure('color_convert', lambda: detector.color_frame(frame))
            else:
                detection = measure('detect', lambda: detector.detect(frame, settings))
                if session is not None:
                    image = measure('annotation', lambda: detection.annotated_frame)
                    measure('jpeg_and_write', lambda: session.append(detection.spot_count, image))
            count += 1
            now = time.perf_counter()
            if now - last_memory_sample >= 1:
                memory = _rss_bytes()
                if memory is not None:
                    # Bound diagnostic memory, even for very long runs.
                    rss.append({'elapsed_seconds': now - started, 'rss_bytes': memory})
                    rss = rss[-3600:]
                last_memory_sample = now
        failed = False
    finally:
        if session is not None:
            try:
                session.stop(device='benchmark', resolution=tuple(dimensions) if dimensions else None,
                             source_metadata={'kind': 'benchmark'}, status='failed' if failed else 'completed')
            finally:
                session.abort()
    elapsed = time.perf_counter() - started
    cpu = time.process_time() - cpu_started
    for stage in stages.values():
        stage['mean_ms'] = 1000 * stage['total_seconds'] / max(stage['samples'], 1)
    return {
        'platform': platform.platform(), 'machine': platform.machine(),
        'python': platform.python_version(), 'opencv': cv2.__version__,
        'mode': mode, 'frames': count, 'dimensions': dimensions,
        'elapsed_seconds': elapsed, 'throughput_fps': count / max(elapsed, 1e-9),
        'cpu_percent_one_core': 100 * cpu / max(elapsed, 1e-9),
        'rss_samples': rss, 'stages': stages, 'decode_state': 'unknown',
        'limitations': ['Headless: no Qt display/upload timing', 'CPU 100% equals one core',
                        'Read includes source pacing; not isolated decode time',
                        'RSS sampling and finalization included in wall time',
                        'No proof of active hardware decode'],
    }


@contextmanager
def _mute_native_stderr():
    # Native FFmpeg errors may echo credentials. Do not retain their text.
    saved = os.dup(2)
    try:
        with open(os.devnull, 'wb') as sink:
            os.dup2(sink.fileno(), 2)
            yield
    finally:
        os.dup2(saved, 2)
        os.close(saved)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument('--synthetic', action='store_true')
    sources.add_argument('--usb', type=int)
    sources.add_argument('--rtsp-env', help='Name of environment variable containing URL; never pass URL on argv')
    parser.add_argument('--frames', type=int, default=300)
    parser.add_argument('--warmup', type=int, default=30)
    parser.add_argument('--mode', choices=['preview', 'monitor', 'record'], default='monitor')
    parser.add_argument('--output', type=Path, help='Recording output directory for record mode')
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if args.frames < 1 or args.warmup < 0:
        parser.error('frames must be positive and warmup nonnegative')
    capture = None
    try:
        with _mute_native_stderr():
            if args.synthetic:
                frame = np.zeros((1080, 1920, 3), np.uint8)
                frame[100:104, 100:104] = 255
                def read():
                    return True, frame
                fps = 30.0
                backend = 'synthetic'
            else:
                source = (VideoSource.usb(args.usb) if args.usb is not None else
                          VideoSource.rtsp(os.environ.get(args.rtsp_env, '')))
                capture = open_capture(source)
                if not capture.isOpened():
                    raise ValueError('Cannot open source')
                read = capture.read
                fps = capture.get(cv2.CAP_PROP_FPS)
                backend = capture.getBackendName()
            for _ in range(args.warmup):
                if not read()[0]:
                    raise ValueError('Warmup failed')
            def frames():
                for _ in range(args.frames):
                    ok, frame = read()
                    if not ok or frame is None:
                        raise ValueError('Frame read failed')
                    yield frame
            report = benchmark_frames(frames(), mode=args.mode, output=args.output, source_fps=fps)
            report['backend'] = backend
            report['source_kind'] = 'synthetic' if args.synthetic else ('usb' if args.usb is not None else 'rtsp')
            report['reported_source_fps'] = fps
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, indent=2, allow_nan=False), encoding='utf-8')
    except (OSError, ValueError, RuntimeError, cv2.error):
        print('Benchmark failed; check source, FPS and output permissions. Sensitive native errors suppressed.', file=sys.stderr)
        return 1
    finally:
        if capture is not None:
            capture.release()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
