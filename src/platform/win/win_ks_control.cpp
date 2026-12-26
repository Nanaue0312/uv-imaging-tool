#include "platform/device_control.h"

#ifdef _WIN32

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <cfgmgr32.h>
#include <devioctl.h>
#include <initguid.h>
#include <ks.h>
#include <ksmedia.h>
#include <setupapi.h>

#include <algorithm>
#include <array>
#include <cctype>
#include <cstring>
#include <cwctype>
#include <sstream>

namespace uv::platform {

namespace {

// Explicitly define KS GUIDs inline so both MSVC and MinGW/Clang64 link cleanly
// without needing strmiids/ksguid import libraries.
const GUID kKsCategoryVideo = {
    0x6994AD05, 0x93EF, 0x11D0,
    {0xA3, 0xCC, 0x00, 0xA0, 0xC9, 0x22, 0x31, 0x96}
};

const GUID kPropSetIdVidCapVideoProcAmp = {
    0xC6E13360, 0x30AC, 0x11D0,
    {0xA1, 0x8C, 0x00, 0xA0, 0xC9, 0x11, 0x89, 0x56}
};

// dac-mode-v1 Extension Unit GUID: {41769EA2-04DE-E347-8B2B-F4341AFF003B}
const GUID kDacXuGuid = {
    0x41769EA2, 0x04DE, 0xE347,
    {0x8B, 0x2B, 0xF4, 0x34, 0x1A, 0xFF, 0x00, 0x3B}
};

constexpr ULONG kDacModeSelector = 0x0D;
constexpr ULONG kDacCalibrationMaxSelector = 0x0E;
constexpr int kMaxNodeProbe = 32;

struct PuKeyMapping {
    const char* key;
    ULONG ks_id;
};

constexpr PuKeyMapping kPuMappings[] = {
    {"brightness", KSPROPERTY_VIDEOPROCAMP_BRIGHTNESS},
    {"contrast", KSPROPERTY_VIDEOPROCAMP_CONTRAST},
    {"hue", KSPROPERTY_VIDEOPROCAMP_HUE},
    {"saturation", KSPROPERTY_VIDEOPROCAMP_SATURATION},
    {"sharpness", KSPROPERTY_VIDEOPROCAMP_SHARPNESS},
    {"gamma", KSPROPERTY_VIDEOPROCAMP_GAMMA},
    {"white_balance_temperature", KSPROPERTY_VIDEOPROCAMP_WHITEBALANCE},
    {"backlight_compensation", KSPROPERTY_VIDEOPROCAMP_BACKLIGHT_COMPENSATION},
    {"gain", KSPROPERTY_VIDEOPROCAMP_GAIN},
};

std::string wide_to_utf8(const std::wstring& w) {
    if (w.empty()) return {};
    const int needed = WideCharToMultiByte(CP_UTF8, 0, w.data(), static_cast<int>(w.size()),
                                           nullptr, 0, nullptr, nullptr);
    if (needed <= 0) return {};
    std::string out(static_cast<size_t>(needed), '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.data(), static_cast<int>(w.size()),
                        out.data(), needed, nullptr, nullptr);
    return out;
}

std::wstring utf8_to_wide(const std::string& s) {
    if (s.empty()) return {};
    const int needed = MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()),
                                           nullptr, 0);
    if (needed <= 0) return {};
    std::wstring out(static_cast<size_t>(needed), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()),
                        out.data(), needed);
    return out;
}

std::string win32_error_text(DWORD err) {
    char* msg = nullptr;
    const DWORD len = FormatMessageA(
        FORMAT_MESSAGE_ALLOCATE_BUFFER | FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS,
        nullptr, err, 0, reinterpret_cast<LPSTR>(&msg), 0, nullptr);
    std::string out;
    if (len > 0 && msg) {
        out.assign(msg, len);
        while (!out.empty() && (out.back() == '\r' || out.back() == '\n')) {
            out.pop_back();
        }
        LocalFree(msg);
    } else {
        out = "Win32 error " + std::to_string(err);
    }
    return out;
}

std::wstring devinst_id(DEVINST inst) {
    wchar_t buf[MAX_DEVICE_ID_LEN + 1] = {};
    if (CM_Get_Device_IDW(inst, buf, MAX_DEVICE_ID_LEN, 0) != CR_SUCCESS) {
        return {};
    }
    return std::wstring(buf);
}

