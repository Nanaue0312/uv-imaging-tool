#pragma once

#include "core/models.h"

#include <filesystem>
#include <string>
#include <string_view>

namespace uv::core {

inline constexpr std::string_view kAppTempDirName = "uv-imaging-tool";
inline constexpr std::string_view kModuleNoiseDetect = "noise-detect";
inline constexpr std::string_view kModuleImageCalib = "image-calib";
inline constexpr std::string_view kModuleDacCalib = "dac-calib";

std::filesystem::path default_config_path();
std::filesystem::path default_output_directory();

struct AppConfig {
    DetectionSettings detection;
    std::filesystem::path output_directory = default_output_directory();
    UsbPuControlSettings usb_pu_controls;
    bool export_spot_coordinates = false;

    std::filesystem::path module_output_directory(std::string_view module_name) const {
        return output_directory / std::filesystem::path(module_name);
    }

    static AppConfig load(const std::filesystem::path& path = default_config_path());
    void save(const std::filesystem::path& path = default_config_path()) const;
};

}  // namespace uv::core
