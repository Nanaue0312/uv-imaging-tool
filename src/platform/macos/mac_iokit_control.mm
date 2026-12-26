#import "platform/device_control.h"

#ifdef __APPLE__

#import <CoreFoundation/CoreFoundation.h>
#import <IOKit/IOCFPlugIn.h>
#import <IOKit/IOKitLib.h>
#import <IOKit/usb/IOUSBLib.h>

#include <algorithm>
#include <cctype>
#include <cstring>
#include <iomanip>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <sstream>

namespace uv::platform {

namespace {

// UVC Class-Specific Request Codes
constexpr uint8_t kUvcSetCur = 0x01;
constexpr uint8_t kUvcGetCur = 0x81;
constexpr uint8_t kUvcGetMin = 0x82;
constexpr uint8_t kUvcGetMax = 0x83;
constexpr uint8_t kUvcGetRes = 0x84;
constexpr uint8_t kUvcGetInfo = 0x86;
constexpr uint8_t kUvcGetDef = 0x87;

// UVC Descriptor Types / Subtypes
constexpr uint8_t kDescTypeInterface = 0x04;
constexpr uint8_t kDescTypeCsInterface = 0x24;
constexpr uint8_t kVcProcessingUnit = 0x05;
constexpr uint8_t kVcExtensionUnit = 0x06;
constexpr uint8_t kUsbClassVideo = 0x0E;
constexpr uint8_t kUsbSubClassVideoControl = 0x01;

// dac-mode-v1 Extension Unit GUID: {41769EA2-04DE-E347-8B2B-F4341AFF003B}
constexpr uint8_t kDacXuGuidBytes[16] = {
    0xA2, 0x9E, 0x76, 0x41, 0xDE, 0x04, 0x47, 0xE3,
    0x8B, 0x2B, 0xF4, 0x34, 0x1A, 0xFF, 0x00, 0x3B,
};
constexpr uint8_t kDacCalibrationMaxSelector = 0x0E;
constexpr uint8_t kDacModeSelector = 0x0D;  // bmControls bit 12 (byte[1] & 0x10)
constexpr uint32_t kControlTimeoutMs = 1000;

struct MacPuSpec {
    const char* key;
    uint8_t selector;
    uint16_t length;
    bool is_signed;
    uint8_t bm_control_bit;
    uint8_t auto_selector;
    uint8_t auto_bm_bit;
};

constexpr MacPuSpec kMacPuSpecs[] = {
    {"backlight_compensation", 0x01, 2, false, 8, 0, 0},
    {"brightness", 0x02, 2, true, 0, 0, 0},
    {"contrast", 0x03, 2, false, 1, 0, 0},
    {"gain", 0x04, 2, false, 9, 0, 0},
    {"hue", 0x06, 2, true, 2, 0x10, 11},
    {"saturation", 0x07, 2, false, 3, 0, 0},
    {"sharpness", 0x08, 2, false, 4, 0, 0},
    {"gamma", 0x09, 2, false, 5, 0, 0},
    {"white_balance_temperature", 0x0A, 2, false, 6, 0x0B, 12},
};

struct MacUsbIdentity {
    uint32_t location_id = 0;
    std::optional<uint16_t> vendor_id;
    std::optional<uint16_t> product_id;
};

struct UvcTopology {
    uint8_t vc_interface = 0;
    std::optional<uint8_t> pu_unit_id;
    uint32_t pu_bm_controls = 0;
    std::optional<uint8_t> xu_unit_id;
    bool xu_ambiguous = false;
    bool has_calibration_max = false;
};

const MacPuSpec* find_pu_spec(const std::string& key) {
    for (const auto& spec : kMacPuSpecs) {
        if (key == spec.key) {
            return &spec;
        }
    }
    return nullptr;
}

std::string format_ioreturn(IOReturn kr) {
    std::ostringstream ss;
    ss << "0x" << std::hex << std::setw(8) << std::setfill('0')
       << static_cast<uint32_t>(kr);
    return ss.str();
}

std::string format_macos_device_id(uint32_t loc, uint16_t vid, uint16_t pid) {
    const uint64_t combined = (static_cast<uint64_t>(loc) << 32) |
                              (static_cast<uint64_t>(vid) << 16) |
                              static_cast<uint64_t>(pid);
    std::ostringstream ss;
    ss << "0x" << std::hex << std::nouppercase << combined;
    return ss.str();
}

std::string cfstring_to_utf8(CFStringRef str) {
    if (!str) return {};
    const CFIndex len = CFStringGetLength(str);
    const CFIndex max_size = CFStringGetMaximumSizeForEncoding(len, kCFStringEncodingUTF8) + 1;
    std::string out(static_cast<size_t>(max_size), '\0');
    if (CFStringGetCString(str, out.data(), max_size, kCFStringEncodingUTF8)) {
        out.resize(std::strlen(out.c_str()));
        return out;
    }
    return {};
}

std::optional<uint32_t> read_cf_uint32_opt(io_service_t service, CFStringRef key) {
    if (service == IO_OBJECT_NULL) return std::nullopt;
    CFTypeRef prop = IORegistryEntryCreateCFProperty(service, key, kCFAllocatorDefault, 0);
    if (!prop) return std::nullopt;
    std::optional<uint32_t> out;
    if (CFGetTypeID(prop) == CFNumberGetTypeID()) {
        int64_t val = 0;
        if (CFNumberGetValue(static_cast<CFNumberRef>(prop), kCFNumberSInt64Type, &val)) {
            out = static_cast<uint32_t>(static_cast<uint64_t>(val));
        }
    }
    CFRelease(prop);
    return out;
}

std::string read_cf_string(io_service_t service, CFStringRef key) {
    if (service == IO_OBJECT_NULL) return {};
    CFTypeRef prop = IORegistryEntryCreateCFProperty(service, key, kCFAllocatorDefault, 0);
    if (!prop) return {};
    std::string out;
    if (CFGetTypeID(prop) == CFStringGetTypeID()) {
        out = cfstring_to_utf8(static_cast<CFStringRef>(prop));
    }
    CFRelease(prop);
    return out;
}

std::string trim_ascii(const std::string& s) {
    size_t start = 0;
    while (start < s.size() && std::isspace(static_cast<unsigned char>(s[start]))) {
        ++start;
    }
    size_t end = s.size();
    while (end > start && std::isspace(static_cast<unsigned char>(s[end - 1]))) {
        --end;
    }
    return s.substr(start, end - start);
}

bool parse_usb_identity(const std::string& device_id, MacUsbIdentity& out) {
    out = MacUsbIdentity{};
    std::string s = trim_ascii(device_id);
    if (s.size() >= 2 && s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
        s.erase(0, 2);
    }
    if (s.empty() || s.size() > 16) {
        return false;
    }
    for (char c : s) {
        if (!std::isxdigit(static_cast<unsigned char>(c))) {
            return false;
        }
    }

    uint64_t val = 0;
    try {
        size_t parsed = 0;
        val = std::stoull(s, &parsed, 16);
        if (parsed != s.size()) {
            return false;
        }
    } catch (...) {
        return false;
    }

    if (s.size() >= 9) {
        out.location_id = static_cast<uint32_t>(val >> 32);
        out.vendor_id = static_cast<uint16_t>((val >> 16) & 0xFFFFu);
        out.product_id = static_cast<uint16_t>(val & 0xFFFFu);
    } else {
        out.location_id = static_cast<uint32_t>(val);
    }
    return out.location_id != 0;
}

int32_t decode_uvc_int(const uint8_t* buf, uint16_t len, bool is_signed) {
    if (len == 1) {
        return is_signed ? static_cast<int8_t>(buf[0]) : static_cast<int32_t>(buf[0]);
    }
    const uint16_t raw = static_cast<uint16_t>(
        static_cast<uint16_t>(buf[0]) | (static_cast<uint16_t>(buf[1]) << 8));
    return is_signed ? static_cast<int16_t>(raw) : static_cast<int32_t>(raw);
}

UvcTopology parse_uvc_topology(const uint8_t* cfg_bytes,
                               uint16_t total_len,
                               uint8_t target_vc_interface) {
    UvcTopology topo;
    topo.vc_interface = target_vc_interface;
    if (!cfg_bytes || total_len < 2) {
        return topo;
    }

    int cur_intf = -1;
    uint16_t off = 0;
    while (off + 2 <= total_len) {
        const uint8_t b_len = cfg_bytes[off];
        const uint8_t b_type = cfg_bytes[off + 1];
        if (b_len < 2 || off + b_len > total_len) {
            break;
        }
        const uint8_t* desc = cfg_bytes + off;
        if (b_type == kDescTypeInterface && b_len >= 9) {
            cur_intf = desc[2];
        } else if (b_type == kDescTypeCsInterface &&
                   cur_intf == static_cast<int>(target_vc_interface) &&
                   b_len >= 4) {
            const uint8_t subtype = desc[2];
            if (subtype == kVcProcessingUnit && b_len >= 8) {
                topo.pu_unit_id = desc[3];
                topo.pu_bm_controls = 0;
                const uint8_t ctrl_size = desc[7];
                const uint8_t max_bytes = std::min<uint8_t>(ctrl_size, 4);
                for (uint8_t i = 0; i < max_bytes && static_cast<uint16_t>(8 + i) < b_len; ++i) {
                    topo.pu_bm_controls |= static_cast<uint32_t>(desc[8 + i]) << (8u * i);
                }
            } else if (subtype == kVcExtensionUnit && b_len >= 24) {
                if (std::memcmp(desc + 4, kDacXuGuidBytes, sizeof(kDacXuGuidBytes)) == 0) {
                    const uint8_t nr_in = desc[21];
                    const uint16_t ctrl_size_off = static_cast<uint16_t>(22 + nr_in);
                    if (ctrl_size_off < b_len) {
                        const uint8_t ctrl_size = desc[ctrl_size_off];
                        const uint16_t bm_off = static_cast<uint16_t>(ctrl_size_off + 1);
                        if (ctrl_size >= 2 &&
                            static_cast<uint16_t>(bm_off + ctrl_size) <= b_len &&
                            (desc[bm_off + 1] & 0x10u) != 0) {
                            if (topo.xu_unit_id.has_value()) {
                                topo.xu_ambiguous = true;
                                topo.xu_unit_id.reset();
                            } else if (!topo.xu_ambiguous) {
                                topo.xu_unit_id = desc[3];
                                topo.has_calibration_max = (desc[bm_off + 1] & 0x20u) != 0;
                            }
                        }
                    }
                }
            }
        }
        off = static_cast<uint16_t>(off + b_len);
    }
    return topo;
}

class MacUvcSession {
public:
    MacUvcSession() = default;
    ~MacUvcSession() {
        if (intf_) {
            (*intf_)->Release(intf_);
            intf_ = nullptr;
        }
        if (dev_) {
            (*dev_)->Release(dev_);
            dev_ = nullptr;
        }
    }