void parse_vid_pid_serial(const std::vector<std::wstring>& pnp_ids,
                          uint16_t& vid_out,
                          uint16_t& pid_out,
                          std::string& serial_out) {
    vid_out = 0;
    pid_out = 0;
    serial_out.clear();

    auto extract_hex4 = [](const std::wstring& text, const wchar_t* tag) -> uint16_t {
        const size_t pos = text.find(tag);
        if (pos == std::wstring::npos || pos + wcslen(tag) + 4 > text.size()) {
            return 0;
        }
        try {
            return static_cast<uint16_t>(std::stoul(text.substr(pos + wcslen(tag), 4), nullptr, 16));
        } catch (...) {
            return 0;
        }
    };

    for (const auto& id : pnp_ids) {
        std::wstring upper = id;
        for (wchar_t& c : upper) c = static_cast<wchar_t>(std::towupper(c));
        if (vid_out == 0) vid_out = extract_hex4(upper, L"VID_");
        if (pid_out == 0) pid_out = extract_hex4(upper, L"PID_");
    }

    // Prefer parent USB\VID_xxxx&PID_yyyy\<serial> (without '&' in instance ID, which marks Windows-generated IDs)
    for (auto it = pnp_ids.rbegin(); it != pnp_ids.rend(); ++it) {
        const auto& id = *it;
        const size_t last_sep = id.rfind(L'\\');
        if (last_sep == std::wstring::npos || last_sep + 1 >= id.size()) {
            continue;
        }
        const std::wstring inst_part = id.substr(last_sep + 1);
        if (inst_part.find(L'&') == std::wstring::npos && !inst_part.empty()) {
            serial_out = wide_to_utf8(inst_part);
            return;
        }
    }
}

struct ScopedHandle {
    HANDLE h = INVALID_HANDLE_VALUE;
    explicit ScopedHandle(HANDLE handle) : h(handle) {}
    ~ScopedHandle() {
        if (h != INVALID_HANDLE_VALUE && h != nullptr) {
            CloseHandle(h);
        }
    }
    bool valid() const { return h != INVALID_HANDLE_VALUE && h != nullptr; }
};

HANDLE open_ks_device(const std::string& device_id, std::string* error_out) {
    const std::wstring target = utf8_to_wide(device_id);
    if (target.empty()) {
        if (error_out) *error_out = "设备路径为空";
        return INVALID_HANDLE_VALUE;
    }
    HANDLE h = CreateFileW(
        target.c_str(),
        GENERIC_READ | GENERIC_WRITE,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        nullptr,
        OPEN_EXISTING,
        0,
        nullptr);
    if (h == INVALID_HANDLE_VALUE) {
        if (error_out) *error_out = "无法打开 KS 设备：" + win32_error_text(GetLastError());
    }
    return h;
}

bool ks_procamp_get_filter(HANDLE h, ULONG prop_id, int32_t& value_out, DWORD* err_out = nullptr) {
    KSPROPERTY_VIDEOPROCAMP_S req{};
    req.Property.Set = kPropSetIdVidCapVideoProcAmp;
    req.Property.Id = prop_id;
    req.Property.Flags = KSPROPERTY_TYPE_GET;
    req.Flags = KSPROPERTY_VIDEOPROCAMP_FLAGS_MANUAL;
    KSPROPERTY_VIDEOPROCAMP_S resp{};
    resp.Property.Set = kPropSetIdVidCapVideoProcAmp;
    resp.Property.Id = prop_id;
    resp.Property.Flags = KSPROPERTY_TYPE_GET;
    DWORD returned = 0;
    if (DeviceIoControl(h, IOCTL_KS_PROPERTY, &req, sizeof(req),
                        &resp, sizeof(resp), &returned, nullptr)) {
        value_out = static_cast<int32_t>(resp.Value);
        return true;
    }
    if (err_out) *err_out = GetLastError();
    return false;
}

