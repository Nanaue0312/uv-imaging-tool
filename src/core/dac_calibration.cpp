#include "core/dac_calibration.h"

#include <miniz.h>
#include <nlohmann/json.hpp>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <ctime>
#include <iomanip>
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
                                        const std::string& created_utc) {
    if (target_identity.empty() || reference_identity.empty()) {
        throw std::invalid_argument("需要两台设备的明确身份");
    }
    if (target_identity == reference_identity) {
        throw std::invalid_argument("目标与参考不能是同一台设备");
    }

    const auto lut = interpolate_dac_lut(points);
    const auto bin = serialize_dac_lut_bin(lut);
    const uint32_t crc = static_cast<uint32_t>(mz_crc32(MZ_CRC32_INIT, bin.data(), bin.size()));

    nlohmann::json manual_points_json = nlohmann::json::array();
    for (uint16_t nx : kDacNodeX) {
        const auto& pt = points.at(nx);
        manual_points_json.push_back({
            {"x", pt.x},
            {"y", pt.y},
            {"reference_mean", pt.reference_mean},
            {"target_mean", pt.target_mean},
            {"recorded_utc", pt.recorded_utc},
        });
    }

    nlohmann::json doc{
        {"format", "dac-manual-lut"},
        {"version", 1},
        {"created_utc", created_utc.empty() ? utc_iso_now() : created_utc},
        {"device_applied", false},
        {"selected_source", "manual"},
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