    MacUvcSession(const MacUvcSession&) = delete;
    MacUvcSession& operator=(const MacUvcSession&) = delete;

    static std::unique_ptr<MacUvcSession> open(const std::string& device_id,
                                               std::string* error_out) {
        MacUsbIdentity identity;
        if (!parse_usb_identity(device_id, identity)) {
            if (error_out) {
                *error_out = "macOS 设备标识不是有效的 USB 摄像头标识：" + device_id;
            }
            return nullptr;
        }

        io_iterator_t iter = IO_OBJECT_NULL;
        CFMutableDictionaryRef matching = IOServiceMatching("IOUSBHostInterface");
        if (!matching) {
            if (error_out) *error_out = "无法创建 IOKit IOUSBHostInterface 匹配字典";
            return nullptr;
        }
        const kern_return_t match_kr = IOServiceGetMatchingServices(kIOMainPortDefault, matching, &iter);
        if (match_kr != KERN_SUCCESS) {
            if (error_out) {
                *error_out = "枚举 macOS UVC 接口失败：" + format_ioreturn(match_kr);
            }
            return nullptr;
        }

        io_service_t matched_intf = IO_OBJECT_NULL;
        io_service_t matched_parent = IO_OBJECT_NULL;
        uint8_t matched_vc_num = 0;
        int match_count = 0;

        io_service_t cand = IO_OBJECT_NULL;
        while ((cand = IOIteratorNext(iter)) != IO_OBJECT_NULL) {
            const auto cls = read_cf_uint32_opt(cand, CFSTR("bInterfaceClass"));
            const auto sub = read_cf_uint32_opt(cand, CFSTR("bInterfaceSubClass"));
            if (!cls.has_value() || !sub.has_value() ||
                *cls != kUsbClassVideo || *sub != kUsbSubClassVideoControl) {
                IOObjectRelease(cand);
                continue;
            }

            io_service_t parent = IO_OBJECT_NULL;
            IORegistryEntryGetParentEntry(cand, kIOServicePlane, &parent);

            auto loc = read_cf_uint32_opt(parent, CFSTR(kUSBDevicePropertyLocationID));
            if (!loc.has_value()) {
                loc = read_cf_uint32_opt(cand, CFSTR(kUSBDevicePropertyLocationID));
            }
            auto vid = read_cf_uint32_opt(parent, CFSTR(kUSBVendorID));
            if (!vid.has_value()) {
                vid = read_cf_uint32_opt(cand, CFSTR(kUSBVendorID));
            }
            auto pid = read_cf_uint32_opt(parent, CFSTR(kUSBProductID));
            if (!pid.has_value()) {
                pid = read_cf_uint32_opt(cand, CFSTR(kUSBProductID));
            }
            const auto intf_num = read_cf_uint32_opt(cand, CFSTR("bInterfaceNumber"));

            const bool loc_ok = loc.has_value() && *loc == identity.location_id;
            const bool vid_ok = !identity.vendor_id.has_value() ||
                                (vid.has_value() && static_cast<uint16_t>(*vid) == *identity.vendor_id);
            const bool pid_ok = !identity.product_id.has_value() ||
                                (pid.has_value() && static_cast<uint16_t>(*pid) == *identity.product_id);

            if (loc_ok && vid_ok && pid_ok && intf_num.has_value()) {
                ++match_count;
                if (match_count == 1) {
                    matched_intf = cand;
                    matched_parent = parent;
                    matched_vc_num = static_cast<uint8_t>(*intf_num);
                    continue;
                }
            }
            if (parent != IO_OBJECT_NULL) IOObjectRelease(parent);
            IOObjectRelease(cand);
        }
        IOObjectRelease(iter);

        if (match_count == 0) {
            if (error_out) {
                *error_out = "未找到匹配的 macOS UVC VideoControl 接口";
            }
            return nullptr;
        }
        if (match_count > 1) {
            if (matched_parent != IO_OBJECT_NULL) IOObjectRelease(matched_parent);
            if (matched_intf != IO_OBJECT_NULL) IOObjectRelease(matched_intf);
            if (error_out) {
                *error_out = "匹配到多个 UVC VideoControl 接口，拒绝猜测目标设备";
            }
            return nullptr;
        }

        auto session = std::make_unique<MacUvcSession>();
        session->topology_.vc_interface = matched_vc_num;

        // Acquire IOUSBInterfaceInterface190 without calling USBInterfaceOpen()
        // so UVCAssistant keeps exclusive ownership and video streaming keeps running.
        IOCFPlugInInterface** intf_plugin = nullptr;
        SInt32 score = 0;
        const IOReturn intf_kr = IOCreatePlugInInterfaceForService(
            matched_intf,
            kIOUSBInterfaceUserClientTypeID,
            kIOCFPlugInInterfaceID,
            &intf_plugin,
            &score);
        if (intf_kr == kIOReturnSuccess && intf_plugin) {
            IOUSBInterfaceInterface190** intf = nullptr;
            const HRESULT hr = (*intf_plugin)->QueryInterface(
                intf_plugin,
                CFUUIDGetUUIDBytes(kIOUSBInterfaceInterfaceID190),
                reinterpret_cast<LPVOID*>(&intf));
            IODestroyPlugInInterface(intf_plugin);
            if (hr == S_OK && intf) {
                session->intf_ = intf;
            }
        }

        // Acquire parent IOUSBDeviceInterface320 without calling USBDeviceOpen()
        // to read configuration descriptors and serve as control transfer fallback.
        if (matched_parent != IO_OBJECT_NULL) {
            IOCFPlugInInterface** dev_plugin = nullptr;
            score = 0;
            const IOReturn dev_kr = IOCreatePlugInInterfaceForService(
                matched_parent,
                kIOUSBDeviceUserClientTypeID,
                kIOCFPlugInInterfaceID,
                &dev_plugin,
                &score);
            if (dev_kr == kIOReturnSuccess && dev_plugin) {
                IOUSBDeviceInterface320** dev = nullptr;
                const HRESULT hr = (*dev_plugin)->QueryInterface(
                    dev_plugin,
                    CFUUIDGetUUIDBytes(kIOUSBDeviceInterfaceID320),
                    reinterpret_cast<LPVOID*>(&dev));
                IODestroyPlugInInterface(dev_plugin);
                if (hr == S_OK && dev) {
                    session->dev_ = dev;
                    session->load_topology_from_device();
                }
            }
            IOObjectRelease(matched_parent);
        }
        IOObjectRelease(matched_intf);

        if (!session->intf_ && !session->dev_) {
            if (error_out) {
                *error_out = "无法创建 macOS IOKit USB 控制接口句柄（" +
                             format_ioreturn(intf_kr) + "）";
            }
            return nullptr;
        }
        return session;
    }

