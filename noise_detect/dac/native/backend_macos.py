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

from . import protocol
from . import macos_native

try:  # Bundled libusb binary (wheel ships one per platform).
    import libusb_package

    _BACKEND = libusb_package.get_libusb1_backend()
except ImportError:  # Fall back to a system libusb (e.g. Homebrew).
    _BACKEND = None

CS_INTERFACE = 0x24
VC_PROCESSING_UNIT = 0x05
VC_EXTENSION_UNIT = 0x06
PU_SATURATION_CONTROL = 0x07


def _find_xu(dev):
    """Return (vc_interface_number, xu_unit_id, pu_unit_id or None) or None."""
    try:
        cfg = dev.get_active_configuration()
    except usb.core.USBError:
        cfg = dev[0]
    for intf in cfg:
        if intf.bInterfaceClass != 0x0E or intf.bInterfaceSubClass != 0x01:
            continue
        extra = bytes(intf.extra_descriptors or b"")
        pos = 0
        xu = pu = None
        while pos + 2 < len(extra):
            length = extra[pos]
            if length < 3:
                break
            desc = extra[pos:pos + length]
            if desc[1] == CS_INTERFACE and desc[2] == VC_PROCESSING_UNIT and length >= 4:
                pu = desc[3]
            # bLength, CS_INTERFACE, VC_EXTENSION_UNIT, bUnitID, guidExtensionCode[16]
            if (desc[1] == CS_INTERFACE and desc[2] == VC_EXTENSION_UNIT and length >= 20
                    and desc[4:20] == protocol.XU_GUID_BYTES):
                xu = desc[3]
            pos += length
        if xu is not None:
            return intf.bInterfaceNumber, xu, pu
    return None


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

    def get_cur(self):
        return self._control(self.unit, protocol.XU_SELECTOR, protocol.WIRE_SIZE)

    def set_cur(self, data):
        self._control(self.unit, protocol.XU_SELECTOR, len(data), data)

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
    raise OSError("设备 %s 不存在或不支持 DAC 曲线" % device_id)


def list_devices():
    found = []
    errors = []
    for dev, (intf, unit, pu) in _iter():
        m = None
        try:
            m = _MacDevice(dev, intf, unit, pu)
            try:
                protocol.validate(protocol.decode(m.get_cur()))
            except (OSError, usb.core.USBError, protocol.CurveError):
                # GUID already matched by _iter; new firmware retains PU.
                m.get_saturation()
        except (usb.core.USBError, OSError) as exc:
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
