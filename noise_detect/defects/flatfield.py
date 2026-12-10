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
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .storage import atomic_write

_DOMAINS = {'decoded-full': (0, 255), 'y-limited': (16, 235)}
_MAX_PIXELS = 4096 * 4096
_MIN_FRAMES, _MAX_FRAMES = 5, 64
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


def _summarize(frames, domain, shape, cancel):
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
    f, mad, low, high = (np.empty(shape, np.uint8) for _ in range(4))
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


def _masks(levels, cancel):
    """Hysteresis uses the union across levels, not an intersection of all three."""
    shape = levels[0].f.shape
    edge = np.zeros(shape, bool)
    core = edge.copy()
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
    return edge, core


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
    edge, core = _masks(levels, cancel)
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
        if area > min(16384, .12*w*h) or left < 2 or top < 2 or left+width > w-2 or top+height > h-2:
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
    return refined, seeds, uncertain


def _regions(levels, domain, quality_ok, cancel, *, include_points=False):
    edge, core, uncertain = _verified_masks(levels, cancel)
    h, w = edge.shape
    _, labels, stats, _ = cv2.connectedComponentsWithStats(edge.astype(np.uint8), connectivity=8)
    active = np.unique(labels[core]); active = active[active != 0]
    if len(active) > 4096:
        raise ValueError('异常区域过多，不是可用的均匀平场，请重拍。')
    candidates, chunks = [], []
    black, white = _DOMAINS[domain]
    for label in active:
        _check(cancel)
        left, top, width, height, area = map(int, stats[label])
        x0, y0 = max(0, left-6), max(0, top-6)
        bounds = np.s_[y0:min(h, top+height+6), x0:min(w, left+width+6)]
        mask = (labels[bounds] == label).astype(np.uint8)
        ys, xs = np.nonzero(mask)
        x, y = xs+x0, ys+y0
        f = np.asarray([v.f[y, x] for v in levels], np.float32)
        reason = ''
        if left < 2 or top < 2 or left+width > w-2 or top+height > h-2:
            reason = '邻近边界，缺少完整背景环。'
        elif area > min(16384, .12*w*h):
            reason = '异常区域过大，需人工复核均匀照明。'
        elif np.any(uncertain[y, x]):
            reason = '斑外背景不可靠，请复核。'
        ring = (cv2.dilate(mask, np.ones((11, 11), np.uint8)).astype(bool)
                & ~cv2.dilate(mask, np.ones((3, 3), np.uint8)).astype(bool) & ~edge[bounds])
        b = None if reason else _ring_background(levels, bounds, ring, xs, ys)
        if b is None:
            reason = reason or '背景环不可靠。'
            b = np.broadcast_to(np.array([v.brightness for v in levels])[:, None], f.shape)
        distance = cv2.distanceTransform(mask, cv2.DIST_L2, 3)[ys, xs]
        j = int(np.argmax(distance) if area > 4 else np.argmax(np.max(np.abs(b-f), axis=0)))
        kind, confidence = 'review', 0.
        if not quality_ok:
            reason = '帧集质量未通过，请重新采集。'
        if not reason:
            residual = f - b
            noise = np.array([v.mad[y[j], x[j]] for v in levels])
            snr = np.max(np.abs(residual[:, j]) / np.maximum(2., 1.4826 * noise))
            confidence = float(np.clip(1.-1./max(1., snr), 0., .99))
            if area <= 4 and max(width, height) <= 3:
                hard = None
                for mid in range(1, len(levels)-1):
                    ix = [0, mid, len(levels)-1]
                    hard = _hard_kind(f[ix, j], b[ix, j], [levels[k] for k in ix],
                                      int(x[j]), int(y[j]), black, white, area == 1)
                    if hard:
                        break
                if hard:
                    kind = hard
                    if include_points:
                        # Only the classified center, never the legacy 5x5 expansion.
                        chunks.append(([x[j]], [y[j]], [1.], [0.], [y[j]*w+x[j]], [True]))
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
                compact = max(width, height) <= 40 and area <= 800
                can_fill = compact and reliable_core and np.mean(np.any(usable, axis=0)) >= .8
                if (np.mean(ok) >= .85 and ok[j]) or can_fill:
                    fill = ~ok & can_fill
                    keep = ok | fill
                    kind = 'soft'  # existing sparse-PC selection/serialization path
                    reason = ('固定异常区域：局部背景补偿，无法可靠拟合的像素使用轮廓外插值。'
                              if np.any(fill) else '固定异常区域：按斑外背景拟合亮度响应，边缘渐变。')
                    weight = np.minimum(1., distance[keep] / 2.)
                    g = np.where(fill[keep], 1., 1.+(gain[keep]-1.)*weight)
                    d = np.where(fill[keep], 0., bias[keep]*weight)
                    owner = np.full(int(keep.sum()), int(y[j])*w+int(x[j]), dtype=np.int32)
                    chunks.append((x[keep], y[keep], g, d, owner, fill[keep]))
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
    if not separated:
        warnings.append('三档亮度未充分递增，请按低、中、高重拍。')
    quality_ok = not warnings
    _check(cancel)
    candidates, arrays = _regions(levels, domain, quality_ok, cancel, include_points=datasets)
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


def _read_images(paths, cancel):
    for path in paths:
        _check(cancel)
        frame = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
        if frame is None or frame.dtype != np.uint8 or not (frame.ndim == 2 or (frame.ndim == 3 and frame.shape[2] == 3)):
            raise ValueError(f'不是可用的 8-bit 采集帧：{path.name}')
        yield cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame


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


def scan_datasets(directories, *, geometry_confirmed=False, cancel=None):
    """Analyze every selected recording; sort by measured illumination, not its filename."""
    paths = [Path(p).resolve(strict=True) for p in directories]
    if not 3 <= len(paths) <= 12 or len(set(paths)) != len(paths):
        raise ValueError('请选择 3–12 个不同的数据集，至少覆盖三个明显不同的亮度。')
    captures = [_capture(p, 24, cancel) for p in paths]
    if len({(kind, identity, geometry) for _, kind, identity, geometry in captures}) != 1:
        raise ValueError('数据集的设备、来源或图像尺寸不一致，不能联合分析。')
    _, kind, identity, _ = captures[0]
    if type(geometry_confirmed) is not bool:
        raise ValueError('需要明确的几何确认状态。')
    ranked = []
    for path, (files, _, _, _) in zip(paths, captures):
        level = _summarize(_read_images(files, cancel), 'decoded-full', None, cancel)
        ranked.append((level, path))
    ranked.sort(key=lambda row: row[0].brightness)
    levels, ordered_paths = zip(*ranked)
    result = _analyze_levels(levels, 'decoded-full', kind, identity, geometry_confirmed, cancel, datasets=True)
    problems = tuple(f'{path}：' + '、'.join(msg for msg, bad in [('截断', level.clipped), ('亮度漂移', level.drift)] if bad)
                     for level, path in ranked if level.clipped or level.drift)
    return replace(result, warnings=result.warnings + problems), ordered_paths, tuple(level.brightness for level in levels)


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
