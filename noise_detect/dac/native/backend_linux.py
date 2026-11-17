"""Linux backend: uvcvideo UVCIOC_CTRL_QUERY on /dev/videoN."""
import ctypes
import fcntl
import glob
import os
from pathlib import Path

from ..mode import MODE_SELECTOR, MODE_SIZE, decode_mode, encode_mode, mode_units

UVC_SET_CUR = 0x01
UVC_GET_CUR = 0x81


class uvc_xu_control_query(ctypes.Structure):
    _fields_ = [
        ("unit", ctypes.c_uint8),
        ("selector", ctypes.c_uint8),
        ("query", ctypes.c_uint8),
        ("size", ctypes.c_uint16),
        ("data", ctypes.POINTER(ctypes.c_uint8)),
    ]


class v4l2_control(ctypes.Structure):
    _fields_ = [("id", ctypes.c_uint32), ("value", ctypes.c_int32)]


def _iowr(t, nr, size):
    return (3 << 30) | (size << 16) | (ord(t) << 8) | nr


UVCIOC_CTRL_QUERY = _iowr("u", 0x21, ctypes.sizeof(uvc_xu_control_query))
VIDIOC_G_CTRL = _iowr("V", 27, ctypes.sizeof(v4l2_control))
VIDIOC_S_CTRL = _iowr("V", 28, ctypes.sizeof(v4l2_control))
V4L2_CID_SATURATION = 0x00980902


def _mode_unit(path):
    device = (Path("/sys/class/video4linux") / Path(path).name / "device").resolve()
    for parent in (device, *device.parents):
        descriptors = parent / "descriptors"
        if descriptors.exists():
            units = mode_units(descriptors.read_bytes())
            if len(units) == 1:
                return units[0]
            break
    raise OSError("缺少唯一 DAC 模式 XU 描述符；请检查固件")


class _LinuxDevice:
    def __init__(self, path):
        self.unit = _mode_unit(path)
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)

    def _query(self, query, payload, *, selector=MODE_SELECTOR, size=MODE_SIZE):
        buf = (ctypes.c_uint8 * size).from_buffer_copy(payload.ljust(size, b"\0"))
        q = uvc_xu_control_query(self.unit, selector, query, size,
                                 ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8)))
        fcntl.ioctl(self.fd, UVCIOC_CTRL_QUERY, q)
        return bytes(buf)

    def get_mode(self):
        return decode_mode(self._query(UVC_GET_CUR, b"", selector=MODE_SELECTOR, size=MODE_SIZE))

    def set_mode(self, value):
        self._query(UVC_SET_CUR, encode_mode(value), selector=MODE_SELECTOR, size=MODE_SIZE)

    def get_saturation(self):
        c = v4l2_control(V4L2_CID_SATURATION, 0)
        fcntl.ioctl(self.fd, VIDIOC_G_CTRL, c)
        return c.value

    def set_saturation(self, value):
        fcntl.ioctl(self.fd, VIDIOC_S_CTRL, v4l2_control(V4L2_CID_SATURATION, int(value)))

    def close(self):
        os.close(self.fd)


def open_device(device_id):
    return _LinuxDevice(device_id)


def _name(path):
    try:
        with open("/sys/class/video4linux/%s/name" % os.path.basename(path)) as f:
            return f.read().strip()
    except OSError:
        return ""


def list_devices():
    found = []
    def key(p):
        tail = p[len("/dev/video"):]
        return (0, int(tail)) if tail.isdigit() else (1, p)

    for path in sorted(glob.glob("/dev/video*"), key=key):
        try:
            dev = _LinuxDevice(path)
        except OSError:
            continue
        try:
            dev.get_mode()
            dev.get_saturation()
        except (OSError, ValueError):
            continue
        finally:
            dev.close()
        found.append((path, "%s (%s)" % (_name(path) or "UVC", path)))
    return found
