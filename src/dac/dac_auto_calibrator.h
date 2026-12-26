#pragma once

#include "core/dac_calibration.h"
#include "dac/dac_session.h"

#include <atomic>
#include <cstdint>
#include <functional>
#include <map>
#include <optional>
#include <string>
#include <vector>

namespace uv::dac {

struct AutoCalibrationOptions {
    size_t sweep_point_count = 33;          // 17 / 33 / 65
    int steady_frame_count = 5;             // Number of distinct post-settle frames averaged
    int discard_initial_frames = 1;         // Transition frames dropped after settle
    double max_frame_jitter = 1.5;          // Soft warning threshold for temporal peak-to-peak jitter
    double brightness_tolerance = 0.5;      // Target |target_mean - desired_mean| for closed-loop refinement
    bool enable_closed_loop_refine = true;  // Run secant/bisection refinement after sweep inversion
    int max_refine_iterations = 8;          // Max refinement steps inside bracketed interval (8 covers 1-LSB bisection on 256 codes)
    double sample_timeout_sec = 4.0;        // Max wait to collect steady frames per step
    int poll_interval_ms = 20;              // Sleep interval when waiting for new frames (0 in unit tests)
    bool use_point_source_roi = false;      // Use local point-source ROI mean instead of whole-frame mean
    PointSourceAnalysisOptions point_source;
};

enum class LightAdjustAction {
    Retry,
    ProceedAnyway,
    Cancel,
};

struct LightAdjustRequest {
    uint16_t x = 0;
    int node_index = 0;
    PointSourceState state = PointSourceState::Valid;
    BrightnessSample sample;
};

using LightAdjustCallbackFn = std::function<LightAdjustAction(const LightAdjustRequest&)>;

struct AutoProgress {
    int completed_steps = 0;
    int total_steps = 1;
    std::string stage;   // "ref_sweep", "target_sweep", "invert", "refine", "verify"
    std::string detail;
    std::optional<uint16_t> current_x;
};

struct AutoCalibrationReport {
    uv::core::SweepInvertResult sweep_result;
    std::array<double, uv::core::kDacNodeCount> desired_brightness = {};
    int refined_nodes = 0;
    double max_abs_error = 0.0;
    double rmse = 0.0;
    std::vector<std::string> warnings;
};

struct SinglePointRefineResult {
    uint16_t x = 0;
    uint16_t best_y = 0;
    double desired_brightness = 0.0;
    double measured_brightness = 0.0;
    int iterations = 0;
    uv::core::DacSaturationFlag saturation = uv::core::DacSaturationFlag::None;
    bool converged = false;
};

struct VerificationNodeResult {
    uint16_t x = 0;
    double reference_mean = 0.0;
    double target_mean = 0.0;
    double error = 0.0;  // target_mean - reference_mean
    bool passed = false;
};

struct VerificationReport {
    uv::core::DacReferenceMode mode = uv::core::DacReferenceMode::DualCamera;
    double tolerance = 1.5;
    std::vector<VerificationNodeResult> nodes;
    double max_abs_error = 0.0;
    double mean_abs_error = 0.0;
    double rmse = 0.0;
    bool all_passed = false;
    std::vector<std::string> restore_errors;
};

struct SteadySampleResult {
    BrightnessSample sample;
    int frame_count = 0;
    double temporal_span = 0.0;  // max - min across collected frames
    bool high_jitter = false;
};

/**
 * Pure sampling callback returning the latest available BrightnessSample for a camera
 * (target or reference). Must be thread-safe.
 */
using SampleProviderFn = std::function<std::optional<BrightnessSample>()>;
using ProgressCallbackFn = std::function<void(const AutoProgress&)>;
using SleepMsFn = std::function<void(int)>;

class CalibrationCancelledError : public std::runtime_error {
public:
    CalibrationCancelledError() : std::runtime_error("已取消自动标定操作。") {}
};

/**
 * Collects N distinct post-settle frames from a SampleProviderFn and computes the temporal mean.
 * Rejects stale samples or timeouts; honors `cancel_flag`.
 */
SteadySampleResult collect_steady_sample(
    const SampleProviderFn& provider,
    double ready_at_sec,
    const AutoCalibrationOptions& opts,
    const std::atomic<bool>& cancel_flag,
    const ManualDacSession::ClockFn& clock = ManualDacSession::default_monotonic_seconds,
    const SleepMsFn& sleep_fn = nullptr);

/**
 * Automated DAC calibration and post-deploy verification engine built on top of ManualDacSession.
 * Completely independent of Qt UI widgets so it can be thoroughly tested with simulated cameras.
 */
class DacAutoCalibrator {
public:
    DacAutoCalibrator(SampleProviderFn target_sampler,
                      SampleProviderFn reference_sampler = nullptr,
                      ManualDacSession::ClockFn clock = ManualDacSession::default_monotonic_seconds,
                      SleepMsFn sleep_fn = nullptr);