bool ks_procamp_get_node(HANDLE h, ULONG prop_id, ULONG node, int32_t& value_out, DWORD* err_out = nullptr) {
    KSPROPERTY_VIDEOPROCAMP_NODE_S req{};
    req.NodeProperty.Property.Set = kPropSetIdVidCapVideoProcAmp;
    req.NodeProperty.Property.Id = prop_id;
    req.NodeProperty.Property.Flags = KSPROPERTY_TYPE_GET | KSPROPERTY_TYPE_TOPOLOGY;
    req.NodeProperty.NodeId = node;
    req.Flags = KSPROPERTY_VIDEOPROCAMP_FLAGS_MANUAL;
    KSPROPERTY_VIDEOPROCAMP_NODE_S resp{};
    resp.NodeProperty.Property.Set = kPropSetIdVidCapVideoProcAmp;
    resp.NodeProperty.Property.Id = prop_id;
    resp.NodeProperty.Property.Flags = KSPROPERTY_TYPE_GET | KSPROPERTY_TYPE_TOPOLOGY;
    resp.NodeProperty.NodeId = node;
    DWORD returned = 0;
    if (DeviceIoControl(h, IOCTL_KS_PROPERTY, &req, sizeof(req),
                        &resp, sizeof(resp), &returned, nullptr)) {
        value_out = static_cast<int32_t>(resp.Value);
        return true;
    }
    if (err_out) *err_out = GetLastError();
    return false;
}

bool ks_procamp_set_filter(HANDLE h, ULONG prop_id, int32_t value, DWORD* err_out = nullptr) {
    KSPROPERTY_VIDEOPROCAMP_S req{};
    req.Property.Set = kPropSetIdVidCapVideoProcAmp;
    req.Property.Id = prop_id;
    req.Property.Flags = KSPROPERTY_TYPE_SET;
    req.Value = value;
    req.Flags = KSPROPERTY_VIDEOPROCAMP_FLAGS_MANUAL;
    DWORD returned = 0;
    if (DeviceIoControl(h, IOCTL_KS_PROPERTY, &req, sizeof(req),
                        &req, sizeof(req), &returned, nullptr)) {
        return true;
    }
    if (err_out) *err_out = GetLastError();
    return false;
}

bool ks_procamp_set_node(HANDLE h, ULONG prop_id, ULONG node, int32_t value, DWORD* err_out = nullptr) {
    KSPROPERTY_VIDEOPROCAMP_NODE_S req{};
    req.NodeProperty.Property.Set = kPropSetIdVidCapVideoProcAmp;
    req.NodeProperty.Property.Id = prop_id;
    req.NodeProperty.Property.Flags = KSPROPERTY_TYPE_SET | KSPROPERTY_TYPE_TOPOLOGY;
    req.NodeProperty.NodeId = node;
    req.Value = value;
    req.Flags = KSPROPERTY_VIDEOPROCAMP_FLAGS_MANUAL;
    DWORD returned = 0;
    if (DeviceIoControl(h, IOCTL_KS_PROPERTY, &req, sizeof(req),
                        &req, sizeof(req), &returned, nullptr)) {
        return true;
    }
    if (err_out) *err_out = GetLastError();
    return false;
}

bool ks_procamp_get_value(HANDLE h, ULONG prop_id, int32_t& value_out, std::string* error_out = nullptr) {
    DWORD filter_err = 0;
    if (ks_procamp_get_filter(h, prop_id, value_out, &filter_err)) {
        return true;
    }
    DWORD node_err = filter_err;
    for (ULONG node = 0; node < static_cast<ULONG>(kMaxNodeProbe); ++node) {
        if (ks_procamp_get_node(h, prop_id, node, value_out, &node_err)) {
            return true;
        }
    }
    if (error_out) {
        *error_out = "读取 PU 属性失败：" + win32_error_text(node_err);
    }
    return false;
}

bool ks_procamp_set_value(HANDLE h, ULONG prop_id, int32_t value, std::string* error_out) {
    DWORD filter_err = 0;
    if (ks_procamp_set_filter(h, prop_id, value, &filter_err)) {
        return true;
    }
    DWORD last_err = filter_err;
    for (ULONG node = 0; node < static_cast<ULONG>(kMaxNodeProbe); ++node) {
        if (ks_procamp_set_node(h, prop_id, node, value, &last_err)) {
            return true;
        }
    }
    if (error_out) *error_out = "写入 PU 属性失败：" + win32_error_text(last_err);
    return false;
}

