"""Offline three-level flat-field calibration. Coordinates always refer to input pixels.

Grayscale ``y-limited`` means native 16..235 Y; ``decoded-full`` means 0..255
luma (including RGB decoded by the capture pipeline). Never infer one from the
image histogram or silently reuse coefficients in another domain.
"""
from __future__ import annotations

import io
import json
import re
import struct
import zipfile
import zlib
from contextlib import nullcontext
from dataclasses import dataclass, replace
from tempfile import TemporaryFile
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .storage import atomic_write

_DOMAINS = {'decoded-full': (0, 255), 'y-limited': (16, 235)}
IMAGE_EXTENSIONS = frozenset({'.bmp', '.png', '.jpg', '.jpeg', '.tif', '.tiff'})
_MAX_PIXELS = 4096 * 4096
_MIN_FRAMES, _MAX_FRAMES = 5, 64
_SUMMARY_RAM_BYTES = 96 * 1024**2
Cancel = Callable[[], bool] | None


class ScanCancelled(Exception):
    """Caller requested cancellation; partial results are never published."""


def _check(cancel):
    if cancel is not None and cancel():
        raise ScanCancelled('扫描已取消。')


@dataclass(frozen=True)
class Candidate:
    x: int
    y: int
    kind: str  # bright/dark = hard centers, soft = fitted patch, review = excluded
    centers: tuple[float, ...]
    backgrounds: tuple[float, ...]
    confidence: float  # evidence score, not a calibrated probability
    reason: str


@dataclass(frozen=True, eq=False)
class FlatfieldAsset:
    width: int
    height: int
    domain: str
    source_identity: str | None
    source_kind: str | None
    geometry_confirmed: bool
    x: np.ndarray
    y: np.ndarray
    gain: np.ndarray
    bias: np.ndarray
    region: np.ndarray  # per-pixel center encoded as center_y * width + center_x
    interpolate: np.ndarray | None = None  # sparse bool flags aligned with x/y


@dataclass(frozen=True, eq=False)
class ScanResult:
    candidates: tuple[Candidate, ...]
    asset: FlatfieldAsset
    deployable: bool  # geometry/provenance/quality only; not approval of any mark
    warnings: tuple[str, ...]
    source_identity: str | None


@dataclass(frozen=True)
class DatasetInfo:
    path: Path
    frame_count: int
    width: int
    height: int
    has_manifest: bool
    source_kind: str | None
    source_identity: str | None
    manifest_error: str | None


@dataclass(frozen=True)
class AssetSummary:
    width: int
    height: int
    domain: str
    pixel_count: int
    region_count: int
    affine_count: int
    interpolate_count: int
    source_kind: str | None
    source_identity: str | None
    geometry_confirmed: bool
    board_compatible: bool
    board_blocker: str | None


@dataclass
class _Level:
    f: np.ndarray
    mad: np.ndarray
    low: np.ndarray  # temporal 20th/80th bounds for persistent deviations
    high: np.ndarray
    brightness: float
    clipped: bool
    drift: bool


def _identity(identity):
    if identity is not None and (not isinstance(identity, str) or not identity.strip()
            or len(identity) > 256 or any(s in identity for s in ('://', '@', '\n', '\r', '\0'))):
        raise ValueError('设备来源标识无效。')


def _gray(frame, domain):
    if not isinstance(frame, np.ndarray) or frame.dtype != np.uint8:
        raise ValueError('需要 8-bit 灰度或 RGB 帧。')
    if frame.ndim == 3 and frame.shape[2] == 3 and domain == 'decoded-full':
        return cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
    if frame.ndim != 2:
        raise ValueError('帧通道数或亮度值域无效。')
    return frame


def _summarize(frames, domain, shape, cancel, planes=None):
    images, levels = [], []
    for frame in frames:
        _check(cancel)
        image = _gray(frame, domain)
        if shape is None:
            shape = image.shape
        if image.shape != shape or min(shape) < 12 or image.size > _MAX_PIXELS:
            raise ValueError('帧集图像尺寸不一致或不支持。')
        if len(images) >= _MAX_FRAMES:
            raise ValueError('单档帧数超限，请先等距抽样。')
        images.append(image)
        levels.append(float(np.median(image[::4, ::4])))
    n = len(images)
    if n < _MIN_FRAMES:
        raise ValueError(f'每档至少需要 {_MIN_FRAMES} 个不同帧。')
    f, mad, low, high = planes if planes is not None else (np.empty(shape, np.uint8) for _ in range(4))
    # Partition strips instead of allocating a 3 x N x H x W float volume.
    i, j = (n - 1) // 5, n // 2
    for start in range(0, shape[0], 64):
        _check(cancel)
        rows = slice(start, start + 64)
        t = np.stack([image[rows] for image in images], axis=-1)
        t.partition((i, j, n - 1 - i), axis=-1)
        m = t[..., j]
        f[rows], low[rows], high[rows] = m, t[..., i], t[..., n - 1 - i]
        deviations = np.abs(t.astype(np.int16) - m[..., None])
        deviations.partition(j, axis=-1)
        mad[rows] = deviations[..., j]
    black, white = _DOMAINS[domain]
    return _Level(f, mad, low, high, float(np.median(levels)),
                  np.mean((f <= black + 2) | (f >= white - 2)) > 0.05,
                  max(levels) - min(levels) > 6)


def _wide_dark_proposal(level):
    """Look beyond a broad depression: short local filters see only its textured rim."""
    h, w = level.f.shape
    sh, sw = h // 8, w // 8
    if min(sh, sw) < 24:
        return None
    # Use the temporal upper bound: a transient shadow is not a dark flat-field spot.
    field = cv2.resize(level.high, (sw, sh), interpolation=cv2.INTER_AREA).astype(np.float32)
    y, x = np.indices(field.shape)
    dx = np.minimum(24, np.minimum(x, sw-1-x))
    dy = np.minimum(24, np.minimum(y, sh-1-y))
    d = np.minimum(dx, dy)
    pairs = (field[y, x+dx] + field[y, x-dx], field[y+dy, x] + field[y-dy, x],
             field[y+d, x+d] + field[y-d, x-d], field[y+d, x-d] + field[y-d, x+d])
    contrast = .5 * np.median(pairs, axis=0) - field
    n, labels, stats, _ = cv2.connectedComponentsWithStats((contrast >= 5).astype(np.uint8))
    cores = np.bincount(labels[contrast >= 12], minlength=n)
    # Require a spatially extended core, not a single point or a long thin edge.
    keep = (cores >= 8) & (stats[:, 2:4].min(axis=1) >= 8)
    keep[0] = False
    if not keep.any():
        return None
    proposal = np.where(keep[labels], contrast, 0.)
    return cv2.resize(proposal, (w, h), interpolation=cv2.INTER_LINEAR)


