#include "core/dac_calibration.h"

#include <miniz.h>
#include <nlohmann/json.hpp>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <ctime>
#include <iomanip>
#include <numeric>
#include <sstream>
#include <stdexcept>

namespace uv::core {

namespace {

std::string utc_iso_now() {
    const auto now = std::chrono::system_clock::now();
    const auto time_t_val = std::chrono::system_clock::to_time_t(now);
    std::tm utc_tm{};
#ifdef _WIN32
    gmtime_s(&utc_tm, &time_t_val);
#else
    gmtime_r(&time_t_val, &utc_tm);
#endif
    std::ostringstream oss;
    oss << std::put_time(&utc_tm, "%Y-%m-%dT%H:%M:%S+00:00");
    return oss.str();
}

std::string format_crc32_hex(uint32_t crc) {
    std::ostringstream oss;
    oss << std::hex << std::nouppercase << std::setw(8) << std::setfill('0') << crc;
    return oss.str();
}

const char* point_source_name(DacPointSource src) {
    switch (src) {
        case DacPointSource::Manual: return "manual";
        case DacPointSource::AutoSweep: return "auto_sweep";
        case DacPointSource::AutoRefined: return "auto_refined";
    }
    return "manual";
}

const char* saturation_name(DacSaturationFlag flag) {
    switch (flag) {
        case DacSaturationFlag::None: return "none";
        case DacSaturationFlag::ClampedLow: return "clamped_low";
        case DacSaturationFlag::ClampedHigh: return "clamped_high";
    }
    return "none";
}

const char* curve_kind_to_string(TargetCurveKind kind) {
    switch (kind) {
        case TargetCurveKind::Linear: return "linear";
        case TargetCurveKind::Gamma: return "gamma";
        case TargetCurveKind::CustomNodes: return "custom_nodes";
    }
    return "linear";
}

TargetCurveKind curve_kind_from_string(const std::string& s) {
    if (s == "linear") return TargetCurveKind::Linear;
    if (s == "gamma") return TargetCurveKind::Gamma;
    if (s == "custom_nodes") return TargetCurveKind::CustomNodes;
    throw std::invalid_argument("未知目标亮度曲线类型：" + s);
}

double interpolate_monotone_brightness(const std::vector<DacResponseSample>& curve, uint16_t code) {
    if (curve.empty()) return 0.0;
    if (code <= curve.front().code) return curve.front().brightness;
    if (code >= curve.back().code) return curve.back().brightness;
    auto it = std::lower_bound(curve.begin(), curve.end(), code,
                               [](const DacResponseSample& s, uint16_t c) { return s.code < c; });
    if (it != curve.end() && it->code == code) {
        return it->brightness;
    }
    const auto prev = std::prev(it);
    const double span = static_cast<double>(it->code - prev->code);
    if (span <= 0.0) return prev->brightness;
    const double t = static_cast<double>(code - prev->code) / span;
    return prev->brightness + t * (it->brightness - prev->brightness);
}

}  // namespace

void DacManualPoint::validate() const {
    if (x > 4095 || y > 4095) {
        throw std::invalid_argument("设定值/输出码必须为0–4095整数");
    }
    if (std::find(kDacNodeX.begin(), kDacNodeX.end(), x) == kDacNodeX.end()) {
        throw std::invalid_argument("不是固定17点中的参考输入");
    }
    if (!std::isfinite(reference_mean) || reference_mean < 0.0 || reference_mean > 255.0 ||
        !std::isfinite(target_mean) || target_mean < 0.0 || target_mean > 255.0) {
        throw std::invalid_argument("画面亮度必须为0–255有限数值");
    }
    if (recorded_utc.empty()) {
        throw std::invalid_argument("标定点时间无效");
    }
}

TargetBrightnessCurve TargetBrightnessCurve::make_linear(double min_l,
                                                         double max_l,
                                                         const std::string& name) {
    TargetBrightnessCurve c;
    c.name = name.empty() ? "标准线性目标曲线" : name;
    c.kind = TargetCurveKind::Linear;
    c.min_brightness = min_l;
    c.max_brightness = max_l;
    c.gamma = 1.0;
    c.validate();
    c.node_brightness = c.evaluate_nodes();
    return c;
}

TargetBrightnessCurve TargetBrightnessCurve::make_gamma(double min_l,
                                                        double max_l,
                                                        double gamma,
                                                        const std::string& name) {
    TargetBrightnessCurve c;
    c.name = name.empty() ? "Gamma 目标曲线" : name;
    c.kind = TargetCurveKind::Gamma;
    c.min_brightness = min_l;
    c.max_brightness = max_l;
    c.gamma = gamma;
    c.validate();
    c.node_brightness = c.evaluate_nodes();
    return c;
}

TargetBrightnessCurve TargetBrightnessCurve::from_node_brightness(
    const std::array<double, kDacNodeCount>& nodes,
    const std::string& name) {
    TargetBrightnessCurve c;
    c.name = name.empty() ? "自定义目标亮度曲线" : name;
    c.kind = TargetCurveKind::CustomNodes;
    c.node_brightness = nodes;
    c.min_brightness = nodes.front();
    c.max_brightness = nodes.back();
    c.gamma = 1.0;
    c.validate();
    return c;
}

void TargetBrightnessCurve::validate() const {
    if (kind == TargetCurveKind::Linear || kind == TargetCurveKind::Gamma) {
        if (!std::isfinite(min_brightness) || !std::isfinite(max_brightness) ||
            min_brightness < 0.0 || max_brightness > 255.0 || min_brightness > max_brightness) {
            throw std::invalid_argument("目标亮度范围必须在 0..255 内且下限不大于上限。");
        }
        if (kind == TargetCurveKind::Gamma && (!std::isfinite(gamma) || gamma <= 0.05 || gamma > 10.0)) {
            throw std::invalid_argument("Gamma 系数必须在 (0.05, 10.0] 范围内。");
        }
    } else {
        for (size_t i = 0; i < kDacNodeCount; ++i) {
            const double v = node_brightness[i];
            if (!std::isfinite(v) || v < 0.0 || v > 255.0) {
                throw std::invalid_argument("自定义目标曲线节点亮度必须在 0..255 内。");
            }
            if (i > 0 && v < node_brightness[i - 1] - 1e-6) {
                throw std::invalid_argument("自定义目标曲线节点亮度必须单调不减。");
            }
        }
    }
}

double TargetBrightnessCurve::evaluate(uint16_t x) const {
    validate();
    const uint16_t clamped_x = std::min<uint16_t>(x, 4095);
    const double t = static_cast<double>(clamped_x) / 4095.0;
    if (kind == TargetCurveKind::Linear) {
        return min_brightness + (max_brightness - min_brightness) * t;
    }
    if (kind == TargetCurveKind::Gamma) {
        return min_brightness + (max_brightness - min_brightness) * std::pow(t, gamma);
    }
    const size_t idx = std::min<size_t>(clamped_x / 256, kDacNodeCount - 2);
    const double x0 = static_cast<double>(kDacNodeX[idx]);
    const double x1 = static_cast<double>(kDacNodeX[idx + 1]);
    const double alpha = (static_cast<double>(clamped_x) - x0) / (x1 - x0);
    return node_brightness[idx] + alpha * (node_brightness[idx + 1] - node_brightness[idx]);
}

std::array<double, kDacNodeCount> TargetBrightnessCurve::evaluate_nodes() const {
    validate();
    std::array<double, kDacNodeCount> out{};
    for (size_t i = 0; i < kDacNodeCount; ++i) {
        out[i] = evaluate(kDacNodeX[i]);
    }
    return out;
}

std::string TargetBrightnessCurve::to_json_string() const {
    validate();
    const auto nodes = evaluate_nodes();
    nlohmann::json nodes_json = nlohmann::json::array();
    for (size_t i = 0; i < kDacNodeCount; ++i) {
        nodes_json.push_back({
            {"x", kDacNodeX[i]},
            {"brightness", nodes[i]},
        });
    }
    nlohmann::json doc{
        {"format", "dac-target-brightness-curve"},
        {"version", 1},
        {"name", name},
        {"kind", curve_kind_to_string(kind)},
        {"min_brightness", min_brightness},
        {"max_brightness", max_brightness},
        {"gamma", gamma},
        {"nodes", nodes_json},
    };
    return doc.dump(2);
}

TargetBrightnessCurve TargetBrightnessCurve::from_json_string(const std::string& json_text) {
    const auto doc = nlohmann::json::parse(json_text);
    if (!doc.is_object() || doc.value("format", "") != "dac-target-brightness-curve") {
        throw std::invalid_argument("不是有效的目标亮度曲线 JSON 文件。");
    }
    TargetBrightnessCurve c;
    c.name = doc.value("name", std::string("导入目标亮度曲线"));
    c.kind = curve_kind_from_string(doc.value("kind", std::string("custom_nodes")));
    c.min_brightness = doc.value("min_brightness", 15.0);
    c.max_brightness = doc.value("max_brightness", 230.0);
    c.gamma = doc.value("gamma", 1.0);

    if (doc.contains("nodes") && doc["nodes"].is_array() && doc["nodes"].size() == kDacNodeCount) {
        for (size_t i = 0; i < kDacNodeCount; ++i) {
            const auto& entry = doc["nodes"][i];
            if (entry.is_object()) {
                const uint16_t nx = entry.at("x").get<uint16_t>();
                if (nx != kDacNodeX[i]) {
                    throw std::invalid_argument("目标亮度曲线节点 x 顺序与固定 17 点不匹配。");
                }
                c.node_brightness[i] = entry.at("brightness").get<double>();
            } else {
                c.node_brightness[i] = entry.get<double>();
            }
        }
    } else if (c.kind == TargetCurveKind::CustomNodes) {
        throw std::invalid_argument("自定义目标亮度曲线必须包含全部 17 个节点亮度。");
    }
    c.validate();
    if (c.kind != TargetCurveKind::CustomNodes) {
        c.node_brightness = c.evaluate_nodes();
    }
    return c;
}

std::vector<uint16_t> build_dac_sweep_codes(size_t count) {
    if (count < 2) {
        throw std::invalid_argument("扫点数量必须至少为 2。");
    }
    if (count == kDacNodeCount) {
        return std::vector<uint16_t>(kDacNodeX.begin(), kDacNodeX.end());
    }
    std::vector<uint16_t> codes;
    codes.reserve(count);
    const size_t segments = count - 1;
    for (size_t i = 0; i < count; ++i) {
        uint16_t code = 0;
        if (i == segments) {
            code = 4095;
        } else {
            const double raw = (4096.0 * static_cast<double>(i)) / static_cast<double>(segments);
            code = static_cast<uint16_t>(std::min<int>(4095, static_cast<int>(std::llround(raw))));
        }
        if (codes.empty() || codes.back() != code) {
            codes.push_back(code);
        }
    }
    if (codes.back() != 4095) {
        codes.push_back(4095);
    }
    return codes;
}

std::vector<DacResponseSample> isotonic_regression_response(
    const std::vector<DacResponseSample>& raw_samples,
    bool* had_drop_out,
    double* max_drop_out) {
    if (raw_samples.size() < 2) {
        throw std::invalid_argument("响应曲线至少需要 2 个采样点。");
    }

    // Group & average duplicate codes while sorting ascending by code
    std::map<uint16_t, std::pair<double, size_t>> grouped_mean;
    std::map<uint16_t, double> grouped_std;
    for (const auto& s : raw_samples) {
        if (s.code > 4095) {
            throw std::invalid_argument("响应采样输出码超出 0..4095 范围。");
        }
        if (!std::isfinite(s.brightness) || s.brightness < 0.0 || s.brightness > 255.0) {
            throw std::invalid_argument("响应采样亮度必须在 0..255 内。");
        }
        auto& entry = grouped_mean[s.code];
        entry.first += s.brightness;
        entry.second += 1;
        grouped_std[s.code] = std::max(grouped_std[s.code], std::isfinite(s.stddev) ? s.stddev : 0.0);
    }

    std::vector<DacResponseSample> sorted;
    sorted.reserve(grouped_mean.size());
    for (const auto& [code, acc] : grouped_mean) {
        sorted.push_back(DacResponseSample{
            code,
            acc.first / static_cast<double>(acc.second),
            grouped_std[code],
        });
    }
    if (sorted.size() < 2) {
        throw std::invalid_argument("响应曲线至少需要 2 个不同的输出码。");
    }

    bool had_drop = false;
    double max_drop = 0.0;
    for (size_t i = 1; i < sorted.size(); ++i) {
        const double drop = sorted[i - 1].brightness - sorted[i].brightness;
        if (drop > 1e-9) {
            had_drop = true;
            max_drop = std::max(max_drop, drop);
        }
    }
    if (had_drop_out) *had_drop_out = had_drop;
    if (max_drop_out) *max_drop_out = max_drop;

    // PAVA: Pool Adjacent Violators Algorithm (non-decreasing L2 projection)
    struct Block {
        size_t start = 0;
        size_t count = 0;
        double sum = 0.0;
        double mean() const { return sum / static_cast<double>(count); }
    };
    std::vector<Block> blocks;
    blocks.reserve(sorted.size());
    for (size_t i = 0; i < sorted.size(); ++i) {
        blocks.push_back(Block{i, 1, sorted[i].brightness});
        while (blocks.size() >= 2 &&
               blocks[blocks.size() - 2].mean() > blocks.back().mean()) {
            Block last = blocks.back();
            blocks.pop_back();
            blocks.back().count += last.count;
            blocks.back().sum += last.sum;
        }
    }

    std::vector<DacResponseSample> result = sorted;
    for (const auto& b : blocks) {
        const double m = std::clamp(b.mean(), 0.0, 255.0);
        for (size_t i = b.start; i < b.start + b.count; ++i) {
            result[i].brightness = m;
        }
    }
    return result;
}

SweepInvertResult invert_response_to_dac_points(
    const std::vector<DacResponseSample>& raw_target_response,
    const std::array<double, kDacNodeCount>& desired_brightness_at_nodes,
    const std::string& recorded_utc) {
    SweepInvertResult out;
    out.monotone_response = isotonic_regression_response(
        raw_target_response, &out.had_non_monotonic_raw, &out.max_raw_drop);

    const auto& resp = out.monotone_response;
    out.response_min_brightness = resp.front().brightness;
    out.response_max_brightness = resp.back().brightness;

    const std::string stamp = recorded_utc.empty() ? utc_iso_now() : recorded_utc;

    // Ensure desired brightness is finite & in [0, 255]
    for (double d : desired_brightness_at_nodes) {
        if (!std::isfinite(d) || d < 0.0 || d > 255.0) {
            throw std::invalid_argument("目标节点亮度必须在 0..255 内。");
        }
    }

    uint16_t prev_y = 0;
    for (size_t k = 0; k < kDacNodeCount; ++k) {
        const uint16_t x = kDacNodeX[k];
        const double target_l = desired_brightness_at_nodes[k];

        uint16_t y = 0;
        DacSaturationFlag sat = DacSaturationFlag::None;

        if (target_l <= resp.front().brightness + 1e-9) {
            y = resp.front().code;
            if (target_l < resp.front().brightness - 0.25) {
                sat = DacSaturationFlag::ClampedLow;
                out.saturated_low_count++;
            }
        } else if (target_l >= resp.back().brightness - 1e-9) {
            y = resp.back().code;
            if (target_l > resp.back().brightness + 0.25) {
                sat = DacSaturationFlag::ClampedHigh;
                out.saturated_high_count++;
            }
        } else {
            // Find interval [i, i+1] where resp[i].brightness <= target_l <= resp[i+1].brightness
            size_t i = 0;
            while (i + 1 < resp.size() && resp[i + 1].brightness < target_l) {
                ++i;
            }
            if (i + 1 >= resp.size()) {
                y = resp.back().code;
            } else {
                const double l0 = resp[i].brightness;
                const double l1 = resp[i + 1].brightness;
                if (std::abs(l1 - l0) <= 1e-9) {
                    // Plateau: pick midpoint of the flat region covering target_l
                    size_t j = i + 1;
                    while (j + 1 < resp.size() && std::abs(resp[j + 1].brightness - l0) <= 1e-9) {
                        ++j;
                    }
                    const double mid_code = 0.5 * (static_cast<double>(resp[i].code) +
                                                   static_cast<double>(resp[j].code));
                    y = static_cast<uint16_t>(std::clamp<int>(
                        static_cast<int>(std::llround(mid_code)), 0, 4095));
                } else {
                    const double t = (target_l - l0) / (l1 - l0);
                    const double interp_y = static_cast<double>(resp[i].code) +
                                            t * static_cast<double>(resp[i + 1].code - resp[i].code);
                    y = static_cast<uint16_t>(std::clamp<int>(
                        static_cast<int>(std::llround(interp_y)), 0, 4095));
                }
            }
        }

        if (k > 0 && y < prev_y) {
            y = prev_y;
        }
        prev_y = y;

        DacManualPoint pt;
        pt.x = x;
        pt.y = y;
        pt.reference_mean = target_l;
        pt.target_mean = interpolate_monotone_brightness(resp, y);
        pt.recorded_utc = stamp;
        pt.source = DacPointSource::AutoSweep;
        pt.saturation = sat;
        pt.validate();
        out.points[x] = std::move(pt);
    }

    return out;
}

void enforce_monotonic_y(std::map<uint16_t, DacManualPoint>& points) {
    uint16_t prev_y = 0;
    bool has_prev = false;
    for (uint16_t nx : kDacNodeX) {
        auto it = points.find(nx);
        if (it == points.end()) continue;
        if (has_prev && it->second.y < prev_y) {
            it->second.y = prev_y;
        }
        prev_y = it->second.y;
        has_prev = true;
    }
}

std::array<uint16_t, kDacLutSize> interpolate_dac_lut(const std::map<uint16_t, DacManualPoint>& points) {
    if (points.size() != kDacNodeCount) {
        throw std::invalid_argument("需要全部17点，当前" + std::to_string(points.size()) + "/17");
    }
    for (uint16_t nx : kDacNodeX) {
        auto it = points.find(nx);
        if (it == points.end()) {
            throw std::invalid_argument("缺少固定17点中的参考输入 x=" + std::to_string(nx));
        }
        it->second.validate();
    }

    for (size_t i = 0; i + 1 < kDacNodeCount; ++i) {
        const auto& a = points.at(kDacNodeX[i]);
        const auto& b = points.at(kDacNodeX[i + 1]);
        if (a.y > b.y) {
            throw std::invalid_argument(
                "下降冲突：x=" + std::to_string(a.x) + "的y=" + std::to_string(a.y) +
                " > x=" + std::to_string(b.x) + "的y=" + std::to_string(b.y));
        }
    }

    std::array<uint16_t, kDacLutSize> lut{};
    for (size_t x = 0; x < kDacLutSize; ++x) {
        const size_t idx = std::min<size_t>(x / 256, 15);
        const auto& a = points.at(kDacNodeX[idx]);
        const auto& b = points.at(kDacNodeX[idx + 1]);
        const int64_t width = static_cast<int64_t>(b.x) - static_cast<int64_t>(a.x);
        const int64_t dx = static_cast<int64_t>(x) - static_cast<int64_t>(a.x);
        const int64_t dy = static_cast<int64_t>(b.y) - static_cast<int64_t>(a.y);
        const int64_t y = static_cast<int64_t>(a.y) + (2 * dx * dy + width) / (2 * width);
        lut[x] = static_cast<uint16_t>(y);
    }
    return lut;
}

std::vector<uint8_t> serialize_dac_lut_bin(const std::array<uint16_t, kDacLutSize>& lut) {
    std::vector<uint8_t> bin(kDacLutSize * 2);
    for (size_t i = 0; i < kDacLutSize; ++i) {
        bin[2 * i] = static_cast<uint8_t>(lut[i] & 0xFFu);
        bin[2 * i + 1] = static_cast<uint8_t>((lut[i] >> 8) & 0xFFu);
    }
    return bin;
}

std::vector<uint8_t> export_dac_lut_zip(const std::string& target_identity,
                                        const std::string& reference_identity,
                                        const std::map<uint16_t, DacManualPoint>& points,
                                        const std::string& created_utc,
                                        const DacExportMetadata* extra_meta) {
    if (target_identity.empty() || reference_identity.empty()) {
        throw std::invalid_argument("需要两台设备的明确身份");
    }
    if (target_identity == reference_identity) {
        throw std::invalid_argument("目标与参考不能是同一台设备");
    }

    const auto lut = interpolate_dac_lut(points);
    const auto bin = serialize_dac_lut_bin(lut);
    const uint32_t crc = static_cast<uint32_t>(mz_crc32(MZ_CRC32_INIT, bin.data(), bin.size()));

    bool any_auto = false;
    nlohmann::json manual_points_json = nlohmann::json::array();
    for (uint16_t nx : kDacNodeX) {
        const auto& pt = points.at(nx);
        if (pt.source != DacPointSource::Manual) any_auto = true;
        nlohmann::json item = {
            {"x", pt.x},
            {"y", pt.y},
            {"reference_mean", pt.reference_mean},
            {"target_mean", pt.target_mean},
            {"recorded_utc", pt.recorded_utc},
        };
        if (extra_meta != nullptr) {
            item["source"] = point_source_name(pt.source);
            item["saturation"] = saturation_name(pt.saturation);
            item["error"] = pt.error();
        }
        manual_points_json.push_back(std::move(item));
    }

    nlohmann::json doc{
        {"format", "dac-manual-lut"},
        {"version", 1},
        {"created_utc", created_utc.empty() ? utc_iso_now() : created_utc},
        {"device_applied", false},
        {"selected_source", (extra_meta && any_auto) ? "auto_assisted" : "manual"},
        {"metadata", {
            {"target_identity", target_identity},
            {"reference_identity", reference_identity},
            {"sessions", nlohmann::json::array()},
        }},
        {"target_identity_confirmation", "not_recorded"},
        {"fit", {
            {"method", "piecewise_linear_half_up"},
            {"manual_inputs", kDacNodeX},
            {"verified_inputs", nlohmann::json::array()},
            {"all_inputs_verified", false},
            {"monotonic_correction", false},
        }},
        {"mapping", {
            {"count", kDacLutSize},
            {"encoding", "uint16-le"},
            {"bytes", bin.size()},
            {"crc32_ieee", format_crc32_hex(crc)},
            {"values", lut},
        }},
        {"manual_points", manual_points_json},
        {"warning", "人工匹配；插值点未经实测，不代表已部署或效果已验证。"},
    };
    if (extra_meta != nullptr) {
        nlohmann::json cal_meta{
            {"reference_mode", extra_meta->reference_mode == DacReferenceMode::TargetCurve ? "target_curve" : "dual_camera"},
            {"steady_frames", extra_meta->steady_frames},
        };
        if (!extra_meta->target_curve_name.empty()) {
            cal_meta["target_curve_name"] = extra_meta->target_curve_name;
        }
        if (extra_meta->verified_max_abs_error.has_value()) {
            cal_meta["verified_max_abs_error"] = *extra_meta->verified_max_abs_error;
        }
        if (extra_meta->verified_rmse.has_value()) {
            cal_meta["verified_rmse"] = *extra_meta->verified_rmse;
        }
        doc["calibration_meta"] = std::move(cal_meta);
    }
    const std::string json_str = doc.dump(2);

    std::ostringstream csv_out;
    csv_out << "x,y,manual_point,reference_mean,target_mean\r\n";
    for (size_t x = 0; x < kDacLutSize; ++x) {
        auto it = points.find(static_cast<uint16_t>(x));
        if (it != points.end()) {
            csv_out << x << "," << lut[x] << ",1,"
                    << it->second.reference_mean << "," << it->second.target_mean << "\r\n";
        } else {
            csv_out << x << "," << lut[x] << ",0,,\r\n";
        }
    }
    const std::string csv_str = csv_out.str();

    mz_zip_archive zip{};
    if (!mz_zip_writer_init_heap(&zip, 0, 0)) {
        throw std::runtime_error("初始化 ZIP 归档失败");
    }

    auto add_entry = [&](const char* name, const void* data, size_t size) {
        if (!mz_zip_writer_add_mem(&zip, name, data, size, static_cast<mz_uint>(MZ_DEFAULT_COMPRESSION))) {
            mz_zip_writer_end(&zip);
            throw std::runtime_error(std::string("写入 ZIP 成员失败: ") + name);
        }
    };

    add_entry("curve.bin", bin.data(), bin.size());
    add_entry("curve.csv", csv_str.data(), csv_str.size());
    add_entry("curve.json", json_str.data(), json_str.size());

    void* out_buf = nullptr;
    size_t out_size = 0;
    if (!mz_zip_writer_finalize_heap_archive(&zip, &out_buf, &out_size)) {
        mz_zip_writer_end(&zip);
        throw std::runtime_error("完成 ZIP 归档失败");
    }
    mz_zip_writer_end(&zip);

    std::vector<uint8_t> result(static_cast<const uint8_t*>(out_buf),
                                static_cast<const uint8_t*>(out_buf) + out_size);
    mz_free(out_buf);
    return result;
}

}  // namespace uv::core
