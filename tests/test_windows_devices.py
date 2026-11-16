"""DirectShow metadata enumeration: no camera or Windows installation required."""
import ctypes
from unittest.mock import Mock

import pytest

from noise_detect.camera import windows_devices as devices


def _set_pointer(output, value):
    ctypes.cast(output, ctypes.POINTER(ctypes.c_void_p))[0] = value


def _fake_com(monkeypatch, *, initialized=0, create_result=0, enum_result=0,
              next_results=(0, 0, 1)):
    ole32 = Mock()
    ole32.CoInitializeEx.return_value = initialized

    def create(_clsid, _outer, _context, _iid, output):
        _set_pointer(output, 10 if create_result >= 0 else None)
        return create_result

    ole32.CoCreateInstance.side_effect = create
    monkeypatch.setattr(ctypes, 'WinDLL', lambda name: ole32 if name == 'ole32' else Mock(),
                        raising=False)
    results = iter(enumerate(next_results))

    def create_enum(_self, _category, output, _flags):
        _set_pointer(output, 20 if enum_result == 0 else None)
        return enum_result

    def next_moniker(_self, _count, output, _fetched):
        index, result = next(results)
        _set_pointer(output, 30 + index if result == 0 else None)
        return result

    def method(pointer, slot, *_signature):
        if pointer.value == 10 and slot == 3:
            return create_enum
        if pointer.value == 20 and slot == 3:
            return next_moniker
        raise AssertionError((pointer, slot))

    release = Mock()
    monkeypatch.setattr(devices, '_method', method)
    monkeypatch.setattr(devices, '_release', lambda pointer: release(pointer.value) if pointer else None)
    read = Mock(side_effect=lambda _moniker, index, _oleaut:
                ('Same camera', f'path-{index}'))
    monkeypatch.setattr(devices, '_read_device', read)
    return ole32, release, read


def test_enumerator_preserves_duplicate_names_and_directshow_order(monkeypatch):
    ole32, release, read = _fake_com(monkeypatch)
    assert devices.enumerate_video_devices() == [
        ('Same camera', 'path-0'), ('Same camera', 'path-1')]
    assert [call.args[0] for call in release.call_args_list] == [30, 31, 20, 10]
    assert read.call_count == 2
    ole32.CoUninitialize.assert_called_once()


@pytest.mark.parametrize('initialized', [0, 1, -2147417850])
def test_com_apartment_ownership(monkeypatch, initialized):
    ole32, release, _ = _fake_com(monkeypatch, initialized=initialized, enum_result=1)
    assert devices.enumerate_video_devices() == []
    assert release.call_args.args == (10,)
    assert ole32.CoUninitialize.call_count == (1 if initialized >= 0 else 0)


@pytest.mark.parametrize('failure', ['create', 'next'])
def test_com_failure_releases_resources(monkeypatch, failure):
    ole32, release, _ = _fake_com(
        monkeypatch, create_result=-1 if failure == 'create' else 0,
        next_results=(-1,))
    with pytest.raises(OSError, match='HRESULT'):
        devices.enumerate_video_devices()
    assert [call.args[0] for call in release.call_args_list] == (
        [] if failure == 'create' else [20, 10])
    ole32.CoUninitialize.assert_called_once()


def test_unreadable_metadata_keeps_its_index(monkeypatch):
    monkeypatch.setattr(devices, '_method', lambda *_args: lambda *_call: -1)
    monkeypatch.setattr(devices, '_release', Mock())
    assert devices._read_device(ctypes.c_void_p(30), 4, Mock()) == ('USB 视频设备 4', None)


def test_property_bstr_is_copied_before_variant_clear(monkeypatch):
    buffer = ctypes.create_unicode_buffer('  UV CAM-7B6B7A49  ')
    oleaut = Mock()

    def read(_bag, _name, output, _error_log):
        value = ctypes.cast(output, ctypes.POINTER(devices._VARIANT)).contents
        value.vt = 8
        value.value.bstr = ctypes.addressof(buffer)
        return 0

    monkeypatch.setattr(devices, '_method', lambda *_args: read)
    assert devices._read_property(ctypes.c_void_p(40), 'FriendlyName', oleaut) == 'UV CAM-7B6B7A49'
    oleaut.VariantClear.assert_called_once()