    const UvcTopology& topology() const { return topology_; }

    bool control_transfer(uint8_t request_type,
                          uint8_t b_request,
                          uint16_t w_value,
                          uint8_t unit_id,
                          void* data,
                          uint16_t length,
                          IOReturn* kr_out = nullptr) const {
        IOUSBDevRequestTO req{};
        req.bmRequestType = request_type;
        req.bRequest = b_request;
        req.wValue = w_value;
        req.wIndex = static_cast<uint16_t>(
            (static_cast<uint16_t>(unit_id) << 8) | topology_.vc_interface);
        req.wLength = length;
        req.pData = data;
        req.noDataTimeout = kControlTimeoutMs;
        req.completionTimeout = kControlTimeoutMs;

        const bool is_in = (request_type & 0x80u) != 0;
        IOReturn last_kr = kIOReturnNotReady;

        if (intf_) {
            last_kr = (*intf_)->ControlRequestTO(intf_, 0, &req);
            if (last_kr == kIOReturnSuccess && (!is_in || req.wLenDone >= length)) {
                if (kr_out) *kr_out = last_kr;
                return true;
            }
        }

        if (dev_) {
            req.wLenDone = 0;
            last_kr = (*dev_)->DeviceRequestTO(dev_, &req);
            if (last_kr == kIOReturnSuccess && (!is_in || req.wLenDone >= length)) {
                if (kr_out) *kr_out = last_kr;
                return true;
            }
        }

        if (kr_out) *kr_out = last_kr;
        return false;
    }

