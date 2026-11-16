"""Read camera names in OpenCV CAP_DSHOW index order without opening streams.

Use DirectShow's System Device Enumerator, not Qt/SetupAPI enumeration order.
Only the Python standard library is needed; COM resources stay on this thread.
"""
from __future__ import annotations

import ctypes
import uuid

from noise_detect.camera.macos_uvc import ControlRange


# VideoProcAmpProperty values from strmif.h (not OpenCV property IDs).
_PU_PROPERTIES = {
    "brightness": 0, "contrast": 1, "hue": 2, "saturation": 3,
    "sharpness": 4, "gamma": 5, "white_balance_temperature": 7,
    "backlight_compensation": 8, "gain": 9,
}
_BASE_FILTER = "56a86895-0ad4-11ce-b03a-0020af0ba770"
_VIDEO_PROC_AMP = "c6e13360-30ac-11d0-a18c-00a0c9118956"


def read_pu_control_ranges(device_path: str | None) -> dict[str, ControlRange]:
    """Read IAMVideoProcAmp.GetRange from the selected device, without writes."""
    if not device_path:
        raise OSError("设备缺少唯一标识，无法读取 USB PU 范围。")

    def read(moniker, index, oleaut32):
        _, path = _read_device(moniker, index, oleaut32)
        if path is None or path.casefold() != device_path.casefold():
            return None
        return _read_pu_ranges(moniker)

    matches = [ranges for ranges in _enumerate_video_devices(read) if ranges is not None]
    if len(matches) != 1:
        raise OSError("无法通过设备标识唯一匹配 USB PU 范围，请刷新设备。")
    return matches[0]


def _read_pu_ranges(moniker) -> dict[str, ControlRange]:
    camera = ctypes.c_void_p()
    controls = ctypes.c_void_p()
    try:
        _check(_method(moniker, 8, _HRESULT, ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
            moniker, None, None, ctypes.byref(_GUID(_BASE_FILTER)), ctypes.byref(camera)))
        _check(_method(camera, 0, _HRESULT, ctypes.POINTER(_GUID),
                       ctypes.POINTER(ctypes.c_void_p))(
            camera, ctypes.byref(_GUID(_VIDEO_PROC_AMP)), ctypes.byref(controls)))
        ranges = {}
        get_range = _method(controls, 3, _HRESULT, ctypes.c_int32,
                            *([ctypes.POINTER(ctypes.c_int32)] * 5))
        for key, property_id in _PU_PROPERTIES.items():
            minimum, maximum, step, default, flags = [ctypes.c_int32() for _ in range(5)]
            result = get_range(controls, property_id, ctypes.byref(minimum),
                               ctypes.byref(maximum), ctypes.byref(step),
                               ctypes.byref(default), ctypes.byref(flags))
            # Skip unsupported/invalid/auto-only controls, not invented bounds.
            if result >= 0 and flags.value & 2 and minimum.value <= maximum.value and step.value > 0:
                ranges[key] = ControlRange(minimum.value, maximum.value, step.value)
        return ranges
    finally:
        _release(controls)
        _release(camera)


class _GUID(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]

    def __init__(self, value: str):
        super().__init__()
        self.data[:] = uuid.UUID(value).bytes_le


class _VariantValue(ctypes.Union):
    # VARIANT's largest member is two pointers (BRECORD), even though we only
    # read BSTR. This gives the correct size/alignment on both Win32 and Win64.
    _fields_ = [("bstr", ctypes.c_void_p), ("record", ctypes.c_void_p * 2),
                ("alignment", ctypes.c_int64)]


class _VARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_uint16), ("reserved", ctypes.c_uint16 * 3),
                ("value", _VariantValue)]


_HRESULT = ctypes.c_int32
_SYSTEM_DEVICE_ENUM = "62be5d10-60eb-11d0-bd3b-00a0c911ce86"
_CREATE_DEV_ENUM = "29840822-5b84-11d0-bd3b-00a0c911ce86"
_VIDEO_INPUT_CATEGORY = "860bb310-5d01-11d0-bd3b-00a0c911ce86"
_PROPERTY_BAG = "55272a00-42cb-11ce-8135-00aa004bb851"


def _method(pointer, slot, result, *arguments):
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *arguments)(table[slot])


def _release(pointer) -> None:
    if pointer:
        _method(pointer, 2, ctypes.c_uint32)(pointer)


