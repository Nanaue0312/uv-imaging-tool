"""Native-scale regression for a mid-brightness defect larger than the 5×5 kernel."""
import json

import cv2
import numpy as np
import pytest

from noise_detect.defects.flatfield import apply_asset, compute, scan_datasets


@pytest.mark.parametrize('polarity', [1, -1])
def test_nonlinear_cluster_on_sloping_field(polarity):
    y, x = np.indices((120, 160))
    halo = np.exp(-.5 * (((x-81)/4.1)**2 + ((y-64)/3.4)**2))
    gradient = .14 * (x-80) + .09 * (y-60)
    rng = np.random.default_rng(427)
    groups = []
    for base, delta in zip((42, 135, 218), (6, 85, 12)):
        image = base + gradient + polarity * delta * halo
        frames = [np.clip(np.rint(image + rng.normal(0, .7, image.shape)), 0, 255).astype(np.uint8) for _ in range(9)]
        frames[2][15:17, 22:25] = 250  # transient patch is not a fixed defect
        groups.append(frames)
    result = compute(groups)
    spot, = result.candidates
    assert spot.kind == 'soft' and np.hypot(spot.x-81, spot.y-64) <= 2
    a = result.asset
    mask = np.zeros(halo.shape, bool); mask[a.y, a.x] = True
    assert mask[85 * halo >= 12].mean() >= .98
    assert not mask[85 * halo <= 1].any()
    assert a.interpolate.any()
    # Fresh noise, same physical flat field; only the approved area may change.
    clean = 135 + gradient
    frame = np.rint(clean + polarity * 85 * halo + rng.normal(0, .5, clean.shape)).astype(np.uint8)
    corrected = apply_asset(frame, a)
    assert np.mean(np.abs(corrected.astype(float) - clean)[85 * halo >= 20]) < 5
    np.testing.assert_array_equal(corrected[~mask], frame[~mask])


def test_uneven_clean_field_has_no_approved_regions():
    y, x = np.indices((120, 180))
    grad = .2*x + .15*y + 3*np.sin(x/50.)
    groups = [[np.rint(level + grad).astype(np.uint8)]*5 for level in (25, 108, 175)]
    result = compute(groups)
    assert not result.candidates and result.asset.x.size == 0


@pytest.mark.parametrize('persistent', [False, True])
def test_wide_dark_patch_against_sloping_background(tmp_path, persistent):
    y, x = np.indices((576, 800))
    clean = 87 + .035*x - .024*y + 2*np.sin(x/160)
    # Uneven interior and gradual, non-circular rim; intentionally off-center.
    radius = np.hypot((x-461)/111, (y-246)/79)
    loss = np.clip((1.25-radius)/.5, 0, 1) * (28 + 4*np.sin(x/13))
    rows = []
    for i in range(7):
        a = np.rint(clean - (loss if persistent or i == 1 else 0)).astype(np.uint8)
        name = f'frame-{i}.png'
        (tmp_path/name).write_bytes(cv2.imencode('.png', a)[1].tobytes())
        rows.append(dict(sequence=i, file=name))
    (tmp_path/'capture.json').write_text(json.dumps(dict(version=1, source_kind='usb',
        source_identity='unit-A', error=None, frames=rows)))
    result, _, _ = scan_datasets([tmp_path]); asset = result.asset
    if not persistent:
        assert not result.candidates and not asset.x.size
        return
    spot, = result.candidates
    assert spot.kind == 'soft' and np.unique(asset.region).tolist() == [spot.y*asset.width + spot.x]
    mask = np.zeros(x.shape, bool); mask[asset.y, asset.x] = True
    assert mask[loss >= 12].mean() > .98
    assert not mask[loss <= 2].any()
