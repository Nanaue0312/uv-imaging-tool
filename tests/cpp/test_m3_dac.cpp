#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>

#include "core/dac_calibration.h"
#include "dac/dac_auto_calibrator.h"
#include "dac/dac_session.h"

#include <atomic>
#include <cmath>
#include <functional>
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
    void write_setpoint(uint16_t v) override {
        if (fail_setpoint_write) throw std::runtime_error("simulated setpoint write failure");
        setpoint_ = tamper_readback ? static_cast<uint16_t>((v + 1) % 4096) : v;
    }
    uint8_t read_mode() override { return mode_; }
    void write_mode(uint8_t m) override {
        if (fail_mode_write) throw std::runtime_error("simulated mode write failure");
        mode_ = m;
    }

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
    void write_setpoint(uint16_t v) override { setpoint_ = v; }
    uint8_t read_mode() override { return mode_; }
    void write_mode(uint8_t m) override { mode_ = m; }

    void deploy_lut(const std::array<uint16_t, uv::core::kDacLutSize>& lut) { normal_lut_ = lut; }

    double current_brightness() const {
        const uint16_t effective_code =
            (mode_ == uv::dac::kDacModeCalibrationLinear) ? setpoint_ : normal_lut_[setpoint_];
        return std::clamp(response_fn_(effective_code), 0.0, 255.0);
    }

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
            0.2, 2.5, opts, cancel);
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