bool ks_procamp_get_range(HANDLE h, ULONG prop_id, PuControlRange& range_out) {
    auto parse_description = [&](const std::vector<uint8_t>& buf, DWORD returned) -> bool {
        if (returned < sizeof(KSPROPERTY_DESCRIPTION)) {
            return false;
        }
        const auto* desc = reinterpret_cast<const KSPROPERTY_DESCRIPTION*>(buf.data());
        if (desc->MembersListCount == 0) {
            return false;
        }
        size_t offset = sizeof(KSPROPERTY_DESCRIPTION);
        for (ULONG i = 0; i < desc->MembersListCount; ++i) {
            if (offset + sizeof(KSPROPERTY_MEMBERSHEADER) > returned) {
                break;
            }
            const auto* hdr = reinterpret_cast<const KSPROPERTY_MEMBERSHEADER*>(buf.data() + offset);
            offset += sizeof(KSPROPERTY_MEMBERSHEADER);
            if (hdr->MembersFlags == KSPROPERTY_MEMBER_STEPPEDRANGES &&
                hdr->MembersCount >= 1 &&
                offset + sizeof(KSPROPERTY_STEPPING_LONG) <= returned) {
                const auto* step = reinterpret_cast<const KSPROPERTY_STEPPING_LONG*>(buf.data() + offset);
                if (step->Bounds.SignedMinimum <= step->Bounds.SignedMaximum &&
                    step->SteppingDelta > 0) {
                    range_out.minimum = static_cast<int32_t>(step->Bounds.SignedMinimum);
                    range_out.maximum = static_cast<int32_t>(step->Bounds.SignedMaximum);
                    range_out.step = static_cast<int32_t>(step->SteppingDelta);
                    range_out.supports_manual = true;
                    return true;
                }
            }
            offset += hdr->MembersSize;
        }
        return false;
    };

    // Query KSPROPERTY_TYPE_BASICSUPPORT at filter level, then node level
    std::vector<uint8_t> out_buf(512);
    {
        KSPROPERTY req{};
        req.Set = kPropSetIdVidCapVideoProcAmp;
        req.Id = prop_id;
        req.Flags = KSPROPERTY_TYPE_BASICSUPPORT;
        DWORD returned = 0;
        if (DeviceIoControl(h, IOCTL_KS_PROPERTY, &req, sizeof(req),
                            out_buf.data(), static_cast<DWORD>(out_buf.size()),
                            &returned, nullptr)) {
            if (parse_description(out_buf, returned)) {
                return true;
            }
        }
    }
    for (ULONG node = 0; node < static_cast<ULONG>(kMaxNodeProbe); ++node) {
        KSP_NODE req{};
        req.Property.Set = kPropSetIdVidCapVideoProcAmp;
        req.Property.Id = prop_id;
        req.Property.Flags = KSPROPERTY_TYPE_BASICSUPPORT | KSPROPERTY_TYPE_TOPOLOGY;
        req.NodeId = node;
        DWORD returned = 0;
        if (DeviceIoControl(h, IOCTL_KS_PROPERTY, &req, sizeof(req),
                            out_buf.data(), static_cast<DWORD>(out_buf.size()),
                            &returned, nullptr)) {
            if (parse_description(out_buf, returned)) {
                return true;
            }
        }
    }
    return false;
}

bool ks_dac_transfer(HANDLE h, ULONG flags, ULONG node_id, ULONG selector,
                     uint8_t* data, DWORD size,
                     DWORD* error_code_out = nullptr,
                     DWORD* returned_out = nullptr) {
    KSP_NODE req{};
    req.Property.Set = kDacXuGuid;
    req.Property.Id = selector;
    req.Property.Flags = flags | KSPROPERTY_TYPE_TOPOLOGY;
    req.NodeId = node_id;

    DWORD returned = 0;
    if (!DeviceIoControl(h, IOCTL_KS_PROPERTY, &req, sizeof(req), data, size,
                         &returned, nullptr)) {
        if (error_code_out) *error_code_out = GetLastError();
        if (returned_out) *returned_out = returned;
        return false;
    }
    if (error_code_out) *error_code_out = ERROR_SUCCESS;
    if (returned_out) *returned_out = returned;
    return flags != KSPROPERTY_TYPE_GET || returned == size;
}

bool ks_xu_ioctl(HANDLE h, ULONG flags, ULONG node_id, uint8_t& mode_byte) {
    uint8_t buf = mode_byte;
    if (!ks_dac_transfer(h, flags, node_id, kDacModeSelector, &buf, 1)) {
        return false;
    }
    if (flags == KSPROPERTY_TYPE_GET) {
        if (buf > 1) {
            return false;
        }
        mode_byte = buf;
    }
    return true;
}

