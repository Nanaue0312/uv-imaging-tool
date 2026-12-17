#include "core/file_naming.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <regex>
#include <stdexcept>
#include <unordered_set>

namespace uv::core {

namespace {

bool is_invalid_dir_char(unsigned char ch) {
    if (ch <= 0x1F || ch == 0x7F || std::isspace(ch)) {
        return true;
    }
    switch (ch) {
        case '<':
        case '>':
        case ':':
        case '"':
        case '/':
        case '\\':
        case '|':
        case '?':
        case '*':
            return true;
        default:
            return false;
    }
}

std::string trim_dots_underscores(const std::string& s) {
    size_t start = 0;
    while (start < s.size() && (s[start] == '.' || s[start] == '_')) {
        ++start;
    }
    size_t end = s.size();
    while (end > start && (s[end - 1] == '.' || s[end - 1] == '_')) {
        --end;
    }
    return s.substr(start, end - start);
}

std::string rtrim_dots_underscores(const std::string& s) {
    size_t end = s.size();
    while (end > 0 && (s[end - 1] == '.' || s[end - 1] == '_')) {
        --end;
    }
    return s.substr(0, end);
}

bool is_windows_reserved(const std::string& stem_upper) {
    static const std::unordered_set<std::string> kReserved = {
        "CON", "PRN", "AUX", "NUL",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
    };
    return kReserved.contains(stem_upper);
}

}  // namespace

std::string sanitize_device_name(std::string_view device_name) {
    if (device_name.empty()) {
        return {};
    }
    std::string out;
    out.reserve(device_name.size());
    bool prev_underscore = false;
    for (unsigned char ch : device_name) {
        if (is_invalid_dir_char(ch) || ch == '_') {
            if (!prev_underscore) {
                out.push_back('_');
                prev_underscore = true;
            }
        } else {
            out.push_back(static_cast<char>(ch));
            prev_underscore = false;
        }
    }
    out = trim_dots_underscores(out);
    if (out.size() > kMaxDeviceNameLength) {
        out.resize(kMaxDeviceNameLength);
    }
    out = rtrim_dots_underscores(out);
    if (out.empty()) {
        return {};
    }

    const size_t dot_pos = out.find('.');
    std::string stem = dot_pos == std::string::npos ? out : out.substr(0, dot_pos);
    std::transform(stem.begin(), stem.end(), stem.begin(),
                   [](unsigned char c) { return static_cast<char>(std::toupper(c)); });
    if (is_windows_reserved(stem)) {
        out = "device_" + out;
        if (out.size() > kMaxDeviceNameLength) {
            out.resize(kMaxDeviceNameLength);
        }
        out = rtrim_dots_underscores(out);
    }
    return out;
}

std::string build_csv_filename(double source_fps) {
    if (!std::isfinite(source_fps) || source_fps <= 0.0) {
        throw std::invalid_argument("相机没有提供有效帧率，无法生成带帧率的 CSV 文件名。");
    }
    const long long rounded = std::llround(source_fps);
    if (rounded <= 0) {
        throw std::invalid_argument("相机帧率四舍五入后无效。");
    }
    return std::string(kCsvNamePrefix) + "_fps_" + std::to_string(rounded) + ".csv";
}

double parse_fps_from_csv_filename(const std::filesystem::path& path) {
    const std::string name = path.filename().string();
    static const std::regex pattern(R"(^spot_counts_fps_(\d+)\.csv$)", std::regex::icase);
    std::smatch match;
    if (!std::regex_match(name, match, pattern)) {
        throw std::invalid_argument(
            "CSV 文件名中缺少帧率信息。应使用类似 spot_counts_fps_30.csv 的文件名。");
    }
    const double fps = static_cast<double>(std::stoll(match[1].str()));
    if (!std::isfinite(fps) || fps <= 0.0) {
        throw std::invalid_argument("CSV 文件名中的帧率无效：" + name);
    }
    return fps;
}

}  // namespace uv::core
