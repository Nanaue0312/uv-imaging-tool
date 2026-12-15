"""Windows backend: IOCTL_KS_PROPERTY with KSP_NODE on the camera's KS filter.

This is what DirectShow's IKsControl::KsProperty does under the hood; calling
it through SetupAPI + DeviceIoControl avoids a COM dependency. The XU is
addressed by its GUID (property set) and control selector (property id); the
topology node id is found by probing.
"""
import ctypes
from ctypes import wintypes

from ..mode import XU_GUID_BYTES, MODE_SELECTOR, MODE_SIZE, decode_mode, encode_mode

setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
cfgmgr32 = ctypes.WinDLL("cfgmgr32", use_last_error=True)


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def from_usb_bytes(cls, b):
        # USB descriptors store the GUID in its little-endian in-memory layout.
        return cls.from_buffer_copy(bytes(b))

    @classmethod
    def from_string(cls, s):
        h = s.strip("{}").replace("-", "")
        g = cls(int(h[0:8], 16), int(h[8:12], 16), int(h[12:16], 16))
        for i in range(8):
            g.Data4[i] = int(h[16 + 2 * i:18 + 2 * i], 16)
        return g


class _KSIDENTIFIER_FIELDS(ctypes.Structure):
    _fields_ = [("Set", GUID), ("Id", wintypes.ULONG), ("Flags", wintypes.ULONG)]


class KSPROPERTY(ctypes.Union):
    # ks.h: KSIDENTIFIER (also typedef'd as KSPROPERTY) contains a LONGLONG
    # union member enforcing 8-byte alignment. Flattening the three fields
    # loses this alignment and the tail padding of enclosing structures.
    _anonymous_ = ("Identifier",)
    _fields_ = [("Identifier", _KSIDENTIFIER_FIELDS), ("Alignment", ctypes.c_int64)]


class KSP_NODE(ctypes.Structure):
    _anonymous_ = ("Property",)
    _fields_ = [("Property", KSPROPERTY),
                ("NodeId", wintypes.ULONG), ("Reserved", wintypes.ULONG)]


class KSPROPERTY_VIDEOPROCAMP_S(ctypes.Structure):
    _anonymous_ = ("Property",)
    _fields_ = [("Property", KSPROPERTY),
                ("Value", wintypes.LONG), ("PropFlags", wintypes.ULONG),
                ("Capabilities", wintypes.ULONG)]


class KSPROPERTY_VIDEOPROCAMP_NODE_S(ctypes.Structure):
    _anonymous_ = ("NodeProperty",)
    _fields_ = [("NodeProperty", KSP_NODE),
                ("Value", wintypes.LONG), ("PropFlags", wintypes.ULONG),
                ("Capabilities", wintypes.ULONG)]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("InterfaceClassGuid", GUID),
                ("Flags", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]


class SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("ClassGuid", GUID),
                ("DevInst", wintypes.DWORD), ("Reserved", ctypes.c_void_p)]


XU_GUID = GUID.from_usb_bytes(XU_GUID_BYTES)  # {41769EA2-04DE-E347-8B2B-F4341AFF003B}
KSCATEGORY_VIDEO = GUID.from_string("6994AD05-93EF-11D0-A3CC-00A0C9223196")
PROPSETID_VIDCAP_VIDEOPROCAMP = GUID.from_string("C6E13360-30AC-11D0-A18C-00A0C9118956")
KSPROPERTY_VIDEOPROCAMP_SATURATION = 3
KSPROPERTY_VIDEOPROCAMP_FLAGS_MANUAL = 0x2

IOCTL_KS_PROPERTY = 0x002F0003
KSPROPERTY_TYPE_GET = 0x00000001
KSPROPERTY_TYPE_SET = 0x00000002
KSPROPERTY_TYPE_TOPOLOGY = 0x10000000
MAX_NODE_PROBE = 32

DIGCF_PRESENT = 0x02
DIGCF_DEVICEINTERFACE = 0x10
SPDRP_FRIENDLYNAME = 0x0C
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x1
FILE_SHARE_WRITE = 0x2
OPEN_EXISTING = 3

kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
kernel32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                     ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                     ctypes.c_void_p]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
setupapi.SetupDiGetClassDevsW.restype = wintypes.HANDLE
setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
setupapi.SetupDiEnumDeviceInterfaces.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(GUID),
                                                 wintypes.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [wintypes.HANDLE, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
                                                      ctypes.c_void_p, wintypes.DWORD,
                                                      ctypes.POINTER(wintypes.DWORD),
                                                      ctypes.POINTER(SP_DEVINFO_DATA)]
setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [wintypes.HANDLE, ctypes.POINTER(SP_DEVINFO_DATA),
                                                       wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                                       ctypes.c_void_p, wintypes.DWORD,
                                                       ctypes.POINTER(wintypes.DWORD)]
