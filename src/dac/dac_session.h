#pragma once

#include "core/dac_calibration.h"

#include <chrono>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

namespace uv::dac {

inline constexpr uint8_t kDacModeNormal = 0;
inline constexpr uint8_t kDacModeCalibrationLinear = 1;
inline constexpr const char* kDacModeProtocol = "dac-mode-v1";

struct BrightnessSample {
    double mean = 0.0;
    double captured_at_sec = 0.0;  // monotonic seconds
};

/**
 * Hardware control interface for a single UVC DAC camera (Saturation setpoint 0..4095 + dac-mode-v1 XU).
 * Implemented by PlatformDacDevice in production and mock devices in Catch2 unit tests.
 */
class SetpointDevice {
public:
    virtual ~SetpointDevice() = default;
    virtual std::string identity() const = 0;
    virtual uint16_t read_setpoint() = 0;
    virtual void write_setpoint(uint16_t value) = 0;
    virtual uint8_t read_mode() = 0;
    virtual void write_mode(uint8_t mode) = 0;
};

struct DacDeviceEndpoint {
    std::string device_id;      // Windows KS DevicePath / macOS locationID-based ID
    std::string friendly_name;
    std::string serial_number;  // Hardware serial (empty if absent)
    std::string identity;       // Unique identity string (usb:<serial> or path:<hash>)
    uint16_t vendor_id = 0;
    uint16_t product_id = 0;
    uint8_t current_mode = 0;
    uint16_t current_setpoint = 0;
};

/**
 * Read-only discovery of connected USB cameras supporting `dac-mode-v1` XU + Saturation (0..4095).
 */
std::vector<DacDeviceEndpoint> discover_dac_devices();

/**
 * Create a live SetpointDevice bound to a discovered DacDeviceEndpoint.
 */
std::shared_ptr<SetpointDevice> open_platform_dac_device(const DacDeviceEndpoint& endpoint);

/**
 * Manual DAC brightness calibration session mirroring Python `noise_detect.dac.session.ManualSession`.
 *
 * Guarantees:
 * - Backs up both target & reference original setpoint and mode before the first write.
 * - Rejects residual linear mode (requires explicit "恢复正常模式" first).
 * - Switches ONLY the target device to CALIBRATION_LINEAR (1), verifying reference stays NORMAL (0).
 * - Verifies setpoint & mode readback on every select / adjust / record.
 * - Enforces capture-time monotonic freshness (captured_at >= ready_at and age <= 2.0 s).
 * - Independent best-effort restoration of both input & mode for both devices on stop().
 */
class ManualDacSession {
public:
    using ClockFn = std::function<double()>;

    static double default_monotonic_seconds();

    ManualDacSession(std::shared_ptr<SetpointDevice> target,
                     std::shared_ptr<SetpointDevice> reference,
                     std::map<uint16_t, uv::core::DacManualPoint>& points_store,
                     bool confirmed,
                     double settle_seconds = 0.5,
                     ClockFn clock = default_monotonic_seconds);

    bool is_active() const { return active_; }
    std::optional<uint16_t> current_x() const { return current_x_; }
    std::optional<uint16_t> current_y() const { return current_y_; }
    double ready_at_seconds() const { return ready_at_sec_; }

    uint16_t original_target_setpoint() const { return original_target_setpoint_; }
    uint16_t original_reference_setpoint() const { return original_reference_setpoint_; }
    uint8_t original_target_mode() const { return original_target_mode_; }
    uint8_t original_reference_mode() const { return original_reference_mode_; }
    const std::vector<std::string>& restore_errors() const { return restore_errors_; }

    void select(uint16_t x);
    void adjust(uint16_t y);
    void record(const BrightnessSample& reference_sample, const BrightnessSample& target_sample);
    std::vector<std::string> stop();

private:
    void require_active() const;
    static void write_and_verify_setpoint(SetpointDevice& dev, uint16_t value);
    static void write_and_verify_mode(SetpointDevice& dev, uint8_t mode);
    void check_modes() const;

    std::shared_ptr<SetpointDevice> target_;
    std::shared_ptr<SetpointDevice> reference_;
    std::map<uint16_t, uv::core::DacManualPoint>& points_;
    double settle_seconds_ = 0.5;
    ClockFn clock_;

    bool active_ = false;
    std::optional<uint16_t> current_x_;
    std::optional<uint16_t> current_y_;
    double ready_at_sec_ = 0.0;

    uint16_t original_target_setpoint_ = 0;
    uint16_t original_reference_setpoint_ = 0;
    uint8_t original_target_mode_ = 0;
    uint8_t original_reference_mode_ = 0;
    std::vector<std::string> restore_errors_;
};

class SessionStartError : public std::runtime_error {
public:
    SessionStartError(const std::string& msg, std::vector<std::string> restore_errors)
        : std::runtime_error(msg), restore_errors_(std::move(restore_errors)) {}

    const std::vector<std::string>& restore_errors() const { return restore_errors_; }

private:
    std::vector<std::string> restore_errors_;
};

}  // namespace uv::dac
