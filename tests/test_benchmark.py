import json
import numpy as np
import pytest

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