std::optional<ULONG> find_dac_xu_node(HANDLE h) {
    for (ULONG node = 0; node < static_cast<ULONG>(kMaxNodeProbe); ++node) {
        uint8_t mode = 0;
        if (ks_xu_ioctl(h, KSPROPERTY_TYPE_GET, node, mode)) {
            return node;
        }
    }
    return std::nullopt;
}

}  // namespace

std::vector<UsbCameraDescriptor> enumerate_usb_cameras() {
    std::vector<UsbCameraDescriptor> result;
    const HDEVINFO hdev = SetupDiGetClassDevsW(
        &kKsCategoryVideo, nullptr, nullptr, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE);
    if (hdev == INVALID_HANDLE_VALUE) {
        return result;
    }

    for (DWORD idx = 0;; ++idx) {
        SP_DEVICE_INTERFACE_DATA ifd{};
        ifd.cbSize = sizeof(ifd);
        if (!SetupDiEnumDeviceInterfaces(hdev, nullptr, &kKsCategoryVideo, idx, &ifd)) {
            break;
        }
        DWORD required = 0;
        SetupDiGetDeviceInterfaceDetailW(hdev, &ifd, nullptr, 0, &required, nullptr);
        if (required == 0) {
            continue;
        }
        std::vector<uint8_t> detail_buf(required);
        auto* detail = reinterpret_cast<SP_DEVICE_INTERFACE_DETAIL_DATA_W*>(detail_buf.data());
        detail->cbSize = sizeof(SP_DEVICE_INTERFACE_DETAIL_DATA_W);

        SP_DEVINFO_DATA dinfo{};
        dinfo.cbSize = sizeof(dinfo);
        if (!SetupDiGetDeviceInterfaceDetailW(hdev, &ifd, detail, required, nullptr, &dinfo)) {
            continue;
        }

        UsbCameraDescriptor desc;
        desc.device_id = wide_to_utf8(detail->DevicePath);

        // Read friendly name / device description
        wchar_t name_buf[256] = {};
        DWORD prop_type = 0;
        if (SetupDiGetDeviceRegistryPropertyW(
                hdev, &dinfo, SPDRP_FRIENDLYNAME, &prop_type,
                reinterpret_cast<PBYTE>(name_buf), sizeof(name_buf), nullptr) ||
            SetupDiGetDeviceRegistryPropertyW(
                hdev, &dinfo, SPDRP_DEVICEDESC, &prop_type,
                reinterpret_cast<PBYTE>(name_buf), sizeof(name_buf), nullptr)) {
            desc.friendly_name = wide_to_utf8(name_buf);
        } else {
            desc.friendly_name = "USB 视频设备 " + std::to_string(idx);
        }

        // Walk devinst and its parent to recover hardware USB serial for composite cameras
        std::vector<std::wstring> pnp_ids;
        DEVINST cur = dinfo.DevInst;
        for (int depth = 0; depth < 2; ++depth) {
            auto id = devinst_id(cur);
            if (!id.empty()) {
                pnp_ids.push_back(std::move(id));
            }
            DEVINST parent = 0;
            if (CM_Get_Parent(&parent, cur, 0) != CR_SUCCESS) {
                break;
            }
            cur = parent;
        }
        parse_vid_pid_serial(pnp_ids, desc.vendor_id, desc.product_id, desc.serial_number);
        result.push_back(std::move(desc));
    }

    SetupDiDestroyDeviceInfoList(hdev);
    return result;
}

std::map<std::string, PuControlState> read_pu_controls_readonly(
    const std::string& device_id,
    std::string* error_out) {
    std::map<std::string, PuControlState> controls;
    ScopedHandle handle(open_ks_device(device_id, error_out));
    if (!handle.valid()) {
        return controls;
    }

    for (const auto& mapping : kPuMappings) {
        PuControlRange range;
        if (!ks_procamp_get_range(handle.h, mapping.ks_id, range)) {
            continue;
        }
        PuControlState state;
        state.range = range;
        int32_t current = 0;
        if (ks_procamp_get_value(handle.h, mapping.ks_id, current)) {
            state.current_value = current;
        }
        controls[mapping.key] = state;
    }
    return controls;
}

