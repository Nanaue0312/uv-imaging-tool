#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>

#include "core/dac_calibration.h"
#include "core/frame_marker.h"
#include "dac/dac_auto_calibrator.h"
#include "dac/dac_session.h"

#include <algorithm>
#include <atomic>
#include <cmath>
#include <functional>
#include <limits>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>

namespace {

class MockSetpointDevice final : public uv::dac::SetpointDevice {
public:
    MockSetpointDevice(std::string id, uint16_t init_sp, uint8_t init_mode)
        : id_(std::move(id)), setpoint_(init_sp), mode_(init_mode) {}

    std::string identity() const override { return id_; }
    uint16_t read_setpoint() override { return setpoint_; }
    uint16_t read_calibration_max() override {
        if (!limit) throw std::runtime_error("XU 0x0E unavailable");
        return *limit;
    }
    std::optional<uint16_t> limit = 4095;
    void write_setpoint(uint16_t v) override {
        ++writes;
        if (fail_setpoint_write) throw std::runtime_error("simulated setpoint write failure");
        setpoint_ = tamper_readback ? static_cast<uint16_t>((v + 1) % 4096) : v;
    }
    uint8_t read_mode() override { return mode_; }
    void write_mode(uint8_t m) override {
        ++writes;
        if (fail_mode_write) throw std::runtime_error("simulated mode write failure");
        mode_ = m;
    }

    unsigned writes = 0;
    bool fail_setpoint_write = false;
    bool fail_mode_write = false;
    bool tamper_readback = false;

private:
    std::string id_;
    uint16_t setpoint_ = 0;
    uint8_t mode_ = 0;
};

}  // namespace

TEST_CASE("M3 ManualDacSession enforces backup, linear mode, freshness, and full restoration", "[m3][dac]") {
    double fake_time = 100.0;
    auto clock = [&]() { return fake_time; };

    auto target = std::make_shared<MockSetpointDevice>("usb:target-01", 1234, uv::dac::kDacModeNormal);
    auto ref = std::make_shared<MockSetpointDevice>("usb:ref-01", 2345, uv::dac::kDacModeNormal);
    std::map<uint16_t, uv::core::DacManualPoint> points;

    // 1. Must be confirmed
    REQUIRE_THROWS_AS(
        uv::dac::ManualDacSession(target, ref, points, false, 0.5, clock),
        std::invalid_argument);

    // 2. Reject duplicate device identity
    REQUIRE_THROWS_AS(
        uv::dac::ManualDacSession(target, target, points, true, 0.5, clock),
        std::invalid_argument);

    // 3. Reject residual linear mode before starting
    target->write_mode(uv::dac::kDacModeCalibrationLinear);
    REQUIRE_THROWS_AS(
        uv::dac::ManualDacSession(target, ref, points, true, 0.5, clock),
        std::invalid_argument);
    target->write_mode(uv::dac::kDacModeNormal);

    // 4. Normal lifecycle: target switches to CALIBRATION_LINEAR, reference stays NORMAL
    uv::dac::ManualDacSession session(target, ref, points, true, 0.5, clock);
    REQUIRE(session.is_active());
    REQUIRE(target->read_mode() == uv::dac::kDacModeCalibrationLinear);
    REQUIRE(ref->read_mode() == uv::dac::kDacModeNormal);

    // Select node x=512 -> both reference and target move to 512, ready_at = 100.5
    session.select(512);
    REQUIRE(ref->read_setpoint() == 512);
    REQUIRE(target->read_setpoint() == 512);
    REQUIRE(session.current_x() == 512);
    REQUIRE(session.current_y() == 512);

    // Adjust target to y=600 -> ready_at = 100.5
    session.adjust(600);
    REQUIRE(target->read_setpoint() == 600);
    REQUIRE(session.current_y() == 600);

    // Sample captured BEFORE settle deadline (100.4 < 100.5) must be rejected
    fake_time = 100.6;
    REQUIRE_THROWS_AS(
        session.record(uv::dac::BrightnessSample{88.0, 100.4}, uv::dac::BrightnessSample{88.2, 100.55}),
        std::invalid_argument);

    // Stale sample (> 2s old) must be rejected
    fake_time = 103.0;
    REQUIRE_THROWS_AS(
        session.record(uv::dac::BrightnessSample{88.0, 100.6}, uv::dac::BrightnessSample{88.2, 100.6}),
        std::invalid_argument);

    // Fresh post-settle sample succeeds
    fake_time = 101.0;
    session.record(uv::dac::BrightnessSample{88.0, 100.8}, uv::dac::BrightnessSample{88.1, 100.9});
    REQUIRE(points.size() == 1);
    REQUIRE(points.at(512).y == 600);
    REQUIRE(points.at(512).reference_mean == Catch::Approx(88.0));
    REQUIRE(points.at(512).target_mean == Catch::Approx(88.1));

    // Stop restores BOTH devices' original setpoints and modes cleanly
    const auto errs = session.stop();
    REQUIRE(errs.empty());
    REQUIRE_FALSE(session.is_active());
    REQUIRE(target->read_mode() == uv::dac::kDacModeNormal);
    REQUIRE(ref->read_mode() == uv::dac::kDacModeNormal);
    REQUIRE(target->read_setpoint() == 1234);
    REQUIRE(ref->read_setpoint() == 2345);
}

