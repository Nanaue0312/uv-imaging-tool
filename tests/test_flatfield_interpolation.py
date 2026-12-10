import json
from dataclasses import replace

import numpy as np
import pytest

from noise_detect.defects.flatfield import FlatfieldAsset, apply_asset, load_asset, save_asset, select_soft


@pytest.fixture
def mixed():
    # Two adjacent holes belong to different patches. The surrounding affine
    # donors read 65 on capture but must contribute their corrected luma, 100.
    y, x = np.mgrid[2:9, 2:9].astype(np.int32).reshape(2, -1)
    holes = (y == 5) & ((x == 5) | (x == 6))
    region = np.where(x <= 5, 5*11 + 5, 5*11 + 6).astype(np.int32)
    return FlatfieldAsset(11, 11, 'decoded-full', 'unit', 'usb', False, x, y,
                          np.ones(x.size, np.float32), np.full(x.size, 35, np.float32), region, holes)


def test_replay_uses_corrected_donors_and_preserves_chroma(mixed):
    frame = np.empty((11, 11, 3), np.uint8)
    frame[:] = [111, 100, 97]
    frame[mixed.y, mixed.x] = [76, 65, 62]
    frame[5, 5] = [21, 10, 7]
    frame[5, 6] = [231, 220, 217]
    original = frame.copy()
    out = apply_asset(frame, mixed)
    np.testing.assert_array_equal(out, np.broadcast_to(original[0, 0], frame.shape))
    np.testing.assert_array_equal(frame, original)


def test_limited_range_clips_only_repaired_pixels(mixed):
    asset = replace(mixed, domain='y-limited')
    for background, expected in [(0, 16), (255, 235)]:
        frame = np.full((11, 11), background, np.uint8)
        # Interpolate only; even if the caller has out-of-domain donors, leave
        # those input samples unchanged, and clamp only the reconstruction.
        chosen = replace(asset, x=asset.x[asset.interpolate], y=asset.y[asset.interpolate],
                         region=asset.region[asset.interpolate], gain=np.ones(2, np.float32),
                         bias=np.zeros(2, np.float32), interpolate=np.ones(2, bool))
        frame[chosen.y, chosen.x] = 128
        out = apply_asset(frame, chosen, domain='y-limited')
        frame[chosen.y, chosen.x] = expected
        np.testing.assert_array_equal(out, frame)


def test_versions_and_selection(mixed, tmp_path):
    path = tmp_path / 'correction.npz'
    # Make the right-hand region affine-only, then select it after a V2 reload.
    flags = mixed.interpolate & (mixed.x == 5)
    save_asset(path, replace(mixed, interpolate=flags))
    with np.load(path, allow_pickle=False) as z:
        assert json.loads(z['metadata'].item())['version'] == 2
        np.testing.assert_array_equal(z['interpolate'], flags)
    restored = load_asset(path)
    np.testing.assert_array_equal(restored.interpolate, flags)
    left = select_soft(restored, [(5, 5)])
    np.testing.assert_array_equal(left.interpolate, flags[mixed.x <= 5])
    for centers in ([], [(6, 5)]):
        affine = select_soft(restored, centers)
        assert affine.interpolate.shape == affine.x.shape and not affine.interpolate.any()
        save_asset(path, affine)
        with np.load(path, allow_pickle=False) as z:
            assert json.loads(z['metadata'].item())['version'] == 1
            assert 'interpolate' not in z
        assert load_asset(path).interpolate is None


@pytest.mark.parametrize('fault', ['dtype', 'length', 'ndim', 'missing', 'v1-extra'])
def test_reject_malformed_sparse_flags(mixed, tmp_path, fault):
    path = tmp_path / 'bad.npz'
    save_asset(path, mixed)
    with np.load(path, allow_pickle=False) as archive:
        data = dict(archive)
    flags = data['interpolate']
    if fault == 'missing':
        del data['interpolate']
    elif fault == 'v1-extra':
        meta = json.loads(data['metadata'].item())
        data['metadata'] = json.dumps(meta | {'version': 1})
    else:
        data['interpolate'] = {'dtype': flags.astype(np.uint8), 'length': flags[:-1],
                               'ndim': flags[:, None]}[fault]
    np.savez(path, **data)
    with pytest.raises(ValueError):
        load_asset(path)


def test_reject_mask_without_donors(tmp_path):
    xy = np.zeros(1, np.int32)
    asset = FlatfieldAsset(1, 1, 'decoded-full', None, None, False, xy, xy, np.ones(1, np.float32),
                           np.zeros(1, np.float32), xy, np.ones(1, bool))
    with pytest.raises(ValueError):
        apply_asset(np.zeros((1, 1), np.uint8), asset)
    with pytest.raises(ValueError):
        save_asset(tmp_path / 'no-donors.npz', asset)
