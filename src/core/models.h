#pragma once

#include <cmath>
#include <cstdint>
#include <filesystem>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace uv::core {

struct DetectionSettings {
    int white_threshold = 220;
    int min_spot_area = 5;
    int max_spot_area = 500;
    int blur_kernel_size = 3;
    int morphology_kernel_size = 3;

    void validate() const {
        if (white_threshold < 0 || white_threshold > 255) {
            throw std::invalid_argument("白色阈值必须在 0 到 255 之间。");
        }
        if (min_spot_area < 1) {
            throw std::invalid_argument("最小光斑面积必须大于 0。");
        }
        if (max_spot_area < min_spot_area) {
            throw std::invalid_argument("最大光斑面积不能小于最小光斑面积。");
        }
        if (blur_kernel_size < 1 || (blur_kernel_size % 2) == 0) {
            throw std::invalid_argument("模糊核大小必须是大于 0 的奇数。");
        }
        if (morphology_kernel_size < 1 || (morphology_kernel_size % 2) == 0) {
            throw std::invalid_argument("形态学核大小必须是大于 0 的奇数。");
        }
    }

    bool operator==(const DetectionSettings&) const = default;
};

struct UsbPuControlSettings {
    std::optional<double> brightness;
    std::optional<double> contrast;
    std::optional<double> saturation;
    std::optional<double> hue;
    std::optional<double> sharpness;
    std::optional<double> gamma;
    std::optional<double> gain;
    std::optional<double> backlight_compensation;
    std::optional<double> white_balance_temperature;

    void validate() const {
        auto check = [](const char* name, const std::optional<double>& value) {
            if (value.has_value() && !std::isfinite(*value)) {
                throw std::invalid_argument(std::string("USB PU 参数 ") + name + " 必须是有限数字。");
            }
        };
        check("brightness", brightness);
        check("contrast", contrast);
        check("saturation", saturation);
        check("hue", hue);
        check("sharpness", sharpness);
        check("gamma", gamma);
        check("gain", gain);
        check("backlight_compensation", backlight_compensation);
        check("white_balance_temperature", white_balance_temperature);
    }

    bool operator==(const UsbPuControlSettings&) const = default;
};

struct BoundingBox {
    int x = 0;
    int y = 0;
    int width = 0;
    int height = 0;

    std::pair<double, double> center() const {
        return {
            static_cast<double>(x) + static_cast<double>(width - 1) / 2.0,
            static_cast<double>(y) + static_cast<double>(height - 1) / 2.0,
        };
    }

    bool operator==(const BoundingBox&) const = default;
};

struct FrameRecord {
    int frame_index = 0;
    std::string timestamp;
    double elapsed_seconds = 0.0;
    int spot_count = 0;
    std::string image_path;
    std::vector<std::pair<double, double>> spot_coordinates;
    std::optional<uint64_t> device_stream_id;
    std::optional<uint32_t> device_frame_seq;
};

struct SessionSummary {
    std::filesystem::path output_directory;
    std::filesystem::path csv_path;
    std::optional<std::filesystem::path> chart_path;
    std::filesystem::path session_path;
    int total_frames = 0;
    int64_t dropped_frames = 0;
    double duration_seconds = 0.0;
    std::string status = "completed";
    std::string failure_reason;
};

}  // namespace uv::core
