from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray


# Must stay in sync with uvc/frame_id_marker.h.
MARKER_ROWS = 10
MARKER_COLS = 16
MARKER_BYTES = 20
MARKER_MAGIC = (0xD3, 0x91)
MARKER_MAGIC_TAIL = (0x2C, 0x8D)
MARKER_LOW = 16
MARKER_HIGH = 64


@dataclass(frozen=True, slots=True)
class FrameMarker:
    camera_id: int
    stream_id: int
    frame_seq: int
    x: int
    y: int
    width: int
    height: int


def marker_region(width: int, height: int) -> tuple[int, int, int]:
    """Return the device marker's x/y origin and cell size for a frame."""
    if width < 640 or height < 360:
        raise ValueError("画面尺寸过小，不能包含帧标记。")
    cell = width // 320
    return 2 * cell, height - (MARKER_ROWS + 2) * cell, cell


def _crc16(payload: bytes | bytearray) -> int:
    crc = 0xFFFF
    for value in payload:
        crc ^= int(value) << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def _packet(camera_id: int, stream_id: int, frame_seq: int) -> bytes:
    if not 0 <= camera_id <= 0xFF:
        raise ValueError("camera_id 必须在 0 到 255 之间。")
    if not 1 <= stream_id <= 0xFFFFFFFFFFFFFFFF:
        raise ValueError("stream_id 必须在 1 到 0xffffffffffffffff 之间。")
    if not 1 <= frame_seq <= 0xFFFFFFFF:
        raise ValueError("frame_seq 必须在 1 到 0xffffffff 之间。")
    payload = bytearray(MARKER_BYTES)
    payload[0:2] = MARKER_MAGIC
    payload[2] = 1
    payload[3] = camera_id
    payload[4:12] = stream_id.to_bytes(8, "big")
    payload[12:16] = frame_seq.to_bytes(4, "big")
    crc = _crc16(payload[:16])
    payload[16:18] = crc.to_bytes(2, "big")
    payload[18:20] = MARKER_MAGIC_TAIL
    return bytes(payload)


def _as_gray(frame: NDArray[np.generic]) -> NDArray[np.float32]:
    array = np.asarray(frame)
    if array.ndim == 2:
        return array.astype(np.float32, copy=False)
    if array.ndim == 3 and array.shape[2] >= 3:
        # The marker is achromatic. Averaging avoids depending on BGR/RGB.
        return array[:, :, :3].astype(np.float32, copy=False).mean(axis=2)
    raise ValueError(f"不支持的帧形状：{array.shape}")


def decode_frame_marker(frame: NDArray[np.generic]) -> FrameMarker | None:
    """Decode a valid device marker, or None if identity is unavailable."""
    gray = _as_gray(frame)
    height, width = gray.shape
    if width < 640 or height < 360:
        return None
    x0, y0, cell = marker_region(width, height)
    marker_width = MARKER_COLS * cell
    marker_height = MARKER_ROWS * cell
    if x0 < 0 or y0 < 0 or x0 + marker_width > width or y0 + marker_height > height:
        return None

    # Read the central half of every module. This tolerates JPEG/H.264 edges
    # and the 1920->1280 resize while rejecting arbitrary bright corners.
    samples = np.empty((MARKER_ROWS, MARKER_COLS), dtype=np.float32)
    inset = max(1, cell // 4)
    for row in range(MARKER_ROWS):
        for col in range(MARKER_COLS):
            top = y0 + row * cell + inset
            bottom = y0 + (row + 1) * cell - inset
            left = x0 + col * cell + inset
            right = x0 + (col + 1) * cell - inset
            if top >= bottom or left >= right:
                return None
            samples[row, col] = float(gray[top:bottom, left:right].mean())

    low = float(samples.min())
    high = float(samples.max())
    if high - low < 35.0:
        return None
    threshold = (low + high) * 0.5
    payload = bytearray()
    for row in range(MARKER_ROWS):
        value = 0
        for col in range(MARKER_COLS):
            value = (value << 1) | int(samples[row, col] > threshold)
        payload.extend((value >> 8, value & 0xFF))

    if tuple(payload[:2]) != MARKER_MAGIC or payload[2] != 1 or tuple(payload[18:20]) != MARKER_MAGIC_TAIL:
        return None
    if int.from_bytes(payload[16:18], "big") != _crc16(payload[:16]):
        return None
    return FrameMarker(
        camera_id=payload[3],
        stream_id=int.from_bytes(payload[4:12], "big"),
        frame_seq=int.from_bytes(payload[12:16], "big"),
        x=x0,
        y=y0,
        width=marker_width,
        height=marker_height,
    )


def encode_frame_marker(
    frame: NDArray[np.generic],
    frame_seq: int,
    *,
    stream_id: int = 1,
    camera_id: int = 0,
) -> NDArray[np.generic]:
    """Draw a test marker using the device wire format."""
    array = np.asarray(frame).copy()
    gray = _as_gray(array)
    height, width = gray.shape
    x0, y0, cell = marker_region(width, height)
    payload = _packet(camera_id, stream_id, frame_seq)
    for row in range(MARKER_ROWS):
        for col in range(MARKER_COLS):
            bit = row * MARKER_COLS + col
            pixel = MARKER_HIGH if payload[bit // 8] & (1 << (7 - bit % 8)) else MARKER_LOW
            y_start = y0 + row * cell
            y_end = y_start + cell
            x_start = x0 + col * cell
            x_end = x_start + cell
            if array.ndim == 2:
                array[y_start:y_end, x_start:x_end] = pixel
            else:
                array[y_start:y_end, x_start:x_end, :3] = pixel
    return array