TEST_CASE("M3 ManualDacSession restores mode even if setpoint restore fails", "[m3][dac]") {
    double fake_time = 50.0;
    auto clock = [&]() { return fake_time; };

    auto target = std::make_shared<MockSetpointDevice>("usb:target-02", 500, uv::dac::kDacModeNormal);
    auto ref = std::make_shared<MockSetpointDevice>("usb:ref-02", 800, uv::dac::kDacModeNormal);
    std::map<uint16_t, uv::core::DacManualPoint> points;

    uv::dac::ManualDacSession session(target, ref, points, true, 0.2, clock);
    REQUIRE(target->read_mode() == uv::dac::kDacModeCalibrationLinear);

    // Force setpoint restore failure on target, verify mode STILL gets restored to NORMAL
    target->fail_setpoint_write = true;
    const auto errs = session.stop();
    REQUIRE(errs.size() == 1);
    REQUIRE(target->read_mode() == uv::dac::kDacModeNormal);
    REQUIRE(ref->read_mode() == uv::dac::kDacModeNormal);
    REQUIRE(ref->read_setpoint() == 800);
}

TEST_CASE("M3 ManualDacSession calibrates all 17 nodes including 3072..4095 and exports full LUT", "[m3][dac]") {
    double fake_time = 200.0;
    auto clock = [&]() { return fake_time; };

    auto target = std::make_shared<MockSetpointDevice>("usb:target-17", 1024, uv::dac::kDacModeNormal);
    auto ref = std::make_shared<MockSetpointDevice>("usb:ref-17", 1024, uv::dac::kDacModeNormal);
    std::map<uint16_t, uv::core::DacManualPoint> points;

    uv::dac::ManualDacSession session(target, ref, points, true, 0.25, clock);
    REQUIRE(session.is_active());

    for (uint16_t x : uv::core::kDacNodeX) {
        session.select(x);
        REQUIRE(session.is_active());
        REQUIRE(ref->read_setpoint() == x);
        REQUIRE(target->read_setpoint() == x);
        const uint16_t y = static_cast<uint16_t>(std::min<int>(4095, static_cast<int>(x)));
        session.adjust(y);
        fake_time += 0.5;
        session.record(
            uv::dac::BrightnessSample{100.0, fake_time - 0.05},
            uv::dac::BrightnessSample{100.1, fake_time - 0.05});
    }

    REQUIRE(points.size() == uv::core::kDacNodeCount);
    REQUIRE(points.count(3072) == 1);
    REQUIRE(points.count(4095) == 1);

    const auto lut = uv::core::interpolate_dac_lut(points);
    REQUIRE(lut[0] == 0);
    REQUIRE(lut[3072] == 3072);
    REQUIRE(lut[4095] == 4095);

    const auto errs = session.stop();
    REQUIRE(errs.empty());
    REQUIRE(target->read_mode() == uv::dac::kDacModeNormal);
    REQUIRE(ref->read_mode() == uv::dac::kDacModeNormal);
    REQUIRE(target->read_setpoint() == 1024);
    REQUIRE(ref->read_setpoint() == 1024);
}

namespace {

/**
 * Simulated nonlinear DAC camera supporting both CALIBRATION_LINEAR (raw output = setpoint)
 * and NORMAL (output = deployed LUT[setpoint]) modes with configurable hardware response curve.
 */
class SimulatedDacCamera final : public uv::dac::SetpointDevice {
public:
    using ResponseFn = std::function<double(uint16_t raw_dac_code)>;

    SimulatedDacCamera(std::string id, uint16_t init_sp, ResponseFn response_fn)
        : id_(std::move(id)), setpoint_(init_sp), response_fn_(std::move(response_fn)) {
        for (size_t i = 0; i < uv::core::kDacLutSize; ++i) {
            normal_lut_[i] = static_cast<uint16_t>(i);
        }
    }

    std::string identity() const override { return id_; }
    uint16_t read_setpoint() override { return setpoint_; }
    void write_setpoint(uint16_t v) override {
        setpoint_ = v;
        write_history.push_back(v);
    }
    uint16_t read_calibration_max() override { return limit; }
    uint16_t limit = 4095;
    uint8_t read_mode() override { return mode_; }
    void write_mode(uint8_t m) override { mode_ = m; }

    void deploy_lut(const std::array<uint16_t, uv::core::kDacLutSize>& lut) { normal_lut_ = lut; }

    double current_brightness() const {
        const uint16_t effective_code =
            (mode_ == uv::dac::kDacModeCalibrationLinear) ? setpoint_ : normal_lut_[setpoint_];
        return std::clamp(response_fn_(effective_code), 0.0, 255.0);
    }

    std::vector<uint16_t> write_history;

private:
    std::string id_;
    uint16_t setpoint_ = 0;
    uint8_t mode_ = uv::dac::kDacModeNormal;
    ResponseFn response_fn_;
    std::array<uint16_t, uv::core::kDacLutSize> normal_lut_{};
};

}  // namespace

