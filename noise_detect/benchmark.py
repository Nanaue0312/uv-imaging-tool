"""Headless stage benchmark. Does not claim to measure Qt rendering or hardware use.

Run: python -m noise_detect.benchmark --synthetic --frames 300
Real sources are opt-in: --usb INDEX or --rtsp-env ENVIRONMENT_VARIABLE_NAME.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import inspect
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
from noise_detect.camera.frames import FramePacket
from noise_detect.detection.spot_detector import SpotDetector
from noise_detect.models import DetectionSettings
from noise_detect.recording.background import BackgroundRecorder
from noise_detect.recording.session import RecordingSession


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ('cb', wintypes.DWORD),
        ('PageFaultCount', wintypes.DWORD),
        ('PeakWorkingSetSize', ctypes.c_size_t),
        ('WorkingSetSize', ctypes.c_size_t),
        ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
        ('QuotaPagedPoolUsage', ctypes.c_size_t),
        ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
        ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
        ('PagefileUsage', ctypes.c_size_t),
        ('PeakPagefileUsage', ctypes.c_size_t),
    ]


def _configure_opencv_threads() -> int:
    raw = os.environ.get('NOISE_DETECT_OPENCV_THREADS', '1')
    try:
        threads = int(raw)
    except ValueError:
        threads = 1
    threads = threads if threads > 0 else 1
    cv2.setNumThreads(threads)
    return cv2.getNumThreads()


def _rss_bytes() -> int | None:
    try:
        if sys.platform.startswith('linux'):
            pages = int(Path('/proc/self/statm').read_text().split()[1])
            return pages * os.sysconf('SC_PAGE_SIZE')
        if sys.platform == 'darwin':
            value = subprocess.check_output(['ps', '-o', 'rss=', '-p', str(os.getpid())], timeout=2)
            return int(value.strip()) * 1024
        if sys.platform == 'win32':
            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
            handle = kernel32.GetCurrentProcess()
            for dll_name, fn_name in (('psapi', 'GetProcessMemoryInfo'), ('kernel32', 'K32GetProcessMemoryInfo')):
                try:
                    dll = ctypes.WinDLL(dll_name, use_last_error=True)
                    fn = getattr(dll, fn_name)
                except (OSError, AttributeError):
                    continue
                fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessMemoryCounters), wintypes.DWORD]
                fn.restype = wintypes.BOOL
                if fn(handle, ctypes.byref(counters), counters.cb):
                    return int(counters.WorkingSetSize)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


@contextmanager
def _temporary_encoder_env(video_encoder: str | None):
    if video_encoder is None:
        yield
        return
    key = 'NOISE_DETECT_VIDEO_ENCODER'
    previous = os.environ.get(key)
    os.environ[key] = video_encoder
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous


def _directory_bytes(directory: Path | None) -> int | None:
    if directory is None or not directory.exists():
        return None
    total = 0
    for item in directory.rglob('*'):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def benchmark_frames(
    frames,
    *,
    mode: str = 'monitor',
    output: Path | None = None,
    source_fps: float = 30.0,
    record_video: bool = False,
    frame_image_policy: str = 'spots_only',
    video_encoder: str | None = None,
    async_recorder: bool = False,
) -> dict:
    if mode not in ('preview', 'monitor', 'record'):
        raise ValueError('Unknown benchmark mode')
    if frame_image_policy not in ('spots_only', 'all'):
        raise ValueError('Unknown frame_image_policy')
    if mode == 'record' and output is None:
        raise ValueError('Record benchmark requires an output directory')
    detector, settings = SpotDetector(), DetectionSettings()
    stages = {}
    rss = []
    count = 0
    dimensions = None
    session_kwargs: dict = {
        'source_fps': source_fps,
        'record_video': record_video,
    }
    session_params = inspect.signature(RecordingSession.__init__).parameters
    if 'frame_image_policy' in session_params:
        session_kwargs['frame_image_policy'] = frame_image_policy
    if 'device_name' in session_params:
        session_kwargs['device_name'] = 'benchmark'

    def measure(name, action):
        before = time.perf_counter()
        result = action()
        elapsed = time.perf_counter() - before
        stage = stages.setdefault(name, {'samples': 0, 'total_seconds': 0.0, 'max_seconds': 0.0})
        stage['samples'] += 1
        stage['total_seconds'] += elapsed
        stage['max_seconds'] = max(stage['max_seconds'], elapsed)
        return result

    with _temporary_encoder_env(video_encoder):
        session = RecordingSession(output, settings, **session_kwargs) if mode == 'record' else None
        recorder = (
            BackgroundRecorder(session, device='benchmark', resolution=None)
            if (session is not None and async_recorder)
            else None
        )
        started, cpu_started = time.perf_counter(), time.process_time()
        last_memory_sample = -float('inf')
        iterator = iter(frames)
        failed = True
        recorder_started = False
        try:
            while True:
                try:
                    frame = measure('read', lambda: next(iterator))
                except StopIteration:
                    break
                dimensions = [frame.shape[1], frame.shape[0]]
                if recorder is not None and not recorder_started:
                    if record_video and hasattr(session, 'prepare_video_writer'):
                        session.prepare_video_writer(frame.shape[1], frame.shape[0])
                    recorder.start()
                    recorder_started = True
                if mode == 'preview':
                    measure('color_convert', lambda: detector.color_frame(frame))
                else:
                    detection = measure('detect', lambda: detector.detect(frame, settings))
                    if session is not None:
                        if recorder is not None:
                            captured_at = max(time.monotonic(), session.started_monotonic)
                            packet = FramePacket(
                                count + 1,
                                captured_at,
                                detection.plain_frame,
                                source_fps,
                                detection,
                            )
                            submitted = measure('submit', lambda: recorder.submit(packet, annotated=True))
                            if not submitted:
                                raise RuntimeError(recorder.error or 'Recording queue overflowed')
                        else:
                            image = measure('annotation', lambda: detection.annotated_frame)
                            marker = detection.device_marker
                            measure(
                                'jpeg_and_write',
                                lambda: session.append(
                                    detection.spot_count,
                                    image,
                                    spot_coordinates=detection.spot_coordinates,
                                    device_stream_id=marker.stream_id if marker is not None else None,
                                    device_frame_seq=marker.frame_seq if marker is not None else None,
                                    device_marker_checked=detection.device_marker_checked,
                                ),
                            )
                count += 1
                now = time.perf_counter()
                if now - last_memory_sample >= 1:
                    memory = _rss_bytes()
                    if memory is not None:
                        # Bound diagnostic memory, even for very long runs.
                        rss.append({'elapsed_seconds': now - started, 'rss_bytes': memory})
                        rss = rss[-3600:]
                    last_memory_sample = now
            if recorder is not None:
                if not recorder_started:
                    recorder.start()
                    recorder_started = True
                recorder.finish()
                if not recorder.wait(30_000):
                    raise TimeoutError('BackgroundRecorder did not finish within 30s')
                if recorder.error:
                    raise RuntimeError(recorder.error)
            failed = False
        finally:
            if recorder is not None:
                if failed:
                    if not recorder_started:
                        recorder.start()
                    recorder.finish(error='benchmark failed')
                    recorder.wait(30_000)
            elif session is not None:
                try:
                    session.stop(
                        device='benchmark',
                        resolution=tuple(dimensions) if dimensions else None,
                        source_metadata={'kind': 'benchmark'},
                        status='failed' if failed else 'completed',
                    )
                finally:
                    session.abort()
        elapsed = time.perf_counter() - started
        cpu = time.process_time() - cpu_started

    for stage in stages.values():
        stage['mean_ms'] = 1000 * stage['total_seconds'] / max(stage['samples'], 1)
    encode_info_obj = getattr(session, 'encode_info', None) if session is not None else None
    encode_info_dict = (
        encode_info_obj.to_dict()
        if hasattr(encode_info_obj, 'to_dict')
        else None
    )
    return {
        'platform': platform.platform(),
        'machine': platform.machine(),
        'python': platform.python_version(),
        'opencv': cv2.__version__,
        'opencv_threads': cv2.getNumThreads(),
        'mode': mode,
        'record_video': record_video,
        'async_recorder': async_recorder,
        'frame_image_policy': frame_image_policy,
        'video_encoder': video_encoder,
        'frames': count,
        'dimensions': dimensions,
        'elapsed_seconds': elapsed,
        'throughput_fps': count / max(elapsed, 1e-9),
        'cpu_percent_one_core': 100 * cpu / max(elapsed, 1e-9),
        'rss_samples': rss,
        'stages': stages,
        'recording_performance': session.performance.snapshot() if session is not None else None,
        'encode_info': encode_info_dict,
        'saved_frame_images': getattr(session, 'saved_frame_images', None) if session is not None else None,
        'output_bytes': _directory_bytes(session.output_directory) if session is not None else None,
        'decode_state': 'unknown',
        'limitations': [
            'Headless: no Qt display/upload timing',
            'CPU 100% equals one core',
            'Read includes source pacing; not isolated decode time',
            'RSS sampling and finalization included in wall time',
            'No proof of active hardware decode',
        ],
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
    parser.add_argument('--record-video', action='store_true', help='Also encode recording.mp4 in record mode')
    parser.add_argument('--all-frame-images', action='store_true', help='Save JPEG for every frame instead of spots_only')
    parser.add_argument('--async-recorder', action='store_true', help='Submit frames through BackgroundRecorder')
    parser.add_argument('--encoder', default=None, help='Override NOISE_DETECT_VIDEO_ENCODER for record mode')
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if args.frames < 1 or args.warmup < 0:
        parser.error('frames must be positive and warmup nonnegative')
    _configure_opencv_threads()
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
            report = benchmark_frames(
                frames(),
                mode=args.mode,
                output=args.output,
                source_fps=fps,
                record_video=args.record_video,
                frame_image_policy='all' if args.all_frame_images else 'spots_only',
                video_encoder=args.encoder,
                async_recorder=args.async_recorder,
            )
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
