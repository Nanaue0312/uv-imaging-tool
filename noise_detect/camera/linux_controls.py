"""Read V4L2 control metadata only; never probe ranges by writing values."""
from __future__ import annotations

import errno
import os
import struct

from noise_detect.camera.macos_uvc import ControlRange

# videodev2.h: struct v4l2_queryctrl and VIDIOC_QUERYCTRL.
_QUERY = struct.Struct("=II32siiiiI2I")
_QUERY_CONTROL = 0xC0445624
_CONTROL_IDS = {
    "brightness": 0x00980900, "contrast": 0x00980901,
    "saturation": 0x00980902, "hue": 0x00980903,
    "gamma": 0x00980910, "gain": 0x00980913,
    "white_balance_temperature": 0x0098091A,
    "sharpness": 0x0098091B, "backlight_compensation": 0x0098091C,
}


def read_pu_control_ranges(device_path: str | None) -> dict[str, ControlRange]:
    import fcntl

    if not device_path:
        raise OSError("设备缺少唯一标识，无法读取 USB PU 范围。")
    descriptor = os.open(device_path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        ranges = {}
        for key, control_id in _CONTROL_IDS.items():
            query = bytearray(_QUERY.pack(control_id, 0, b"", 0, 0, 0, 0, 0, 0, 0))
            try:
                fcntl.ioctl(descriptor, _QUERY_CONTROL, query, True)
            except OSError as error:
                if error.errno == errno.EINVAL:  # Unsupported control.
                    continue
                raise
            _, kind, _, minimum, maximum, step, _, flags, _, _ = _QUERY.unpack(query)
            if kind == 1 and not flags & (1 | 4 | 8 | 16 | 64) and minimum <= maximum and step > 0:
                ranges[key] = ControlRange(minimum, maximum, step)
        return ranges
    finally:
        os.close(descriptor)