TEST_CASE("M3 PAVA isotonic regression, TargetBrightnessCurve JSON round-trip, and boundary saturation", "[m3][dac][auto]") {
    // 1. TargetBrightnessCurve round-trip
    const auto gamma_curve = uv::core::TargetBrightnessCurve::make_gamma(18.0, 226.0, 1.25, "产线统一基准");
    const auto json_str = gamma_curve.to_json_string();
    const auto loaded = uv::core::TargetBrightnessCurve::from_json_string(json_str);
    REQUIRE(loaded.name == "产线统一基准");
    REQUIRE(loaded.kind == uv::core::TargetCurveKind::Gamma);
    REQUIRE(loaded.evaluate(0) == Catch::Approx(18.0));
    REQUIRE(loaded.evaluate(4095) == Catch::Approx(226.0));
    REQUIRE(loaded.evaluate(2048) == Catch::Approx(gamma_curve.evaluate(2048)).margin(1e-6));

    // 2. PAVA smooths local measurement noise dips into non-decreasing response
    std::vector<uv::core::DacResponseSample> noisy = {
        {0, 20.0, 0.2},
        {512, 42.0, 0.2},
        {1024, 40.5, 0.2},  // dip of 1.5
        {2048, 120.0, 0.2},
        {3072, 185.0, 0.2},
        {4095, 220.0, 0.2},
    };
    bool had_drop = false;
    double max_drop = 0.0;
    const auto mono = uv::core::isotonic_regression_response(noisy, &had_drop, &max_drop);
    REQUIRE(had_drop);
    REQUIRE(max_drop == Catch::Approx(1.5));
    for (size_t i = 1; i < mono.size(); ++i) {
        REQUIRE(mono[i].brightness >= mono[i - 1].brightness - 1e-9);
    }

    // 3. Inversion detects both dark and bright saturation and produces strictly monotonic 17 nodes
    const auto wide_curve = uv::core::TargetBrightnessCurve::make_linear(5.0, 245.0);
    const auto inv = uv::core::invert_response_to_dac_points(noisy, wide_curve.evaluate_nodes(), "2026-12-18T00:00:00+00:00");
    REQUIRE(inv.points.size() == uv::core::kDacNodeCount);
    REQUIRE(inv.saturated_low_count >= 1);
    REQUIRE(inv.saturated_high_count >= 1);
    REQUIRE(inv.points.at(0).saturation == uv::core::DacSaturationFlag::ClampedLow);
    REQUIRE(inv.points.at(4095).saturation == uv::core::DacSaturationFlag::ClampedHigh);
    REQUIRE_NOTHROW(uv::core::interpolate_dac_lut(inv.points));
}

TEST_CASE("M3 DacAutoCalibrator aligns multiple hardware-divergent cameras to matching brightness", "[m3][dac][auto]") {
    double fake_time = 1000.0;
    auto clock = [&]() { return fake_time; };
    auto sleeper = [&](int) { fake_time += 0.05; };

    // Three cameras with very different hardware brightness responses:
    //  - Camera A (Reference): sub-linear gamma 0.85, range [14, 232]
    //  - Camera B (Target 1):  super-linear gamma 1.40, range [10, 242]
    //  - Camera C (Target 2):  S-curve + offset, range [8, 246]
    auto cam_ref = std::make_shared<SimulatedDacCamera>("usb:cam-ref", 1000, [](uint16_t y) {
        return 14.0 + 218.0 * std::pow(static_cast<double>(y) / 4095.0, 0.85);
    });
    auto cam_b = std::make_shared<SimulatedDacCamera>("usb:cam-b", 1200, [](uint16_t y) {
        return 10.0 + 232.0 * std::pow(static_cast<double>(y) / 4095.0, 1.40);
    });
    auto cam_c = std::make_shared<SimulatedDacCamera>("usb:cam-c", 800, [](uint16_t y) {
        const double t = static_cast<double>(y) / 4095.0;
        const double s = 0.65 * std::pow(t, 0.7) + 0.35 * std::pow(t, 1.8);
        return 8.0 + 238.0 * s;
    });

    auto make_sampler = [&](const std::shared_ptr<SimulatedDacCamera>& cam) {
        return [&, cam]() -> std::optional<uv::dac::BrightnessSample> {
            fake_time += 0.04;
            uv::dac::BrightnessSample s;
            s.mean = cam->current_brightness();
            s.captured_at_sec = fake_time;
            s.stddev = 0.3;
            return s;
        };
    };

    uv::dac::AutoCalibrationOptions opts;
    opts.sweep_point_count = 33;
    opts.steady_frame_count = 3;
    opts.discard_initial_frames = 1;
    opts.brightness_tolerance = 0.4;
    opts.enable_closed_loop_refine = true;
    opts.poll_interval_ms = 0;

    std::atomic<bool> cancel{false};

    // Scenario 1: Dual-camera mode aligns cam_b -> cam_ref
    {
        std::map<uint16_t, uv::core::DacManualPoint> points_b;
        uv::dac::ManualDacSession session(cam_b, cam_ref, points_b, true, 0.2, clock);
        uv::dac::DacAutoCalibrator cal(make_sampler(cam_b), make_sampler(cam_ref), clock, sleeper);
        const auto rep = cal.run_auto_calibration(session, points_b, opts, cancel);
        REQUIRE(points_b.size() == uv::core::kDacNodeCount);
        REQUIRE(rep.refined_nodes == static_cast<int>(uv::core::kDacNodeCount));
        REQUIRE(rep.max_abs_error <= 0.6);

        const auto lut_b = uv::core::interpolate_dac_lut(points_b);
        REQUIRE(session.stop().empty());
        REQUIRE(cam_b->read_mode() == uv::dac::kDacModeNormal);
        REQUIRE(cam_b->read_setpoint() == 1200);
        REQUIRE(cam_ref->read_setpoint() == 1000);

        // Deploy LUT to cam_b and run NORMAL-mode verification across nodes + midpoints
        cam_b->deploy_lut(lut_b);
        const auto verify = cal.run_normal_mode_verification(
            cam_b, cam_ref, std::nullopt,
            uv::dac::DacAutoCalibrator::default_verification_codes(),
            0.2, 2.8, opts, cancel);
        INFO("max_abs_error=" << verify.max_abs_error << " rmse=" << verify.rmse);
        REQUIRE(verify.all_passed);
        REQUIRE(verify.rmse <= 1.0);
        // On the 17 calibrated nodes themselves, error should be <= 0.6
        for (uint16_t x : uv::core::kDacNodeX) {
            cam_b->write_setpoint(x);
            cam_ref->write_setpoint(x);
            REQUIRE(std::abs(cam_b->current_brightness() - cam_ref->current_brightness()) <= 0.6);
        }
        cam_b->write_setpoint(1200);
        cam_ref->write_setpoint(1000);
        REQUIRE(cam_b->read_setpoint() == 1200);
        REQUIRE(cam_ref->read_setpoint() == 1000);
    }

    // Scenario 2: Single-camera TargetCurve mode aligns cam_b AND cam_c to the SAME unified L*(x)
    {
        const auto unified_curve = uv::core::TargetBrightnessCurve::make_linear(20.0, 225.0, "产线统一线性基准");

        auto calibrate_to_curve = [&](const std::shared_ptr<SimulatedDacCamera>& cam) {
            std::map<uint16_t, uv::core::DacManualPoint> pts;
            uv::dac::ManualDacSession session(cam, nullptr, pts, true, 0.2, clock, /*allow_single_target=*/true);
            REQUIRE_FALSE(session.is_dual_camera());
            uv::dac::DacAutoCalibrator cal(make_sampler(cam), nullptr, clock, sleeper);
            const auto rep = cal.run_auto_calibration(session, pts, opts, cancel, unified_curve);
            REQUIRE(pts.size() == uv::core::kDacNodeCount);
            REQUIRE(rep.max_abs_error <= 0.6);
            const auto lut = uv::core::interpolate_dac_lut(pts);
            REQUIRE(session.stop().empty());
            REQUIRE(cam->read_mode() == uv::dac::kDacModeNormal);
            cam->deploy_lut(lut);
        };

        calibrate_to_curve(cam_b);
        calibrate_to_curve(cam_c);

        // Verify cam_b and cam_c now produce almost identical brightness at every setpoint x!
        for (uint16_t x : uv::core::kDacNodeX) {
            cam_b->write_setpoint(x);
            cam_c->write_setpoint(x);
            const double lb = cam_b->current_brightness();
            const double lc = cam_c->current_brightness();
            const double target_l = unified_curve.evaluate(x);
            REQUIRE(std::abs(lb - target_l) <= 0.6);
            REQUIRE(std::abs(lc - target_l) <= 0.6);
            REQUIRE(std::abs(lb - lc) <= 0.8);
        }

        // Also test single-camera NORMAL-mode verification report (including midpoints between nodes)
        uv::dac::DacAutoCalibrator cal_c(make_sampler(cam_c), nullptr, clock, sleeper);
        const auto verify_c = cal_c.run_normal_mode_verification(
            cam_c, nullptr, unified_curve,
            uv::dac::DacAutoCalibrator::default_verification_codes(),
            0.2, 2.5, opts, cancel);
        INFO("single-camera max_abs_error=" << verify_c.max_abs_error << " rmse=" << verify_c.rmse);
        REQUIRE(verify_c.all_passed);
        REQUIRE(verify_c.rmse <= 1.0);
    }
}