    std::optional<int32_t> read_pu_value(const MacPuSpec& spec, std::string* error_out) const {
        if (!topology_.pu_unit_id.has_value()) {
            if (error_out) *error_out = "未在 UVC 描述符中找到 Processing Unit";
            return std::nullopt;
        }
        if (topology_.pu_bm_controls != 0 &&
            ((topology_.pu_bm_controls >> spec.bm_control_bit) & 1u) == 0) {
            if (error_out) *error_out = std::string("设备不支持 PU 控制项：") + spec.key;
            return std::nullopt;
        }
        uint8_t cur_b[2]{};
        IOReturn kr = kIOReturnSuccess;
        const uint16_t w_value = static_cast<uint16_t>(static_cast<uint16_t>(spec.selector) << 8);
        if (!control_transfer(0xA1, kUvcGetCur, w_value, *topology_.pu_unit_id,
                              cur_b, spec.length, &kr)) {
            if (error_out) {
                *error_out = "macOS IOKit 读取 PU 控制失败（" + format_ioreturn(kr) + "）";
            }
            return std::nullopt;
        }
        return decode_uvc_int(cur_b, spec.length, spec.is_signed);
    }

    bool write_pu_value(const MacPuSpec& spec, int32_t value, std::string* error_out) const {
        if (!topology_.pu_unit_id.has_value()) {
            if (error_out) *error_out = "未在 UVC 描述符中找到 Processing Unit";
            return false;
        }
        if (topology_.pu_bm_controls != 0 &&
            ((topology_.pu_bm_controls >> spec.bm_control_bit) & 1u) == 0) {
            if (error_out) *error_out = std::string("设备不支持 PU 控制项：") + spec.key;
            return false;
        }
        // Best-effort: switch off auto mode if supported for hue / white balance temperature.
        if (spec.auto_selector != 0 &&
            ((topology_.pu_bm_controls >> spec.auto_bm_bit) & 1u) != 0) {
            uint8_t manual = 0;
            const uint16_t auto_w_value =
                static_cast<uint16_t>(static_cast<uint16_t>(spec.auto_selector) << 8);
            control_transfer(0x21, kUvcSetCur, auto_w_value, *topology_.pu_unit_id,
                             &manual, 1, nullptr);
        }
        uint8_t buf[2] = {
            static_cast<uint8_t>(value & 0xFF),
            static_cast<uint8_t>((value >> 8) & 0xFF),
        };
        IOReturn kr = kIOReturnSuccess;
        const uint16_t w_value = static_cast<uint16_t>(static_cast<uint16_t>(spec.selector) << 8);
        if (!control_transfer(0x21, kUvcSetCur, w_value, *topology_.pu_unit_id,
                              buf, spec.length, &kr)) {
            if (error_out) {
                *error_out = "macOS IOKit 写入 PU 控制失败（" + format_ioreturn(kr) + "）";
            }
            return false;
        }
        return true;
    }

