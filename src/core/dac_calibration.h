#pragma once

#include <array>
#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <vector>

namespace uv::core {

inline constexpr size_t kDacNodeCount = 17;
inline constexpr size_t kDacLutSize = 4096;
inline constexpr std::array<uint16_t, kDacNodeCount> kDacNodeX = {
    0, 256, 512, 768, 1024, 1280, 1536, 1792, 2048,
    2304, 2560, 2816, 3072, 3328, 3584, 3840, 4095,
};

enum class DacReferenceMode {
    DualCamera = 0,
    TargetCurve = 1,
};

enum class DacPointSource {
    Manual = 0,
    AutoSweep = 1,
    AutoRefined = 2,
};

enum class DacSaturationFlag {
    None = 0,
    ClampedLow = 1,
    ClampedHigh = 2,
};

struct DacManualPoint {
    uint16_t x = 0;
    uint16_t y = 0;
    double reference_mean = 0.0;
    double target_mean = 0.0;
    std::string recorded_utc;
    DacPointSource source = DacPointSource::Manual;
    DacSaturationFlag saturation = DacSaturationFlag::None;

    void validate() const;
    double error() const { return target_mean - reference_mean; }
};

enum class TargetCurveKind {
    Linear = 0,
    Gamma = 1,
    CustomNodes = 2,
};

/**
 * Target brightness curve L*(x) for unifying multiple cameras onto a single absolute
 * brightness standard (in 0..255 grayscale domain).
 */
struct TargetBrightnessCurve {
    std::string name = "标准线性目标曲线";
    TargetCurveKind kind = TargetCurveKind::Linear;
    double min_brightness = 15.0;
    double max_brightness = 230.0;
    double gamma = 1.0;
    std::array<double, kDacNodeCount> node_brightness = {};

    static TargetBrightnessCurve make_linear(double min_l = 15.0,
                                             double max_l = 230.0,
                                             const std::string& name = "标准线性目标曲线");
    static TargetBrightnessCurve make_gamma(double min_l,
                                            double max_l,
                                            double gamma,
                                            const std::string& name = "Gamma 目标曲线");
    static TargetBrightnessCurve from_node_brightness(const std::array<double, kDacNodeCount>& nodes,
                                                      const std::string& name = "自定义目标亮度曲线");

    void validate() const;
    double evaluate(uint16_t x) const;
    std::array<double, kDacNodeCount> evaluate_nodes() const;

    std::string to_json_string() const;
    static TargetBrightnessCurve from_json_string(const std::string& json_text);
};

struct DacResponseSample {
    uint16_t code = 0;      // Raw DAC output code y in [0, 4095] (under CALIBRATION_LINEAR)
    double brightness = 0.0;
    double stddev = 0.0;
};

struct SweepInvertResult {
    std::map<uint16_t, DacManualPoint> points;
    std::vector<DacResponseSample> monotone_response;
    bool had_non_monotonic_raw = false;
    double max_raw_drop = 0.0;
    size_t saturated_low_count = 0;
    size_t saturated_high_count = 0;
    double response_min_brightness = 0.0;
    double response_max_brightness = 0.0;
};

struct DacExportMetadata {
    DacReferenceMode reference_mode = DacReferenceMode::DualCamera;
    int steady_frames = 1;
    std::string target_curve_name;
    std::optional<double> verified_max_abs_error;
    std::optional<double> verified_rmse;
};

/**
 * Sweep target output codes, including 0 and max_code. Logical X nodes stay fixed.
 */
std::vector<uint16_t> build_dac_sweep_codes(size_t count = 33, uint16_t max_code = 4095);

/**
 * Pool Adjacent Violators Algorithm (PAVA) isotonic non-decreasing regression on response samples.
 * Samples are sorted by `code` (duplicates averaged). Returns smoothed non-decreasing curve plus
 * diagnostic metrics on the raw drop magnitude.
 */
std::vector<DacResponseSample> isotonic_regression_response(
    const std::vector<DacResponseSample>& raw_samples,
    bool* had_drop_out = nullptr,
    double* max_drop_out = nullptr);

/**
 * Invert target camera's monotonic brightness response L_tgt(y) against 17 desired target
 * brightness values L*(x_k) to compute an initial monotonic 17-node transfer curve y(x_k).
 */
SweepInvertResult invert_response_to_dac_points(
    const std::vector<DacResponseSample>& raw_target_response,
    const std::array<double, kDacNodeCount>& desired_brightness_at_nodes,
    const std::string& recorded_utc = "");

/**
 * Enforce non-decreasing monotonicity on 17 points by clamping any local dip up to previous y,
 * or returning the first offending pair if validation-only is preferred.
 */
void enforce_monotonic_y(std::map<uint16_t, DacManualPoint>& points);

/**
 * Validate 17 manual points (fixed NODE_X, monotonic non-decreasing y in [0, 4095])
 * and compute the 4096-entry LUT using exact integer half-up linear interpolation.
 */
std::array<uint16_t, kDacLutSize> interpolate_dac_lut(const std::map<uint16_t, DacManualPoint>& points);

/**
 * Serialize the 4096-entry LUT to little-endian uint16 binary (8192 bytes).
 */
std::vector<uint8_t> serialize_dac_lut_bin(const std::array<uint16_t, kDacLutSize>& lut);

/**
 * Export complete dac-lut.zip bundle (curve.bin, curve.csv, curve.json)
 * byte-compatible with the Python implementation when `extra_meta` is nullptr.
 */
std::vector<uint8_t> export_dac_lut_zip(const std::string& target_identity,
                                        const std::string& reference_identity,
                                        const std::map<uint16_t, DacManualPoint>& points,
                                        const std::string& created_utc = "",
                                        const DacExportMetadata* extra_meta = nullptr);

}  // namespace uv::core