TEST_CASE("M3 DacAutoCalibrator honors mid-sweep cancellation cleanly", "[m3][dac][auto]") {
    double fake_time = 500.0;
    auto clock = [&]() { return fake_time; };
    auto sleeper = [&](int) { fake_time += 0.05; };

    auto cam = std::make_shared<SimulatedDacCamera>("usb:cam-cancel", 777, [](uint16_t y) {
        return 10.0 + 220.0 * (static_cast<double>(y) / 4095.0);
    });
    std::map<uint16_t, uv::core::DacManualPoint> pts;
    uv::dac::ManualDacSession session(cam, nullptr, pts, true, 0.1, clock, true);

    std::atomic<bool> cancel{false};
    int sample_calls = 0;
    auto sampler = [&]() -> std::optional<uv::dac::BrightnessSample> {
        fake_time += 0.04;
        if (++sample_calls >= 6) {
            cancel.store(true);
        }
        return uv::dac::BrightnessSample{cam->current_brightness(), fake_time};
    };

    uv::dac::AutoCalibrationOptions opts;
    opts.sweep_point_count = 17;
    opts.steady_frame_count = 2;
    opts.poll_interval_ms = 0;

    uv::dac::DacAutoCalibrator cal(sampler, nullptr, clock, sleeper);
    const auto curve = uv::core::TargetBrightnessCurve::make_linear(15.0, 220.0);
    REQUIRE_THROWS_AS(
        cal.run_auto_calibration(session, pts, opts, cancel, curve),
        uv::dac::CalibrationCancelledError);
    // Session remains active for user decision, and stopping restores original setpoint & mode cleanly
    REQUIRE(session.is_active());
    REQUIRE(session.stop().empty());
    REQUIRE(cam->read_mode() == uv::dac::kDacModeNormal);
    REQUIRE(cam->read_setpoint() == 777);
}

