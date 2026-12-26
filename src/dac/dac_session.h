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
#include <utility>
#include <vector>

namespace uv::dac {

inline constexpr uint8_t kDacModeNormal = 0;
inline constexpr uint8_t kDacModeCalibrationLinear = 1;
inline constexpr const char* kDacModeProtocol = "dac-mode-v1";

enum class PointSourceState {
    Valid,
    NoSpot,
    MultipleSpots,
    AreaTooLarge,
};

struct PointSourceAnalysisOptions {
    double min_threshold = 35.0;
    double bg_delta_threshold = 25.0;
    double max_threshold = 128.0;
    int min_spot_area = 9;
    double max_bright_area_ratio = 0.05;
    int min_roi_radius = 24;
    double roi_radius_fraction = 1.0 / 20.0;
};

struct BrightnessSample {
    double mean = 0.0;
    double captured_at_sec = 0.0;  // monotonic seconds
    double stddev = 0.0;
    double clipped_low_ratio = 0.0;
    double clipped_high_ratio = 0.0;
    bool has_point_source_metrics = false;
    double roi_mean = 0.0;
    int spot_count = 0;
    double bright_area_ratio = 0.0;
    double largest_spot_ratio = 0.0;
    int roi_x = 0;
    int roi_y = 0;
    int roi_width = 0;
    int roi_height = 0;
};

double active_brightness(const BrightnessSample& sample, bool use_roi);

PointSourceState evaluate_point_source(const BrightnessSample& sample,
                                       const PointSourceAnalysisOptions& opts = {});

void analyze_point_source_frame(const uint8_t* gray,
                                int width,
                                int height,
                                int stride_bytes,
                                BrightnessSample& sample_out,
                                const PointSourceAnalysisOptions& opts = {},
                                std::optional<std::pair<double, double>> fallback_center = std::nullopt);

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
    virtual uint16_t read_calibration_max() = 0;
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
    std::optional<uint16_t> calibration_max; // Optional on NORMAL-only reference cameras.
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
 * DAC brightness calibration session supporting both:
 *  - Dual-camera real-time reference mode (`reference != nullptr`)
 *  - Single-camera target brightness curve mode (`reference == nullptr`)
 *
 * Guarantees:
 * - Backs up target (and reference if present) original setpoint and mode before the first write.
 * - Rejects residual linear mode (requires explicit "恢复正常模式" first).
 * - Switches ONLY the target device to CALIBRATION_LINEAR (1), verifying reference stays NORMAL (0).
 * - Verifies setpoint & mode readback on every select / adjust / record.
 * - Enforces capture-time monotonic freshness (captured_at >= ready_at and age <= 2.0 s).
 * - Independent best-effort restoration of both input & mode for every participating device on stop().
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
                     ClockFn clock = default_monotonic_seconds,
                     bool allow_single_target = false);

    bool is_active() const { return active_; }
    bool is_dual_camera() const { return reference_ != nullptr; }
    std::optional<uint16_t> current_x() const { return current_x_; }
    std::optional<uint16_t> current_y() const { return current_y_; }
    double ready_at_seconds() const { return ready_at_sec_; }
    double settle_seconds() const { return settle_seconds_; }
    void set_settle_seconds(double settle_seconds);

    uint16_t target_max() const { return target_max_; }
    uint16_t original_target_setpoint() const { return original_target_setpoint_; }
    uint16_t original_reference_setpoint() const { return original_reference_setpoint_; }
    uint8_t original_target_mode() const { return original_target_mode_; }
    uint8_t original_reference_mode() const { return original_reference_mode_; }
    const std::vector<std::string>& restore_errors() const { return restore_errors_; }

    /**
     * Select a standard 17-node reference input x.
     * In dual-camera mode, writes x to reference and initial y to target.
     * In single-camera mode, writes initial y to target (current_x_ still tracks logical setpoint x).
     */
    void select(uint16_t x);

    /**
     * Write arbitrary raw DAC output code y to target (under CALIBRATION_LINEAR),
     * used both during manual adjustment and during automated response sweep.
     * Unlike `adjust`, does not require `select(x)` to have been called first.
     */
    void write_target_raw(uint16_t y);

    /**
     * Write reference setpoint x (dual-camera mode only), used during reference sweep.
     */
    void write_reference_raw(uint16_t x);

    void adjust(uint16_t y);

    void record(const BrightnessSample& reference_sample, const BrightnessSample& target_sample);

    /**
     * Single-camera target-curve record: reference brightness is the mathematical/custom target L*(x),
     * and only `target_sample` is checked for freshness.
     */
    void record_target_only(double desired_brightness,
                            const BrightnessSample& target_sample,
                            uv::core::DacPointSource source = uv::core::DacPointSource::Manual,
                            uv::core::DacSaturationFlag saturation = uv::core::DacSaturationFlag::None);

    /**
     * Record a point with explicit source & saturation metadata (dual-camera mode).
     */
    void record_with_meta(const BrightnessSample& reference_sample,
                          const BrightnessSample& target_sample,
                          uv::core::DacPointSource source,
                          uv::core::DacSaturationFlag saturation);

    /**
     * Verify current hardware mode invariants (target LINEAR, reference NORMAL if dual).
     */
    void verify_modes_now();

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

    uint16_t target_max_ = 0;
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