    std::optional<uint16_t> read_calibration_max(std::string* error_out) const {
        if (topology_.xu_ambiguous || !topology_.xu_unit_id || !topology_.has_calibration_max) {
            if (error_out) *error_out = "未找到唯一的 XU 0x0E，请检查目标机固件。";
            return std::nullopt;
        }
        uint8_t data[2]{};
        IOReturn kr = kIOReturnSuccess;
        if (!control_transfer(0xA1, kUvcGetCur, kDacCalibrationMaxSelector << 8,
                              *topology_.xu_unit_id, data, sizeof(data), &kr)) {
            if (error_out) *error_out = "读取 XU 0x0E 失败（" + format_ioreturn(kr) + "）";
            return std::nullopt;
        }
        return static_cast<uint16_t>(decode_uvc_int(data, sizeof(data), false));
    }

    std::optional<uint8_t> read_dac_mode(std::string* error_out) const {
        if (topology_.xu_ambiguous) {
            if (error_out) *error_out = "检测到多个匹配的 DAC 标定模式 XU，拒绝猜测";
            return std::nullopt;
        }
        if (!topology_.xu_unit_id.has_value()) {
            if (error_out) *error_out = "未找到 DAC 标定模式接口；请升级固件";
            return std::nullopt;
        }
        uint8_t mode = 0;
        IOReturn kr = kIOReturnSuccess;
        const uint16_t w_value = static_cast<uint16_t>(static_cast<uint16_t>(kDacModeSelector) << 8);
        if (!control_transfer(0xA1, kUvcGetCur, w_value, *topology_.xu_unit_id, &mode, 1, &kr) ||
            mode > 1) {
            if (error_out) {
                *error_out = "读取 DAC 标定模式失败（" + format_ioreturn(kr) + "）";
            }
            return std::nullopt;
        }
        return mode;
    }

