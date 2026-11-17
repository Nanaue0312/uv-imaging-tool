"""macOS backend.

macOS exposes no XU API to applications, and the VideoControl interface is
exclusively owned by UVCAssistant, so libusb control transfers are refused
(even for root). pyusb/libusb is only used to enumerate devices and read the
configuration descriptor (VideoControl interface number, XU unit id matched
by GUID, PU unit id); the GET_CUR/SET_CUR requests themselves go through the
native IOUSBLib helper in macos_native, which needs no sudo and leaves the
video stream running.
"""
import usb.core
import usb.util

from ..mode import MODE_SELECTOR, MODE_SIZE, decode_mode, encode_mode, mode_units
from . import macos_native

try:  # Bundled libusb binary (wheel ships one per platform).
    import libusb_package

    _BACKEND = libusb_package.get_libusb1_backend()
except ImportError:  # Fall back to a system libusb (e.g. Homebrew).
    _BACKEND = None

CS_INTERFACE = 0x24
VC_PROCESSING_UNIT = 0x05
PU_SATURATION_CONTROL = 0x07


def _find_xu(dev):
    """Return (vc_interface_number, xu_unit_id, pu_unit_id or None) or None."""
    try:
        cfg = dev.get_active_configuration()
    except usb.core.USBError:
        cfg = dev[0]
    matches = []
    for intf in cfg:
        if intf.bInterfaceClass != 0x0E or intf.bInterfaceSubClass != 0x01:
            continue
        extra = bytes(intf.extra_descriptors or b"")
        candidates = mode_units(extra)
        if len(candidates) > 1:
            return None
        if not candidates:
            continue
        pos = 0
        xu, pu = candidates[0], None
        while pos + 2 < len(extra):
            length = extra[pos]
            if length < 3:
                break
            desc = extra[pos:pos + length]
            if desc[1] == CS_INTERFACE and desc[2] == VC_PROCESSING_UNIT and length >= 4:
                pu = desc[3]
            pos += length
        matches.append((intf.bInterfaceNumber, xu, pu))
    return matches[0] if len(matches) == 1 else None


class _MacDevice:
    def __init__(self, dev, intf, unit, pu=None):
        self.dev, self.intf, self.unit, self.pu = dev, intf, unit, pu
        self.vid, self.pid = dev.idVendor, dev.idProduct
        self.location = macos_native.location_id(dev.bus, dev.port_numbers)
        if self.location is None:
            raise OSError('无法确定唯一USB位置，拒绝使用VID/PID回退控制')

    def _control(self, unit, selector, length, data=None):
        return macos_native.control(self.vid, self.pid, self.intf, unit, selector, length, data,
                                    location=self.location)

    def get_mode(self):
        return decode_mode(self._control(self.unit, MODE_SELECTOR, MODE_SIZE))

    def set_mode(self, value):
        self._control(self.unit, MODE_SELECTOR, MODE_SIZE, encode_mode(value))

    def get_saturation(self):
        if self.pu is None:
            raise usb.core.USBError("设备没有处理单元")
        data = self._control(self.pu, PU_SATURATION_CONTROL, 2)
        return int.from_bytes(data[:2], "little")

    def set_saturation(self, v):
        if self.pu is None:
            raise usb.core.USBError("设备没有处理单元")
        self._control(self.pu, PU_SATURATION_CONTROL, 2, int(v).to_bytes(2, "little"))

    def close(self):
        usb.util.dispose_resources(self.dev)


def _device_id(dev):
    return "usb:%d:%s" % (dev.bus, ".".join(str(p) for p in (dev.port_numbers or [dev.address])))


def _iter():
    for dev in usb.core.find(find_all=True, backend=_BACKEND):
        try:
            xu = _find_xu(dev)
        except (usb.core.USBError, NotImplementedError, ValueError):
            continue
        if xu:
            yield dev, xu


def open_device(device_id):
    for dev, (intf, unit, pu) in _iter():
        if _device_id(dev) == device_id:
            return _MacDevice(dev, intf, unit, pu)
    raise OSError("设备 %s 不存在或不支持唯一 DAC 标定模式接口；请检查固件" % device_id)


def list_devices():
    found = []
    errors = []
    for dev, (intf, unit, pu) in _iter():
        m = None
        try:
            m = _MacDevice(dev, intf, unit, pu)
            m.get_mode()
            m.get_saturation()
        except (usb.core.USBError, OSError, ValueError) as exc:
            errors.append("%04x:%04x interface %d: %s" %
                          (dev.idVendor, dev.idProduct, intf, exc))
            continue
        finally:
            if m is not None:
                m.close()
        try:
            name = usb.util.get_string(dev, dev.iProduct) or "UVC"
        except (usb.core.USBError, ValueError):
            name = "UVC"
        found.append((_device_id(dev), "%s (%04x:%04x %s)" % (name, dev.idVendor, dev.idProduct,
                                                           _device_id(dev))))
    if not found and errors:
        raise OSError("无法读取 DAC 控制接口：" + "；".join(errors))
    return found
