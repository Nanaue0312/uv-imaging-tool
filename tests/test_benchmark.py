import json
import sys
import numpy as np
import pytest

from noise_detect import benchmark
from noise_detect.benchmark import benchmark_frames


def test_synthetic_benchmark_reports_stage_metrics_without_source_credentials():
    frames = [np.zeros((16, 16, 3), np.uint8) for _ in range(3)]
    report = benchmark_frames(iter(frames), mode='monitor')
    assert report['frames'] == 3
    assert report['dimensions'] == [16, 16]
    assert report['cpu_percent_one_core'] >= 0
    assert report['stages']['detect']['samples'] == 3
    assert report['decode_state'] == 'unknown'
    assert 'rtsp://' not in json.dumps(report)


def test_failed_benchmark_recording_is_not_marked_completed(tmp_path):
    def frames():
        yield np.zeros((16, 16, 3), np.uint8)
        raise ValueError('source disconnected')
    with pytest.raises(ValueError):
        benchmark_frames(frames(), mode='record', output=tmp_path)
    metadata = json.loads(next(tmp_path.glob('*/session.json')).read_text())
    assert metadata['status'] == 'failed'


def test_benchmark_record_video_and_async_recorder_passes_marker_checked(tmp_path, monkeypatch):
    decode_calls = []
    from noise_detect.recording import session as session_module

    original_decode = session_module.decode_frame_marker

    def tracking_decode(*args, **kwargs):
        decode_calls.append(1)
        return original_decode(*args, **kwargs)

    monkeypatch.setattr(session_module, 'decode_frame_marker', tracking_decode)
    frames = [np.zeros((32, 32, 3), np.uint8) for _ in range(4)]
    report = benchmark_frames(
        iter(frames),
        mode='record',
        output=tmp_path,
        record_video=True,
        async_recorder=True,
        video_encoder='opencv',
    )
    assert report['frames'] == 4
    assert report['record_video'] is True
    assert report['async_recorder'] is True
    assert report['recording_performance'] is not None
    assert report['output_bytes'] is not None and report['output_bytes'] > 0
    assert decode_calls == []
    metadata = json.loads(next(tmp_path.glob('*/session.json')).read_text())
    assert metadata['status'] == 'completed'
    assert metadata['total_frames'] == 4
    assert 'video' in metadata['files']


def test_rss_bytes_returns_positive_int_on_windows():
    if sys.platform != 'win32':
        pytest.skip('Windows RSS test')
    rss = benchmark._rss_bytes()
    assert isinstance(rss, int) and rss > 0