def test_pu_query_matches_identity_not_name_or_order(monkeypatch):
    from noise_detect.camera.macos_uvc import ControlRange

    ole32, release, _ = _fake_com(monkeypatch)
    ranges = {"saturation": ControlRange(0, 4095, 1)}
    read = Mock(return_value=ranges)
    monkeypatch.setattr(devices, '_read_pu_ranges', read)
    assert devices.read_pu_control_ranges('PATH-1') == ranges
    assert read.call_args.args[0].value == 31
    assert read.call_count == 1
    ole32.CoUninitialize.assert_called_once()


@pytest.mark.parametrize('path', [None, 'missing'])
def test_pu_query_does_not_guess_device(monkeypatch, path):
    _fake_com(monkeypatch)
    read = Mock()
    monkeypatch.setattr(devices, '_read_pu_ranges', read)
    with pytest.raises(OSError):
        devices.read_pu_control_ranges(path)
    read.assert_not_called()


def test_pu_query_rejects_duplicate_identity(monkeypatch):
    _fake_com(monkeypatch)
    monkeypatch.setattr(devices, '_read_device', lambda *_: ('Same', 'duplicate'))
    monkeypatch.setattr(devices, '_read_pu_ranges', lambda *_: {})
    with pytest.raises(OSError, match='唯一'):
        devices.read_pu_control_ranges('duplicate')


@pytest.mark.parametrize('query_failure', [False, True])
def test_native_pu_getrange_reads_driver_values_and_releases(monkeypatch, query_failure):
    from noise_detect.camera.macos_uvc import ControlRange

    calls = []
    release = Mock()
    monkeypatch.setattr(devices, '_release', lambda pointer: release(pointer.value) if pointer else None)

    def bind(_self, _context, _left, _iid, output):
        _set_pointer(output, 40)
        return 0

    def query(_self, _iid, output):
        if query_failure:
            return -1
        _set_pointer(output, 50)
        return 0

    def get_range(_self, property_id, *outputs):
        calls.append(property_id)
        values = {0: (-128, 127, 1, 0, 2), 3: (0, 4095, 1, 100, 3),
                  4: (0, 10, 0, 0, 2), 5: (0, 10, 1, 0, 1)}.get(property_id)
        if values is None:
            return -1
        for output, value in zip(outputs, values):
            ctypes.cast(output, ctypes.POINTER(ctypes.c_int32))[0] = value
        return 0

    def method(pointer, slot, *_signature):
        return {(30, 8): bind, (40, 0): query, (50, 3): get_range}[(pointer.value, slot)]

    monkeypatch.setattr(devices, '_method', method)
    if query_failure:
        with pytest.raises(OSError):
            devices._read_pu_ranges(ctypes.c_void_p(30))
    else:
        assert devices._read_pu_ranges(ctypes.c_void_p(30)) == {
            'brightness': ControlRange(-128, 127, 1), 'saturation': ControlRange(0, 4095, 1),
        }
        assert calls == list(devices._PU_PROPERTIES.values())
    assert [call.args[0] for call in release.call_args_list] == ([40] if query_failure else [50, 40])


def test_variant_layout_matches_windows_abi():
    assert ctypes.sizeof(devices._GUID) == 16
    assert ctypes.sizeof(devices._VARIANT) == (24 if ctypes.sizeof(ctypes.c_void_p) == 8 else 16)


def test_enumerator_frees_unused_com_libraries_in_existing_apartment(monkeypatch):
    ole32, _, _ = _fake_com(monkeypatch, initialized=-2147417850)
    assert len(devices.enumerate_video_devices()) == 2
    ole32.CoFreeUnusedLibrariesEx.assert_called_once_with(0, 0)
    ole32.CoUninitialize.assert_not_called()