setupapi.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]
cfgmgr32.CM_Get_Device_IDW.restype = wintypes.DWORD
cfgmgr32.CM_Get_Device_IDW.argtypes = [wintypes.DWORD, wintypes.LPWSTR, wintypes.ULONG, wintypes.ULONG]
cfgmgr32.CM_Get_Parent.restype = wintypes.DWORD
cfgmgr32.CM_Get_Parent.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, wintypes.ULONG]
CR_SUCCESS = 0
MAX_DEVICE_ID_LEN = 200


class _WinDevice:
    def __init__(self, path, node_id=None):
        self.handle = kernel32.CreateFileW(path, GENERIC_READ | GENERIC_WRITE,
                                           FILE_SHARE_READ | FILE_SHARE_WRITE, None,
                                           OPEN_EXISTING, 0, None)
        if self.handle in (None, INVALID_HANDLE_VALUE):
            raise ctypes.WinError(ctypes.get_last_error())
        self.node_id = node_id
        self._procamp_node_id = None
        if node_id is None:
            try:
                self.node_id = self._find_node()
            except (OSError, ValueError):
                self.close()
                raise

    def _ioctl(self, flags, node_id, data, *, selector=MODE_SELECTOR, size=MODE_SIZE):
        prop = KSP_NODE(Set=XU_GUID, Id=selector,
                       Flags=flags | KSPROPERTY_TYPE_TOPOLOGY, NodeId=node_id)
        buf = ctypes.create_string_buffer(bytes(data), size)
        returned = wintypes.DWORD(0)
        ok = kernel32.DeviceIoControl(self.handle, IOCTL_KS_PROPERTY, ctypes.byref(prop),
                                      ctypes.sizeof(prop), buf, size,
                                      ctypes.byref(returned), None)
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        if flags & KSPROPERTY_TYPE_GET:
            if returned.value != size:
                raise OSError("DAC 模式响应长度错误；请检查固件协议版本")
            return buf.raw
        return b""

    def _find_node(self):
        for node in range(MAX_NODE_PROBE):
            try:
                decode_mode(self._ioctl(KSPROPERTY_TYPE_GET, node, b"",
                                        selector=MODE_SELECTOR, size=MODE_SIZE))
                return node
            except (OSError, ValueError):
                continue
        raise OSError("未找到 DAC 标定模式接口；请升级固件")

    def get_mode(self):
        return decode_mode(self._ioctl(KSPROPERTY_TYPE_GET, self.node_id, b"",
                                      selector=MODE_SELECTOR, size=MODE_SIZE))

    def set_mode(self, value):
        self._ioctl(KSPROPERTY_TYPE_SET, self.node_id, encode_mode(value),
                    selector=MODE_SELECTOR, size=MODE_SIZE)

    def _procamp_filter(self, flags, value=0):
        """Access a filter-level VideoProcAmp property."""
        prop = KSPROPERTY_VIDEOPROCAMP_S(
            Set=PROPSETID_VIDCAP_VIDEOPROCAMP, Id=KSPROPERTY_VIDEOPROCAMP_SATURATION,
            Flags=flags, Value=int(value), PropFlags=KSPROPERTY_VIDEOPROCAMP_FLAGS_MANUAL)
        # Initialize the property-data header too, matching VideoProcAmp
        # KsProperty examples rather than relying on a zero-filled GET buffer.
        out = KSPROPERTY_VIDEOPROCAMP_S(
            Set=PROPSETID_VIDCAP_VIDEOPROCAMP, Id=KSPROPERTY_VIDEOPROCAMP_SATURATION,
            Flags=flags)
        returned = wintypes.DWORD(0)
        ok = kernel32.DeviceIoControl(
            self.handle, IOCTL_KS_PROPERTY, ctypes.byref(prop), ctypes.sizeof(prop),
            ctypes.byref(out if flags & KSPROPERTY_TYPE_GET else prop),
            ctypes.sizeof(out), ctypes.byref(returned), None)
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        return out.Value

    def _procamp_node(self, flags, node_id, value=0):
        """Access a node-level VideoProcAmp property.

        UVC cameras commonly expose Saturation on the processing-unit node,
        while some Windows drivers also accept the filter-level form. Linux
        uses the processing unit directly, so try the node form when the
        filter-level request is rejected by the Windows driver.
        """
        prop = KSPROPERTY_VIDEOPROCAMP_NODE_S(
            Set=PROPSETID_VIDCAP_VIDEOPROCAMP, Id=KSPROPERTY_VIDEOPROCAMP_SATURATION,
            Flags=flags | KSPROPERTY_TYPE_TOPOLOGY, NodeId=node_id, Value=int(value),
            PropFlags=KSPROPERTY_VIDEOPROCAMP_FLAGS_MANUAL)
        # Preserve the property header and node routing in the data buffer,
        # just as for the filter-level VideoProcAmp request.
        out = KSPROPERTY_VIDEOPROCAMP_NODE_S(
            Set=PROPSETID_VIDCAP_VIDEOPROCAMP, Id=KSPROPERTY_VIDEOPROCAMP_SATURATION,
            Flags=flags | KSPROPERTY_TYPE_TOPOLOGY, NodeId=node_id)
        returned = wintypes.DWORD(0)
        ok = kernel32.DeviceIoControl(
            self.handle, IOCTL_KS_PROPERTY, ctypes.byref(prop), ctypes.sizeof(prop),
            ctypes.byref(out if flags & KSPROPERTY_TYPE_GET else prop),
            ctypes.sizeof(out), ctypes.byref(returned), None)
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        return out.Value

    def _find_procamp_node(self):
        errors = []
        for node in range(MAX_NODE_PROBE):
            try:
                self._procamp_node(KSPROPERTY_TYPE_GET, node)
                return node
            except OSError as exc:
                errors.append("节点 %d: %s" % (node, exc))
        raise OSError("未找到 VideoProcAmp 节点；" + "；".join(errors[-3:]))

    def _procamp(self, flags, value=0):
        # Prefer the standard filter-level request. The UVC driver may expose
        # the same control only on its processing-unit topology node, however.
        if self._procamp_node_id is None:
            try:
                return self._procamp_filter(flags, value)
            except OSError as filter_error:
                try:
                    self._procamp_node_id = self._find_procamp_node()
                except OSError as node_error:
                    raise OSError("滤镜级请求失败：%s；节点级请求失败：%s"
                                  % (filter_error, node_error)) from node_error
        return self._procamp_node(flags, self._procamp_node_id, value)

    def get_saturation(self):
        return self._procamp(KSPROPERTY_TYPE_GET)

    def set_saturation(self, value):
        self._procamp(KSPROPERTY_TYPE_SET, value)

    def close(self):
        if self.handle not in (None, INVALID_HANDLE_VALUE):
            kernel32.CloseHandle(self.handle)
            self.handle = None


