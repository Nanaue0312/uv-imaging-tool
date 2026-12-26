#pragma once

#include <cstdint>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <vector>

namespace uv::platform {

struct PuControlRange {
    int32_t minimum = 0;
    int32_t maximum = 0;
    int32_t step = 1;
    int32_t default_value = 0;
    bool supports_manual = false;
};

struct PuControlState {
    PuControlRange range;
    std::optional<int32_t> current_value;
};

struct UsbCameraDescriptor {
    std::string device_id;        // Windows DevicePath / macOS locationID-based unique ID
    std::string friendly_name;
    std::string serial_number;    // Hardware USB serial (resolved from parent composite device on Win)
    uint16_t vendor_id = 0;
    uint16_t product_id = 0;
};

inline constexpr const char* kPuControlKeys[] = {
    "brightness",
    "contrast",
    "saturation",
    "hue",
    "sharpness",
    "gamma",
    "gain",
    "backlight_compensation",
    "white_balance_temperature",
};

/**
 * Enumerate connected UVC/USB video devices with hardware identity.
 * Strictly read-only — never opens video streams or writes hardware controls.
 */
std::vector<UsbCameraDescriptor> enumerate_usb_cameras();

/**
 * Read supported VideoProcAmp PU control ranges (and optionally current values)
 * for a specific device identified by `device_id` (Windows symbolic DevicePath
 * or macOS unique location/ID). Strictly read-only — NEVER writes hardware state.
 */
std::map<std::string, PuControlState> read_pu_controls_readonly(
    const std::string& device_id,
    std::string* error_out = nullptr);

/**
 * Explicitly read a single PU control value (strictly read-only, avoids scanning all controls).
 */
std::optional<int32_t> read_pu_control_value(const std::string& device_id,
                                             const std::string& control_key,
                                             std::string* error_out = nullptr);

/**
 * Explicitly write a single PU control value (only called on user action).
 */
bool write_pu_control(const std::string& device_id,
                      const std::string& control_key,
                      int32_t value,
                      std::string* error_out = nullptr);

/**
 * Read/write `dac-mode-v1` UVC Extension Unit mode (0=normal, 1=calibration)
 * and Saturation for DAC calibration (used in M3, implemented in the same native backend).
 */
std::optional<uint8_t> read_dac_mode(const std::string& device_id,
                                     std::string* error_out = nullptr);
bool write_dac_mode(const std::string& device_id,
                    uint8_t mode,
                    std::string* error_out = nullptr);

/**
 * Persistent DAC hardware handle (caches KS file handle + XU node ID + VideoProcAmp node ID
 * on Windows; caches UVC descriptor VC interface + XU unit ID + PU unit ID on macOS).
 * Eliminates repeated node probing and multi-control BASICSUPPORT scans during calibration.
 */
class NativeDacHandle {
public:
    virtual ~NativeDacHandle() = default;
    // XU 0x0E, independent of the full 12-bit PU saturation range.
    virtual std::optional<uint16_t> read_calibration_max(std::string* error_out = nullptr) = 0;
    virtual std::optional<uint8_t> read_mode(std::string* error_out = nullptr) = 0;
    virtual bool write_mode(uint8_t mode, std::string* error_out = nullptr) = 0;
    virtual std::optional<int32_t> read_saturation(std::string* error_out = nullptr) = 0;
    virtual bool write_saturation(int32_t value, std::string* error_out = nullptr) = 0;
};

std::unique_ptr<NativeDacHandle> open_native_dac_handle(const std::string& device_id,
                                                        std::string* error_out = nullptr);

}  // namespace uv::platform