def _check(result: int) -> None:
    if result < 0:
        raise OSError(f"DirectShow enumeration failed: HRESULT 0x{result & 0xffffffff:08x}")


def _read_property(bag, name: str, oleaut32) -> str | None:
    value = _VARIANT()
    try:
        result = _method(bag, 3, _HRESULT, ctypes.c_wchar_p,
                         ctypes.POINTER(_VARIANT), ctypes.c_void_p)(
                             bag, name, ctypes.byref(value), None)
        if result >= 0 and value.vt == 8 and value.value.bstr:  # VT_BSTR
            return ctypes.wstring_at(value.value.bstr).strip() or None
        return None
    finally:
        oleaut32.VariantClear(ctypes.byref(value))


def _read_device(moniker, index: int, oleaut32) -> tuple[str, str | None]:
    bag = ctypes.c_void_p()
    try:
        result = _method(moniker, 9, _HRESULT, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
                             moniker, None, None, ctypes.byref(_GUID(_PROPERTY_BAG)),
                             ctypes.byref(bag))
        if result >= 0 and bag:
            name = (_read_property(bag, "FriendlyName", oleaut32)
                    or _read_property(bag, "Description", oleaut32))
            return name or f"USB 视频设备 {index}", _read_property(bag, "DevicePath", oleaut32)
        # Keep the slot even if a driver cannot supply metadata, otherwise all
        # following names would shift to the wrong OpenCV index.
        return f"USB 视频设备 {index}", None
    finally:
        _release(bag)


def enumerate_video_devices() -> list[tuple[str, str | None]]:
    """Return (friendly name, device path) pairs in DirectShow index order.

    Raise OSError if COM enumeration fails, distinct from an empty inventory.
    Duplicate names and unreadable metadata slots are kept.
    """
    return _enumerate_video_devices(_read_device)


def _enumerate_video_devices(reader):
    """Visit monikers inside their owning COM apartment; never retain pointers."""
    oleaut32 = ctypes.WinDLL("oleaut32")
    oleaut32.VariantClear.argtypes = [ctypes.POINTER(_VARIANT)]
    oleaut32.VariantClear.restype = _HRESULT

    # WinDLL is intentional here: OleDLL raises on RPC_E_CHANGED_MODE before
    # we can handle an existing Qt STA apartment. Other calls use HRESULTs too.
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ole32.CoInitializeEx.restype = _HRESULT
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoCreateInstance.argtypes = [ctypes.POINTER(_GUID), ctypes.c_void_p,
                                      ctypes.c_uint32, ctypes.POINTER(_GUID),
                                      ctypes.POINTER(ctypes.c_void_p)]
    ole32.CoCreateInstance.restype = _HRESULT
    if hasattr(ole32, "CoFreeUnusedLibrariesEx"):
        ole32.CoFreeUnusedLibrariesEx.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        ole32.CoFreeUnusedLibrariesEx.restype = None
    initialized = ole32.CoInitializeEx(None, 0)
    if initialized != -2147417850:  # RPC_E_CHANGED_MODE: use the existing apartment.
        _check(initialized)
    system = ctypes.c_void_p()
    enumerator = ctypes.c_void_p()
    try:
        _check(ole32.CoCreateInstance(ctypes.byref(_GUID(_SYSTEM_DEVICE_ENUM)), None,
                                     1, ctypes.byref(_GUID(_CREATE_DEV_ENUM)),
                                     ctypes.byref(system)))
        result = _method(system, 3, _HRESULT, ctypes.POINTER(_GUID),
                         ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint32)(
                             system, ctypes.byref(_GUID(_VIDEO_INPUT_CATEGORY)),
                             ctypes.byref(enumerator), 0)
        _check(result)
        if result == 1:  # S_FALSE: no video input devices.
            return []
        devices = []
        while True:
            moniker = ctypes.c_void_p()
            try:
                result = _method(enumerator, 3, _HRESULT, ctypes.c_uint32,
                                 ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p)(
                                     enumerator, 1, ctypes.byref(moniker), None)
                _check(result)
                if result == 1:
                    break
                devices.append(reader(moniker, len(devices), oleaut32))
            finally:
                _release(moniker)
        return devices
    finally:
        _release(enumerator)
        _release(system)
        if hasattr(ole32, "CoFreeUnusedLibrariesEx"):
            ole32.CoFreeUnusedLibrariesEx(0, 0)
        if initialized >= 0:
            ole32.CoUninitialize()