    bool write_dac_mode(uint8_t mode, std::string* error_out) const {
        if (mode > 1) {
            if (error_out) *error_out = "DAC 模式值必须为 0 或 1";
            return false;
        }
        if (topology_.xu_ambiguous) {
            if (error_out) *error_out = "检测到多个匹配的 DAC 标定模式 XU，拒绝猜测";
            return false;
        }
        if (!topology_.xu_unit_id.has_value()) {
            if (error_out) *error_out = "未找到 DAC 标定模式接口；请升级固件";
            return false;
        }
        uint8_t val = mode;
        IOReturn kr = kIOReturnSuccess;
        const uint16_t w_value = static_cast<uint16_t>(static_cast<uint16_t>(kDacModeSelector) << 8);
        if (!control_transfer(0x21, kUvcSetCur, w_value, *topology_.xu_unit_id, &val, 1, &kr)) {
            if (error_out) {
                *error_out = "写入 DAC 标定模式失败（" + format_ioreturn(kr) + "）";
            }
            return false;
        }
        return true;
    }

private:
    void load_topology_from_device() {
        if (!dev_) return;
        UInt8 num_configs = 0;
        if ((*dev_)->GetNumberOfConfigurations(dev_, &num_configs) != kIOReturnSuccess ||
            num_configs == 0) {
            num_configs = 1;
        }

        IOUSBConfigurationDescriptorPtr cfg = nullptr;
        UInt8 active_cfg_val = 0;
        if (num_configs > 1 &&
            (*dev_)->GetConfiguration(dev_, &active_cfg_val) == kIOReturnSuccess &&
            active_cfg_val != 0) {
            for (UInt8 i = 0; i < num_configs; ++i) {
                IOUSBConfigurationDescriptorPtr cand = nullptr;
                if ((*dev_)->GetConfigurationDescriptorPtr(dev_, i, &cand) == kIOReturnSuccess &&
                    cand && cand->bConfigurationValue == active_cfg_val) {
                    cfg = cand;
                    break;
                }
            }
        }
        if (!cfg) {
            if ((*dev_)->GetConfigurationDescriptorPtr(dev_, 0, &cfg) != kIOReturnSuccess || !cfg) {
                return;
            }
        }

        const uint16_t total_len = OSSwapLittleToHostInt16(cfg->wTotalLength);
        topology_ = parse_uvc_topology(
            reinterpret_cast<const uint8_t*>(cfg), total_len, topology_.vc_interface);
    }

    IOUSBInterfaceInterface190** intf_ = nullptr;
    IOUSBDeviceInterface320** dev_ = nullptr;
    UvcTopology topology_;
};

class MacIokitDacHandle final : public NativeDacHandle {
public:
    explicit MacIokitDacHandle(std::unique_ptr<MacUvcSession> session)
        : session_(std::move(session)) {}

    std::optional<uint16_t> read_calibration_max(std::string* error_out) override {
        std::lock_guard<std::mutex> lock(mutex_);
        return session_->read_calibration_max(error_out);
    }

    std::optional<uint8_t> read_mode(std::string* error_out) override {
        std::lock_guard<std::mutex> lock(mutex_);
        return session_->read_dac_mode(error_out);
    }

    bool write_mode(uint8_t mode, std::string* error_out) override {
        std::lock_guard<std::mutex> lock(mutex_);
        return session_->write_dac_mode(mode, error_out);
    }

    std::optional<int32_t> read_saturation(std::string* error_out) override {
        std::lock_guard<std::mutex> lock(mutex_);
        const MacPuSpec* spec = find_pu_spec("saturation");
        if (!spec) {
            if (error_out) *error_out = "未知的 PU 控制项：saturation";
            return std::nullopt;
        }
        return session_->read_pu_value(*spec, error_out);
    }

