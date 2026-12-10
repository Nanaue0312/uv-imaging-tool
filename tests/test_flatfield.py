import json
from dataclasses import replace

import cv2
import numpy as np
import pytest

from noise_detect.defects.flatfield import (
    ScanCancelled, apply_asset, compute, load_asset, save_asset, scan_capture_dirs, select_soft,
)


@pytest.fixture(scope='module')
def samples():
    y, x = np.indices((96, 128))
    radius = np.hypot(x-65, y-51)
    attenuation = 1. - .33 * np.clip((10-radius)/3., 0, 1)
    rng = np.random.default_rng(6)
    groups = []
    for brightness in (34, 104, 219):
        base = brightness + .09*x + .06*y
        group = []
        for k in range(9):
            # Include a faint stable block artifact as well as temporal noise.
            f = base * attenuation + rng.normal(0, .8, x.shape) + (x//8 % 2)*.5
            f[13, 19] = min(237, base[13, 19] + 190)  # nearly invisible at high
            f[77, 102] = 5
            if k == 3:
                f[55, 26] = 255
            group.append(f.round().clip(0, 255).astype(np.uint8))
        groups.append(group)
    return groups, attenuation, radius


def test_union_centers_classification_and_repeatability(samples):
    groups, _, _ = samples
    first = compute(groups, geometry_confirmed=True, source_kind='usb', source_identity='cam-a')
    other = compute(groups)
    assert first.candidates == other.candidates
    assert {(c.x, c.y, c.kind) for c in first.candidates if c.kind != 'soft'} == {
        (19, 13, 'bright'), (102, 77, 'dark'),
    }
    soft, = [c for c in first.candidates if c.kind == 'soft']
    assert np.hypot(soft.x-65, soft.y-51) <= 1.5
    for c in first.candidates:
        assert len(c.centers) == len(c.backgrounds) == 3 and c.reason and .5 < c.confidence <= 1
    assert not first.deployable and first.warnings  # nonnative geometry, despite confirmation
    assert np.array_equal(first.asset.gain, other.asset.gain)
    assert not any((x,y) in {(19,13),(102,77)} for x,y in zip(first.asset.x,first.asset.y))


def test_replay_held_out_flat_and_thin_line(samples, tmp_path):
    groups, transmission, radius = samples
    asset = compute(groups, source_identity='camera-A').asset
    path = tmp_path / 'flatfield.npz'
    save_asset(path, asset)
    reloaded = load_asset(path)
    y, x = np.indices(radius.shape)
    ideal = 162 + .09*x + .06*y
    ideal[:, 64] -= 75  # independent feature; inpainting/blur would erase it
    original = (ideal * transmission).round().astype(np.uint8)
    copy = original.copy()
    corrected = apply_asset(original, reloaded, source_identity='camera-A')
    err = np.abs(corrected.astype(float)-ideal)
    assert err[radius < 7].mean() < 1.8
    assert np.abs(original-ideal)[radius < 7].mean() > 30
    assert np.all(err[(x == 64) & (radius < 7)] < 3)
    assert np.all(err[(radius > 10) & (radius <= 13)] < 2)  # no bright halo
    mask = np.zeros(radius.shape, bool); mask[asset.y, asset.x] = True
    np.testing.assert_array_equal(corrected[~mask], original[~mask])
    np.testing.assert_array_equal(original, copy)
    np.testing.assert_array_equal(corrected, apply_asset(original, asset))
    rgb = np.stack([original+4, original, original-2], axis=-1)
    out = apply_asset(rgb, reloaded)
    np.testing.assert_array_equal(out[:, :, 0] - out[:, :, 2], rgb[:, :, 0] - rgb[:, :, 2])
    with pytest.raises(ValueError):
        apply_asset(original, asset, source_identity='another-camera')
    with pytest.raises(ValueError):
        apply_asset(original, asset, domain='y-limited')
    with pytest.raises(ValueError):
        apply_asset(original[:-1], asset)


def test_clipped_dark_patch_and_border_are_review_only(samples):
    groups, _, radius = samples
    damaged = [[a.copy() for a in level] for level in groups]
    for level in damaged:
        for a in level:
            a[radius < 11] = 0
            a[0, 100] = 255
    result = compute(damaged)
    assert {(c.x, c.y) for c in result.candidates if c.kind == 'review'} >= {(100,0),(65,51)}
    assert not any(c.kind == 'soft' for c in result.candidates)
    assert result.asset.x.size == 0


@pytest.mark.parametrize('fault,warning', [('clipping', '截断'), ('drift', '漂移'), ('order', '递增')])
def test_quality_failures_never_export(fault, warning):
    groups = [[np.full((32, 48), l, np.uint8) for _ in range(6)] for l in (40, 100, 210)]
    if fault == 'clipping':
        for a in groups[-1]: a[:, :10] = 255
    elif fault == 'drift':
        groups[0][-1] += 10
    else:
        groups[1] = groups[0]
    for group in groups:
        for a in group: a[16, 23] = 245
    result = compute(groups, source_kind='usb', source_identity='A', geometry_confirmed=True)
    assert not result.deployable and any(warning in w for w in result.warnings)
    assert all(c.kind == 'review' for c in result.candidates) and not result.asset.x.size


def test_native_geometry_guard():
    # Shared arrays keep this full-size provenance test lightweight without changing geometry.
    groups = [[np.full((1080, 1920), l, np.uint8)]*5 for l in (40, 100, 210)]
    kwargs = dict(source_kind='usb', geometry_confirmed=True, source_identity='unit-A')
    result = compute(groups, **kwargs)
    assert result.deployable and not result.warnings and not result.candidates
    for key, value in (('source_identity', None), ('geometry_confirmed', False), ('source_kind','rtsp')):
        assert not compute(groups, **(kwargs | {key: value})).deployable


def make_capture(path, brightness, count=9):
    path.mkdir()
    rows = []
    for k in range(count):
        a = np.full((48, 64, 3), brightness, np.uint8)
        a[9, 47] = 235
        name = f'frame-{k:06}.bmp'
        (path/name).write_bytes(cv2.imencode('.bmp', a)[1].tobytes())
        rows.append(dict(sequence=k+30, elapsed=k*.1, file=name))
    payload = dict(version=1, source_kind='usb', source_identity='dev-1', error=None, frames=rows)
    (path/'capture.json').write_text(json.dumps(payload))
    return path


@pytest.fixture
def dirs(tmp_path):
    return [make_capture(tmp_path/str(i), l) for i,l in enumerate((35, 110, 220))]


def test_capture_sampled_evenly_and_cancel(dirs, monkeypatch):
    seen = []
    from noise_detect.defects import flatfield
    reader = flatfield._read_images
    def observe(paths, cancel):
        seen.append([int(p.stem.split('-')[1]) for p in paths]); return reader(paths, cancel)
    monkeypatch.setattr(flatfield, '_read_images', observe)
    result = scan_capture_dirs(dirs, sample_count=5)
    assert seen == [[0,2,4,6,8]]*3
    assert result.source_identity == 'dev-1' and result.asset.domain == 'decoded-full'
    assert [(c.x, c.y, c.kind) for c in result.candidates] == [(47,9,'bright')]
    checks = iter([False]*45+[True])
    with pytest.raises(ScanCancelled):
        scan_capture_dirs(dirs, cancel=lambda: next(checks))
    with pytest.raises(ValueError):
        scan_capture_dirs(dirs[:2]+[dirs[0]])


@pytest.mark.parametrize('fault', ['manifest-error', 'identity', 'kind', 'sequence', 'path', 'duplicate',
                                   'size', 'unsampled-size', 'stats', 'missing', 'few'])
def test_capture_manifest_rejection(dirs, fault):
    path = dirs[-1]/'capture.json'; p = json.loads(path.read_text())
    if fault == 'manifest-error': p['error'] = 'stopped early'
    elif fault == 'identity': p['source_identity'] = 'unit-X'
    elif fault == 'kind': p['source_kind'] = 'rtsp'
    elif fault == 'sequence': p['frames'][3]['sequence'] = p['frames'][2]['sequence']
    elif fault == 'path': p['frames'][1]['file'] = '../bad.bmp'
    elif fault == 'duplicate': p['frames'][1]['file'] = p['frames'][0]['file']
    elif fault == 'missing': (dirs[-1]/p['frames'][2]['file']).unlink()
    elif fault == 'stats': p['stats'] = {'accepted_frames': 12, 'saved_frames': 9}
    elif fault in ('size', 'unsampled-size'):
        index = 0 if fault == 'size' else 1
        (dirs[-1]/p['frames'][index]['file']).write_bytes(cv2.imencode('.bmp', np.zeros((35,30), np.uint8))[1].tobytes())
    else: p['frames'] = p['frames'][:3]
    path.write_text(json.dumps(p))
    with pytest.raises(ValueError):
        scan_capture_dirs(dirs, sample_count=5)


def test_asset_validates_schema_and_never_loads_pickle(samples, tmp_path):
    groups, _, _ = samples; asset = compute(groups).asset
    path = tmp_path/'flatfield.npz'; save_asset(path, asset)
    with np.load(path, allow_pickle=False) as z:
        data = dict(z)
    meta = json.loads(data['metadata'].item())
    for change in (dict(metadata=json.dumps(meta | {'version': 2})),
                   dict(x=np.array([{}], dtype=object)), dict(gain=asset.gain[:-1]),
                   dict(bias=np.full_like(asset.bias, np.nan)), dict(x=asset.x + asset.width),
                   dict(x=np.zeros_like(asset.x), y=np.zeros_like(asset.y))):
        np.savez(path, **(data | change))
        with pytest.raises(ValueError): load_asset(path)
    with pytest.raises(ValueError): save_asset(path, replace(asset, domain='unknown'))


@pytest.mark.parametrize('invert', [False, True])
def test_mid_only_hard_point_at_clipped_and_unclipped_endpoint(invert):
    groups = []
    triples = list(zip((25, 149, 247), (29, 225, 253), (29, 225, 249)))
    if invert:
        triples = [tuple(255-v for v in t) for t in reversed(triples)]
    for bg, censored, uncensored in triples:
        group = []
        for k in range(9):
            f = np.full((48,64), bg, np.uint8)
            f[10,15] = censored
            f[35,28] = uncensored
            f[12,35] = round(.57 * bg)  # affine, not dead
            if k == 3: f[22,29] = censored
            group.append(f)
        groups.append(group)
    result = compute(groups)
    kind = 'dark' if invert else 'bright'
    assert {(c.x,c.y,c.kind) for c in result.candidates} == {(15,10,kind),(28,35,kind),(35,12,'review')}


def test_selection_preserves_region_ownership_across_reload(samples, tmp_path):
    groups, _, _ = samples
    groups = [[np.concatenate([a,a], axis=1) for a in group] for group in groups]
    result = compute(groups)
    left, right = sorted((c.x,c.y) for c in result.candidates if c.kind == 'soft')
    path = tmp_path/'flatfield.npz'; save_asset(path, result.asset)
    asset = load_asset(path)
    chosen = select_soft(asset, [right])
    assert chosen.x.size and np.all(chosen.x > 128) and chosen.x.size < asset.x.size
    assert select_soft(asset, []).x.size == 0
    assert select_soft(asset, [left,right]).x.size == asset.x.size
    with pytest.raises(ValueError): select_soft(asset, [(19,13)])


def test_limited_luma_is_explicit(samples):
    groups, _, _ = samples
    limited = [[np.rint(16 + a.astype(float)*219/255).astype(np.uint8) for a in g] for g in groups]
    asset = compute(limited, domain='y-limited').asset
    assert asset.x.size and asset.domain == 'y-limited'
    frame = limited[1][0]; result = apply_asset(frame, asset, domain='y-limited')
    assert np.all((result >= 16) & (result <= 235))
    with pytest.raises(ValueError): apply_asset(frame, asset)
    with pytest.raises(ValueError): apply_asset(np.repeat(frame[...,None], 3, axis=2), asset, domain='y-limited')