TEST_CASE("M3 DacAutoCalibrator refine_single_node brackets by 256-code gears before refining interval", "[m3][dac][auto]") {
    double fake_time = 2000.0;
    auto clock = [&]() { return fake_time; };
    auto sleeper = [&](int) { fake_time += 0.05; };

    auto response_fn = [](uint16_t y) {
        return 10.0 + 220.0 * std::pow(static_cast<double>(y) / 4095.0, 1.3);
    };
    auto cam = std::make_shared<SimulatedDacCamera>("usb:cam-gear", 1024, response_fn);
    auto make_sampler = [&]() {
        return [&]() -> std::optional<uv::dac::BrightnessSample> {
            fake_time += 0.04;
            return uv::dac::BrightnessSample{cam->current_brightness(), fake_time};
        };
    };

    uv::dac::AutoCalibrationOptions opts;
    opts.steady_frame_count = 2;
    opts.discard_initial_frames = 1;
    opts.brightness_tolerance = 0.5;
    opts.max_refine_iterations = 8;
    opts.poll_interval_ms = 0;

    std::atomic<bool> cancel{false};
    std::map<uint16_t, uv::core::DacManualPoint> pts;
    uv::dac::ManualDacSession session(cam, nullptr, pts, true, 0.1, clock, /*allow_single_target=*/true);
    uv::dac::DacAutoCalibrator cal(make_sampler(), nullptr, clock, sleeper);

    // 1. Upward bracketing from 1024 -> target at y ≈ 1420 (inside [1280, 1536])
    {
        const double desired = response_fn(1420);
        cam->write_history.clear();
        const auto res = cal.refine_single_node(session, 1024, desired, 1024, opts, cancel);
        REQUIRE(cam->write_history.size() >= 4);
        REQUIRE(cam->write_history[0] == 1024);
        REQUIRE(cam->write_history[1] == 1280);
        REQUIRE(cam->write_history[2] == 1536);
        for (size_t i = 3; i < cam->write_history.size(); ++i) {
            REQUIRE(cam->write_history[i] > 1280);
            REQUIRE(cam->write_history[i] < 1536);
        }
        REQUIRE(res.converged);
        REQUIRE(res.saturation == uv::core::DacSaturationFlag::None);
        REQUIRE(std::abs(res.measured_brightness - desired) <= opts.brightness_tolerance);
    }

    // 2. Downward bracketing from 1024 -> target at y ≈ 640 (inside [512, 768])
    {
        const double desired = response_fn(640);
        cam->write_history.clear();
        const auto res = cal.refine_single_node(session, 1024, desired, 1024, opts, cancel);
        REQUIRE(cam->write_history.size() >= 4);
        REQUIRE(cam->write_history[0] == 1024);
        REQUIRE(cam->write_history[1] == 768);
        REQUIRE(cam->write_history[2] == 512);
        for (size_t i = 3; i < cam->write_history.size(); ++i) {
            REQUIRE(cam->write_history[i] > 512);
            REQUIRE(cam->write_history[i] < 768);
        }
        REQUIRE(res.converged);
        REQUIRE(res.saturation == uv::core::DacSaturationFlag::None);
        REQUIRE(std::abs(res.measured_brightness - desired) <= opts.brightness_tolerance);
    }

    // 3. High boundary saturation -> ClampedHigh at 4095
    {
        const double desired = 250.0;
        cam->write_history.clear();
        const auto res = cal.refine_single_node(session, 3840, desired, 3840, opts, cancel);
        REQUIRE(res.best_y == 4095);
        REQUIRE_FALSE(res.converged);
        REQUIRE(res.saturation == uv::core::DacSaturationFlag::ClampedHigh);
    }

    // 4. Low boundary saturation -> ClampedLow at 0
    {
        const double desired = 2.0;
        cam->write_history.clear();
        const auto res = cal.refine_single_node(session, 256, desired, 256, opts, cancel);
        REQUIRE(res.best_y == 0);
        REQUIRE_FALSE(res.converged);
        REQUIRE(res.saturation == uv::core::DacSaturationFlag::ClampedLow);
    }

    REQUIRE(session.stop().empty());
}

TEST_CASE("M3 ManualDacSession allows updating settle_seconds while active", "[m3][dac]") {
    double fake_time = 200.0;
    auto clock = [&]() { return fake_time; };

    auto target = std::make_shared<MockSetpointDevice>("usb:target-01", 100, uv::dac::kDacModeNormal);
    auto ref = std::make_shared<MockSetpointDevice>("usb:ref-01", 200, uv::dac::kDacModeNormal);
    std::map<uint16_t, uv::core::DacManualPoint> points;

    uv::dac::ManualDacSession session(target, ref, points, true, 0.35, clock);
    REQUIRE(session.settle_seconds() == Catch::Approx(0.35));

    // Invalid inputs throw and leave previous settle_seconds unchanged
    REQUIRE_THROWS_AS(session.set_settle_seconds(-0.1), std::invalid_argument);
    REQUIRE_THROWS_AS(session.set_settle_seconds(std::numeric_limits<double>::quiet_NaN()), std::invalid_argument);
    REQUIRE_THROWS_AS(session.set_settle_seconds(std::numeric_limits<double>::infinity()), std::invalid_argument);
    REQUIRE(session.settle_seconds() == Catch::Approx(0.35));

    // Initial select uses original settle time
    session.select(512);
    REQUIRE(session.ready_at_seconds() == Catch::Approx(200.35));

    // Updating settle_seconds does not retroactively change current ready_at_seconds
    session.set_settle_seconds(1.2);
    REQUIRE(session.settle_seconds() == Catch::Approx(1.2));
    REQUIRE(session.ready_at_seconds() == Catch::Approx(200.35));

    // Subsequent adjust uses the updated settle time and enforces it in record()
    fake_time = 201.0;
    session.adjust(600);
    REQUIRE(session.ready_at_seconds() == Catch::Approx(202.2));

    fake_time = 202.5;
    REQUIRE_THROWS_AS(
        session.record(uv::dac::BrightnessSample{10.0, 202.1}, uv::dac::BrightnessSample{10.0, 202.3}),
        std::invalid_argument);
    session.record(uv::dac::BrightnessSample{10.0, 202.25}, uv::dac::BrightnessSample{10.1, 202.3});
    REQUIRE(points.size() == 1);
    REQUIRE(points.at(512).y == 600);

    // Subsequent select also uses the updated settle time
    fake_time = 203.0;
    session.select(768);
    REQUIRE(session.ready_at_seconds() == Catch::Approx(204.2));

    REQUIRE(session.stop().empty());
}

