#include "dac/dac_auto_calibrator.h"

#include <algorithm>
#include <cmath>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <thread>

namespace uv::dac {

namespace {

void default_sleep_ms(int ms) {
    if (ms > 0) {
        std::this_thread::sleep_for(std::chrono::milliseconds(ms));
    }
}

void check_cancel(const std::atomic<bool>& cancel_flag) {
    if (cancel_flag.load(std::memory_order_relaxed)) {
        throw CalibrationCancelledError();
    }
}

double estimate_local_slope(const std::vector<uv::core::DacResponseSample>& resp, uint16_t y) {
    if (resp.size() < 2) return 0.0;
    auto it = std::lower_bound(resp.begin(), resp.end(), y,
                               [](const uv::core::DacResponseSample& s, uint16_t c) { return s.code < c; });
    size_t idx = static_cast<size_t>(std::distance(resp.begin(), it));
    if (idx == 0) idx = 1;
    if (idx >= resp.size()) idx = resp.size() - 1;
    const size_t lo = (idx > 0) ? idx - 1 : 0;
    const size_t hi = std::min(resp.size() - 1, idx + (idx == lo ? 1 : 0));
    const double dy = static_cast<double>(resp[hi].code) - static_cast<double>(resp[lo].code);
    const double dl = resp[hi].brightness - resp[lo].brightness;
    if (dy <= 0.0) return 0.0;
    return dl / dy;
}

int next_gear_up(int cur, int max_b) {
    if (cur >= max_b) return cur;
    for (uint16_t nx : uv::core::kDacNodeX) {
        if (static_cast<int>(nx) > cur) {
            return std::min(static_cast<int>(nx), max_b);
        }
    }
    return max_b;
}

int next_gear_down(int cur, int min_b) {
    if (cur <= min_b) return cur;
    for (auto it = uv::core::kDacNodeX.rbegin(); it != uv::core::kDacNodeX.rend(); ++it) {
        if (static_cast<int>(*it) < cur) {
            return std::max(static_cast<int>(*it), min_b);
        }
    }
    return min_b;
}

}  // namespace

SteadySampleResult collect_steady_sample(
    const SampleProviderFn& provider,
    double ready_at_sec,
    const AutoCalibrationOptions& opts,
    const std::atomic<bool>& cancel_flag,
    const ManualDacSession::ClockFn& clock,
    const SleepMsFn& sleep_fn) {
    if (!provider) {
        throw std::invalid_argument("缺少画面亮度采样源。");
    }
    const auto clk = clock ? clock : ManualDacSession::ClockFn(ManualDacSession::default_monotonic_seconds);
    const auto sleeper = sleep_fn ? sleep_fn : SleepMsFn(default_sleep_ms);

    const int target_frames = std::max(1, opts.steady_frame_count);
    const int discard_frames = std::max(0, opts.discard_initial_frames);
    const int total_needed = target_frames + discard_frames;
    const double timeout = std::max(0.5, opts.sample_timeout_sec);
    const double deadline = std::max(clk(), ready_at_sec) + timeout;

    std::vector<BrightnessSample> collected;
    collected.reserve(static_cast<size_t>(target_frames));
    int seen_post_settle = 0;
    double last_ts = -std::numeric_limits<double>::infinity();

    while (static_cast<int>(collected.size()) < target_frames) {
        check_cancel(cancel_flag);
        const double now = clk();
        if (now > deadline) {
            throw std::runtime_error("等待稳定画面超时，请检查视频流连接或适当延长稳定时间。");
        }
        if (now < ready_at_sec) {
            const double remain_ms = (ready_at_sec - now) * 1000.0;
            const int step = opts.poll_interval_ms > 0
                ? std::min(opts.poll_interval_ms, std::max(1, static_cast<int>(std::ceil(remain_ms))))
                : 0;
            sleeper(step);
            continue;
        }

        const auto sample_opt = provider();
        if (sample_opt.has_value() &&
            std::isfinite(sample_opt->captured_at_sec) &&
            sample_opt->captured_at_sec >= ready_at_sec &&
            sample_opt->captured_at_sec > last_ts + 1e-9 &&
            (clk() - sample_opt->captured_at_sec) <= 2.0) {
            last_ts = sample_opt->captured_at_sec;
            ++seen_post_settle;
            if (seen_post_settle > discard_frames) {
                collected.push_back(*sample_opt);
            }
            if (static_cast<int>(collected.size()) >= target_frames) {
                break;
            }
        }
        if (seen_post_settle < total_needed) {
            sleeper(opts.poll_interval_ms);
        }
    }

    double sum_mean = 0.0;
    double sum_std = 0.0;
    double sum_low = 0.0;
    double sum_high = 0.0;
    double sum_roi = 0.0;
    double sum_bright_ratio = 0.0;
    double sum_largest_ratio = 0.0;
    std::vector<int> spot_counts;
    int ps_count = 0;
    const BrightnessSample* last_ps = nullptr;
    double min_m = std::numeric_limits<double>::infinity();
    double max_m = -std::numeric_limits<double>::infinity();
    for (const auto& s : collected) {
        sum_mean += s.mean;
        sum_std += s.stddev;
        sum_low += s.clipped_low_ratio;
        sum_high += s.clipped_high_ratio;
        const double metric = active_brightness(s, opts.use_point_source_roi);
        min_m = std::min(min_m, metric);
        max_m = std::max(max_m, metric);
        if (s.has_point_source_metrics) {
            sum_roi += s.roi_mean;
            sum_bright_ratio += s.bright_area_ratio;
            sum_largest_ratio += s.largest_spot_ratio;
            spot_counts.push_back(s.spot_count);
            ++ps_count;
            last_ps = &s;
        }
    }

    const double inv_n = 1.0 / static_cast<double>(collected.size());
    SteadySampleResult out;
    out.frame_count = static_cast<int>(collected.size());
    out.temporal_span = (max_m >= min_m) ? (max_m - min_m) : 0.0;
    out.high_jitter = (out.temporal_span > opts.max_frame_jitter);
    out.sample.mean = sum_mean * inv_n;
    out.sample.stddev = sum_std * inv_n;
    out.sample.clipped_low_ratio = sum_low * inv_n;
    out.sample.clipped_high_ratio = sum_high * inv_n;
    out.sample.captured_at_sec = collected.back().captured_at_sec;
    if (ps_count > 0 && last_ps != nullptr) {
        const double inv_ps = 1.0 / static_cast<double>(ps_count);
        std::sort(spot_counts.begin(), spot_counts.end());
        out.sample.has_point_source_metrics = true;
        out.sample.roi_mean = sum_roi * inv_ps;
        out.sample.bright_area_ratio = sum_bright_ratio * inv_ps;
        out.sample.largest_spot_ratio = sum_largest_ratio * inv_ps;
        out.sample.spot_count = spot_counts[spot_counts.size() / 2];
        out.sample.roi_x = last_ps->roi_x;
        out.sample.roi_y = last_ps->roi_y;
        out.sample.roi_width = last_ps->roi_width;
        out.sample.roi_height = last_ps->roi_height;
    }
    return out;
}

DacAutoCalibrator::DacAutoCalibrator(SampleProviderFn target_sampler,
                                     SampleProviderFn reference_sampler,
                                     ManualDacSession::ClockFn clock,
                                     SleepMsFn sleep_fn)
    : target_sampler_(std::move(target_sampler)),
      reference_sampler_(std::move(reference_sampler)),
      clock_(clock ? std::move(clock) : ManualDacSession::ClockFn(ManualDacSession::default_monotonic_seconds)),
      sleep_fn_(sleep_fn ? std::move(sleep_fn) : SleepMsFn(default_sleep_ms)) {}

AutoCalibrationReport DacAutoCalibrator::run_auto_calibration(
    ManualDacSession& session,
    std::map<uint16_t, uv::core::DacManualPoint>& points_store,
    const AutoCalibrationOptions& opts,
    const std::atomic<bool>& cancel_flag,
    const std::optional<uv::core::TargetBrightnessCurve>& target_curve,
    const ProgressCallbackFn& on_progress,
    const LightAdjustCallbackFn& on_light_adjust) {
    if (!session.is_active()) {
        throw std::runtime_error("自动标定需要在已启动的标定会话中运行。");
    }
    const bool dual = session.is_dual_camera();
    const uint16_t target_max = session.target_max();
    if (dual && !reference_sampler_) {
        throw std::invalid_argument("双相机模式缺少参考相机亮度采样源。");
    }
    if (!dual && !target_curve.has_value()) {
        throw std::invalid_argument("单机模式必须提供目标亮度曲线。");
    }
    if (!target_sampler_) {
        throw std::invalid_argument("缺少目标相机亮度采样源。");
    }

    AutoCalibrationReport report;
    int jitter_warnings = 0;

    if (dual) {
        const int total_steps = static_cast<int>(uv::core::kDacNodeCount);
        int done_steps = 0;
        int sat_low_count = 0;
        int sat_high_count = 0;

        auto emit = [&](const std::string& stage,
                        const std::string& detail,
                        std::optional<uint16_t> current_x = std::nullopt) {
            if (on_progress) {
                on_progress(AutoProgress{done_steps, total_steps, stage, detail, current_x});
            }
        };

        auto point_source_reason = [](PointSourceState st, const BrightnessSample& s) -> std::string {
            switch (st) {
                case PointSourceState::AreaTooLarge:
                    return "高亮面积占比过大（" +
                           std::to_string(static_cast<int>(std::llround(s.bright_area_ratio * 100.0))) + "%）";
                case PointSourceState::MultipleSpots:
                    return "检测到多个离散亮斑（" + std::to_string(s.spot_count) + " 个）";
                case PointSourceState::NoSpot:
                    return "未检测到有效点光源";
                case PointSourceState::Valid:
                    return "正常";
            }
            return "未知状态";
        };

        uint16_t prev_y = 0;
        for (size_t k = 0; k < uv::core::kDacNodeCount; ++k) {
            check_cancel(cancel_flag);
            const uint16_t x = uv::core::kDacNodeX[k];
            emit("node_calib",
                 "逐档标定 " + std::to_string(k + 1) + "/17 (x=" + std::to_string(x) + ")：检测参考点光源…",
                 x);

            session.select(x);
            double ready_floor = session.ready_at_seconds();
            auto ref_steady = collect_steady_sample(
                reference_sampler_, ready_floor, opts, cancel_flag, clock_, sleep_fn_);

            PointSourceState ps_state = evaluate_point_source(ref_steady.sample, opts.point_source);
            bool prompted_for_light = false;
            while (ps_state == PointSourceState::AreaTooLarge ||
                   (prompted_for_light && ps_state == PointSourceState::NoSpot)) {
                prompted_for_light = true;
                if (!on_light_adjust) {
                    report.warnings.push_back(
                        "档位 x=" + std::to_string(x) + " 参考画面异常（" +
                        point_source_reason(ps_state, ref_steady.sample) + "）。");
                    break;
                }
                emit("wait_light",
                     "档位 x=" + std::to_string(x) + " 需调整光源强度：" +
                     point_source_reason(ps_state, ref_steady.sample),
                     x);
                const LightAdjustAction action = on_light_adjust(
                    LightAdjustRequest{x, static_cast<int>(k), ps_state, ref_steady.sample});
                if (action == LightAdjustAction::Cancel) {
                    throw CalibrationCancelledError();
                }
                if (action == LightAdjustAction::ProceedAnyway) {
                    report.warnings.push_back(
                        "档位 x=" + std::to_string(x) + " 用户选择忽略提示（" +
                        point_source_reason(ps_state, ref_steady.sample) + "）。");
                    break;
                }
                // Retry: wait settle duration so frames captured before light adjustment are discarded
                check_cancel(cancel_flag);
                ready_floor = clock_() + session.settle_seconds();
                ref_steady = collect_steady_sample(
                    reference_sampler_, ready_floor, opts, cancel_flag, clock_, sleep_fn_);
                ps_state = evaluate_point_source(ref_steady.sample, opts.point_source);
            }

            if (ref_steady.high_jitter) ++jitter_warnings;
            const double desired_l = active_brightness(ref_steady.sample, opts.use_point_source_roi);
            report.desired_brightness[k] = desired_l;

            const uint16_t init_y = (k == 0)
                ? 0
                : static_cast<uint16_t>(next_gear_up(static_cast<int>(prev_y), target_max));

            emit("refine",
                 "逐档标定 " + std::to_string(k + 1) + "/17 (x=" + std::to_string(x) + ")：对齐目标相机…",
                 x);
            const auto ref_res = refine_single_node(
                session,
                x,
                desired_l,
                init_y,
                opts,
                cancel_flag,
                0.0,
                prev_y,
                target_max,
                ready_floor);

            if (!session.current_y().has_value() || *session.current_y() != ref_res.best_y) {
                session.adjust(ref_res.best_y);
            }
            const double final_ready = std::max(session.ready_at_seconds(), ready_floor);
            const auto final_tgt = collect_steady_sample(
                target_sampler_, final_ready, opts, cancel_flag, clock_, sleep_fn_);
            const auto final_ref = collect_steady_sample(
                reference_sampler_, final_ready, opts, cancel_flag, clock_, sleep_fn_);

            BrightnessSample ref_rec = final_ref.sample;
            ref_rec.mean = active_brightness(final_ref.sample, opts.use_point_source_roi);
            BrightnessSample tgt_rec = final_tgt.sample;
            tgt_rec.mean = active_brightness(final_tgt.sample, opts.use_point_source_roi);

            session.record_with_meta(
                ref_rec,
                tgt_rec,
                uv::core::DacPointSource::AutoRefined,
                ref_res.saturation);

            if (ref_res.saturation == uv::core::DacSaturationFlag::ClampedLow) ++sat_low_count;
            if (ref_res.saturation == uv::core::DacSaturationFlag::ClampedHigh) ++sat_high_count;

            prev_y = points_store.at(x).y;
            ++report.refined_nodes;
            ++done_steps;
            emit("refine",
                 "已完成 " + std::to_string(k + 1) + "/17 (x=" + std::to_string(x) +
                 " -> y=" + std::to_string(prev_y) + ")",
                 x);
        }

        uv::core::enforce_monotonic_y(points_store);

        if (sat_low_count > 0) {
            report.warnings.push_back(
                "有 " + std::to_string(sat_low_count) +
                " 个暗端节点超出目标机最低可达亮度（已截断到 y=0）。");
        }
        if (sat_high_count > 0) {
            report.warnings.push_back(
                "有 " + std::to_string(sat_high_count) +
                " 个亮端节点超出目标机最高可达亮度（已截断到 y=" + std::to_string(target_max) + "）。");
        }
        if (jitter_warnings > 0) {
            report.warnings.push_back(
                "标定期间检测到 " + std::to_string(jitter_warnings) +
                " 次帧间亮度波动超过阈值，建议确认光源/场景稳定并适当增加稳定时间。");
        }

        double sum_sq = 0.0;
        double max_abs = 0.0;
        size_t count = 0;
        for (uint16_t nx : uv::core::kDacNodeX) {
            const auto it = points_store.find(nx);
            if (it == points_store.end()) continue;
            const double err = std::abs(it->second.error());
            max_abs = std::max(max_abs, err);
            sum_sq += err * err;
            ++count;
        }
        report.max_abs_error = max_abs;
        report.rmse = count > 0 ? std::sqrt(sum_sq / static_cast<double>(count)) : 0.0;
        return report;
    }

    const auto sweep_codes = uv::core::build_dac_sweep_codes(opts.sweep_point_count, target_max);
    const int tgt_steps = static_cast<int>(sweep_codes.size());
    const int refine_steps = opts.enable_closed_loop_refine ? static_cast<int>(uv::core::kDacNodeCount) : 0;
    const int total_steps = tgt_steps + refine_steps + 1;
    int done_steps = 0;

    auto emit = [&](const std::string& stage,
                    const std::string& detail,
                    std::optional<uint16_t> current_x = std::nullopt) {
        if (on_progress) {
            on_progress(AutoProgress{done_steps, total_steps, stage, detail, current_x});
        }
    };

    // Stage 1: Obtain desired brightness L*(x_k) from target curve
    target_curve->validate();
    report.desired_brightness = target_curve->evaluate_nodes();

    // Stage 2: Sweep target camera response L_tgt(y) under CALIBRATION_LINEAR
    std::vector<uv::core::DacResponseSample> raw_target;
    raw_target.reserve(sweep_codes.size());
    emit("target_sweep", "正在扫描目标相机原始亮度响应曲线…");
    for (size_t i = 0; i < sweep_codes.size(); ++i) {
        check_cancel(cancel_flag);
        const uint16_t code = sweep_codes[i];
        session.write_target_raw(code);
        const auto steady = collect_steady_sample(
            target_sampler_, session.ready_at_seconds(), opts, cancel_flag, clock_, sleep_fn_);
        raw_target.push_back(uv::core::DacResponseSample{code, steady.sample.mean, steady.sample.stddev});
        if (steady.high_jitter) ++jitter_warnings;
        ++done_steps;
        emit("target_sweep",
             "目标扫描 " + std::to_string(i + 1) + "/" + std::to_string(sweep_codes.size()) +
             " (y=" + std::to_string(code) + ")");
    }

    // Stage 3: Isotonic PAVA & monotone inversion
    check_cancel(cancel_flag);
    emit("invert", "正在执行保序回归与单调反演拟合 17 点传递曲线…");
    report.sweep_result = uv::core::invert_response_to_dac_points(raw_target, report.desired_brightness);
    points_store = report.sweep_result.points;
    ++done_steps;
    emit("invert", "初始 17 点传递曲线反演完成");

    if (report.sweep_result.had_non_monotonic_raw && report.sweep_result.max_raw_drop > 2.0) {
        report.warnings.push_back(
            "目标原始亮度响应存在非单调波动（最大回落 " +
            std::to_string(report.sweep_result.max_raw_drop) + " 灰度），已做保序平滑，请确认光源稳定。");
    }
    if (report.sweep_result.saturated_low_count > 0) {
        report.warnings.push_back(
            "有 " + std::to_string(report.sweep_result.saturated_low_count) +
            " 个暗端节点超出目标机最低可达亮度（已截断到 y=0）。");
    }
    if (report.sweep_result.saturated_high_count > 0) {
        report.warnings.push_back(
            "有 " + std::to_string(report.sweep_result.saturated_high_count) +
            " 个亮端节点超出目标机最高可达亮度（已截断到 y=" + std::to_string(target_max) + "）。");
    }
    if (jitter_warnings > 0) {
        report.warnings.push_back(
            "扫点期间检测到 " + std::to_string(jitter_warnings) +
            " 次帧间亮度波动超过阈值，建议确认光源/场景稳定并适当增加稳定时间。");
    }

    // Stage 4: Optional closed-loop refinement on each node
    if (opts.enable_closed_loop_refine) {
        uint16_t prev_y = 0;
        for (size_t k = 0; k < uv::core::kDacNodeCount; ++k) {
            check_cancel(cancel_flag);
            const uint16_t x = uv::core::kDacNodeX[k];
            auto& pt = points_store.at(x);
            const double slope = estimate_local_slope(report.sweep_result.monotone_response, pt.y);

            // In dual mode, refresh reference to x so live reference frame matches x
            double desired_l = report.desired_brightness[k];
            if (dual) {
                session.select(x);
                const auto ref_steady = collect_steady_sample(
                    reference_sampler_, session.ready_at_seconds(), opts, cancel_flag, clock_, sleep_fn_);
                desired_l = ref_steady.sample.mean;
                report.desired_brightness[k] = desired_l;
            } else {
                session.select(x);
            }

            const auto ref_res = refine_single_node(
                session,
                x,
                desired_l,
                std::max(prev_y, pt.y),
                opts,
                cancel_flag,
                slope,
                prev_y,
                target_max);

            // Park at best_y if the last iteration wasn't already there, and record formally via session
            if (!session.current_y().has_value() || *session.current_y() != ref_res.best_y) {
                session.adjust(ref_res.best_y);
            }
            const auto final_tgt = collect_steady_sample(
                target_sampler_, session.ready_at_seconds(), opts, cancel_flag, clock_, sleep_fn_);

            if (dual) {
                const auto final_ref = collect_steady_sample(
                    reference_sampler_, session.ready_at_seconds(), opts, cancel_flag, clock_, sleep_fn_);
                session.record_with_meta(
                    final_ref.sample,
                    final_tgt.sample,
                    uv::core::DacPointSource::AutoRefined,
                    ref_res.saturation);
            } else {
                session.record_target_only(
                    desired_l,
                    final_tgt.sample,
                    uv::core::DacPointSource::AutoRefined,
                    ref_res.saturation);
            }

            prev_y = points_store.at(x).y;
            ++report.refined_nodes;
            ++done_steps;
            emit("refine",
                 "闭环精修 " + std::to_string(k + 1) + "/17 (x=" + std::to_string(x) +
                 " -> y=" + std::to_string(prev_y) + ")",
                 x);
        }
        uv::core::enforce_monotonic_y(points_store);
    }

    // Compute residual summary
    double sum_sq = 0.0;
    double max_abs = 0.0;
    size_t count = 0;
    for (uint16_t nx : uv::core::kDacNodeX) {
        const auto it = points_store.find(nx);
        if (it == points_store.end()) continue;
        const double err = std::abs(it->second.error());
        max_abs = std::max(max_abs, err);
        sum_sq += err * err;
        ++count;
    }
    report.max_abs_error = max_abs;
    report.rmse = count > 0 ? std::sqrt(sum_sq / static_cast<double>(count)) : 0.0;
    return report;
}

SinglePointRefineResult DacAutoCalibrator::refine_single_node(
    ManualDacSession& session,
    uint16_t x,
    double desired_brightness,
    uint16_t initial_y,
    const AutoCalibrationOptions& opts,
    const std::atomic<bool>& cancel_flag,
    double local_slope_hint,
    uint16_t min_y_bound,
    uint16_t max_y_bound,
    double min_ready_at_sec) {
    if (!session.is_active()) {
        throw std::runtime_error("单点自动逼近需要在活动标定会话中运行。");
    }
    if (min_y_bound > max_y_bound) {
        std::swap(min_y_bound, max_y_bound);
    }
    max_y_bound = std::min(max_y_bound, session.target_max());
    if (min_y_bound > max_y_bound) {
        throw std::invalid_argument("搜索区间超出目标机 DAC 标定范围。");
    }
    uint16_t cur_y = std::clamp(initial_y, min_y_bound, max_y_bound);

    // Ensure session is positioned on node x
    if (!session.current_x().has_value() || *session.current_x() != x) {
        session.select(x);
    }

    auto measure_at = [&](uint16_t y) -> double {
        check_cancel(cancel_flag);
        if (!session.current_y().has_value() || *session.current_y() != y) {
            session.adjust(y);
        }
        const double ready_at = std::max(session.ready_at_seconds(), min_ready_at_sec);
        const auto steady = collect_steady_sample(
            target_sampler_, ready_at, opts, cancel_flag, clock_, sleep_fn_);
        return active_brightness(steady.sample, opts.use_point_source_roi);
    };

    const double tol = std::max(0.05, opts.brightness_tolerance);
    const int max_interval_iters = std::max(1, opts.max_refine_iterations);
    const int min_b = static_cast<int>(min_y_bound);
    const int max_b = static_cast<int>(max_y_bound);

    int lo_y = min_b;
    double lo_l = 0.0;
    bool has_lo = false;
    int hi_y = max_b;
    double hi_l = 0.0;
    bool has_hi = false;

    double cur_l = measure_at(cur_y);
    uint16_t best_y = cur_y;
    double best_l = cur_l;
    double best_abs_err = std::abs(cur_l - desired_brightness);
    int iters = 1;

    if (cur_l < desired_brightness) {
        lo_y = static_cast<int>(cur_y);
        lo_l = cur_l;
        has_lo = true;
    } else if (cur_l > desired_brightness) {
        hi_y = static_cast<int>(cur_y);
        hi_l = cur_l;
        has_hi = true;
    }

    auto record_probe = [&](uint16_t y_u16) -> double {
        const double measured_l = measure_at(y_u16);
        ++iters;
        const double abs_err = std::abs(measured_l - desired_brightness);
        if (abs_err < best_abs_err) {
            best_abs_err = abs_err;
            best_y = y_u16;
            best_l = measured_l;
        }
        return measured_l;
    };

    // Optional fast local-slope probe ONLY when a sweep-derived slope hint is available
    // (Stage 4 of run_auto_calibration). Standalone single-point refinement skips this so
    // the first probe after initial_y steps directly to the adjacent 256-code gear.
    if (local_slope_hint > 1e-4 && best_abs_err > tol) {
        const double err = desired_brightness - cur_l;
        const double delta = std::clamp(err / local_slope_hint, -256.0, 256.0);
        int cand = std::clamp(static_cast<int>(std::llround(static_cast<double>(cur_y) + delta)), min_b, max_b);
        if (cand == static_cast<int>(cur_y)) {
            cand = std::clamp(static_cast<int>(cur_y) + (err > 0.0 ? 1 : -1), min_b, max_b);
        }
        if (cand != static_cast<int>(cur_y)) {
            const uint16_t cand_u16 = static_cast<uint16_t>(cand);
            const double measured_l = record_probe(cand_u16);
            if (measured_l < desired_brightness) {
                lo_y = cand;
                lo_l = measured_l;
                has_lo = true;
            } else if (measured_l > desired_brightness) {
                hi_y = cand;
                hi_l = measured_l;
                has_hi = true;
            }
            cur_y = cand_u16;
            cur_l = measured_l;
        }
    }

    // Phase 1: Gear-interval bracketing across 256-code nodes (kDacNodeX)
    while (!(has_lo && has_hi) && best_abs_err > tol) {
        check_cancel(cancel_flag);
        const bool go_up = (cur_l < desired_brightness);
        const int next_y = go_up ? next_gear_up(static_cast<int>(cur_y), max_b)
                                 : next_gear_down(static_cast<int>(cur_y), min_b);
        if (next_y == static_cast<int>(cur_y)) {
            break;
        }

        const uint16_t y_u16 = static_cast<uint16_t>(next_y);
        const double measured_l = record_probe(y_u16);
        if (measured_l < desired_brightness) {
            lo_y = next_y;
            lo_l = measured_l;
            has_lo = true;
        } else if (measured_l > desired_brightness) {
            hi_y = next_y;
            hi_l = measured_l;
            has_hi = true;
        } else {
            break;
        }
        cur_y = y_u16;
        cur_l = measured_l;
    }

    // Phase 2: Bracketed interval refinement via linear interpolation with bisection fallback
    int refine_iters = 0;
    int last_updated_side = 0;  // -1 for lo, +1 for hi
    int same_side_streak = 0;
    while (has_lo && has_hi && refine_iters < max_interval_iters && best_abs_err > tol && (hi_y - lo_y) > 1) {
        check_cancel(cancel_flag);
        int next_y = (lo_y + hi_y) / 2;
        if (same_side_streak < 2 && hi_l > lo_l + 1e-6) {
            const double t = (desired_brightness - lo_l) / (hi_l - lo_l);
            const int interp_y = static_cast<int>(std::llround(
                static_cast<double>(lo_y) + t * static_cast<double>(hi_y - lo_y)));
            if (interp_y > lo_y && interp_y < hi_y) {
                next_y = interp_y;
            }
        }

        const uint16_t y_u16 = static_cast<uint16_t>(next_y);
        const double measured_l = record_probe(y_u16);
        ++refine_iters;
        if (measured_l < desired_brightness) {
            lo_y = next_y;
            lo_l = measured_l;
            same_side_streak = (last_updated_side == -1) ? (same_side_streak + 1) : 1;
            last_updated_side = -1;
        } else if (measured_l > desired_brightness) {
            hi_y = next_y;
            hi_l = measured_l;
            same_side_streak = (last_updated_side == 1) ? (same_side_streak + 1) : 1;
            last_updated_side = 1;
        } else {
            break;
        }
    }

    // Leave target parked at best_y
    if (!session.current_y().has_value() || *session.current_y() != best_y) {
        session.adjust(best_y);
    }

    SinglePointRefineResult res;
    res.x = x;
    res.best_y = best_y;
    res.desired_brightness = desired_brightness;
    res.measured_brightness = best_l;
    res.iterations = iters;
    res.converged = (best_abs_err <= tol);
    if (best_y == 0 && best_l > desired_brightness + tol) {
        res.saturation = uv::core::DacSaturationFlag::ClampedLow;
    } else if (best_y == session.target_max() && best_l < desired_brightness - tol) {
        res.saturation = uv::core::DacSaturationFlag::ClampedHigh;
    }
    return res;
}

std::vector<uint16_t> DacAutoCalibrator::default_verification_codes() {
    // 9 points covering endpoints, nodes, and non-node midpoints (128, 3968, etc.)
    return {0, 128, 512, 1024, 1792, 2304, 3072, 3712, 4095};
}

VerificationReport DacAutoCalibrator::run_normal_mode_verification(
    const std::shared_ptr<SetpointDevice>& target,
    const std::shared_ptr<SetpointDevice>& reference,
    const std::optional<uv::core::TargetBrightnessCurve>& target_curve,
    const std::vector<uint16_t>& test_codes,
    double settle_seconds,
    double pass_tolerance,
    const AutoCalibrationOptions& opts,
    const std::atomic<bool>& cancel_flag,
    const ProgressCallbackFn& on_progress) {
    if (!target) {
        throw std::invalid_argument("一致性回测缺少目标设备。");
    }
    if (!target_sampler_) {
        throw std::invalid_argument("一致性回测缺少目标亮度采样源。");
    }
    const bool dual = (reference != nullptr);
    if (dual && !reference_sampler_) {
        throw std::invalid_argument("双机回测缺少参考亮度采样源。");
    }
    if (!dual && !target_curve.has_value()) {
        throw std::invalid_argument("单机回测必须提供目标亮度曲线。");
    }
    if (test_codes.empty()) {
        throw std::invalid_argument("一致性回测至少需要 1 个测试设定值。");
    }

    // Verify NORMAL mode BEFORE writing anything
    if (target->read_mode() != kDacModeNormal) {
        throw std::runtime_error("目标设备不处于 NORMAL 正常模式，请先恢复正常模式再进行回测验证。");
    }
    if (dual && reference->read_mode() != kDacModeNormal) {
        throw std::runtime_error("参考设备不处于 NORMAL 正常模式，无法进行回测验证。");
    }

    const uint16_t orig_target_sp = target->read_setpoint();
    const uint16_t orig_ref_sp = dual ? reference->read_setpoint() : 0;

    VerificationReport report;
    report.mode = dual ? uv::core::DacReferenceMode::DualCamera : uv::core::DacReferenceMode::TargetCurve;
    report.tolerance = std::max(0.1, pass_tolerance);
    report.nodes.reserve(test_codes.size());

    auto restore = [&]() {
        try {
            target->write_setpoint(orig_target_sp);
            if (target->read_setpoint() != orig_target_sp) {
                report.restore_errors.push_back("目标设备设定值恢复读回不一致");
            }
        } catch (const std::exception& ex) {
            report.restore_errors.push_back(std::string("目标设备设定值恢复失败：") + ex.what());
        }
        if (dual) {
            try {
                reference->write_setpoint(orig_ref_sp);
                if (reference->read_setpoint() != orig_ref_sp) {
                    report.restore_errors.push_back("参考设备设定值恢复读回不一致");
                }
            } catch (const std::exception& ex) {
                report.restore_errors.push_back(std::string("参考设备设定值恢复失败：") + ex.what());
            }
        }
    };

    try {
        for (size_t i = 0; i < test_codes.size(); ++i) {
            check_cancel(cancel_flag);
            const uint16_t x = std::min<uint16_t>(test_codes[i], 4095);
            if (target->read_mode() != kDacModeNormal ||
                (dual && reference->read_mode() != kDacModeNormal)) {
                throw std::runtime_error("回测期间检测到设备模式偏离 NORMAL，已停止验证。");
            }

            if (dual) {
                reference->write_setpoint(x);
                if (reference->read_setpoint() != x) {
                    throw std::runtime_error("参考设备回测设定值读回不一致。");
                }
            }
            target->write_setpoint(x);
            if (target->read_setpoint() != x) {
                throw std::runtime_error("目标设备回测设定值读回不一致。");
            }

            const double ready_at = clock_() + std::max(0.0, settle_seconds);
            const auto tgt_s = collect_steady_sample(target_sampler_, ready_at, opts, cancel_flag, clock_, sleep_fn_);
            const double tgt_mean = active_brightness(tgt_s.sample, opts.use_point_source_roi);
            double ref_mean = 0.0;
            if (dual) {
                const auto ref_s = collect_steady_sample(reference_sampler_, ready_at, opts, cancel_flag, clock_, sleep_fn_);
                ref_mean = active_brightness(ref_s.sample, opts.use_point_source_roi);
            } else {
                ref_mean = target_curve->evaluate(x);
            }

            const double err = tgt_mean - ref_mean;
            const bool passed = std::abs(err) <= report.tolerance;
            report.nodes.push_back(VerificationNodeResult{x, ref_mean, tgt_mean, err, passed});

            if (on_progress) {
                on_progress(AutoProgress{
                    static_cast<int>(i + 1),
                    static_cast<int>(test_codes.size()),
                    "verify",
                    "回测验证 " + std::to_string(i + 1) + "/" + std::to_string(test_codes.size()) +
                        " (x=" + std::to_string(x) + ")",
                    x
                });
            }
        }
    } catch (...) {
        restore();
        throw;
    }

    restore();

    double sum_abs = 0.0;
    double sum_sq = 0.0;
    double max_abs = 0.0;
    bool all_ok = true;
    for (const auto& n : report.nodes) {
        const double a = std::abs(n.error);
        sum_abs += a;
        sum_sq += a * a;
        max_abs = std::max(max_abs, a);
        if (!n.passed) all_ok = false;
    }
    const double inv = 1.0 / static_cast<double>(report.nodes.size());
    report.max_abs_error = max_abs;
    report.mean_abs_error = sum_abs * inv;
    report.rmse = std::sqrt(sum_sq * inv);
    report.all_passed = all_ok && report.restore_errors.empty();
    return report;
}

}  // namespace uv::dac