def _masks(levels, cancel):
    """Hysteresis uses the union across levels, not an intersection of all three."""
    shape = levels[0].f.shape
    edge = np.zeros(shape, bool)
    core = edge.copy()
    wide_support = edge.copy()
    for level in levels:
        _check(cancel)
        f = level.f
        local = cv2.medianBlur(f, 5).astype(np.float32)
        # Symmetric pairs preserve a lighting gradient even near frame edges:
        # shorten BOTH offsets when one side would cross the border. The median
        # over directions ignores an isolated dirty neighbor. This coarse pass
        # only proposes regions; the final fit uses a separate clean ring.
        small = cv2.resize(f, ((shape[1]+2)//3, (shape[0]+2)//3), interpolation=cv2.INTER_AREA)
        small = cv2.medianBlur(small, 3).astype(np.float32)
        iy, ix = np.indices(small.shape)
        dx = np.minimum(ix, small.shape[1] - 1 - ix)
        dy = np.minimum(iy, small.shape[0] - 1 - iy)
        references = []
        for radius in (4, 10, 20):
            _check(cancel)
            u, v = np.minimum(dx, radius), np.minimum(dy, radius)
            d = np.minimum(u, v)
            pairs = (small[iy, ix+u] + small[iy, ix-u], small[iy+v, ix] + small[iy-v, ix],
                     small[iy+d, ix+d] + small[iy-d, ix-d], small[iy+d, ix-d] + small[iy-d, ix+d])
            references.append(.5 * np.median(pairs, axis=0))
        # Consensus of external references, symmetric in polarity. The 5x5
        # median remains useful for single pixels but cannot define a blob's rim.
        broad = cv2.resize(np.median(references, axis=0), (shape[1], shape[0]), interpolation=cv2.INTER_LINEAR)
        dark = np.maximum(local, broad) - level.high
        bright = level.low - np.minimum(local, broad)
        evidence = np.maximum(dark, bright)
        core |= evidence >= np.maximum(8., level.mad * 4.5)
        edge |= evidence >= np.maximum(3., level.mad * 2.5)
        wide = _wide_dark_proposal(level)
        if wide is not None:
            wide_support |= wide >= 3.
            core |= wide >= 12.
    return edge | wide_support, core, wide_support


def _oversized(area, image_size, region, wide_support):
    if area > min(131072, .12 * image_size):
        return True
    # Relax the compact-region guard only with independent wide-scale evidence.
    return area > 16384 and np.count_nonzero(region & wide_support) < area / 2


def _ring_background(levels, bounds, ring, xs, ys):
    """Robust tilted-plane interpolation across the patch (not a blurred defect)."""
    ry, rx = np.nonzero(ring)
    if len(rx) < 12:
        return None
    # Coordinates relative to this ROI keep the design matrix well conditioned.
    step = max(1, len(rx) // 2000)
    rx, ry = rx[::step], ry[::step]
    a = np.column_stack([rx, ry, np.ones(len(rx))])
    p = np.column_stack([xs, ys, np.ones(len(xs))])
    results = []
    for level in levels:
        vals = level.f[bounds][ry, rx]
        coeff, _, rank, _ = np.linalg.lstsq(a, vals, rcond=None)
        resid = np.abs(vals - a @ coeff)
        keep = resid <= max(3., 3. * float(np.median(resid)))
        if rank < 3 or keep.mean() < .8 or np.median(resid) > 4:
            return None
        results.append(p @ np.linalg.lstsq(a[keep], vals[keep], rcond=None)[0])
    return np.asarray(results, np.float32)


def _fit(f, b, black, white):
    # Mask before summing: clipped pairs must not influence slopes or intercepts.
    valid = (f > black + 3) & (f < white - 3) & (b > black + 3) & (b < white - 3)
    n = valid.sum(axis=0).clip(1)
    xm, ym = (z * valid for z in (f, b))
    xm, ym = xm.sum(axis=0) / n, ym.sum(axis=0) / n
    dx, dy = f - xm, b - ym
    denom = (dx**2 * valid).sum(axis=0)
    gain = (dx * dy * valid).sum(axis=0) / np.maximum(denom, 1.)
    bias = ym - gain * xm
    err = np.max(np.where(valid, np.abs(f * gain + bias - b), 0.), axis=0)
    monotone = np.ones(f.shape[1], bool)
    for j in range(1, len(f)):
        for i in range(j):
            # Repeated recordings near the same illumination are evidence, not
            # separate steps requiring a five-code response.
            comparable = valid[i] & valid[j]
            if len(f) > 3:
                comparable &= b[j] - b[i] >= 8
            monotone &= ~comparable | ((f[j] - f[i] >= 5) & (b[j] - b[i] >= 8))
    ok = ((valid.sum(axis=0) >= 2) & monotone & (denom >= 64.) & (gain >= .75)
          & (gain <= 1.8) & (np.abs(bias) <= 64) & (err <= 4.))
    return ok, gain, bias


def _hard_kind(center, bg, levels, x, y, black, white, singleton):
    """Hard decisions need stable evidence in the level that supplies polarity."""
    reliable = (bg > black + 3) & (bg < white - 3)
    active = np.flatnonzero(reliable)
    if len(active) < 2:
        return None
    residual = center - bg
    low = np.array([level.low[y, x] for level in levels])
    high = np.array([level.high[y, x] for level in levels])
    noise = np.array([level.mad[y, x] for level in levels])
    sustained = np.where(residual > 0, low - bg, bg - high)
    stable = reliable & (sustained >= np.maximum(8., 5. * noise))
    if not np.any(stable):
        return None
    i, k = active[0], active[-1]
    span = bg[k] - bg[i]
    # A stuck center barely responds, unlike a small but responsive attenuation.
    if span >= 20 and center[k] - center[i] <= max(8., .15 * span):
        index = int(np.argmax(np.where(stable, np.abs(residual), -1)))
        return 'bright' if residual[index] > 0 else 'dark'
    # A singleton can also track the background at BOTH ends, but not at mid
    # brightness. Reject ordinary affine gain/offset (and small codec artifacts).
    valid = reliable & (center > black+3) & (center < white-3)
    if not singleton or not valid[1] or not stable[1] or sustained[1] < max(24., 7. * noise[1]):
        return None
    sign = 1 if residual[1] > 0 else -1
    nonlinear = False
    if valid.all() and bg[0]+8 < bg[1] < bg[2]-8:
        expected = center[0] + (center[2]-center[0]) * (bg[1]-bg[0]) / (bg[2]-bg[0])
        nonlinear = sign * (center[1]-expected) >= max(20., .14 * (bg[2]-bg[0]))
    else:
        # For a mid-only bright point the high endpoint may be clipped (mirror
        # for a dark point). Do NOT fit to that endpoint. Instead require near
        # agreement on the opposite usable flank, an unusually steep measured
        # response, and a large persistent mid deviation. Attenuation cannot
        # produce this gain. Uncertain cases remain available for manual review.
        flank, censored = (0, 2) if sign > 0 else (2, 0)
        if valid[flank] and not valid[censored]:
            delta = sign * (bg[1] - bg[flank])
            nonlinear = (delta >= 20 and abs(residual[flank]) <= 12 and sustained[1] >= 40
                         and sign * (center[1]-center[flank]) >= 1.4 * delta)
    return ('bright' if sign > 0 else 'dark') if nonlinear else None


def _verified_masks(levels, cancel):
    """Estimate a tilted background outside each proposal; grow only supported pixels."""
    edge, core, wide_support = _masks(levels, cancel)
    h, w = edge.shape
    _, labels, stats, _ = cv2.connectedComponentsWithStats(edge.astype(np.uint8), connectivity=8)
    active = np.setdiff1d(np.unique(labels[core]), [0])
    if len(active) > 4096:
        raise ValueError('异常区域过多，不是可用的均匀平场，请重拍。')
    refined, seeds, uncertain = (np.zeros_like(edge) for _ in range(3))
    for label in active:
        _check(cancel)
        left, top, width, height, area = map(int, stats[label])
        radius = min(20, max(6, (max(width, height)+2)//3))
        roi = np.s_[max(0,top-radius):min(h,top+height+radius), max(0,left-radius):min(w,left+width+radius)]
        part = (labels[roi] == label).astype(np.uint8)
        if (_oversized(area, w*h, part, wide_support[roi]) or left < 2 or top < 2
                or left+width > w-2 or top+height > h-2):
            refined[roi] |= part != 0; seeds[roi] |= core[roi] & (part != 0)
            continue
        grow = cv2.dilate(part, np.ones((7,7), np.uint8)).astype(bool)
        ring = cv2.dilate(part, np.ones((2*radius+1,)*2, np.uint8)).astype(bool) & ~grow & ~edge[roi]
        ys, xs = np.nonzero(grow & ((labels[roi] == 0) | (part != 0)))
        ry, rx = np.nonzero(ring)
        b = _ring_background(levels, roi, ring, np.r_[xs, rx], np.r_[ys, ry])
        if b is None:
            # Keep a diagnostic marker, never promote this proposal using a
            # smaller post-segmentation ring after the external fit failed.
            uncertain[roi] |= part != 0
            refined[roi] |= part != 0
            seeds[roi] |= core[roi] & (part != 0)
            continue
        weak = np.zeros(len(xs), bool); strong = weak.copy()
        for level, predicted in zip(levels, b):
            noise = 1.4826 * np.median(np.abs(level.f[roi][ry,rx] - predicted[len(xs):]))
            bg = predicted[:len(xs)]
            evidence = np.maximum(level.low[roi][ys,xs] - bg, bg - level.high[roi][ys,xs])
            sigma = np.maximum(noise, level.mad[roi][ys,xs] * 1.4826)
            weak |= evidence >= np.maximum(3., 2.*sigma)
            strong |= evidence >= np.maximum(8., 3.*sigma)
        refined[roi][ys[weak],xs[weak]] = True
        supported = strong & (part[ys,xs] != 0)
        seeds[roi][ys[supported],xs[supported]] = True
    return refined, seeds, uncertain, wide_support


def _single_level_affine(f_vals: np.ndarray, b_vals: np.ndarray, distance: np.ndarray,
                         width: int, height: int, area: int, *,
                         use_feather: bool = True) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute affine gain/bias for single/limited-level regions without overflowing board interpolation."""
    f_med = np.median(f_vals, axis=0) if f_vals.ndim == 2 else f_vals
    b_med = np.median(b_vals, axis=0) if b_vals.ndim == 2 else b_vals
    lit = (b_med >= 16.0) & (f_med >= 16.0)
    raw_gain = np.where(lit, np.clip(b_med / np.maximum(f_med, 1.0), 0.75, 1.8), 1.0)
    raw_bias = np.clip(b_med - raw_gain * f_med, -64.0, 64.0)
    compact = max(width, height) <= 24 and area <= 400
    residual = np.abs(b_med - (raw_gain * f_med + raw_bias))
    fill = (residual > 8.0) if compact else np.zeros(len(f_med), dtype=bool)
    if use_feather:
        weight = np.minimum(1.0, (distance + 0.5) / 2.0)
        g = np.where(fill, 1.0, 1.0 + (raw_gain - 1.0) * weight).astype(np.float32)
        d = np.where(fill, 0.0, raw_bias * weight).astype(np.float32)
    else:
        g = np.where(fill, 1.0, raw_gain).astype(np.float32)
        d = np.where(fill, 0.0, raw_bias).astype(np.float32)
    return g, d, fill.astype(bool)


def _harmonic_background(f_med_roi: np.ndarray, mask_roi: np.ndarray, exclude_roi: np.ndarray) -> np.ndarray:
    """Solve a boundary-continuous harmonic target surface across ``mask_roi`` from clean outside samples."""
    h, w = mask_roi.shape
    if min(h, w) < 4:
        return f_med_roi.astype(np.float32, copy=True)
    outside = (~exclude_roi & (mask_roi == 0)).astype(np.float32)
    if int(np.count_nonzero(outside)) < 12:
        outside = (mask_roi == 0).astype(np.float32)
    if int(np.count_nonzero(outside)) == 0:
        return f_med_roi.astype(np.float32, copy=True)
    den = cv2.GaussianBlur(outside, (11, 11), 2.5)
    outside_c = np.where(
        den > 1e-3,
        cv2.GaussianBlur(f_med_roi * outside, (11, 11), 2.5) / np.maximum(den, 1e-3),
        f_med_roi,
    ).astype(np.float32)
    scale = 4 if min(h, w) >= 64 else (2 if min(h, w) >= 32 else 1)
    if scale > 1:
        sh0, sw0 = max(8, h // scale), max(8, w // scale)
        sm0 = (cv2.resize(mask_roi, (sw0, sh0), interpolation=cv2.INTER_AREA) > 0).astype(np.uint8)
        so0 = cv2.resize(outside_c, (sw0, sh0), interpolation=cv2.INTER_AREA)
        sb = cv2.inpaint(so0, sm0, 5, cv2.INPAINT_TELEA)
        for s, iters in ((4, 60), (2, 30), (1, 15)):
            if s > scale:
                continue
            sh, sw = (h, w) if s == 1 else (max(8, h // s), max(8, w // s))
            sm = mask_roi if s == 1 else (cv2.resize(mask_roi, (sw, sh), interpolation=cv2.INTER_AREA) > 0).astype(np.uint8)
            so = outside_c if s == 1 else cv2.resize(outside_c, (sw, sh), interpolation=cv2.INTER_AREA)
            if sb.shape != (sh, sw):
                sb = cv2.resize(sb, (sw, sh), interpolation=cv2.INTER_LINEAR)
            sb[sm == 0] = so[sm == 0]
            for _ in range(iters):
                bl = cv2.GaussianBlur(sb, (5, 5), 1.5)
                sb[sm == 1] = bl[sm == 1]
        return sb
    sb = cv2.inpaint(outside_c, mask_roi, 3, cv2.INPAINT_TELEA)
    sb[mask_roi == 0] = outside_c[mask_roi == 0]
    for _ in range(20):
        bl = cv2.GaussianBlur(sb, (5, 5), 1.5)
        sb[mask_roi == 1] = bl[mask_roi == 1]
    return sb


def _expand_region_halo(levels, labels, label: int, edge: np.ndarray, claimed: np.ndarray,
                        left: int, top: int, width: int, height: int,
                        black: int, white: int, seed_x: np.ndarray, seed_y: np.ndarray,
                        polarity_sign: float):
    """Expand a confirmed defect mask into its faint outer halo and re-estimate background outside the halo."""
    h, w = edge.shape
    halo_pad = min(12, max(5, min(width, height) // 10))
    ring_width = min(20, max(8, min(width, height) // 8))
    outer_margin = halo_pad + ring_width
    x0 = max(0, left - outer_margin)
    y0 = max(0, top - outer_margin)
    x1 = min(w, left + width + outer_margin)
    y1 = min(h, top + height + outer_margin)
    roi = np.s_[y0:y1, x0:x1]
    rh, rw = y1 - y0, x1 - x0
    mask_roi = (labels[roi] == label).astype(np.uint8)

    halo_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * halo_pad + 1, 2 * halo_pad + 1))
    outer_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * outer_margin + 1, 2 * outer_margin + 1))
    dilated_halo = cv2.dilate(mask_roi, halo_kernel).astype(bool)
    outer_ring = cv2.dilate(mask_roi, outer_kernel).astype(bool) & ~dilated_halo & ~edge[roi] & ~claimed[roi]

    seed_roi = np.zeros((rh, rw), dtype=bool)
    seed_roi[seed_y - y0, seed_x - x0] = True
    seed_roi &= ~claimed[roi]
    if not seed_roi.any():
        return None

    other_labels = (labels[roi] != 0) & (labels[roi] != label)
    search = dilated_halo & ~other_labels & ~claimed[roi]
    if y0 == 0:
        search[0, :] = False
    if y1 == h:
        search[-1, :] = False
    if x0 == 0:
        search[:, 0] = False
    if x1 == w:
        search[:, -1] = False
    search |= seed_roi

    sy, sx = np.nonzero(search)
    if len(sx) == 0:
        return None
    b_search = _ring_background(levels, roi, outer_ring, sx, sy)
    if b_search is None:
        return None

    f_search = np.asarray([v.f[y0 + sy, x0 + sx] for v in levels], np.float32)
    f_med_roi = np.zeros((rh, rw), np.float32)
    b_med_roi = np.zeros((rh, rw), np.float32)
    f_med_roi[sy, sx] = np.median(f_search, axis=0)
    b_med_roi[sy, sx] = np.median(b_search, axis=0)

    signed_delta = np.zeros((rh, rw), np.float32)
    signed_delta[sy, sx] = polarity_sign * (b_med_roi[sy, sx] - f_med_roi[sy, sx])
    smooth_deficit = cv2.GaussianBlur(signed_delta, (5, 5), 1.2)
    in_range = (b_med_roi > black + 3) if polarity_sign > 0 else (b_med_roi < white - 3)
    halo_roi = search & in_range & (smooth_deficit >= 2.5) & (signed_delta > 2.05)
    candidate_roi = (halo_roi | seed_roi).astype(np.uint8)

    n_comp, comp_labels = cv2.connectedComponents(candidate_roi, connectivity=8)
    if n_comp <= 1:
        return None
    keep_labels = np.setdiff1d(np.unique(comp_labels[seed_roi]), [0])
    if len(keep_labels) == 0:
        return None
    expanded_mask = np.isin(comp_labels, keep_labels).astype(np.uint8)
    ey_loc, ex_loc = np.nonzero(expanded_mask)
    if len(ex_loc) == 0:
        return None
    dist_map = cv2.distanceTransform(expanded_mask, cv2.DIST_L2, 3)
    dist_exp = dist_map[ey_loc, ex_loc]
    b_exp = _ring_background(levels, roi, outer_ring, ex_loc, ey_loc)
    if b_exp is None:
        return None
    ex = ex_loc + x0
    ey = ey_loc + y0
    f_exp = np.asarray([v.f[ey, ex] for v in levels], np.float32)
    full_f_med_roi = np.median(np.asarray([v.f[roi] for v in levels], np.float32), axis=0)
    exclude_roi = other_labels | ((edge[roi] | claimed[roi]) & (expanded_mask == 0))
    b_harm_roi = _harmonic_background(full_f_med_roi, expanded_mask, exclude_roi)
    b_harm_exp = b_harm_roi[ey_loc, ex_loc]
    if len(ex_loc) > 16:
        in_f = expanded_mask.astype(np.float32)
        den_in = cv2.GaussianBlur(in_f, (5, 5), 1.0)
        f_smooth_roi = np.where(
            den_in > 1e-3,
            cv2.GaussianBlur(full_f_med_roi * in_f, (5, 5), 1.0) / np.maximum(den_in, 1e-3),
            full_f_med_roi,
        )
        f_ref_exp = f_smooth_roi[ey_loc, ex_loc]
    else:
        f_ref_exp = np.median(f_exp, axis=0)
    return ex, ey, f_exp, b_exp, dist_exp, f_ref_exp, b_harm_exp


def _regions(levels, domain, review_reason, cancel, *, include_points=False, spatial_only=False, two_level=False):
    edge, core, uncertain, wide_support = _verified_masks(levels, cancel)
    h, w = edge.shape
    _, labels, stats, _ = cv2.connectedComponentsWithStats(edge.astype(np.uint8), connectivity=8)
    active = np.unique(labels[core]); active = active[active != 0]
    if len(active) > 4096:
        raise ValueError('异常区域过多，不是可用的均匀平场，请重拍。')
    candidates, chunks = [], []
    claimed = np.zeros((h, w), dtype=bool)
    black, white = _DOMAINS[domain]
    for label in active:
        _check(cancel)
        left, top, width, height, area = map(int, stats[label])
        # For a diffuse boundary, an immediate ring may still be inside the halo.
        margin = min(32, max(6, min(width, height)//8))
        x0, y0 = max(0, left-margin), max(0, top-margin)
        bounds = np.s_[y0:min(h, top+height+margin), x0:min(w, left+width+margin)]
        mask = (labels[bounds] == label).astype(np.uint8)
        ys, xs = np.nonzero(mask)
        x, y = xs+x0, ys+y0
        f = np.asarray([v.f[y, x] for v in levels], np.float32)
        reason = ''
        if left < 2 or top < 2 or left+width > w-2 or top+height > h-2:
            reason = '邻近边界，缺少完整背景环。'
        elif _oversized(area, w*h, mask, wide_support[bounds]):
            reason = '异常区域过大，需人工复核均匀照明。'
        elif np.any(uncertain[y, x]):
            reason = '斑外背景不可靠，请复核。'
        ring = (cv2.dilate(mask, np.ones((2*margin-1,)*2, np.uint8)).astype(bool)
                & ~cv2.dilate(mask, np.ones((2*(margin//4)+1,)*2, np.uint8)).astype(bool) & ~edge[bounds])
        b = None if reason else _ring_background(levels, bounds, ring, xs, ys)
        if b is None:
            reason = reason or '背景环不可靠。'
            b = np.broadcast_to(np.array([v.brightness for v in levels])[:, None], f.shape)
        distance = cv2.distanceTransform(mask, cv2.DIST_L2, 3)[ys, xs]
        j = int(np.argmax(distance) if area > 4 else np.argmax(np.max(np.abs(b-f), axis=0)))
        kind, confidence = 'review', 0.
        reason = reason or review_reason
        if not reason:
            residual = f - b
            noise = np.array([v.mad[y[j], x[j]] for v in levels])
            snr = np.max(np.abs(residual[:, j]) / np.maximum(2., 1.4826 * noise))
            confidence = float(np.clip(1.-1./max(1., snr), 0., .99))
            if spatial_only:
                # Single-level or near-constant brightness: isolate abnormal pixels, then use
                # interpolation only for tiny points; use optical gain/bias for extended patches
                # so large regions compile cleanly into UVCRGN1 without exceeding the 16px radius.
                keep = np.zeros(len(x), bool)
                for level, bg in zip(levels, b):
                    thresh = np.maximum(6., 4.5 * level.mad[y, x])
                    bright_keep = (bg < white - 3) & ((level.low[y, x] - bg) >= thresh)
                    dark_keep = (bg > black + 3) & ((bg - level.high[y, x]) >= thresh)
                    keep |= bright_keep | dark_keep
                if keep.any():
                    # A component's geometric center need not itself be abnormal.
                    j = int(np.argmax(np.where(keep, distance, -1)))
                    if area <= 4 and max(width, height) <= 3:
                        avail = keep & ~claimed[y, x]
                        if avail.any():
                            kind = ('bright' if residual[np.argmax(np.abs(residual[:, j])), j] > 0 else 'dark') if area == 1 else 'soft'
                            n = int(avail.sum())
                            chunks.append((x[avail], y[avail], np.ones(n), np.zeros(n),
                                           np.full(n, y[j]*w+x[j]), np.ones(n, bool)))
                            claimed[y[avail], x[avail]] = True
                            reason = '多帧持续偏离局部背景；仅对孤立坏点使用邻域插值，不拟合跨亮度系数。'
                        else:
                            reason = '像素已由邻近区域覆盖。'
                    else:
                        kind = 'soft'
                        polarity_sign = -1.0 if float(np.median(residual[:, j])) > 0 else 1.0
                        expanded = _expand_region_halo(
                            levels, labels, int(label), edge, claimed, left, top, width, height,
                            black, white, x[keep], y[keep], polarity_sign,
                        )
                        if expanded is not None:
                            ex, ey, f_exp, b_exp, dist_exp, f_ref_exp, b_harm_exp = expanded
                            g, d, fill = _single_level_affine(
                                f_ref_exp, b_harm_exp, dist_exp, width, height, len(ex), use_feather=False,
                            )
                            owner = np.full(len(ex), int(y[j])*w+int(x[j]), dtype=np.int32)
                            chunks.append((ex, ey, g, d, owner, fill))
                            claimed[ey, ex] = True
                        else:
                            avail = keep & ~claimed[y, x]
                            if avail.any():
                                g, d, fill = _single_level_affine(f[:, avail], b[:, avail], distance[avail], width, height, area)
                                owner = np.full(int(avail.sum()), int(y[j])*w+int(x[j]), dtype=np.int32)
                                chunks.append((x[avail], y[avail], g, d, owner, fill))
                                claimed[y[avail], x[avail]] = True
                        reason = '单档/有限亮度局部平场补偿（边界连续调和背景与增益校正，大区域支持直接上板）。'
                else:
                    reason = '局部背景偏差未超过帧间噪声阈值。'
            elif two_level and (area > 4 or max(width, height) > 3):
                ok, gain, bias = _fit(f, b, black, white)
                keep = np.zeros(len(x), bool)
                for level, bg in zip(levels, b):
                    thresh = np.maximum(6., 4.5 * level.mad[y, x])
                    bright_keep = (bg < white - 3) & ((level.low[y, x] - bg) >= thresh)
                    dark_keep = (bg > black + 3) & ((bg - level.high[y, x]) >= thresh)
                    keep |= bright_keep | dark_keep
                keep |= ok
                if keep.any():
                    j = int(np.argmax(np.where(keep, distance, -1)))
                    kind = 'soft'
                    polarity_sign = -1.0 if float(np.median(residual[:, j])) > 0 else 1.0
                    expanded = _expand_region_halo(
                        levels, labels, int(label), edge, claimed, left, top, width, height,
                        black, white, x[keep], y[keep], polarity_sign,
                    )
                    if expanded is not None:
                        ex, ey, f_exp, b_exp, dist_exp, f_ref_exp, b_harm_exp = expanded
                        ok_e, gain_e, bias_e = _fit(f_exp, b_exp, black, white)
                        fb_g, fb_d, fb_fill = _single_level_affine(
                            f_ref_exp, b_harm_exp, dist_exp, width, height, len(ex), use_feather=False,
                        )
                        weight_e = np.minimum(1., (dist_exp + 0.5) / 2.)
                        fit_g = (1. + (gain_e - 1.) * weight_e).astype(np.float32)
                        fit_d = (bias_e * weight_e).astype(np.float32)
                        g = np.where(ok_e, fit_g, fb_g)
                        d = np.where(ok_e, fit_d, fb_d)
                        fill = np.where(ok_e, False, fb_fill)
                        owner = np.full(len(ex), int(y[j])*w+int(x[j]), dtype=np.int32)
                        chunks.append((ex, ey, g, d, owner, fill))
                        claimed[ey, ex] = True
                        ok_any = bool(ok_e.any())
                    else:
                        avail = keep & ~claimed[y, x]
                        ok_any = bool(ok.any())
                        if avail.any():
                            fb_g, fb_d, fb_fill = _single_level_affine(f[:, avail], b[:, avail], distance[avail], width, height, area)
                            ok_k = ok[avail]
                            weight = np.minimum(1., (distance[avail] + 0.5) / 2.)
                            fit_g = (1. + (gain[avail] - 1.) * weight).astype(np.float32)
                            fit_d = (bias[avail] * weight).astype(np.float32)
                            g = np.where(ok_k, fit_g, fb_g)
                            d = np.where(ok_k, fit_d, fb_d)
                            fill = np.where(ok_k, False, fb_fill)
                            owner = np.full(int(avail.sum()), int(y[j])*w+int(x[j]), dtype=np.int32)
                            chunks.append((x[avail], y[avail], g, d, owner, fill))
                            claimed[y[avail], x[avail]] = True
                    reason = ('双档联合平场校正：已拟合跨亮度线性响应，未通过像素回退局部补偿。'
                              if ok_any else '双档局部平场补偿（含柔边晕环外扩与增益校正，大区域支持直接上板）。')
                else:
                    reason = '局部背景偏差未超过帧间噪声阈值。'
            elif (area <= 4 and max(width, height) <= 3) and two_level:
                keep = np.zeros(len(x), bool)
                for level, bg in zip(levels, b):
                    thresh = np.maximum(6., 4.5 * level.mad[y, x])
                    bright_keep = (bg < white - 3) & ((level.low[y, x] - bg) >= thresh)
                    dark_keep = (bg > black + 3) & ((bg - level.high[y, x]) >= thresh)
                    keep |= bright_keep | dark_keep
                if keep.any():
                    j = int(np.argmax(np.where(keep, distance, -1)))
                    avail = keep & ~claimed[y, x]
                    if avail.any():
                        kind = ('bright' if residual[np.argmax(np.abs(residual[:, j])), j] > 0 else 'dark') if area == 1 else 'soft'
                        n = int(avail.sum())
                        chunks.append((x[avail], y[avail], np.ones(n), np.zeros(n),
                                       np.full(n, y[j]*w+x[j]), np.ones(n, bool)))
                        claimed[y[avail], x[avail]] = True
                        reason = '双档持续偏离局部背景；孤立坏点使用邻域插值。'
                    else:
                        reason = '像素已由邻近区域覆盖。'
                else:
                    reason = '局部背景偏差未超过帧间噪声阈值。'
            elif area <= 4 and max(width, height) <= 3:
                hard = None
                for mid in range(1, len(levels)-1):
                    ix = [0, mid, len(levels)-1]
                    hard = _hard_kind(f[ix, j], b[ix, j], [levels[k] for k in ix],
                                      int(x[j]), int(y[j]), black, white, area == 1)
                    if hard:
                        break
                if hard:
                    kind = hard
                    if include_points and not claimed[y[j], x[j]]:
                        # Only the classified center, never the legacy 5x5 expansion.
                        chunks.append(([x[j]], [y[j]], [1.], [0.], [y[j]*w+x[j]], [True]))
                        claimed[y[j], x[j]] = True
                    reason = '多帧持续偏离局部背景，孤立中心跨档响应异常。'
                else:
                    reason = '微小异常但未确认响应失常，不作为硬坏点。'
            else:
                # Both signs describe a fixed abnormal region. Keep affine pixels
                # where supported; compact, persistently abnormal non-linear cores
                # can instead use donors outside the approved mask. Never export a
                # cloud of V1 centers (each of those expands to 5x5 on the board).
                ok, gain, bias = _fit(f, b, black, white)
                supported = np.stack([np.maximum(l.low[y,x] - bg, bg - l.high[y,x])
                                      for l, bg in zip(levels, b)])
                unclipped = (f > black+3) & (f < white-3) & (b > black+3) & (b < white-3)
                usable = unclipped & (supported >= 3.)
                reliable_core = np.any(usable[:,j] & (supported[:,j] >= np.maximum(12., 5.*noise)))
                compact = max(width, height) <= 32 and area <= 800
                can_fill = compact and reliable_core and np.mean(np.any(usable, axis=0)) >= .8
                if (np.mean(ok) >= .85 and ok[j]) or can_fill:
                    fill = ~ok & can_fill
                    keep = (ok | fill) & ~claimed[y, x]
                    if keep.any():
                        kind = 'soft'  # existing sparse-PC selection/serialization path
                        reason = ('固定异常区域：局部背景补偿，无法可靠拟合的像素使用轮廓外插值。'
                                  if np.any(fill[keep]) else '固定异常区域：按斑外背景拟合亮度响应，边缘渐变。')
                        weight = np.minimum(1., distance[keep] / 2.)
                        g = np.where(fill[keep], 1., 1.+(gain[keep]-1.)*weight)
                        d = np.where(fill[keep], 0., bias[keep]*weight)
                        owner = np.full(int(keep.sum()), int(y[j])*w+int(x[j]), dtype=np.int32)
                        chunks.append((x[keep], y[keep], g, d, owner, fill[keep]))
                        claimed[y[keep], x[keep]] = True
                else:
                    reason = '有效响应或背景证据不足，不能可靠补偿或插值。'
        candidates.append(Candidate(int(x[j]), int(y[j]), kind, tuple(map(float, f[:, j])),
                                    tuple(map(float, b[:, j])), confidence, reason))
    arrays = tuple(np.concatenate([part[i] for part in chunks]).astype(dtype) if chunks
                   else np.empty(0, dtype=dtype) for i, dtype in enumerate(('int32', 'int32', 'float32', 'float32', 'int32', 'bool')))
    return candidates, arrays


def compute(groups, *, domain='decoded-full', source_identity=None, source_kind=None,
            geometry_confirmed=False, cancel: Cancel = None) -> ScanResult:
    """Analyze low, middle, high groups (5..64 frames each), without Qt or I/O.

    geometry_confirmed is an explicit operator attestation, never deduced from
    shape. It covers native full-frame 1:1, orientation, fixed camera settings,
    and clean unannotated inputs. Missing provenance is preview-only.
    """
    _check(cancel)
    if domain not in _DOMAINS or source_kind not in (None, 'usb', 'rtsp') or type(geometry_confirmed) is not bool:
        raise ValueError('亮度域、来源类型或几何确认无效。')
    _identity(source_identity)
    if len(groups) != 3:
        raise ValueError('需要低、中、高三个帧集。')
    levels = []
    for group in groups:
        levels.append(_summarize(group, domain, levels[0].f.shape if levels else None, cancel))
    return _analyze_levels(levels, domain, source_kind, source_identity, geometry_confirmed, cancel)


def _analyze_levels(levels, domain, source_kind, source_identity, geometry_confirmed, cancel, *, datasets=False):
    warnings = []
    if any(v.clipped for v in levels):
        warnings.append('平场大面积黑白截断，请重拍。')
    if any(v.drift for v in levels):
        warnings.append('同档亮度漂移，请稳定后重新采集。')
    brightness = [v.brightness for v in levels]
    separated = (any(brightness[0]+12 <= b <= brightness[-1]-12 for b in brightness[1:-1])
                 if datasets else min(np.diff(brightness)) >= 12)
    two_level = bool(datasets and not separated and len(levels) >= 2 and brightness[-1] - brightness[0] >= 12)
    if not datasets and not separated:
        warnings.append('三档亮度未充分递增，请按低、中、高重拍。')
    review_reason = ' '.join(warnings)
    _check(cancel)
    candidates, arrays = _regions(levels, domain, review_reason, cancel, include_points=datasets,
                                 spatial_only=datasets and not separated and not two_level,
                                 two_level=two_level)
    h, w = levels[0].f.shape
    if (w, h) != (1920, 1080) or not geometry_confirmed or source_kind != 'usb' or not source_identity:
        warnings.append('设备或原生 1080p 全幅几何未确认；仅供 PC 复核，不可部署。')
    asset = FlatfieldAsset(w, h, domain, source_identity, source_kind, geometry_confirmed, *arrays)
    _check(cancel)
    return ScanResult(tuple(candidates), asset, not warnings, tuple(warnings), source_identity)


def _capture_geometry(path):
    # Check even unsampled frames without paying for a full decode. The frame
    # recorder writes Windows BMP (or 8-bit PNG for older recordings).
    with path.open('rb') as stream:
        header = stream.read(54)
    if len(header) >= 54 and header[:2] == b'BM' and struct.unpack_from('<I', header, 14)[0] >= 40:
        w, signed_h, planes, bits = struct.unpack_from('<iiHH', header, 18)
        if planes != 1 or bits not in (8, 24):
            raise ValueError('不支持的 BMP 像素格式。')
        h, channels = abs(signed_h), bits // 8
    elif (len(header) >= 33 and header[:16] == bytes.fromhex('89504e470d0a1a0a0000000d49484452')
          and header[24] == 8 and header[25] in (0, 2)):
        w, h = struct.unpack_from('>II', header, 16)
        channels = 3 if header[25] == 2 else 1
    else:
        raise ValueError(f'不支持的采集帧头：{path.name}')
    if min(w, h) < 12 or w*h > _MAX_PIXELS:
        raise ValueError('采集帧尺寸超限。')
    return w, h, channels


def _capture(directory, sample_count, cancel):
    manifest = directory / 'capture.json'
    if manifest.is_symlink():
        raise ValueError('采集清单不能是符号链接。')
    data = json.loads(manifest.read_text(encoding='utf-8'))
    if (not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1
            or 'error' not in data or data['error'] is not None or data.get('source_kind') not in ('usb', 'rtsp')):
        raise ValueError('采集清单版本、来源无效或采集不完整。')
    identity = data.get('source_identity')
    _identity(identity)
    frames = data.get('frames')
    if not isinstance(frames, list) or len(frames) < _MIN_FRAMES:
        raise ValueError('每档采集的帧数不足。')
    stats = data.get('stats', {})
    if not isinstance(stats, dict) or any(stats.get(key, len(frames)) != len(frames)
                                         for key in ('saved_frames', 'accepted_frames')):
        raise ValueError('采集清单与已保存的帧数不一致。')
    paths, names, sequences = [], set(), set()
    geometry = None
    for row in frames:
        _check(cancel)
        if not isinstance(row, dict):
            raise ValueError('采集帧记录无效。')
        name, sequence = row.get('file'), row.get('sequence')
        if (not isinstance(name, str) or not re.fullmatch(r'[\w.-]+\.(?:bmp|png)', name, re.I)
                or name.casefold() in names or type(sequence) is not int or sequence < 0 or sequence in sequences):
            raise ValueError('采集文件名或帧序号无效/重复。')
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError('采集帧缺失或不是普通文件。')
        current = _capture_geometry(path)
        if geometry is not None and current != geometry:
            raise ValueError('采集帧尺寸或格式不一致。')
        geometry = current
        paths.append(path)
        names.add(name.casefold())
        sequences.add(sequence)
    indices = np.linspace(0, len(paths)-1, min(len(paths), sample_count), dtype=int)
    return [paths[i] for i in indices], data['source_kind'], identity, geometry


def _natural_sort_key(path: Path):
    parts = re.split(r'([0-9]+)', path.name.casefold())
    return [(0, int(p)) if p.isdigit() else (1, p) for p in parts]


def _list_dir_images(directory: Path) -> list[Path]:
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f'无效的数据集目录：{directory}')
    files = [
        p for p in directory.iterdir()
        if not p.is_symlink() and p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
    ]
    files.sort(key=_natural_sort_key)
    return files


def _decode_image(path: Path) -> np.ndarray:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'图像文件缺失或为符号链接：{path.name}')
    try:
        frame = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
    except (OSError, cv2.error) as exc:
        raise ValueError(f'无法读取图像：{path.name}') from exc
    if frame is None or frame.dtype != np.uint8:
        raise ValueError(f'不是可用的 8-bit 图像：{path.name}')
    if frame.ndim == 2:
        pass
    elif frame.ndim == 3 and frame.shape[2] in (3, 4):
        pass
    else:
        raise ValueError(f'不支持的图像通道数：{path.name}')
    h, w = frame.shape[:2]
    if min(w, h) < 12 or w * h > _MAX_PIXELS:
        raise ValueError(f'图像尺寸无效或超限：{path.name}')
    return frame


def _to_rgb(frame: np.ndarray) -> np.ndarray:
    if frame.ndim == 2:
        return np.ascontiguousarray(cv2.cvtColor(frame, cv2.COLOR_GRAY2RGB))
    if frame.shape[2] == 4:
        return np.ascontiguousarray(cv2.cvtColor(frame, cv2.COLOR_BGRA2RGB))
    return np.ascontiguousarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))


def _read_manifest_metadata(directory: Path) -> tuple[str | None, str | None, str | None]:
    manifest = directory / 'capture.json'
    if not manifest.exists() or manifest.is_symlink():
        return None, None, None
    try:
        data = json.loads(manifest.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None, None, '采集清单损坏'
    if not isinstance(data, dict):
        return None, None, '采集清单格式无效'
    kind = data.get('source_kind') if data.get('source_kind') in ('usb', 'rtsp') else None
    identity = data.get('source_identity')
    try:
        _identity(identity)
    except ValueError:
        identity = None
    err = data.get('error')
    err_text = str(err) if err is not None else None
    return kind, identity, err_text


def discover_datasets(directory: Path, *, max_depth: int = 3) -> list[Path]:
    """Find capture-manifest directories or plain image directories under ``directory``."""
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        return []
    resolved_root = directory.resolve()
    if (resolved_root / 'capture.json').is_file():
        return [resolved_root]
    direct_images = _list_dir_images(resolved_root)
    if len(direct_images) >= _MIN_FRAMES:
        return [resolved_root]

    found: list[Path] = []
    seen: set[Path] = set()
    queue: list[tuple[Path, int]] = [(resolved_root, 0)]
    while queue:
        current, depth = queue.pop(0)
        if depth >= max_depth:
            continue
        try:
            children = sorted(
                (c for c in current.iterdir() if c.is_dir() and not c.is_symlink() and not c.name.startswith('.')),
                key=_natural_sort_key,
            )
        except OSError:
            continue
        for child in children:
            resolved = child.resolve()
            if resolved in seen:
                continue
            if (resolved / 'capture.json').is_file():
                found.append(resolved)
                seen.add(resolved)
                continue
            try:
                imgs = _list_dir_images(resolved)
            except ValueError:
                imgs = []
            if len(imgs) >= _MIN_FRAMES:
                found.append(resolved)
                seen.add(resolved)
                continue
            queue.append((resolved, depth + 1))

    if not found and direct_images:
        return [resolved_root]
    return sorted(set(found))


def inspect_dataset(directory: Path) -> DatasetInfo:
    """Inspect a manifest capture directory or a plain image directory without decoding all frames."""
    directory = Path(directory).resolve(strict=True)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f'无效的数据集目录：{directory}')
    manifest = directory / 'capture.json'
    if manifest.is_file() and not manifest.is_symlink():
        try:
            paths, kind, identity, (w, h, _) = _capture(directory, _MAX_FRAMES, None)
            data = json.loads(manifest.read_text(encoding='utf-8'))
            return DatasetInfo(
                path=directory,
                frame_count=len(data['frames']),
                width=w,
                height=h,
                has_manifest=True,
                source_kind=kind,
                source_identity=identity,
                manifest_error=None,
            )
        except (ValueError, OSError, KeyError):
            pass

    files = _list_dir_images(directory)
    if not files:
        raise ValueError(f'目录中未找到支持的图像文件（BMP/PNG/JPG/TIF）：{directory.name}')
    first = _decode_image(files[0])
    h, w = first.shape[:2]
    kind, identity, err_text = _read_manifest_metadata(directory)
    return DatasetInfo(
        path=directory,
        frame_count=len(files),
        width=w,
        height=h,
        has_manifest=(manifest.is_file() and not manifest.is_symlink()),
        source_kind=kind,
        source_identity=identity,
        manifest_error=err_text,
    )


def load_reference_frame(directory: Path) -> np.ndarray:
    """Load the first valid frame of a capture or plain image directory as contiguous 8-bit RGB."""
    directory = Path(directory).resolve(strict=True)
    manifest = directory / 'capture.json'
    if manifest.is_file() and not manifest.is_symlink():
        try:
            data = json.loads(manifest.read_text(encoding='utf-8'))
            first_name = data['frames'][0]['file']
            if isinstance(first_name, str) and re.fullmatch(r'[\w.-]+\.(?:bmp|png)', first_name, re.I):
                return _to_rgb(_decode_image(directory / first_name))
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            pass
    files = _list_dir_images(directory)
    if not files:
        raise ValueError(f'目录中没有可显示的参考图像：{directory.name}')
    return _to_rgb(_decode_image(files[0]))


def _load_dataset_dir(directory: Path, sample_count: int, cancel) -> tuple[list[Path], str | None, str | None, tuple[int, int]]:
    manifest = directory / 'capture.json'
    if manifest.is_file() and not manifest.is_symlink():
        try:
            paths, kind, identity, (w, h, _) = _capture(directory, sample_count, cancel)
            return paths, kind, identity, (w, h)
        except ValueError:
            # Fall back to scanning image files directly when capture.json is incomplete/stopped early
            # unless the directory simply has too few frames.
            files = _list_dir_images(directory)
            if len(files) < _MIN_FRAMES:
                raise
    else:
        files = _list_dir_images(directory)
    if len(files) < _MIN_FRAMES:
        raise ValueError(f'{directory.name} 图像数量不足（{len(files)} 张，至少需要 {_MIN_FRAMES} 张）。')
    first = _decode_image(files[0])
    h, w = first.shape[:2]
    indices = np.linspace(0, len(files) - 1, min(len(files), sample_count), dtype=int)
    sampled = [files[i] for i in indices]
    kind, identity, _ = _read_manifest_metadata(directory)
    return sampled, kind, identity, (w, h)


def _read_images(paths, cancel, expected_shape=None):
    for path in paths:
        _check(cancel)
        frame = _decode_image(path)
        if expected_shape is not None and frame.shape[:2] != expected_shape:
            raise ValueError(f'图像尺寸不一致：{path.name} 为 {frame.shape[1]}×{frame.shape[0]}，期望 {expected_shape[1]}×{expected_shape[0]}。')
        if frame.ndim == 2:
            yield frame
        elif frame.shape[2] == 4:
            yield cv2.cvtColor(frame, cv2.COLOR_BGRA2GRAY)
        else:
            yield cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)


def scan_capture_dirs(directories, *, geometry_confirmed=False, cancel: Cancel = None, sample_count=24):
    """Validate captures, then deterministically sample across each entire recording."""
    _check(cancel)
    directories = [Path(p).resolve(strict=True) for p in directories]
    if len(directories) != 3 or len(set(directories)) != 3:
        raise ValueError('请选择三个不同的低、中、高采集目录。')
    if type(sample_count) is not int or not _MIN_FRAMES <= sample_count <= _MAX_FRAMES:
        raise ValueError('单档抽样帧数无效。')
    captures = [_capture(d, sample_count, cancel) for d in directories]
    kinds = {k for _, k, _, _ in captures}
    identities = {s for _, _, s, _ in captures if s is not None}
    geometry = {g for _, _, _, g in captures}
    if len(kinds) != 1 or len(identities) > 1 or len(geometry) != 1:
        raise ValueError('帧集来源、设备或几何不一致，不能混合标定。')
    identity = captures[0][2] if all(s is not None for _, _, s, _ in captures) else None
    return compute([_read_images(paths, cancel) for paths, _, _, _ in captures], cancel=cancel,
                   source_kind=captures[0][1], source_identity=identity, geometry_confirmed=geometry_confirmed)


def scan_datasets(directories, *, geometry_confirmed=True, allow_mixed_sources=True, cancel=None, sample_count=24):
    """Analyze every selected recording or image folder; sort by measured illumination."""
    _check(cancel)
    if type(geometry_confirmed) is not bool:
        raise ValueError('需要明确的几何确认状态。')
    if type(sample_count) is not int or not _MIN_FRAMES <= sample_count <= _MAX_FRAMES:
        raise ValueError('单组抽样帧数无效。')
    paths = [Path(p).resolve(strict=True) for p in directories]
    if not paths or len(set(paths)) != len(paths):
        raise ValueError('请选择至少一个数据集，不能重复选择同一目录。')
    loaded = [_load_dataset_dir(p, sample_count, cancel) for p in paths]
    shapes = {geom for _, _, _, geom in loaded}
    if len(shapes) != 1:
        desc = '、'.join(f'{w}×{h}' for w, h in sorted(shapes))
        raise ValueError(f'所选数据集图像尺寸不一致（{desc}），不能联合分析。')
    width, height = loaded[0][3]
    sources = {(kind, identity) for _, kind, identity, _ in loaded}
    distinct_identities = {identity for _, _, identity, _ in loaded if identity}
    extra_warnings: list[str] = []
    if len(sources) == 1:
        kind, identity = loaded[0][1], loaded[0][2]
    elif not allow_mixed_sources:
        raise ValueError('数据集的设备或来源不一致，不能联合分析。')
    else:
        kind, identity = None, None
        if len(distinct_identities) > 1:
            extra_warnings.append('所选数据集包含不同设备标识，已按统一尺寸联合分析。')

    spill = len(paths) * 4 * width * height > _SUMMARY_RAM_BYTES
    with TemporaryFile() if spill else nullcontext() as backing:
        planes = (np.memmap(backing, mode='w+', dtype=np.uint8, shape=(len(paths), 4, height, width))
                  if spill else None)
        ranked = []
        for i, (path, (files, _, _, _)) in enumerate(zip(paths, loaded)):
            level = _summarize(_read_images(files, cancel, expected_shape=(height, width)), 'decoded-full',
                               (height, width), cancel, None if planes is None else planes[i])
            ranked.append((level, path))
        ranked.sort(key=lambda row: row[0].brightness)
        good = [(v, p) for v, p in ranked if not v.clipped and not v.drift]
        if good:
            levels, ordered_paths = zip(*good)
            result = _analyze_levels(levels, 'decoded-full', kind, identity, geometry_confirmed, cancel, datasets=True)
        else:
            levels, ordered_paths = zip(*ranked)
            candidates, arrays = _regions(levels, 'decoded-full', '', cancel, include_points=True, spatial_only=True)
            asset = FlatfieldAsset(width, height, 'decoded-full', identity, kind, geometry_confirmed, *arrays)
            notes = []
            if (width, height) != (1920, 1080) or not geometry_confirmed or kind != 'usb' or not identity:
                notes.append('设备或原生 1080p 全幅几何未确认；仅供 PC 复核或手动转换，不可直接按设备身份绑定。')
            result = ScanResult(tuple(candidates), asset, bool(arrays[0].size), tuple(notes), identity)
            extra_warnings.append('所选数据集存在亮度截断或漂移，已按显著异常像素生成插值规则，请复核后再使用。')
        problems = tuple(f'{p.name}（灰度 {v.brightness:.0f}）：' + '、'.join(
            msg for msg, bad in [('截断', v.clipped), ('亮度漂移', v.drift)] if bad) + '。'
            for v, p in ranked if v.clipped or v.drift)
        return replace(result, warnings=result.warnings + tuple(extra_warnings) + problems), ordered_paths, tuple(v.brightness for v in levels)


def summarize_asset(asset: FlatfieldAsset) -> AssetSummary:
    """Summarize an NPZ asset and report whether it can compile into a 1080p UVCRGN1 board table."""
    validate_asset(asset)
    pixel_count = int(len(asset.x))
    region_count = int(np.unique(asset.region).size) if pixel_count else 0
    interpolate_count = int(np.count_nonzero(asset.interpolate)) if asset.interpolate is not None else 0
    affine_count = pixel_count - interpolate_count
    blocker = None
    if pixel_count == 0:
        blocker = '校正包中没有任何像素规则。'
    elif pixel_count > 65536:
        blocker = f'像素数（{pixel_count}）超过板端上限 65536。'
    elif (asset.width, asset.height) != (1920, 1080):
        blocker = f'当前尺寸为 {asset.width}×{asset.height}，板端仅支持 1920×1080。'
    elif asset.domain != 'decoded-full':
        blocker = f'当前亮度域为 {asset.domain}，板端转换仅支持 decoded-full。'
    return AssetSummary(
        width=asset.width,
        height=asset.height,
        domain=asset.domain,
        pixel_count=pixel_count,
        region_count=region_count,
        affine_count=affine_count,
        interpolate_count=interpolate_count,
        source_kind=asset.source_kind,
        source_identity=asset.source_identity,
        geometry_confirmed=asset.geometry_confirmed,
        board_compatible=(blocker is None),
        board_blocker=blocker,
    )


def validate_asset(a):
    if (type(a.width) is not int or type(a.height) is not int or min(a.width, a.height) < 1
            or a.width*a.height > _MAX_PIXELS or a.domain not in _DOMAINS
            or a.source_kind not in (None, 'usb', 'rtsp') or type(a.geometry_confirmed) is not bool):
        raise ValueError('软斑校正包元数据无效。')
    _identity(a.source_identity)
    for v, dtype in zip((a.x, a.y, a.gain, a.bias, a.region), ('int32', 'int32', 'float32', 'float32', 'int32')):
        if not isinstance(v, np.ndarray) or v.ndim != 1 or v.dtype != dtype or v.shape != a.x.shape:
            raise ValueError('稀疏坐标或校正系数的类型、尺寸无效。')
    if a.interpolate is not None:
        flags = a.interpolate
        if not isinstance(flags, np.ndarray) or flags.dtype != np.bool_ or flags.shape != a.x.shape:
            raise ValueError('插值标志的类型或尺寸无效。')
        if np.count_nonzero(flags) == a.width * a.height:
            raise ValueError('插值掩码没有可用的背景像素。')
    positions = a.y.astype(np.int64)*a.width + a.x
    if (len(a.x) > a.width*a.height or np.any((a.x < 0) | (a.x >= a.width) | (a.y < 0) | (a.y >= a.height))
            or np.unique(positions).size != len(a.x)
            or not np.all(np.isin(np.unique(a.region), positions[positions == a.region]))
            or not np.all(np.isfinite(a.gain) & np.isfinite(a.bias) & (a.gain >= .75) & (a.gain <= 1.8)
                          & (np.abs(a.bias) <= 64))):
        raise ValueError('无效的坐标或校正系数。')


def save_asset(path, asset):
    """Atomically save a PC-only asset; affine-only patches retain the V1 schema."""
    validate_asset(asset)
    metadata = {k: getattr(asset, k) for k in ('width','height','domain','source_kind','source_identity','geometry_confirmed')}
    arrays = {k: getattr(asset, k) for k in ('x', 'y', 'gain', 'bias', 'region')}
    metadata['version'] = 1
    if asset.interpolate is not None and asset.interpolate.any():
        metadata['version'] = 2
        arrays['interpolate'] = asset.interpolate
    buf = io.BytesIO()
    np.savez_compressed(buf, metadata=np.array(json.dumps(metadata, ensure_ascii=False)), **arrays)
    atomic_write(Path(path), buf.getvalue())


def _read_member(archive, key, dtype, max_entries):
    info = archive.getinfo(f'{key}.npy')
    if info.file_size > (8192 if key == 'metadata' else 4*max_entries+512):
        raise ValueError('校正包字段过大。')
    # The uncompressed ZIP size alone does not bound allocation: a truncated
    # NPY can claim a much larger shape. Check the header before calling NumPy.
    with archive.open(info) as stream:
        if np.lib.format.read_magic(stream) != (1, 0):
            raise ValueError('不支持的校正包字段版本。')
        shape, _, stored = np.lib.format.read_array_header_1_0(stream)
        if key == 'metadata':
            if shape != () or stored.kind != 'U':
                raise ValueError('校正包元数据无效。')
            count = 1
        else:
            if len(shape) != 1 or not 0 <= shape[0] <= max_entries or stored != dtype:
                raise ValueError('稀疏校正字段结构无效。')
            count = shape[0]
        if stream.tell() + count * stored.itemsize != info.file_size:
            raise ValueError('校正包字段长度无效。')
        stream.seek(0)
        return np.load(stream, allow_pickle=False)


def load_asset(path, *, max_entries=_MAX_PIXELS) -> FlatfieldAsset:
    if not 1 <= max_entries <= _MAX_PIXELS:
        raise ValueError('无效的校正包像素数量上限。')
    types = dict(x='int32', y='int32', gain='float32', bias='float32', region='int32')
    try:
        with zipfile.ZipFile(path) as z:
            meta = json.loads(_read_member(z, 'metadata', None, max_entries).item())
            version = meta.pop('version')
            if type(version) is not int or version not in (1, 2):
                raise ValueError('不支持的校正包版本。')
            if 'interpolate' in meta:
                raise ValueError('插值标志不能存储在元数据中。')
            if version == 2:
                types['interpolate'] = 'bool'
            expected = {'metadata.npy'} | {f'{k}.npy' for k in types}
            if len(z.infolist()) != len(expected) or set(z.namelist()) != expected:
                raise ValueError('校正包字段无效。')
            values = {k: _read_member(z, k, dtype, max_entries) for k, dtype in types.items()}
        asset = FlatfieldAsset(**meta, **values)
        validate_asset(asset)
        return asset
    except (KeyError, TypeError, AttributeError, zipfile.BadZipFile, EOFError, RuntimeError, zlib.error) as exc:
        raise ValueError('校正包结构无效。') from exc


def select_soft(asset, centers):
    """Keep exactly the approved patches; unknown centers are not silently accepted."""
    validate_asset(asset)
    ids = set()
    for x, y in centers:
        if (type(x) is not int or type(y) is not int or not 0 <= x < asset.width
                or not 0 <= y < asset.height):
            raise ValueError('软斑中心坐标无效。')
        ids.add(y * asset.width + x)
    if not ids.issubset(np.unique(asset.region)):
        raise ValueError('所选中心不是此校正包的软斑。')
    mask = np.isin(asset.region, list(ids))
    flags = None if asset.interpolate is None else asset.interpolate[mask]
    return replace(asset, interpolate=flags, **{k: getattr(asset, k)[mask] for k in ('x', 'y', 'gain', 'bias', 'region')})


def apply_asset(frame, asset, *, domain='decoded-full', source_identity=None):
    """Return a corrected copy; preserve chroma via a luma delta, not RGB gain."""
    validate_asset(asset)
    if domain != asset.domain or (source_identity is not None and source_identity != asset.source_identity):
        raise ValueError('校正包亮度域或设备不匹配。')
    gray = _gray(frame, domain)
    if gray.shape != (asset.height, asset.width):
        raise ValueError('校正包与独立帧的尺寸不匹配。')
    y, x = asset.y, asset.x
    before = gray[y, x].astype(np.float32)
    limits = _DOMAINS[domain]
    after = np.rint(np.clip(before*asset.gain + asset.bias, *limits))
    flags = asset.interpolate
    if flags is not None and flags.any():
        # Correct affine donors first. Mask all holes together, even across region
        # boundaries, so no defective measurement can seed the reconstruction.
        donors = gray.copy()
        donors[y, x] = after.astype(np.uint8)
        holes = (y[flags], x[flags])
        mask = np.zeros(gray.shape, np.uint8)
        mask[holes] = 1
        donors[holes] = 0
        after[flags] = cv2.inpaint(donors, mask, 3, cv2.INPAINT_NS)[holes].clip(*limits)
    output = frame.copy()
    if frame.ndim == 2:
        output[y, x] = after.astype(np.uint8)
    else:
        output[y, x] = np.clip(frame[y, x] + (after-before)[:, None], 0, 255).astype(np.uint8)
    return output