TEST_CASE("M3 Point-source frame analysis computes local ROI mean, masks frame marker, and classifies invalid states", "[m3][dac][auto]") {
    constexpr int W = 960;
    constexpr int H = 540;

    auto draw_spot = [&](std::vector<uint8_t>& img, double cx, double cy, double amp, double sigma) {
        for (int y = 0; y < H; ++y) {
            for (int x = 0; x < W; ++x) {
                const double dx = x - cx;
                const double dy = y - cy;
                const double v = amp * std::exp(-(dx * dx + dy * dy) / (2.0 * sigma * sigma));
                const int blended = std::min(255, static_cast<int>(std::llround(img[y * W + x] + v)));
                img[y * W + x] = static_cast<uint8_t>(blended);
            }
        }
    };

    // 1. Clean single point source + corner frame marker (must be masked out)
    std::vector<uint8_t> frame1(W * H, 10);
    draw_spot(frame1, 480.0, 270.0, 180.0, 8.0);
    uv::core::encode_frame_marker(frame1.data(), W, H, W, 1, 42);
    uv::dac::BrightnessSample s1;
    uv::dac::analyze_point_source_frame(frame1.data(), W, H, W, s1);
    REQUIRE(s1.has_point_source_metrics);
    REQUIRE(s1.spot_count == 1);
    REQUIRE(uv::dac::evaluate_point_source(s1) == uv::dac::PointSourceState::Valid);
    REQUIRE(s1.roi_mean > s1.mean);  // local ROI around spot is much brighter than whole frame
    REQUIRE(s1.bright_area_ratio > 0.0);
    REQUIRE(s1.bright_area_ratio < 0.05);

    // 2. Brighter single spot produces strictly higher ROI mean
    std::vector<uint8_t> frame2(W * H, 10);
    draw_spot(frame2, 480.0, 270.0, 240.0, 9.0);
    uv::dac::BrightnessSample s2;
    uv::dac::analyze_point_source_frame(frame2.data(), W, H, W, s2);
    REQUIRE(uv::dac::evaluate_point_source(s2) == uv::dac::PointSourceState::Valid);
    REQUIRE(s2.roi_mean > s1.roi_mean);

    // 3. Bloomed huge spot -> AreaTooLarge
    std::vector<uint8_t> bloom(W * H, 10);
    draw_spot(bloom, 480.0, 270.0, 250.0, 120.0);
    uv::dac::BrightnessSample s_bloom;
    uv::dac::analyze_point_source_frame(bloom.data(), W, H, W, s_bloom);
    REQUIRE(uv::dac::evaluate_point_source(s_bloom) == uv::dac::PointSourceState::AreaTooLarge);

    // 4. Full-screen white -> AreaTooLarge
    std::vector<uint8_t> white(W * H, 255);
    uv::dac::BrightnessSample s_white;
    uv::dac::analyze_point_source_frame(white.data(), W, H, W, s_white);
    REQUIRE(uv::dac::evaluate_point_source(s_white) == uv::dac::PointSourceState::AreaTooLarge);

    // 5. Multiple separated spots -> MultipleSpots
    std::vector<uint8_t> multi(W * H, 10);
    draw_spot(multi, 240.0, 180.0, 200.0, 8.0);
    draw_spot(multi, 600.0, 200.0, 200.0, 8.0);
    draw_spot(multi, 480.0, 380.0, 200.0, 8.0);
    uv::dac::BrightnessSample s_multi;
    uv::dac::analyze_point_source_frame(multi.data(), W, H, W, s_multi);
    REQUIRE(s_multi.spot_count == 3);
    REQUIRE(uv::dac::evaluate_point_source(s_multi) == uv::dac::PointSourceState::MultipleSpots);

    // 6. Dark frame with fallback center -> NoSpot, ROI anchored at fallback center
    std::vector<uint8_t> dark(W * H, 8);
    uv::dac::BrightnessSample s_dark;
    uv::dac::analyze_point_source_frame(dark.data(), W, H, W, s_dark, {}, std::make_pair(180.0, 140.0));
    REQUIRE(s_dark.spot_count == 0);
    REQUIRE(uv::dac::evaluate_point_source(s_dark) == uv::dac::PointSourceState::NoSpot);
    REQUIRE(std::abs((s_dark.roi_x + s_dark.roi_width * 0.5) - 180.0) <= 2.0);
    REQUIRE(std::abs((s_dark.roi_y + s_dark.roi_height * 0.5) - 140.0) <= 2.0);
}

