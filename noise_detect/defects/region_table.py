"""Compile a reviewed PC fit into the board's serial-bound UVCRGN1 table (no I/O)."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
import re
import struct
import zlib

from .document import HEIGHT, WIDTH, Point, validate_marks
from .flatfield import FlatfieldAsset, validate_asset
from .storage import atomic_write

HEADER = struct.Struct('<8sHHIIIIII')
ENTRY = struct.Struct('<IhhB3x')
MAX_ENTRIES = 65536
BOARD_DOMAINS = {'decoded-full': 1, 'y-limited': 2}
_DOMAIN_BY_FLAG = {flag: name for name, flag in BOARD_DOMAINS.items()}
_SERIAL_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,255}')


@dataclass(frozen=True)
class RegionTableInfo:
    version: int
    width: int
    height: int
    board_y_domain: str
    entry_count: int
    affine_count: int
    interpolate_count: int
    serial: str
    crc32: int


def validate_region_source(asset: FlatfieldAsset, source_identity: str | None, *, strict_source: bool = True) -> None:
    validate_asset(asset)
    if not 1 <= len(asset.x) <= MAX_ENTRIES:
        raise ValueError('区域包必须包含 1..65536 个已审阅像素。')
    if (asset.width, asset.height) != (WIDTH, HEIGHT):
        raise ValueError('区域包分辨率必须为 1920×1080。')
    if strict_source:
        if not asset.geometry_confirmed:
            raise ValueError('区域包必须来自已确认的原生 1920×1080 全幅几何。')
        if asset.source_kind != 'usb' or not source_identity or asset.source_identity != source_identity:
            raise ValueError('区域包必须来自与当前来源标识完全一致的 USB 相机。')
    if asset.domain != 'decoded-full':
        raise ValueError('板端转换仅接受 decoded-full 拟合系数；板端实际 Y 域须另行确认或选择。')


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


def find_missing_board_donor(asset: FlatfieldAsset) -> tuple[int, int] | None:
    """Return the first (x, y) interpolated pixel lacking a board donor within 16px, if any."""
    if asset.interpolate is None or not asset.interpolate.any() or (asset.width, asset.height) != (WIDTH, HEIGHT):
        return None
    xs = asset.x
    ys = asset.y
    indices = (ys.astype(int) * WIDTH + xs.astype(int)).tolist()
    entries = set(indices)
    for idx, flag in zip(indices, asset.interpolate.tolist()):
        if flag and not _has_board_donor(idx, entries):
            y, x = divmod(idx, WIDTH)
            return int(x), int(y)
    return None


def compile_region_table(asset: FlatfieldAsset, marks: Mapping[Point, int], *, source_identity: str | None,
                         confirmed_serial: str, native_geometry_confirmed: bool, board_y_domain: str,
                         strict_source: bool = True) -> bytes:
    """``asset`` is the selected subset, not the raw scan. Domain names are explicit;
    the firmware performs the limited-Y mapping using the original full-domain fit.
    """
    validate_region_source(asset, source_identity, strict_source=strict_source)
    if native_geometry_confirmed is not True or board_y_domain not in BOARD_DOMAINS:
        raise ValueError('必须明确确认板端原生几何及实际 Y 域。')
    if not isinstance(confirmed_serial, str) or not _SERIAL_RE.fullmatch(confirmed_serial):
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


def parse_region_table(blob: bytes) -> RegionTableInfo:
    """Validate and inspect a serialized UVCRGN1 binary region table."""
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise ValueError('区域表数据必须为字节串。')
    data = bytes(blob)
    if len(data) < HEADER.size:
        raise ValueError('区域表文件过小，不是有效的 UVCRGN1 二进制文件。')
    magic, version, header_size, width, height, flags, entry_count, serial_len, crc = HEADER.unpack_from(data, 0)
    if magic != b'UVCRGN1\0':
        raise ValueError('文件头魔数不是 UVCRGN1，无法识别该区域表。')
    if version != 1 or header_size != HEADER.size:
        raise ValueError(f'不支持的区域表版本或头长度：v{version} ({header_size} B)。')
    if (width, height) != (WIDTH, HEIGHT):
        raise ValueError(f'区域表分辨率为 {width}×{height}，仅支持 {WIDTH}×{HEIGHT}。')
    domain = _DOMAIN_BY_FLAG.get(flags)
    if domain is None:
        raise ValueError(f'区域表 Y 域标志无效：{flags}。')
    if not 1 <= entry_count <= MAX_ENTRIES:
        raise ValueError(f'区域表像素数量无效：{entry_count}（允许 1..{MAX_ENTRIES}）。')
    if not 1 <= serial_len <= 256:
        raise ValueError(f'区域表序列号长度无效：{serial_len}。')
    expected_len = HEADER.size + serial_len + entry_count * ENTRY.size
    if len(data) != expected_len:
        raise ValueError(f'区域表文件长度不匹配：实际 {len(data)} 字节，期望 {expected_len} 字节。')
    zeroed = bytearray(data)
    struct.pack_into('<I', zeroed, 32, 0)
    computed_crc = zlib.crc32(zeroed)
    if computed_crc != crc:
        raise ValueError(f'区域表 CRC32 校验失败（0x{crc:08x} != 0x{computed_crc:08x}）。')
    serial_bytes = data[HEADER.size:HEADER.size + serial_len]
    try:
        serial = serial_bytes.decode('ascii')
    except UnicodeDecodeError as exc:
        raise ValueError('区域表中的序列号不是有效的 ASCII 字符串。') from exc
    if not _SERIAL_RE.fullmatch(serial):
        raise ValueError('区域表中的设备序列号格式无效。')
    total_pixels = WIDTH * HEIGHT
    prev_index = -1
    interpolate_count = 0
    offset = HEADER.size + serial_len
    for _ in range(entry_count):
        index, _gain, _bias, mode = ENTRY.unpack_from(data, offset)
        offset += ENTRY.size
        if not prev_index < index < total_pixels:
            raise ValueError('区域表像素索引无序或越界。')
        if mode not in (0, 1):
            raise ValueError(f'区域表包含不支持的像素模式：{mode}。')
        if mode == 1:
            interpolate_count += 1
        prev_index = index
    return RegionTableInfo(
        version=version,
        width=width,
        height=height,
        board_y_domain=domain,
        entry_count=entry_count,
        affine_count=entry_count - interpolate_count,
        interpolate_count=interpolate_count,
        serial=serial,
        crc32=crc,
    )


def export_region_bin(asset: FlatfieldAsset, destination: Path, *, target_serial: str,
                      board_y_domain: str = 'decoded-full') -> tuple[bytes, RegionTableInfo]:
    """Compile an NPZ asset into a UVCRGN1 .bin file, write atomically, and verify."""
    blob = compile_region_table(
        asset,
        {},
        source_identity=asset.source_identity,
        confirmed_serial=target_serial,
        native_geometry_confirmed=True,
        board_y_domain=board_y_domain,
        strict_source=False,
    )
    info = parse_region_table(blob)
    destination = Path(destination)
    if destination.is_symlink():
        raise ValueError('目标路径不能是符号链接。')
    atomic_write(destination, blob)
    return blob, info
