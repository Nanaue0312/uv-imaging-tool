from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import cv2
import numpy as np
import pytest

from noise_detect.defects import scan_files
from noise_detect.defects.flatfield import FlatfieldAsset, save_asset
from noise_detect.defects.scan_files import new_run, new_task, save_corrected, save_verification


@pytest.fixture
def external(tmp_path):
    ints = np.array([0], np.int32)
    floats = np.array([1], np.float32)
    asset = FlatfieldAsset(4, 3, 'decoded-full', 'cam', 'usb', True, ints, ints, floats, floats, ints)
    source = tmp_path / 'external' / 'original.npz'
    source.parent.mkdir()
    save_asset(source, asset)
    return source


def test_task_paths_sanitized_and_unique_even_at_same_time(tmp_path, monkeypatch):
    class FixedClock:
        @staticmethod
        def now():
            return datetime(2026, 1, 2)
    monkeypatch.setattr(scan_files, 'datetime', FixedClock)
    root = tmp_path / 'tasks'
    name = r'../../CON/相机:\A'
    a, b = new_task(root, name), new_task(root, name)
    assert a != b and a.is_dir() and b.is_dir()
    assert a.parent == b.parent == root.resolve()
    assert '相机' in a.name and ':' not in a.name


def test_run_and_external_copy_are_independent(tmp_path, external):
    raw = external.read_bytes()
    first = new_task(tmp_path / 'tasks', 'A')
    second = new_task(tmp_path / 'tasks', 'B')
    for task, number in [(first, 1), (first, 2), (second, 1)]:
        path, asset = new_run(task, raw)
        assert path == task / f'run-{number:03d}' / 'flatfield.npz'
        assert path.read_bytes() == raw
        assert asset.source_identity == 'cam' and asset.x.tolist() == [0]
    assert list(external.parent.iterdir()) == [external]
    external.unlink()
    assert (first / 'run-001' / 'flatfield.npz').read_bytes() == raw


def test_disk_readback_failure_does_not_leave_broken_run(tmp_path, external, monkeypatch):
    task = new_task(tmp_path / 'tasks', 'A')
    raw = external.read_bytes()
    old, _ = new_run(task, raw)
    monkeypatch.setattr(scan_files, 'atomic_write', lambda path, data: path.write_bytes(b'corrupted on disk'))
    with pytest.raises(ValueError):
        new_run(task, raw)
    assert list(task.iterdir()) == [old.parent]
    assert old.read_bytes() == raw


def read_png(path):
    data = np.frombuffer(path.read_bytes(), np.uint8)
    return cv2.cvtColor(cv2.imdecode(data, cv2.IMREAD_UNCHANGED), cv2.COLOR_BGR2RGB)


def test_concurrent_verification_and_corrected_pair_are_lossless_and_write_once(tmp_path, external):
    task = new_task(tmp_path, 'A')
    path, _ = new_run(task, external.read_bytes())
    rgb = np.arange(36, dtype=np.uint8).reshape(3, 4, 3)
    inputs = [rgb, 255 - rgb, rgb + 15]
    with ThreadPoolExecutor(max_workers=3) as pool:
        originals = list(pool.map(lambda image: save_verification(path.parent, image), inputs))
    assert {p.name for p in originals} == {f'{i:06d}-original.png' for i in (1, 2, 3)}
    for original, image in zip(originals, inputs):
        assert original.parent == path.parent / 'verify'
        corrected = save_corrected(original, 255 - image)
        assert corrected.name == original.name.replace('original', 'corrected')
        with pytest.raises(FileExistsError):
            save_corrected(original, image)
        np.testing.assert_array_equal(read_png(original), image)
        np.testing.assert_array_equal(read_png(corrected), 255 - image)
    assert len(list((path.parent / 'verify').iterdir())) == 6


def test_rejects_wrong_pixels_and_outputs_outside_verify(tmp_path, external):
    path, _ = new_run(new_task(tmp_path, 'camera'), external.read_bytes())
    rgb = np.zeros((3, 4, 3), np.uint8)
    with pytest.raises(ValueError):
        save_verification(path.parent, rgb.astype(np.uint16))
    with pytest.raises(ValueError):
        save_corrected(external.parent / 'photo.png', rgb)
    assert list((path.parent / 'verify').iterdir()) == []
    assert list(external.parent.iterdir()) == [external]


def test_redirected_verify_directory_is_not_used(tmp_path, external):
    path, _ = new_run(new_task(tmp_path, 'camera'), external.read_bytes())
    verify = path.parent / 'verify'
    verify.rmdir()
    try:
        verify.symlink_to(external.parent, target_is_directory=True)
    except OSError:
        pytest.skip('Directory symlinks unavailable on this host')
    with pytest.raises(ValueError):
        save_verification(path.parent, np.zeros((3, 4, 3), np.uint8))
    assert list(external.parent.iterdir()) == [external]