TEST_CASE("M3 Dual-camera segmented auto-calibration pauses on non-point-source and aligns all 17 nodes across light intensity changes", "[m3][dac][auto]") {
    double fake_time = 3000.0;
    auto clock = [&]() { return fake_time; };
    auto sleeper = [&](int) { fake_time += 0.05; };

    double scene_gain = 1.6;
    auto ref_resp = [&](uint16_t y) {
        return 10.0 + scene_gain * 140.0 * std::pow(static_cast<double>(y) / 4095.0, 0.9);
    };
    auto tgt_resp = [&](uint16_t y) {
        return 10.0 + scene_gain * 155.0 * std::pow(static_cast<double>(y) / 4095.0, 1.15);
    };

    auto cam_ref = std::make_shared<SimulatedDacCamera>("usb:seg-ref", 500, ref_resp);
    auto cam_tgt = std::make_shared<SimulatedDacCamera>("usb:seg-tgt", 500, tgt_resp);

    auto make_ps_sampler = [&](const std::shared_ptr<SimulatedDacCamera>& cam) {
        return [&, cam]() -> std::optional<uv::dac::BrightnessSample> {
            fake_time += 0.04;
            const double roi = cam->current_brightness();
            uv::dac::BrightnessSample s;
            s.captured_at_sec = fake_time;
            s.has_point_source_metrics = true;
            s.roi_mean = roi;
            s.mean = roi * 0.25;  // intentionally distinct from whole-frame mean
            if (roi > 150.0) {
                s.spot_count = 1;
                s.bright_area_ratio = 0.25;
                s.largest_spot_ratio = 0.25;
            } else {
                s.spot_count = 1;
                s.bright_area_ratio = 0.01;
                s.largest_spot_ratio = 0.01;
            }
            return s;
        };
    };

    uv::dac::AutoCalibrationOptions opts;
    opts.steady_frame_count = 2;
    opts.discard_initial_frames = 1;
    opts.brightness_tolerance = 0.6;
    opts.max_refine_iterations = 8;
    opts.poll_interval_ms = 0;
    opts.use_point_source_roi = true;

    // 1. Retry flow:
    //    - Low-gain NoSpot at x=0,256 does NOT trigger prompt
    //    - High-gain scattered photons (MultipleSpots, low bright area) do NOT trigger prompt
    //    - AreaTooLarge DOES trigger prompt; accidental over-dim to NoSpot on first Retry re-prompts once
    {
        scene_gain = 1.6;
        int prompt_count = 0;
        bool saw_over_dim_nospot = false;
        std::atomic<bool> cancel{false};
        std::map<uint16_t, uv::core::DacManualPoint> pts;
        uv::dac::ManualDacSession session(cam_tgt, cam_ref, pts, true, 0.1, clock);

        auto make_mixed_sampler = [&](const std::shared_ptr<SimulatedDacCamera>& cam, bool is_ref) {
            return [&, cam, is_ref]() -> std::optional<uv::dac::BrightnessSample> {
                fake_time += 0.04;
                const uint16_t sp = cam->read_setpoint();
                double roi = cam->current_brightness();
                uv::dac::BrightnessSample s;
                s.captured_at_sec = fake_time;
                s.has_point_source_metrics = true;
                s.roi_mean = roi;
                s.mean = roi * 0.25;
                if (is_ref && prompt_count == 1) {
                    // Simulate accidental over-dimming right after first prompt
                    s.spot_count = 0;
                    s.bright_area_ratio = 0.0;
                    s.largest_spot_ratio = 0.0;
                    s.roi_mean = 0.0;
                    s.mean = 0.0;
                } else if (is_ref && (sp == 0 || sp == 256) && prompt_count == 0) {
                    // Low-gain dark frame at low gears -> NoSpot must NOT block
                    s.spot_count = 0;
                    s.bright_area_ratio = 0.0;
                    s.largest_spot_ratio = 0.0;
                } else if (roi > 150.0) {
                    // Bloomed washout -> AreaTooLarge MUST block
                    s.spot_count = 1;
                    s.bright_area_ratio = 0.25;
                    s.largest_spot_ratio = 0.25;
                } else if (is_ref && sp >= 768 && sp <= 1280) {
                    // Scattered photons at higher gain (136 specks, tiny bright area) -> MUST proceed
                    s.spot_count = 136;
                    s.bright_area_ratio = 0.001;
                    s.largest_spot_ratio = 0.0008;
                } else {
                    s.spot_count = 1;
                    s.bright_area_ratio = 0.01;
                    s.largest_spot_ratio = 0.01;
                }
                return s;
            };
        };

        uv::dac::DacAutoCalibrator cal(make_mixed_sampler(cam_tgt, false),
                                       make_mixed_sampler(cam_ref, true),
                                       clock,
                                       sleeper);

        auto on_light = [&](const uv::dac::LightAdjustRequest& req) {
            ++prompt_count;
            REQUIRE(req.x > 256);  // never prompted on low-gain x=0/256
            if (prompt_count == 1) {
                REQUIRE(req.state == uv::dac::PointSourceState::AreaTooLarge);
            } else if (prompt_count == 2) {
                REQUIRE(req.state == uv::dac::PointSourceState::NoSpot);
                saw_over_dim_nospot = true;
                scene_gain *= 0.55;  // bring spot back into valid intensity range
            }
            return uv::dac::LightAdjustAction::Retry;
        };

        const auto rep = cal.run_auto_calibration(session, pts, opts, cancel, std::nullopt, nullptr, on_light);
        REQUIRE(prompt_count == 2);
        REQUIRE(saw_over_dim_nospot);
        REQUIRE(pts.size() == uv::core::kDacNodeCount);
        REQUIRE(rep.refined_nodes == static_cast<int>(uv::core::kDacNodeCount));
        REQUIRE(rep.max_abs_error <= 1.0);
        const auto lut = uv::core::interpolate_dac_lut(pts);
        REQUIRE(session.stop().empty());

        cam_tgt->deploy_lut(lut);
        scene_gain = 0.85;
        for (uint16_t x : uv::core::kDacNodeX) {
            cam_ref->write_setpoint(x);
            cam_tgt->write_setpoint(x);
            REQUIRE(std::abs(cam_tgt->current_brightness() - cam_ref->current_brightness()) <= 1.2);
        }
    }

    // 2. Cancel action throws CalibrationCancelledError cleanly
    {
        scene_gain = 2.0;
        std::atomic<bool> cancel{false};
        std::map<uint16_t, uv::core::DacManualPoint> pts;
        uv::dac::ManualDacSession session(cam_tgt, cam_ref, pts, true, 0.1, clock);
        uv::dac::DacAutoCalibrator cal(make_ps_sampler(cam_tgt), make_ps_sampler(cam_ref), clock, sleeper);
        auto on_light = [&](const uv::dac::LightAdjustRequest&) { return uv::dac::LightAdjustAction::Cancel; };
        REQUIRE_THROWS_AS(
            cal.run_auto_calibration(session, pts, opts, cancel, std::nullopt, nullptr, on_light),
            uv::dac::CalibrationCancelledError);
        REQUIRE(session.stop().empty());
    }

    // 3. ProceedAnyway bypasses repeated prompts and completes with warnings
    {
        scene_gain = 2.0;
        std::atomic<bool> cancel{false};
        std::map<uint16_t, uv::core::DacManualPoint> pts;
        uv::dac::ManualDacSession session(cam_tgt, cam_ref, pts, true, 0.1, clock);
        uv::dac::DacAutoCalibrator cal(make_ps_sampler(cam_tgt), make_ps_sampler(cam_ref), clock, sleeper);
        auto on_light = [&](const uv::dac::LightAdjustRequest&) { return uv::dac::LightAdjustAction::ProceedAnyway; };
        const auto rep = cal.run_auto_calibration(session, pts, opts, cancel, std::nullopt, nullptr, on_light);
        REQUIRE(pts.size() == uv::core::kDacNodeCount);
        REQUIRE_FALSE(rep.warnings.empty());
        REQUIRE(session.stop().empty());
    }
}

