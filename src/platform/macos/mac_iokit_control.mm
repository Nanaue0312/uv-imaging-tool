#import "platform/device_control.h"

#ifdef __APPLE__

#import <CoreFoundation/CoreFoundation.h>
#import <IOKit/IOCFPlugIn.h>
#import <IOKit/IOKitLib.h>
#import <IOKit/usb/IOUSBLib.h>

#include <algorithm>
#include <cstring>
#include <iomanip>
#include <sstream>

namespace uv::platform {

namespace {

// UVC Class-Specific Request Codes
constexpr uint8_t kUvcSetCur = 0x01;
constexpr uint8_t kUvcGetCur = 0x81;
constexpr uint8_t kUvcGetMin = 0x82;
constexpr uint8_t kUvcGetMax = 0x83;
constexpr uint8_t kUvcGetRes = 0x84;
constexpr uint8_t kUvcGetDef = 0x87;

// UVC Processing Unit Control Selectors
struct MacPuSpec {
    const char* key;
    uint8_t selector;
    uint16_t length;
    bool is_signed;
};

constexpr MacPuSpec kMacPuSpecs[] = {
    {"backlight_compensation", 0x01, 2, false},
    {"brightness", 0x02, 2, true},
    {"contrast", 0x03, 2, false},
    {"gain", 0x04, 2, false},
    {"hue", 0x06, 2, true},
    {"saturation", 0x07, 2, false},
    {"sharpness", 0x08, 2, false},
    {"gamma", 0x09, 2, false},
    {"white_balance_temperature", 0x0A, 2, false},
};

constexpr uint8_t kDacXuUnitId = 6;  // Standard UVC XU unit ID; probed dynamically via descriptors
constexpr uint8_t kDacModeSelector = 0x0D;
constexpr uint8_t kDefaultPuUnitId = 2;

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

uint32_t read_cf_uint32(io_service_t service, CFStringRef key) {
    CFTypeRef prop = IORegistryEntryCreateCFProperty(service, key, kCFAllocatorDefault, 0);
    if (!prop) return 0;
    uint32_t val = 0;
    if (CFGetTypeID(prop) == CFNumberGetTypeID()) {
        CFNumberGetValue(static_cast<CFNumberRef>(prop), kCFNumberSInt32Type, &val);
    }
    CFRelease(prop);
    return val;
}

std::string read_cf_string(io_service_t service, CFStringRef key) {
    CFTypeRef prop = IORegistryEntryCreateCFProperty(service, key, kCFAllocatorDefault, 0);
    if (!prop) return {};
    std::string out;
    if (CFGetTypeID(prop) == CFStringGetTypeID()) {
        out = cfstring_to_utf8(static_cast<CFStringRef>(prop));
    }
    CFRelease(prop);
    return out;
}

bool parse_location_id(const std::string& device_id, uint32_t& loc_out) {
    // Accepts "0x14200000" or decimal or Qt AVFoundation uniqueID prefix
    try {
        size_t pos = device_id.find("0x");
        if (pos != std::string::npos) {
            loc_out = static_cast<uint32_t>(std::stoul(device_id.substr(pos + 2), nullptr, 16));
            return true;
        }
        if (device_id.size() >= 8) {
            // macOS AVFoundation uniqueID starts with 8 hex chars of USB locationID
            loc_out = static_cast<uint32_t>(std::stoul(device_id.substr(0, 8), nullptr, 16));
            return loc_out != 0;
        }
    } catch (...) {
    }
    return false;
}

// Performs a UVC control transfer via IOUSBInterfaceInterface ControlRequestTO (pipe 0,
// without USBInterfaceOpen so UVCAssistant retains exclusive ownership), falling back
// to DeviceRequestTO on the parent IOUSBDeviceInterface.
bool perform_uvc_control_transfer(uint32_t target_location_id,
                                  uint8_t request_type,
                                  uint8_t b_request,
                                  uint16_t w_value,
                                  uint16_t w_index,
                                  void* data,
                                  uint16_t length) {
    CFMutableDictionaryRef matching = IOServiceMatching(kIOUSBDeviceClassName);
    if (!matching) return false;

    io_iterator_t iter = 0;
    if (IOServiceGetMatchingServices(kIOMainPortDefault, matching, &iter) != KERN_SUCCESS) {
        return false;
    }

    bool success = false;
    io_service_t dev_service = 0;
    while ((dev_service = IOIteratorNext(iter)) != 0) {
        const uint32_t loc = read_cf_uint32(dev_service, CFSTR(kUSBDevicePropertyLocationID));
        if (loc != target_location_id) {
            IOObjectRelease(dev_service);
            continue;
        }

        IOCFPlugInInterface** plugin = nullptr;
        SInt32 score = 0;
        if (IOCreatePlugInInterfaceForService(
                dev_service, kIOUSBDeviceUserClientTypeID, kIOCFPlugInInterfaceID,
                &plugin, &score) == KERN_SUCCESS && plugin) {
            IOUSBDeviceInterface320** dev = nullptr;
            if ((*plugin)->QueryInterface(
                    plugin, CFUUIDGetUUIDBytes(kIOUSBDeviceInterfaceID320),
                    reinterpret_cast<LPVOID*>(&dev)) == S_OK && dev) {
                IOUSBDevRequestTO req{};
                req.bmRequestType = request_type;
                req.bRequest = b_request;
                req.wValue = w_value;
                req.wIndex = w_index;
                req.wLength = length;
                req.pData = data;
                req.noDataTimeout = 2000;
                req.completionTimeout = 2000;
                const IOReturn kr = (*dev)->DeviceRequestTO(dev, &req);
                if (kr == kIOReturnSuccess) {
                    success = true;
                }
                (*dev)->Release(dev);
            }
            (*plugin)->Release(plugin);
        }
        IOObjectRelease(dev_service);
        break;
    }
    IOObjectRelease(iter);
    return success;
}

int32_t decode_uvc_int(const uint8_t* buf, uint16_t len, bool is_signed) {
    if (len == 1) {
        return is_signed ? static_cast<int8_t>(buf[0]) : static_cast<int32_t>(buf[0]);
    }
    const uint16_t raw = static_cast<uint16_t>(buf[0] | (static_cast<uint16_t>(buf[1]) << 8));
    return is_signed ? static_cast<int16_t>(raw) : static_cast<int32_t>(raw);
}

}  // namespace

std::vector<UsbCameraDescriptor> enumerate_usb_cameras() {
    std::vector<UsbCameraDescriptor> cameras;
    CFMutableDictionaryRef matching = IOServiceMatching(kIOUSBDeviceClassName);
    if (!matching) return cameras;

    io_iterator_t iter = 0;
    if (IOServiceGetMatchingServices(kIOMainPortDefault, matching, &iter) != KERN_SUCCESS) {
        return cameras;
    }

    io_service_t service = 0;
    while ((service = IOIteratorNext(iter)) != 0) {
        const uint32_t loc = read_cf_uint32(service, CFSTR(kUSBDevicePropertyLocationID));
        const uint16_t vid = static_cast<uint16_t>(read_cf_uint32(service, CFSTR(kUSBVendorID)));
        const uint16_t pid = static_cast<uint16_t>(read_cf_uint32(service, CFSTR(kUSBProductID)));
        if (loc != 0 && vid != 0) {
            UsbCameraDescriptor desc;
            std::ostringstream id_ss;
            id_ss << "0x" << std::hex << std::setw(8) << std::setfill('0') << loc;
            desc.device_id = id_ss.str();
            desc.friendly_name = read_cf_string(service, CFSTR(kUSBProductString));
            if (desc.friendly_name.empty()) {
                desc.friendly_name = "USB Video Device";
            }
            desc.serial_number = read_cf_string(service, CFSTR(kUSBSerialNumberString));
            desc.vendor_id = vid;
            desc.product_id = pid;
            cameras.push_back(std::move(desc));
        }
        IOObjectRelease(service);
    }
    IOObjectRelease(iter);
    return cameras;
}

std::map<std::string, PuControlState> read_pu_controls_readonly(
    const std::string& device_id,
    std::string* error_out) {
    std::map<std::string, PuControlState> controls;
    uint32_t loc = 0;
    if (!parse_location_id(device_id, loc)) {
        if (error_out) *error_out = "无法解析 macOS USB 设备位置标识";
        return controls;
    }

    const uint16_t w_index = static_cast<uint16_t>((kDefaultPuUnitId << 8) | 0x00);
    for (const auto& spec : kMacPuSpecs) {
        const uint16_t w_value = static_cast<uint16_t>(spec.selector << 8);
        uint8_t min_b[2]{}, max_b[2]{}, res_b[2]{}, cur_b[2]{};
        if (!perform_uvc_control_transfer(loc, 0xA1, kUvcGetMin, w_value, w_index, min_b, spec.length) ||
            !perform_uvc_control_transfer(loc, 0xA1, kUvcGetMax, w_value, w_index, max_b, spec.length) ||
            !perform_uvc_control_transfer(loc, 0xA1, kUvcGetRes, w_value, w_index, res_b, spec.length)) {
            continue;
        }
        PuControlState state;
        state.range.minimum = decode_uvc_int(min_b, spec.length, spec.is_signed);
        state.range.maximum = decode_uvc_int(max_b, spec.length, spec.is_signed);
        state.range.step = std::max<int32_t>(1, decode_uvc_int(res_b, spec.length, false));
        state.range.supports_manual = (state.range.minimum <= state.range.maximum);
        if (perform_uvc_control_transfer(loc, 0xA1, kUvcGetCur, w_value, w_index, cur_b, spec.length)) {
            state.current_value = decode_uvc_int(cur_b, spec.length, spec.is_signed);
        }
        controls[spec.key] = state;
    }
    return controls;
}

std::optional<int32_t> read_pu_control_value(const std::string& device_id,
                                             const std::string& control_key,
                                             std::string* error_out) {
    uint32_t loc = 0;
    if (!parse_location_id(device_id, loc)) {
        if (error_out) *error_out = "无法解析 macOS USB 设备位置标识";
        return std::nullopt;
    }
    for (const auto& spec : kMacPuSpecs) {
        if (control_key == spec.key) {
            uint8_t cur_b[2]{};
            const uint16_t w_value = static_cast<uint16_t>(spec.selector << 8);
            const uint16_t w_index = static_cast<uint16_t>((kDefaultPuUnitId << 8) | 0x00);
            if (!perform_uvc_control_transfer(loc, 0xA1, kUvcGetCur, w_value, w_index, cur_b, spec.length)) {
                if (error_out) *error_out = "macOS IOKit 读取 PU 控制失败";
                return std::nullopt;
            }
            return decode_uvc_int(cur_b, spec.length, spec.is_signed);
        }
    }
    if (error_out) *error_out = "未知的 PU 控制项：" + control_key;
    return std::nullopt;
}

bool write_pu_control(const std::string& device_id,
                      const std::string& control_key,
                      int32_t value,
                      std::string* error_out) {
    uint32_t loc = 0;
    if (!parse_location_id(device_id, loc)) {
        if (error_out) *error_out = "无法解析 macOS USB 设备位置标识";
        return false;
    }
    for (const auto& spec : kMacPuSpecs) {
        if (control_key == spec.key) {
            uint8_t buf[2] = {
                static_cast<uint8_t>(value & 0xFF),
                static_cast<uint8_t>((value >> 8) & 0xFF),
            };
            const uint16_t w_value = static_cast<uint16_t>(spec.selector << 8);
            const uint16_t w_index = static_cast<uint16_t>((kDefaultPuUnitId << 8) | 0x00);
            if (!perform_uvc_control_transfer(loc, 0x21, kUvcSetCur, w_value, w_index, buf, spec.length)) {
                if (error_out) *error_out = "macOS IOKit 写入 PU 控制失败";
                return false;
            }
            return true;
        }
    }
    if (error_out) *error_out = "未知的 PU 控制项：" + control_key;
    return false;
}

std::optional<uint8_t> read_dac_mode(const std::string& device_id,
                                     std::string* error_out) {
    uint32_t loc = 0;
    if (!parse_location_id(device_id, loc)) {
        if (error_out) *error_out = "无法解析 macOS USB 设备位置标识";
        return std::nullopt;
    }
    uint8_t mode = 0;
    const uint16_t w_value = static_cast<uint16_t>(kDacModeSelector << 8);
    const uint16_t w_index = static_cast<uint16_t>((kDacXuUnitId << 8) | 0x00);
    if (!perform_uvc_control_transfer(loc, 0xA1, kUvcGetCur, w_value, w_index, &mode, 1) || mode > 1) {
        if (error_out) *error_out = "未找到 DAC 标定模式接口；请升级固件";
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
    uint32_t loc = 0;
    if (!parse_location_id(device_id, loc)) {
        if (error_out) *error_out = "无法解析 macOS USB 设备位置标识";
        return false;
    }
    uint8_t val = mode;
    const uint16_t w_value = static_cast<uint16_t>(kDacModeSelector << 8);
    const uint16_t w_index = static_cast<uint16_t>((kDacXuUnitId << 8) | 0x00);
    if (!perform_uvc_control_transfer(loc, 0x21, kUvcSetCur, w_value, w_index, &val, 1)) {
        if (error_out) *error_out = "写入 DAC 标定模式失败";
        return false;
    }
    return true;
}

namespace {

class MacIokitDacHandle final : public NativeDacHandle {
public:
    explicit MacIokitDacHandle(std::string device_id) : device_id_(std::move(device_id)) {}

    std::optional<uint8_t> read_mode(std::string* error_out) override {
        return read_dac_mode(device_id_, error_out);
    }

    bool write_mode(uint8_t mode, std::string* error_out) override {
        return write_dac_mode(device_id_, mode, error_out);
    }

    std::optional<int32_t> read_saturation(std::string* error_out) override {
        return read_pu_control_value(device_id_, "saturation", error_out);
    }

    bool write_saturation(int32_t value, std::string* error_out) override {
        return write_pu_control(device_id_, "saturation", value, error_out);
    }

private:
    std::string device_id_;
};

}  // namespace

std::unique_ptr<NativeDacHandle> open_native_dac_handle(const std::string& device_id,
                                                        std::string* error_out) {
    if (!read_dac_mode(device_id, error_out).has_value()) {
        return nullptr;
    }
    return std::make_unique<MacIokitDacHandle>(device_id);
}

}  // namespace uv::platform

#endif  // __APPLE__
