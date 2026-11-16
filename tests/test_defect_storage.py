import pytest

from noise_detect.defects.storage import atomic_write


def test_atomic_write_syncs_by_default(tmp_path, monkeypatch):
    synced = []
    monkeypatch.setattr('noise_detect.defects.storage.os.fsync', synced.append)
    target = tmp_path / 'project.json'
    atomic_write(target, b'complete manifest')
    assert target.read_bytes() == b'complete manifest'
    assert len(synced) == 1
    assert list(tmp_path.iterdir()) == [target]


def test_cached_write_publishes_complete_file_without_fsync(tmp_path, monkeypatch):
    def unexpected_sync(descriptor):
        pytest.fail('High-rate frame files must not force a flush')
    monkeypatch.setattr('noise_detect.defects.storage.os.fsync', unexpected_sync)
    target = tmp_path / 'frame.bmp'
    atomic_write(target, b'complete image', sync=False)
    assert target.read_bytes() == b'complete image'
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize('sync', [True, False])
def test_failed_publish_preserves_original_and_cleans_temp(tmp_path, monkeypatch, sync):
    target = tmp_path / 'file'
    target.write_bytes(b'original')
    def fail_replace(*args):
        raise OSError('publish failed')
    monkeypatch.setattr('noise_detect.defects.storage.os.replace', fail_replace)
    with pytest.raises(OSError, match='publish failed'):
        atomic_write(target, b'replacement', sync=sync)
    assert target.read_bytes() == b'original'
    assert list(tmp_path.iterdir()) == [target]