std::optional<int32_t> read_pu_control_value(const std::string& device_id,
                                             const std::string& control_key,
                                             std::string* error_out) {
    ULONG prop_id = UINT32_MAX;
    for (const auto& mapping : kPuMappings) {
        if (control_key == mapping.key) {
            prop_id = mapping.ks_id;
            break;
        }
    }
    if (prop_id == UINT32_MAX) {
        if (error_out) *error_out = "未知的 PU 控制项：" + control_key;
        return std::nullopt;
    }
    ScopedHandle handle(open_ks_device(device_id, error_out));
    if (!handle.valid()) {
        return std::nullopt;
    }
    int32_t val = 0;
    if (!ks_procamp_get_value(handle.h, prop_id, val, error_out)) {
        return std::nullopt;
    }
    return val;
}

bool write_pu_control(const std::string& device_id,
                      const std::string& control_key,
                      int32_t value,
                      std::string* error_out) {
    ULONG prop_id = UINT32_MAX;
    for (const auto& mapping : kPuMappings) {
        if (control_key == mapping.key) {
            prop_id = mapping.ks_id;
            break;
        }
    }
    if (prop_id == UINT32_MAX) {
        if (error_out) *error_out = "未知的 PU 控制项：" + control_key;
        return false;
    }
    ScopedHandle handle(open_ks_device(device_id, error_out));
    if (!handle.valid()) {
        return false;
    }
    return ks_procamp_set_value(handle.h, prop_id, value, error_out);
}

std::optional<uint8_t> read_dac_mode(const std::string& device_id,
                                     std::string* error_out) {
    ScopedHandle handle(open_ks_device(device_id, error_out));
    if (!handle.valid()) {
        return std::nullopt;
    }
    const auto node = find_dac_xu_node(handle.h);
    if (!node.has_value()) {
        if (error_out) *error_out = "未找到 DAC 标定模式接口；请升级固件";
        return std::nullopt;
    }
    uint8_t mode = 0;
    if (!ks_xu_ioctl(handle.h, KSPROPERTY_TYPE_GET, *node, mode)) {
        if (error_out) *error_out = "读取 DAC 标定模式失败";
        return std::nullopt;
    }
    return mode;
}

bool write_dac_mode(const std::string& device_id,
                    uint8_t mode,
                    std::string* error_out) {
    if (mode > 1) {
        if (error_out) *error_out = "DAC 模式值必须为 0 或 1";
        return false;
    }
    ScopedHandle handle(open_ks_device(device_id, error_out));
    if (!handle.valid()) {
        return false;
    }
    const auto node = find_dac_xu_node(handle.h);
    if (!node.has_value()) {
        if (error_out) *error_out = "未找到 DAC 标定模式接口；请升级固件";
        return false;
    }
    uint8_t val = mode;
    if (!ks_xu_ioctl(handle.h, KSPROPERTY_TYPE_SET, *node, val)) {
        if (error_out) *error_out = "写入 DAC 标定模式失败";
        return false;
    }
    return true;
}

namespace {

class WinKsDacHandle final : public NativeDacHandle {
public:
    WinKsDacHandle(std::string device_id, ULONG xu_node)
        : device_id_(std::move(device_id)), xu_node_(xu_node) {}

    std::optional<uint16_t> read_calibration_max(std::string* error_out) override {
        ScopedHandle handle(open_ks_device(device_id_, error_out));
        if (!handle.valid()) return std::nullopt;
        uint8_t data[2]{};
        DWORD win_err = ERROR_SUCCESS;
        DWORD returned = 0;
        if (!ks_dac_transfer(handle.h, KSPROPERTY_TYPE_GET, xu_node_,
                             kDacCalibrationMaxSelector, data, sizeof(data),
                             &win_err, &returned)) {
            if (error_out) {
                if (win_err != ERROR_SUCCESS) {
                    *error_out = "无法读取 XU 0x0E（" + win32_error_text(win_err) + "），请检查目标机固件。";
                } else {
                    *error_out = "XU 0x0E 返回长度无效（预期 2 字节，实际 " +
                                 std::to_string(returned) + " 字节），请检查目标机固件。";
                }
            }
            return std::nullopt;
        }
        return static_cast<uint16_t>(data[0] | (data[1] << 8));
    }

    std::optional<uint8_t> read_mode(std::string* error_out) override {
        ScopedHandle handle(open_ks_device(device_id_, error_out));
        if (!handle.valid()) return std::nullopt;
        uint8_t mode = 0;
        if (!ks_xu_ioctl(handle.h, KSPROPERTY_TYPE_GET, xu_node_, mode)) {
            if (error_out) *error_out = "读取 DAC 标定模式失败：" + win32_error_text(GetLastError());
            return std::nullopt;
        }
        return mode;
    }

