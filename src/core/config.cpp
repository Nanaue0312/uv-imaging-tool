#include "core/config.h"

#include <nlohmann/json.hpp>

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <fstream>
#include <stdexcept>

namespace uv::core {

namespace {

using json = nlohmann::json;

std::string get_env_string(const char* name) {
#ifdef _WIN32
    char* raw = nullptr;
    size_t len = 0;
    if (_dupenv_s(&raw, &len, name) == 0 && raw != nullptr) {
        std::string value(raw);
        std::free(raw);
        return value;
    }
    return {};
#else
    const char* raw = std::getenv(name);
    return raw ? std::string(raw) : std::string{};
#endif
}

std::filesystem::path user_home_directory() {
#ifdef _WIN32
    if (const std::string userprofile = get_env_string("USERPROFILE"); !userprofile.empty()) {
        return std::filesystem::path(userprofile);
    }
    const std::string homedrive = get_env_string("HOMEDRIVE");
    const std::string homepath = get_env_string("HOMEPATH");
    if (!homedrive.empty() && !homepath.empty()) {
        return std::filesystem::path(homedrive + homepath);
    }
#else
    if (const std::string home = get_env_string("HOME"); !home.empty()) {
        return std::filesystem::path(home);
    }
#endif
    return std::filesystem::temp_directory_path();
}

std::filesystem::path expand_user_path(const std::string& raw) {
    if (raw == "~") {
        return user_home_directory();
    }
    if (raw.size() >= 2 && raw[0] == '~' && (raw[1] == '/' || raw[1] == '\\')) {
        return user_home_directory() / std::filesystem::path(raw.substr(2));
    }
    return std::filesystem::path(raw);
}

int read_int_field(const json& obj, const char* key, int default_val) {
    auto it = obj.find(key);
    if (it == obj.end() || it->is_null()) {
        return default_val;
    }
    if (it->is_number_integer()) {
        return it->get<int>();
    }
    if (it->is_number_float()) {
        return static_cast<int>(it->get<double>());
    }
    if (it->is_string()) {
        return std::stoi(it->get<std::string>());
    }
    throw std::invalid_argument(std::string("检测参数 ") + key + " 必须是整数。");
}

std::optional<double> read_optional_double(const json& obj, const char* key) {
    auto it = obj.find(key);
    if (it == obj.end() || it->is_null()) {
        return std::nullopt;
    }
    if (it->is_string()) {
        const auto s = it->get<std::string>();
        if (s.empty()) {
            return std::nullopt;
        }
        double v = std::stod(s);
        if (!std::isfinite(v)) {
            throw std::invalid_argument(std::string("USB PU 参数 ") + key + " 必须是有限数字。");
        }
        return v;
    }
    if (it->is_number()) {
        double v = it->get<double>();
        if (!std::isfinite(v)) {
            throw std::invalid_argument(std::string("USB PU 参数 ") + key + " 必须是有限数字。");
        }
        return v;
    }
    throw std::invalid_argument(std::string("USB PU 参数 ") + key + " 必须是数字。");
}

DetectionSettings parse_detection(const json& obj) {
    if (!obj.is_object()) {
        throw std::invalid_argument("detection 配置必须是对象。");
    }
    DetectionSettings defaults;
    DetectionSettings s;
    s.white_threshold = read_int_field(obj, "white_threshold", defaults.white_threshold);
    s.min_spot_area = read_int_field(obj, "min_spot_area", defaults.min_spot_area);
    s.max_spot_area = read_int_field(obj, "max_spot_area", defaults.max_spot_area);
    s.blur_kernel_size = read_int_field(obj, "blur_kernel_size", defaults.blur_kernel_size);
    s.morphology_kernel_size = read_int_field(obj, "morphology_kernel_size", defaults.morphology_kernel_size);
    s.validate();
    return s;
}

UsbPuControlSettings parse_usb_pu(const json& obj) {
    if (!obj.is_object()) {
        throw std::invalid_argument("usb_pu_controls 配置必须是对象。");
    }
    UsbPuControlSettings pu;
    pu.brightness = read_optional_double(obj, "brightness");
    pu.contrast = read_optional_double(obj, "contrast");
    pu.saturation = read_optional_double(obj, "saturation");
    pu.hue = read_optional_double(obj, "hue");
    pu.sharpness = read_optional_double(obj, "sharpness");
    pu.gamma = read_optional_double(obj, "gamma");
    pu.gain = read_optional_double(obj, "gain");
    pu.backlight_compensation = read_optional_double(obj, "backlight_compensation");
    pu.white_balance_temperature = read_optional_double(obj, "white_balance_temperature");
    pu.validate();
    return pu;
}

std::filesystem::path system_temp_directory() {
#ifndef _WIN32
    std::error_code ec;
    if (std::filesystem::exists("/tmp", ec)) {
        return std::filesystem::path("/tmp");
    }
#endif
    return std::filesystem::temp_directory_path();
}

std::filesystem::path normalize_comparable(const std::filesystem::path& p) {
    std::error_code ec;
    auto abs_p = std::filesystem::absolute(p, ec);
    if (ec) {
        return p.lexically_normal();
    }
    auto norm = abs_p.lexically_normal();
    // Strip trailing separator if not root path (e.g. C:\Temp\ vs C:\Temp)
    if (norm.has_relative_path() && norm.filename().empty()) {
        norm = norm.parent_path();
    }
    return norm;
}

std::filesystem::path parse_output_root(const json& raw) {
    const auto fallback = default_output_directory();
    const auto sys_tmp = normalize_comparable(system_temp_directory());

    if (auto it = raw.find("output_root"); it != raw.end() && it->is_string()) {
        const auto s = it->get<std::string>();
        if (!s.empty()) {
            const auto configured = expand_user_path(s);
            if (normalize_comparable(configured) == sys_tmp) {
                return fallback;
            }
            return configured;
        }
    }

    auto it = raw.find("output_directory");
    if (it == raw.end() || !it->is_string() || it->get<std::string>().empty()) {
        return fallback;
    }

    const auto legacy = expand_user_path(it->get<std::string>());
    std::error_code ec;
    const auto legacy_abs = normalize_comparable(legacy);
    const auto cwd = std::filesystem::current_path(ec);
    const auto mod = std::filesystem::path(kModuleNoiseDetect);
    const auto fallback_norm = normalize_comparable(fallback);
    if (!ec && (legacy_abs == normalize_comparable(cwd / "output") ||
                legacy_abs == normalize_comparable(cwd / mod) ||
                legacy_abs == sys_tmp ||
                legacy_abs == normalize_comparable(sys_tmp / mod) ||
                legacy_abs == normalize_comparable(fallback_norm / mod))) {
        return fallback;
    }
    return legacy;
}

bool parse_export_coords(const json& raw) {
    auto it = raw.find("export_spot_coordinates");
    if (it == raw.end()) {
        return false;
    }
    if (it->is_boolean()) {
        return it->get<bool>();
    }
    if (it->is_string()) {
        std::string s = it->get<std::string>();
        std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
        if (s == "true") {
            return true;
        }
        if (s == "false") {
            return false;
        }
    }
    throw std::invalid_argument("export_spot_coordinates 配置必须是布尔值。");
}

json serialize_detection(const DetectionSettings& s) {
    return json{
        {"white_threshold", s.white_threshold},
        {"min_spot_area", s.min_spot_area},
        {"max_spot_area", s.max_spot_area},
        {"blur_kernel_size", s.blur_kernel_size},
        {"morphology_kernel_size", s.morphology_kernel_size},
    };
}

json serialize_usb_pu(const UsbPuControlSettings& pu) {
    pu.validate();
    json obj = json::object();
    auto put = [&](const char* key, const std::optional<double>& v) {
        if (v.has_value()) {
            obj[key] = *v;
        }
    };
    put("brightness", pu.brightness);
    put("contrast", pu.contrast);
    put("saturation", pu.saturation);
    put("hue", pu.hue);
    put("sharpness", pu.sharpness);
    put("gamma", pu.gamma);
    put("gain", pu.gain);
    put("backlight_compensation", pu.backlight_compensation);
    put("white_balance_temperature", pu.white_balance_temperature);
    return obj;
}

}  // namespace

std::filesystem::path default_config_path() {
    return user_home_directory() / ".noise_detect_tool.json";
}

std::filesystem::path default_output_directory() {
    return system_temp_directory() / std::filesystem::path(kAppTempDirName);
}

AppConfig AppConfig::load(const std::filesystem::path& path) {
    std::error_code ec;
    if (!std::filesystem::exists(path, ec)) {
        return AppConfig{};
    }
    try {
        std::ifstream input(path);
        if (!input.is_open()) {
            return AppConfig{};
        }
        json raw = json::parse(input);
        if (!raw.is_object()) {
            return AppConfig{};
        }
        AppConfig cfg;
        cfg.detection = parse_detection(raw.contains("detection") ? raw.at("detection") : json::object());
        cfg.output_directory = parse_output_root(raw);
        cfg.usb_pu_controls = parse_usb_pu(raw.contains("usb_pu_controls") ? raw.at("usb_pu_controls") : json::object());
        cfg.export_spot_coordinates = parse_export_coords(raw);
        return cfg;
    } catch (...) {
        return AppConfig{};
    }
}

void AppConfig::save(const std::filesystem::path& path) const {
    detection.validate();
    usb_pu_controls.validate();

    json payload{
        {"detection", serialize_detection(detection)},
        {"output_root", output_directory.string()},
        {"usb_pu_controls", serialize_usb_pu(usb_pu_controls)},
        {"export_spot_coordinates", export_spot_coordinates},
    };

    if (path.has_parent_path()) {
        std::filesystem::create_directories(path.parent_path());
    }
    std::ofstream output(path, std::ios::binary | std::ios::trunc);
    if (!output.is_open()) {
        throw std::runtime_error("无法写入配置文件: " + path.string());
    }
    output << payload.dump(2);
}

}  // namespace uv::core