    bool write_saturation(int32_t value, std::string* error_out) override {
        std::lock_guard<std::mutex> lock(mutex_);
        const MacPuSpec* spec = find_pu_spec("saturation");
        if (!spec) {
            if (error_out) *error_out = "未知的 PU 控制项：saturation";
            return false;
        }
        return session_->write_pu_value(*spec, value, error_out);
    }

private:
    std::mutex mutex_;
    std::unique_ptr<MacUvcSession> session_;
};

}  // namespace

std::vector<UsbCameraDescriptor> enumerate_usb_cameras() {
    std::vector<UsbCameraDescriptor> cameras;
    CFMutableDictionaryRef matching = IOServiceMatching("IOUSBHostInterface");
    if (!matching) return cameras;

    io_iterator_t iter = IO_OBJECT_NULL;
    if (IOServiceGetMatchingServices(kIOMainPortDefault, matching, &iter) != KERN_SUCCESS) {
        return cameras;
    }

    std::set<std::string> seen_ids;
    io_service_t intf = IO_OBJECT_NULL;
    while ((intf = IOIteratorNext(iter)) != IO_OBJECT_NULL) {
        const auto cls = read_cf_uint32_opt(intf, CFSTR("bInterfaceClass"));
        const auto sub = read_cf_uint32_opt(intf, CFSTR("bInterfaceSubClass"));
        if (!cls.has_value() || !sub.has_value() ||
            *cls != kUsbClassVideo || *sub != kUsbSubClassVideoControl) {
            IOObjectRelease(intf);
            continue;
        }

        io_service_t parent = IO_OBJECT_NULL;
        IORegistryEntryGetParentEntry(intf, kIOServicePlane, &parent);

        auto loc = read_cf_uint32_opt(parent, CFSTR(kUSBDevicePropertyLocationID));
        if (!loc.has_value()) {
            loc = read_cf_uint32_opt(intf, CFSTR(kUSBDevicePropertyLocationID));
        }
        auto vid = read_cf_uint32_opt(parent, CFSTR(kUSBVendorID));
        if (!vid.has_value()) {
            vid = read_cf_uint32_opt(intf, CFSTR(kUSBVendorID));
        }
        auto pid = read_cf_uint32_opt(parent, CFSTR(kUSBProductID));
        if (!pid.has_value()) {
            pid = read_cf_uint32_opt(intf, CFSTR(kUSBProductID));
        }

        if (loc.has_value() && *loc != 0 && vid.has_value() && *vid != 0 && pid.has_value()) {
            const uint16_t vid16 = static_cast<uint16_t>(*vid);
            const uint16_t pid16 = static_cast<uint16_t>(*pid);
            std::string dev_id = format_macos_device_id(*loc, vid16, pid16);
            if (seen_ids.insert(dev_id).second) {
                UsbCameraDescriptor desc;
                desc.device_id = std::move(dev_id);

                desc.friendly_name = read_cf_string(intf, CFSTR("USB Interface Name"));
                if (desc.friendly_name.empty()) {
                    io_name_t reg_name{};
                    if (IORegistryEntryGetName(intf, reg_name) == KERN_SUCCESS && reg_name[0] != '\0') {
                        desc.friendly_name = reg_name;
                    }
                }
                if (desc.friendly_name.empty()) {
                    desc.friendly_name = read_cf_string(parent, CFSTR(kUSBProductString));
                }
                if (desc.friendly_name.empty()) {
                    desc.friendly_name = "USB Video Device";
                }

                desc.serial_number = read_cf_string(parent, CFSTR(kUSBSerialNumberString));
                desc.vendor_id = vid16;
                desc.product_id = pid16;
                cameras.push_back(std::move(desc));
            }
        }

        if (parent != IO_OBJECT_NULL) IOObjectRelease(parent);
        IOObjectRelease(intf);
    }
    IOObjectRelease(iter);
    return cameras;
}

std::map<std::string, PuControlState> read_pu_controls_readonly(
    const std::string& device_id,
    std::string* error_out) {
    std::map<std::string, PuControlState> controls;
    auto session = MacUvcSession::open(device_id, error_out);
    if (!session) {
        return controls;
    }

    const UvcTopology& topo = session->topology();
    if (!topo.pu_unit_id.has_value()) {
        if (error_out) *error_out = "未在 UVC 描述符中找到 Processing Unit";
        return controls;
    }

    const uint8_t pu_id = *topo.pu_unit_id;
    for (const auto& spec : kMacPuSpecs) {
        if (topo.pu_bm_controls != 0 &&
            ((topo.pu_bm_controls >> spec.bm_control_bit) & 1u) == 0) {
            continue;
        }

        const uint16_t w_value = static_cast<uint16_t>(static_cast<uint16_t>(spec.selector) << 8);
        uint8_t min_b[2]{}, max_b[2]{}, res_b[2]{}, def_b[2]{}, cur_b[2]{}, info_b = 0;

        if (!session->control_transfer(0xA1, kUvcGetMin, w_value, pu_id, min_b, spec.length) ||
            !session->control_transfer(0xA1, kUvcGetMax, w_value, pu_id, max_b, spec.length)) {
            continue;
        }

        PuControlState state;
        state.range.minimum = decode_uvc_int(min_b, spec.length, spec.is_signed);
        state.range.maximum = decode_uvc_int(max_b, spec.length, spec.is_signed);
        if (session->control_transfer(0xA1, kUvcGetRes, w_value, pu_id, res_b, spec.length)) {
            state.range.step = std::max<int32_t>(1, decode_uvc_int(res_b, spec.length, false));
        } else {
            state.range.step = 1;
        }
        if (session->control_transfer(0xA1, kUvcGetDef, w_value, pu_id, def_b, spec.length)) {
            state.range.default_value = decode_uvc_int(def_b, spec.length, spec.is_signed);
        } else {
            state.range.default_value = state.range.minimum;
        }

        bool set_supported = true;
        if (session->control_transfer(0xA1, kUvcGetInfo, w_value, pu_id, &info_b, 1)) {
            set_supported = (info_b & 0x02u) != 0;
        }
        state.range.supports_manual = set_supported && (state.range.minimum <= state.range.maximum);

        if (session->control_transfer(0xA1, kUvcGetCur, w_value, pu_id, cur_b, spec.length)) {
            state.current_value = decode_uvc_int(cur_b, spec.length, spec.is_signed);
        }
        controls[spec.key] = state;
    }

    if (controls.empty() && error_out && error_out->empty()) {
        *error_out = "设备未报告可读取的 UVC PU 控制项";
    }
    return controls;
}

std::optional<int32_t> read_pu_control_value(const std::string& device_id,
                                             const std::string& control_key,
                                             std::string* error_out) {
    const MacPuSpec* spec = find_pu_spec(control_key);
    if (!spec) {
        if (error_out) *error_out = "未知的 PU 控制项：" + control_key;
        return std::nullopt;
    }
    auto session = MacUvcSession::open(device_id, error_out);
    if (!session) {
        return std::nullopt;
    }
    return session->read_pu_value(*spec, error_out);
}

bool write_pu_control(const std::string& device_id,
                      const std::string& control_key,
                      int32_t value,
                      std::string* error_out) {
    const MacPuSpec* spec = find_pu_spec(control_key);
    if (!spec) {
        if (error_out) *error_out = "未知的 PU 控制项：" + control_key;
        return false;
    }
    auto session = MacUvcSession::open(device_id, error_out);
    if (!session) {
        return false;
    }
    return session->write_pu_value(*spec, value, error_out);
}

std::optional<uint8_t> read_dac_mode(const std::string& device_id,
                                     std::string* error_out) {
    auto session = MacUvcSession::open(device_id, error_out);
    if (!session) {
        return std::nullopt;
    }
    return session->read_dac_mode(error_out);
}

bool write_dac_mode(const std::string& device_id,
                    uint8_t mode,
                    std::string* error_out) {
    if (mode > 1) {
        if (error_out) *error_out = "DAC 模式值必须为 0 或 1";
        return false;
    }
    auto session = MacUvcSession::open(device_id, error_out);
    if (!session) {
        return false;
    }
    return session->write_dac_mode(mode, error_out);
}

std::unique_ptr<NativeDacHandle> open_native_dac_handle(const std::string& device_id,
                                                        std::string* error_out) {
    auto session = MacUvcSession::open(device_id, error_out);
    if (!session) {
        return nullptr;
    }
    if (session->topology().xu_ambiguous) {
        if (error_out) *error_out = "检测到多个匹配的 DAC 标定模式 XU，拒绝猜测";
        return nullptr;
    }
    if (!session->topology().xu_unit_id.has_value()) {
        if (error_out) *error_out = "未找到 DAC 标定模式接口；请升级固件";
        return nullptr;
    }
    if (!session->read_dac_mode(error_out).has_value()) {
        return nullptr;
    }
    return std::make_unique<MacIokitDacHandle>(std::move(session));
}

}  // namespace uv::platform

#endif  // __APPLE__