    bool write_mode(uint8_t mode, std::string* error_out) override {
        if (mode > 1) {
            if (error_out) *error_out = "DAC 模式值必须为 0 或 1";
            return false;
        }
        ScopedHandle handle(open_ks_device(device_id_, error_out));
        if (!handle.valid()) return false;
        uint8_t val = mode;
        if (!ks_xu_ioctl(handle.h, KSPROPERTY_TYPE_SET, xu_node_, val)) {
            if (error_out) *error_out = "写入 DAC 标定模式失败：" + win32_error_text(GetLastError());
            return false;
        }
        return true;
    }

    std::optional<int32_t> read_saturation(std::string* error_out) override {
        ScopedHandle handle(open_ks_device(device_id_, error_out));
        if (!handle.valid()) return std::nullopt;
        int32_t val = 0;
        if (procamp_node_.has_value()) {
            DWORD err = 0;
            if (ks_procamp_get_node(handle.h, KSPROPERTY_VIDEOPROCAMP_SATURATION, *procamp_node_, val, &err)) {
                return val;
            }
            if (error_out) *error_out = "读取 Saturation 节点失败：" + win32_error_text(err);
            return std::nullopt;
        }
        DWORD filter_err = 0;
        if (ks_procamp_get_filter(handle.h, KSPROPERTY_VIDEOPROCAMP_SATURATION, val, &filter_err)) {
            return val;
        }
        DWORD node_err = filter_err;
        for (ULONG node = 0; node < static_cast<ULONG>(kMaxNodeProbe); ++node) {
            if (ks_procamp_get_node(handle.h, KSPROPERTY_VIDEOPROCAMP_SATURATION, node, val, &node_err)) {
                procamp_node_ = node;
                return val;
            }
        }
        if (error_out) {
            *error_out = "滤镜级请求失败：" + win32_error_text(filter_err) +
                         "；节点级请求失败：" + win32_error_text(node_err);
        }
        return std::nullopt;
    }

    bool write_saturation(int32_t value, std::string* error_out) override {
        ScopedHandle handle(open_ks_device(device_id_, error_out));
        if (!handle.valid()) return false;
        if (procamp_node_.has_value()) {
            DWORD err = 0;
            if (ks_procamp_set_node(handle.h, KSPROPERTY_VIDEOPROCAMP_SATURATION, *procamp_node_, value, &err)) {
                return true;
            }
            if (error_out) *error_out = "写入 Saturation 节点失败：" + win32_error_text(err);
            return false;
        }
        DWORD filter_err = 0;
        if (ks_procamp_set_filter(handle.h, KSPROPERTY_VIDEOPROCAMP_SATURATION, value, &filter_err)) {
            return true;
        }
        // Probe node ID using read-only GET (never probe by writing)
        int32_t dummy = 0;
        DWORD node_err = filter_err;
        for (ULONG node = 0; node < static_cast<ULONG>(kMaxNodeProbe); ++node) {
            if (ks_procamp_get_node(handle.h, KSPROPERTY_VIDEOPROCAMP_SATURATION, node, dummy, &node_err)) {
                procamp_node_ = node;
                if (ks_procamp_set_node(handle.h, KSPROPERTY_VIDEOPROCAMP_SATURATION, node, value, &node_err)) {
                    return true;
                }
                break;
            }
        }
        if (error_out) {
            *error_out = "写入 Saturation 失败（滤镜级：" + win32_error_text(filter_err) +
                         "；节点级：" + win32_error_text(node_err) + "）";
        }
        return false;
    }

private:
    std::string device_id_;
    ULONG xu_node_ = 0;
    std::optional<ULONG> procamp_node_;
};

}  // namespace

std::unique_ptr<NativeDacHandle> open_native_dac_handle(const std::string& device_id,
                                                        std::string* error_out) {
    ScopedHandle handle(open_ks_device(device_id, error_out));
    if (!handle.valid()) {
        return nullptr;
    }
    const auto node = find_dac_xu_node(handle.h);
    if (!node.has_value()) {
        if (error_out) *error_out = "未找到 DAC 标定模式接口；请升级固件";
        return nullptr;
    }
    return std::make_unique<WinKsDacHandle>(device_id, *node);
}

}  // namespace uv::platform

#endif  // _WIN32
