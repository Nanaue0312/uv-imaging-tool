"""Transport contract tests with mocked OS calls, not hardware acceptance."""
import ctypes
import importlib
import sys
from types import SimpleNamespace

import pytest

from noise_detect.dac.mode import (
    MODE_SELECTOR, MODE_SIZE, XU_GUID_BYTES, mode_units,
)


def xu_descriptor(unit=6, *, guid=XU_GUID_BYTES, controls=b'\x00\x10'):
    # bNumControls=1; selector 13 is bmControls bit 12, not bit 13.
    data = bytes([0, 0x24, 6, unit]) + guid + bytes([1, 1, 2, len(controls)]) + controls + b'\x00'
    return bytes([len(data)]) + data[1:]


def test_xu_descriptor_requires_guid_and_mode_bit():
    assert mode_units(xu_descriptor(unit=9)) == [9]
    assert mode_units(xu_descriptor(guid=bytes(16))) == []
    assert mode_units(xu_descriptor(controls=b'\x00\x08')) == []  # old 0x0c only
    assert mode_units(xu_descriptor(controls=b'\x00\x20')) == []  # off-by-one
    assert mode_units(xu_descriptor(controls=b'\x00')) == []
    assert mode_units(xu_descriptor()[:-1]) == []
    assert mode_units(xu_descriptor() + b'\x00') == []
    assert mode_units(xu_descriptor(6) + xu_descriptor(7)) == [6, 7]


@pytest.fixture
def linux(monkeypatch):
    # Permit pure transport tests on Windows; no real Linux ioctl is executed.
    if sys.platform == 'win32':
        monkeypatch.setitem(sys.modules, 'fcntl', SimpleNamespace(ioctl=None))
    return importlib.import_module('noise_detect.dac.native.backend_linux')


def test_linux_mode_uses_discovered_unit_new_selector_and_one_byte(linux, monkeypatch):
    seen = []
    def ioctl(fd, request, query):
        assert request == linux.UVCIOC_CTRL_QUERY
        seen.append((query.unit, query.selector, query.query, query.size, query.data[0]))
        if query.query == linux.UVC_GET_CUR:
            query.data[0] = 1
    monkeypatch.setattr(linux.fcntl, 'ioctl', ioctl)
    device = linux._LinuxDevice.__new__(linux._LinuxDevice)
    device.fd, device.unit = 123, 9
    assert device.get_mode() == 1
    device.set_mode(0)
    assert seen == [(9, MODE_SELECTOR, linux.UVC_GET_CUR, MODE_SIZE, 0),
                    (9, MODE_SELECTOR, linux.UVC_SET_CUR, MODE_SIZE, 0)]


def test_linux_sysfs_requires_unique_matching_mode_descriptor(linux, monkeypatch, tmp_path):
    from pathlib import Path
    root = tmp_path / 'video4linux'
    device = root / 'video2' / 'device'
    device.mkdir(parents=True)
    descriptors = device / 'descriptors'
    descriptors.write_bytes(xu_descriptor(unit=9))
    monkeypatch.setattr(linux, 'Path', lambda value: root if value == '/sys/class/video4linux' else Path(value))
    assert linux._mode_unit('/dev/video2') == 9
    descriptors.write_bytes(xu_descriptor(6) + xu_descriptor(7))
    with pytest.raises(OSError, match='唯一'):
        linux._mode_unit('/dev/video2')
    descriptors.write_bytes(xu_descriptor(controls=b'\x00\x08'))
    with pytest.raises(OSError):
        linux._mode_unit('/dev/video2')


def test_linux_discovery_does_not_fall_back_to_name_or_probe_by_writing(linux, monkeypatch):
    closed = []
    def fail():
        raise OSError('old firmware')
    old = SimpleNamespace(get_mode=fail, get_saturation=lambda: 120,
                          close=lambda: closed.append('old'))
    new = SimpleNamespace(get_mode=lambda: 0, get_saturation=lambda: 120,
                          close=lambda: closed.append('new'))
    monkeypatch.setattr(linux.glob, 'glob', lambda _: ['/dev/video0', '/dev/video2'])
    monkeypatch.setattr(linux, '_LinuxDevice', lambda path: old if path.endswith('0') else new)
    monkeypatch.setattr(linux, '_name', lambda _: 'UV CAM-test')
    assert linux.list_devices() == [('/dev/video2', 'UV CAM-test (/dev/video2)')]
    assert closed == ['old', 'new']


