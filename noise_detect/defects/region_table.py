"""Compile a reviewed PC fit into the board's serial-bound UVCRGN1 table (no I/O)."""
from __future__ import annotations

from collections.abc import Mapping
import re
import struct
import zlib

from .document import HEIGHT, WIDTH, Point, validate_marks
from .flatfield import FlatfieldAsset, validate_asset

HEADER = struct.Struct('<8sHHIIIIII')
ENTRY = struct.Struct('<IhhB3x')
MAX_ENTRIES = 65536
BOARD_DOMAINS = {'decoded-full': 1, 'y-limited': 2}


def validate_region_source(asset: FlatfieldAsset, source_identity: str) -> None:
    validate_asset(asset)
    if not 1 <= len(asset.x) <= MAX_ENTRIES:
        raise ValueError('区域包必须包含 1..65536 个已审阅像素。')
    if (asset.width, asset.height) != (WIDTH, HEIGHT) or not asset.geometry_confirmed:
        raise ValueError('区域包必须来自已确认的原生 1920×1080 全幅几何。')
    if asset.source_kind != 'usb' or not source_identity or asset.source_identity != source_identity:
        raise ValueError('区域包必须来自与当前来源标识完全一致的 USB 相机。')
    if asset.domain != 'decoded-full':
        raise ValueError('首版只接受 decoded-full 拟合系数；板端实际 Y 域须另行确认。')


def _has_board_donor(index, entries):
    # UVCRGN1 firmware searches eight rays up to 16 steps, excluding all table
    # entries (including affine pixels). Do not publish a plan it cannot load.
    y, x = divmod(index, WIDTH)
    for dx, dy in ((1,0), (-1,0), (0,1), (0,-1), (1,1), (1,-1), (-1,1), (-1,-1)):
        for step in range(1, 17):
            xx, yy = x + step*dx, y + step*dy
            if not (0 <= xx < WIDTH and 0 <= yy < HEIGHT):
                break
            if yy*WIDTH + xx not in entries:
                return True
    return False


def compile_region_table(asset: FlatfieldAsset, marks: Mapping[Point, int], *, source_identity: str,
                         confirmed_serial: str, native_geometry_confirmed: bool, board_y_domain: str) -> bytes:
    """``asset`` is the selected subset, not the raw scan. Domain names are explicit;
    the firmware performs the limited-Y mapping using the original full-domain fit.
    """
    validate_region_source(asset, source_identity)
    if native_geometry_confirmed is not True or board_y_domain not in BOARD_DOMAINS:
        raise ValueError('必须明确确认板端原生几何及实际 Y 域。')
    if not isinstance(confirmed_serial, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,255}', confirmed_serial):
        raise ValueError('需要明确选择的有效 ASCII ADB 序列号（最多 256 字节）。')
    serial = confirmed_serial.encode('ascii')
    entries = {}
    hole = (4096, 0, 1)
    for x, y in validate_marks(marks):
        for row in range(max(0, y-2), min(HEIGHT, y+3)):
            for col in range(max(0, x-2), min(WIDTH, x+3)):
                entries[row * WIDTH + col] = hole
        if len(entries) > MAX_ENTRIES:
            raise ValueError('合并表超过 65536 个像素。')
    for i, (x, y, gain, bias) in enumerate(zip(asset.x, asset.y, asset.gain, asset.bias)):
        # A region's explicit per-pixel policy overrides the legacy 5x5 footprint.
        # 1.8 rounds to 7373, which exceeds the on-wire upper bound.
        entry = (hole if asset.interpolate is not None and asset.interpolate[i] else
                 (min(7372, round(float(gain)*4096)), round(float(bias)*64), 0))
        entries[int(y) * WIDTH + int(x)] = entry
    if len(entries) > MAX_ENTRIES:
        raise ValueError('合并表超过 65536 个像素。')
    blob = bytearray(HEADER.pack(b'UVCRGN1\0', 1, HEADER.size, WIDTH, HEIGHT, BOARD_DOMAINS[board_y_domain],
                                 len(entries), len(serial), 0))
    blob.extend(serial)
    for index, entry in sorted(entries.items()):
        if entry[2] == 1 and not _has_board_donor(index, entries):
            raise ValueError(f'插值像素 ({index % WIDTH}, {index // WIDTH}) 周围没有板端可用的背景样本。')
        blob.extend(ENTRY.pack(index, *entry))
    struct.pack_into('<I', blob, 32, zlib.crc32(blob))
    return bytes(blob)