def _devinst_id(devinst):
    buf = ctypes.create_unicode_buffer(MAX_DEVICE_ID_LEN + 1)
    if cfgmgr32.CM_Get_Device_IDW(devinst, buf, len(buf), 0) != CR_SUCCESS:
        return None
    return buf.value


def _devinst_usb_instance_ids(devinst):
    """Return the PnP instance IDs for devinst and its immediate parent.

    Composite USB cameras expose child interfaces like
    ``USB\\VID_xxxx&PID_yyyy&MI_00\\7&...&0&0000`` whose instance component is
    Windows-generated, while the parent ``USB\\VID_xxxx&PID_yyyy\\<serial>``
    carries the hardware USB serial number.
    """
    ids = []
    current = wintypes.DWORD(devinst)
    for _ in range(2):
        instance_id = _devinst_id(current.value)
        if instance_id:
            ids.append(instance_id)
        parent = wintypes.DWORD(0)
        if cfgmgr32.CM_Get_Parent(ctypes.byref(parent), current.value, 0) != CR_SUCCESS:
            break
        current = parent
    return tuple(ids)


def _interfaces():
    hdev = setupapi.SetupDiGetClassDevsW(ctypes.byref(KSCATEGORY_VIDEO), None, None,
                                         DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
    if hdev == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        index = 0
        while True:
            ifd = SP_DEVICE_INTERFACE_DATA()
            ifd.cbSize = ctypes.sizeof(ifd)
            if not setupapi.SetupDiEnumDeviceInterfaces(hdev, None, ctypes.byref(KSCATEGORY_VIDEO),
                                                        index, ctypes.byref(ifd)):
                break
            index += 1
            need = wintypes.DWORD(0)
            setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(ifd), None, 0,
                                                      ctypes.byref(need), None)
            detail = ctypes.create_string_buffer(need.value)
            # SP_DEVICE_INTERFACE_DETAIL_DATA_W.cbSize: 8 on 64-bit, 6 on 32-bit.
            ctypes.c_uint32.from_buffer(detail).value = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            dinfo = SP_DEVINFO_DATA()
            dinfo.cbSize = ctypes.sizeof(dinfo)
            if not setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(ifd), detail, need,
                                                             None, ctypes.byref(dinfo)):
                continue
            path = ctypes.wstring_at(ctypes.addressof(detail) + 4)
            name_buf = ctypes.create_unicode_buffer(256)
            if not setupapi.SetupDiGetDeviceRegistryPropertyW(hdev, ctypes.byref(dinfo), SPDRP_FRIENDLYNAME,
                                                              None, name_buf, ctypes.sizeof(name_buf), None):
                name_buf.value = "UVC"
            yield path, name_buf.value, dinfo.DevInst
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)


def usb_instance_ids(device_id):
    """Look up the PnP instance IDs (device + parent) for a KS interface path."""
    target = device_id.split("#node=")[0].lower()
    for path, _name, devinst in _interfaces():
        if path.lower() == target:
            return _devinst_usb_instance_ids(devinst)
    return ()


def open_device(device_id):
    path, _, node = device_id.rpartition("#node=")
    if path and node.isdigit():
        return _WinDevice(path, int(node))
    return _WinDevice(device_id)


def list_devices():
    found = []
    for path, name, _devinst in _interfaces():
        try:
            dev = _WinDevice(path)
        except OSError:
            continue
        try:
            dev.get_saturation()
            found.append(("%s#node=%d" % (path, dev.node_id), name))
        except OSError:
            continue
        finally:
            dev.close()
    return found