TEST_CASE("M3 reads the target ceiling before any write, never the reference ceiling", "[m3][dac][limit]") {
    auto target = std::make_shared<MockSetpointDevice>("target", 3800, uv::dac::kDacModeNormal);
    auto ref = std::make_shared<MockSetpointDevice>("ref", 3210, uv::dac::kDacModeNormal);
    ref->limit.reset();
    std::map<uint16_t, uv::core::DacManualPoint> points;
    target->limit.reset();
    REQUIRE_THROWS_AS(uv::dac::ManualDacSession(target, ref, points, true), std::runtime_error);
    for (uint16_t invalid : {0, 4096, 65535}) {
        target->limit = invalid;
        REQUIRE_THROWS_AS(uv::dac::ManualDacSession(target, ref, points, true), std::invalid_argument);
    }
    target->limit = 2916;
    points[4095].y = 3000;
    REQUIRE_THROWS_AS(uv::dac::ManualDacSession(target, ref, points, true), std::invalid_argument);
    REQUIRE(target->writes == 0);
    REQUIRE(ref->writes == 0);
    points.clear();
    for (uint16_t limit : {2916, 3103}) {
        target->limit = limit;
        uv::dac::ManualDacSession session(target, ref, points, true);
        REQUIRE(session.target_max() == limit);
        session.select(4095);
        REQUIRE(ref->read_setpoint() == 4095);
        REQUIRE(target->read_setpoint() == limit);
        REQUIRE(session.current_y() == limit);
        const auto writes = target->writes;
        REQUIRE_THROWS_AS(session.adjust(limit + 1), std::invalid_argument);
        REQUIRE_THROWS_AS(session.write_target_raw(4095), std::invalid_argument);
        REQUIRE(target->writes == writes);
        session.adjust(limit);
        REQUIRE(session.stop().empty());
        REQUIRE(target->read_setpoint() == 3800);
        REQUIRE(target->read_mode() == uv::dac::kDacModeNormal);
        REQUIRE(ref->read_setpoint() == 3210);
    }
}

TEST_CASE("M3 output sweeps span the target ceiling without repeated probes", "[m3][dac][limit]") {
    for (size_t n : {17, 33, 65}) {
        const auto codes = uv::core::build_dac_sweep_codes(n, 2916);
        REQUIRE(codes.size() == n);
        REQUIRE(codes.front() == 0);
        REQUIRE(codes[n / 2] == 1458);
        REQUIRE(codes.back() == 2916);
        REQUIRE(std::adjacent_find(codes.begin(), codes.end(), std::greater_equal<>()) == codes.end());
    }
    const auto full = uv::core::build_dac_sweep_codes(17, 4095);
    REQUIRE(std::equal(full.begin(), full.end(), uv::core::kDacNodeX.begin(), uv::core::kDacNodeX.end()));
    REQUIRE(uv::core::build_dac_sweep_codes(65, 1) == std::vector<uint16_t>{0, 1});
    REQUIRE_THROWS_AS(uv::core::build_dac_sweep_codes(33, 0), std::invalid_argument);
}

TEST_CASE("M3 single and dual calibration cap Y, not the 4096-entry LUT domain", "[m3][dac][auto][limit]") {
    double now = 1.0;
    auto clock = [&] { return now; };
    auto sleep = [&](int) { now += 0.05; };
    auto response = [](uint16_t y) { return 10.0 + 220.0 * y / 4095.0; };
    auto target = std::make_shared<SimulatedDacCamera>("target", 0, response);
    target->limit = 2916;
    auto ref = std::make_shared<SimulatedDacCamera>("ref", 0, response);
    auto sampler = [&](auto camera) {
        return [&, camera]() -> std::optional<uv::dac::BrightnessSample> {
            now += 0.04;
            return uv::dac::BrightnessSample{camera->current_brightness(), now};
        };
    };
    uv::dac::AutoCalibrationOptions opts;
    opts.steady_frame_count = 2;
    opts.discard_initial_frames = 1;
    opts.enable_closed_loop_refine = true;
    opts.poll_interval_ms = 0;
    std::atomic<bool> cancel{false};
    for (bool dual : {false, true}) {
        std::map<uint16_t, uv::core::DacManualPoint> points;
        target->write_history.clear();
        uv::dac::ManualDacSession session(target, dual ? ref : nullptr, points, true, 0.1, clock, true);
        uv::dac::DacAutoCalibrator cal(sampler(target), sampler(ref), clock, sleep);
        auto single = cal.refine_single_node(session, 4095, 250.0, 4095, opts, cancel);
        REQUIRE(single.best_y == 2916);
        REQUIRE(single.saturation == uv::core::DacSaturationFlag::ClampedHigh);
        const auto report = cal.run_auto_calibration(session, points, opts, cancel,
                                                     uv::core::TargetBrightnessCurve::make_linear(10, 230));
        REQUIRE_FALSE(report.warnings.empty());
        REQUIRE(points.size() == 17);
        REQUIRE(points.at(4095).y == 2916);
        REQUIRE(*std::max_element(target->write_history.begin(), target->write_history.end()) == 2916);
        if (dual) REQUIRE(ref->read_setpoint() == 4095);
        const auto lut = uv::core::interpolate_dac_lut(points);
        REQUIRE(lut.size() == 4096);
        REQUIRE(lut.back() == 2916);
        REQUIRE(session.stop().empty());
    }
}