def test_macos_descriptor_and_native_control_route(monkeypatch):
    from noise_detect.dac.native import backend_macos as mac
    intf = SimpleNamespace(bInterfaceClass=14, bInterfaceSubClass=1, bInterfaceNumber=3,
                           extra_descriptors=bytes([4, 0x24, 5, 2]) + xu_descriptor(unit=9))
    dev = SimpleNamespace(get_active_configuration=lambda: [intf])
    assert mac._find_xu(dev) == (3, 9, 2)
    assert mac._find_xu(SimpleNamespace(get_active_configuration=lambda: [intf, intf])) is None
    intf.extra_descriptors = xu_descriptor(controls=b'\x00\x08')
    assert mac._find_xu(dev) is None
    device = mac._MacDevice.__new__(mac._MacDevice)
    device.unit = 9
    seen = []
    def control(unit, selector, size, data=None):
        seen.append((unit, selector, size, data))
        return b'\x01'
    monkeypatch.setattr(device, '_control', control)
    assert device.get_mode() == 1
    device.set_mode(0)
    assert seen == [(9, MODE_SELECTOR, MODE_SIZE, None), (9, MODE_SELECTOR, MODE_SIZE, b'\x00')]


@pytest.mark.skipif(sys.platform != 'win32', reason='Native Windows ctypes layouts')
def test_windows_ks_mode_uses_new_property_and_exact_payload(monkeypatch):
    from noise_detect.dac.native import backend_windows as win
    seen = []
    def ioctl(handle, request, prop_ptr, prop_size, buf, size, returned_ptr, _):
        prop = ctypes.cast(prop_ptr, ctypes.POINTER(win.KSP_NODE)).contents
        seen.append((prop.Id, prop.NodeId, prop.Flags, size, buf.raw))
        ctypes.cast(returned_ptr, ctypes.POINTER(win.wintypes.DWORD)).contents.value = 1
        if prop.Flags & win.KSPROPERTY_TYPE_GET:
            buf[0] = b'\x01'
        return 1
    monkeypatch.setattr(win.kernel32, 'DeviceIoControl', ioctl)
    device = win._WinDevice.__new__(win._WinDevice)
    device.handle, device.node_id = 123, 4
    assert device.get_mode() == 1
    device.set_mode(0)
    assert seen == [(MODE_SELECTOR, 4, win.KSPROPERTY_TYPE_GET | win.KSPROPERTY_TYPE_TOPOLOGY, 1, b'\x00'),
                    (MODE_SELECTOR, 4, win.KSPROPERTY_TYPE_SET | win.KSPROPERTY_TYPE_TOPOLOGY, 1, b'\x00')]


@pytest.mark.skipif(sys.platform != 'win32', reason='Native Windows ctypes bindings')
@pytest.mark.parametrize('length', [0, 2, 34])
def test_windows_rejects_wrong_reported_length(monkeypatch, length):
    from noise_detect.dac.native import backend_windows as win
    def ioctl(handle, request, prop_ptr, prop_size, buf, size, returned_ptr, _):
        ctypes.cast(returned_ptr, ctypes.POINTER(win.wintypes.DWORD)).contents.value = length
        return 1
    monkeypatch.setattr(win.kernel32, 'DeviceIoControl', ioctl)
    device = win._WinDevice.__new__(win._WinDevice)
    device.handle, device.node_id = 123, 4
    with pytest.raises(OSError, match='长度'):
        device.get_mode()


@pytest.mark.skipif(sys.platform != 'win32', reason='Native Windows ctypes bindings')
def test_windows_discovers_mode_node_not_legacy_curve(monkeypatch):
    from noise_detect.dac.native import backend_windows as win
    device = win._WinDevice.__new__(win._WinDevice)
    seen = []
    def ioctl(flags, node, data, *, selector, size):
        seen.append((selector, size))
        if node == 2:
            return b'\x00'
        return bytes(34)
    monkeypatch.setattr(device, '_ioctl', ioctl)
    assert device._find_node() == 2
    assert seen == [(MODE_SELECTOR, 1)] * 3
    monkeypatch.setattr(device, '_ioctl', lambda *args, **kwargs: bytes(34))
    with pytest.raises(OSError, match='升级固件'):
        device._find_node()
