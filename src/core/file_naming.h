#pragma once

#include <cstdint>
#include <filesystem>
#include <string>
#include <string_view>

namespace uv::core {

inline constexpr std::string_view kCsvNamePrefix = "spot_counts";
inline constexpr size_t kMaxDeviceNameLength = 64;

std::string sanitize_device_name(std::string_view device_name);
std::string build_csv_filename(double source_fps);
double parse_fps_from_csv_filename(const std::filesystem::path& path);

}  // namespace uv::core