    /**
     * Full automatic calibration inside an active ManualDacSession:
     *  - Dual-camera mode (`session.is_dual_camera()`):
     *      1) Sweep reference camera across 17 nodes to measure L_ref(x_k)
     *      2) Sweep target camera across N codes (under CALIBRATION_LINEAR) to measure L_tgt(y)
     *      3) Isotonic PAVA + monotone inversion -> initial 17-node y(x_k)
     *      4) Optional closed-loop secant/bisection refinement against live reference brightness
     *  - Single-camera mode (`!session.is_dual_camera()`):
     *      Uses `target_curve` for L*(x_k), skips reference sweep, performs steps 2-4 against L*(x_k).
     *
     * Updates `points_store` in place (guaranteeing monotonic non-decreasing y across all 17 nodes).
     */
    AutoCalibrationReport run_auto_calibration(
        ManualDacSession& session,
        std::map<uint16_t, uv::core::DacManualPoint>& points_store,
        const AutoCalibrationOptions& opts,
        const std::atomic<bool>& cancel_flag,
        const std::optional<uv::core::TargetBrightnessCurve>& target_curve = std::nullopt,
        const ProgressCallbackFn& on_progress = nullptr,
        const LightAdjustCallbackFn& on_light_adjust = nullptr);

    /**
     * Closed-loop refinement for a single node x (already selected or specified) inside an active session.
     * Brackets `desired_brightness` by stepping across 256-code gear nodes (e.g. 1024 -> 1280 -> 1536),
     * then refines inside the bracketed interval via linear interpolation with bisection fallback.
     * Leaves the session parked at the best found y and optionally records it to `points_store`.
     */
    SinglePointRefineResult refine_single_node(
        ManualDacSession& session,
        uint16_t x,
        double desired_brightness,
        uint16_t initial_y,
        const AutoCalibrationOptions& opts,
        const std::atomic<bool>& cancel_flag,
        double local_slope_hint = 0.0,
        uint16_t min_y_bound = 0,
        uint16_t max_y_bound = 4095,
        double min_ready_at_sec = 0.0);

    /**
     * Post-deployment consistency verification in NORMAL mode (outside any active calibration session).
     * Verifies both devices are in NORMAL mode, backs up original setpoints, sweeps `test_codes`
     * (default 9 codes including non-node midpoints), computes brightness residuals, and restores
     * original setpoints even on error or cancellation.
     */
    VerificationReport run_normal_mode_verification(
        const std::shared_ptr<SetpointDevice>& target,
        const std::shared_ptr<SetpointDevice>& reference,
        const std::optional<uv::core::TargetBrightnessCurve>& target_curve,
        const std::vector<uint16_t>& test_codes,
        double settle_seconds,
        double pass_tolerance,
        const AutoCalibrationOptions& opts,
        const std::atomic<bool>& cancel_flag,
        const ProgressCallbackFn& on_progress = nullptr);

    static std::vector<uint16_t> default_verification_codes();

private:
    SampleProviderFn target_sampler_;
    SampleProviderFn reference_sampler_;
    ManualDacSession::ClockFn clock_;
    SleepMsFn sleep_fn_;
};

}  // namespace uv::dac
