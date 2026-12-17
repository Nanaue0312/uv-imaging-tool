#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>

#include "core/dac_calibration.h"
#include "dac/dac_session.h"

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
