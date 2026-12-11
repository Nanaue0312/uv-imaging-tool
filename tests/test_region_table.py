"""Offline UVCRGN1 wire contract: parse independently of the production structs."""
from dataclasses import replace
import struct
import zlib

import numpy as np
import pytest

from noise_detect.defects.flatfield import FlatfieldAsset, load_asset, save_asset, select_soft
from noise_detect.defects.region_table import compile_region_table, export_region_bin, parse_region_table

CONFIRM = dict(source_identity='uvc-path-7', confirmed_serial='board-2',
               native_geometry_confirmed=True, board_y_domain='decoded-full')


def sample_asset(*, sparse=False):
    x = np.array([1919, 1, 0], np.int32)
    y = np.array([1079, 0, 0], np.int32)
    return FlatfieldAsset(1920, 1080, 'decoded-full', 'uvc-path-7', 'usb', True, x, y,
                          np.array([1.8, 1.25, .75], np.float32), np.array([64, -1.5, -64], np.float32),
                          np.array([1920*1080-1, 0, 0], np.int32),
                          np.array([False, True, False]) if sparse else None)


@pytest.mark.parametrize(('sparse', 'domain', 'flag'), [(False, 'decoded-full', 1), (True, 'y-limited', 2)])
def test_reviewed_npz_to_board_wire_format(tmp_path, sparse, domain, flag):
    path = tmp_path / 'reviewed.npz'
    save_asset(path, sample_asset(sparse=sparse))
    original = path.read_bytes()
    asset = load_asset(path)
    blob = compile_region_table(asset, {(0, 0): 0}, **(CONFIRM | dict(board_y_domain=domain)))
    assert path.read_bytes() == original
    magic, version, size, w, h, flags, n, m, crc = struct.unpack_from('<8sHHIIIIII', blob)
    assert (magic, version, size, w, h, flags, n, m) == (b'UVCRGN1\0', 1, 36, 1920, 1080, flag, 10, 7)
    assert blob[36:43] == b'board-2' and len(blob) == 43 + 12*n
    assert zlib.crc32(blob[:32] + b'\0'*4 + blob[36:]) == crc
    rows = list(struct.iter_unpack('<IhhB3s', blob[43:]))
    indices = [r[0] for r in rows]
    assert indices == [0, 1, 2, 1920, 1921, 1922, 3840, 3841, 3842, 2073599]
    assert all(r[-1] == b'\0\0\0' for r in rows)
    assert rows[0][1:4] == (3072, -4096, 0)  # Region overrides hard center.
    assert rows[1][1:4] == ((4096, 0, 1) if sparse else (5120, -96, 0))
    assert all(r[1:4] == (4096, 0, 1) for r in rows[2:-1])
    assert rows[-1][1:4] == (7372, 4096, 0)


def test_only_selected_regions_and_whole_interior_hard_footprint():
    asset = select_soft(sample_asset(), [(0, 0)])
    for marks, count in (({}, 2), ({(20, 20): 1}, 27)):
        blob = compile_region_table(asset, marks, **CONFIRM)
        rows = list(struct.iter_unpack('<IhhB3x', blob[43:]))
        assert len(rows) == count and rows[:2] == [(0, 3072, -4096, 0), (1, 5120, -96, 0)]
        if marks:
            assert {r[0] for r in rows[2:]} == {y*1920+x for y in range(18, 23) for x in range(18, 23)}


@pytest.mark.parametrize('change', [dict(source_identity=None), dict(source_identity='different'),
                                    dict(confirmed_serial=''), dict(confirmed_serial='x'*257),
                                    dict(confirmed_serial='serial\n'), dict(confirmed_serial='不匹配'),
                                    dict(board_y_domain=None), dict(board_y_domain='auto'),
                                    dict(native_geometry_confirmed=False)])
def test_conversion_requires_explicit_confirmations(change):
    with pytest.raises(ValueError):
        compile_region_table(sample_asset(), {}, **(CONFIRM | change))


@pytest.mark.parametrize('change', [dict(source_kind='rtsp'), dict(source_identity=None),
                                    dict(geometry_confirmed=False), dict(width=1921), dict(domain='y-limited'),
                                    dict(gain=np.array([1, 2, 1], np.float32)),
                                    dict(x=np.array([1919,0,0], np.int32)), dict(bias=np.array([0,0,np.nan], np.float32))])
def test_bad_asset_rejected(change):
    with pytest.raises(ValueError):
        compile_region_table(replace(sample_asset(), **change), {}, **CONFIRM)


@pytest.mark.parametrize(('count', 'serial'), [(1, 'X'), (65536, 'S'*256)])
def test_count_and_serial_inclusive_boundaries(count, serial):
    indexes = np.arange(count, dtype=np.int32)
    asset = replace(sample_asset(), x=indexes%1920, y=indexes//1920, gain=np.ones(count, np.float32),
                    bias=np.zeros(count, np.float32), region=np.zeros(count, np.int32))
    blob = compile_region_table(asset, {}, **(CONFIRM | dict(confirmed_serial=serial)))
    assert struct.unpack_from('<II', blob, 24) == (count, len(serial))
    assert blob[36:36+len(serial)] == serial.encode('ascii')
    assert len(blob) == 36 + len(serial) + count*12


def test_unloadable_interpolation_plan_rejected_after_hard_mark_merge():
    # A 17x17 block at the top-left covers every possible donor for the corner.
    with pytest.raises(ValueError, match='背景'):
        compile_region_table(sample_asset(sparse=True), {(x,y): 1 for x in range(2,19,4)
                                                         for y in range(2,19,4)}, **CONFIRM)


def test_empty_region_or_overflow_after_merging_hard_footprints():
    with pytest.raises(ValueError):
        compile_region_table(select_soft(sample_asset(), []), {(1, 1): 1}, **CONFIRM)
    with pytest.raises(ValueError, match='65536'):
        compile_region_table(sample_asset(), {(x,y): 1 for x in range(2,1918,5) for y in range(2,47,5)}, **CONFIRM)


def test_relaxed_conversion_and_bin_export_roundtrip(tmp_path):
    arbitrary = replace(sample_asset(sparse=True), source_kind=None, source_identity=None, geometry_confirmed=False)
    dest = tmp_path / 'regions_1920x1080.bin'
    blob, info = export_region_bin(arbitrary, dest, target_serial='cam-42', board_y_domain='y-limited')
    assert dest.read_bytes() == blob
    parsed = parse_region_table(blob)
    assert parsed == info
    assert parsed.serial == 'cam-42'
    assert parsed.board_y_domain == 'y-limited'
    assert parsed.entry_count == 3 and parsed.affine_count == 2 and parsed.interpolate_count == 1
    corrupted = bytearray(blob)
    corrupted[-1] ^= 0xFF
    with pytest.raises(ValueError, match='CRC32'):
        parse_region_table(bytes(corrupted))
