#include "media/recording_types.h"

#include "core/file_naming.h"

#include <nlohmann/json.hpp>

#include <algorithm>
#include <cmath>
#include <fstream>
#include <sstream>
#include <stdexcept>

namespace uv::media {

namespace {

std::vector<std::string> parse_csv_line(const std::string& line) {
    std::vector<std::string> fields;
    std::string current;
    bool in_quotes = false;
    for (size_t i = 0; i < line.size(); ++i) {
        const char ch = line[i];
        if (in_quotes) {
            if (ch == '"') {
                if (i + 1 < line.size() && line[i + 1] == '"') {
                    current.push_back('"');
                    ++i;
                } else {
                    in_quotes = false;
                }
            } else {
                current.push_back(ch);
            }
        } else {
            if (ch == '"') {
                in_quotes = true;
            } else if (ch == ',') {
                fields.push_back(std::move(current));
                current.clear();
            } else if (ch != '\r') {
                current.push_back(ch);
            }
        }
    }
    fields.push_back(std::move(current));
    return fields;
}

std::string strip_utf8_bom(std::string s) {
    if (s.size() >= 3 &&
        static_cast<unsigned char>(s[0]) == 0xEF &&
        static_cast<unsigned char>(s[1]) == 0xBB &&
        static_cast<unsigned char>(s[2]) == 0xBF) {
        s.erase(0, 3);
    }
    return s;
}

std::string trim(std::string_view sv) {
    size_t start = 0;
    while (start < sv.size() && std::isspace(static_cast<unsigned char>(sv[start]))) {
        ++start;
    }
    size_t end = sv.size();
    while (end > start && std::isspace(static_cast<unsigned char>(sv[end - 1]))) {
        --end;
    }
    return std::string(sv.substr(start, end - start));
}

std::vector<std::pair<double, double>> parse_spot_coordinates(const std::string& raw) {
    const std::string trimmed = trim(raw);
    if (trimmed.empty()) {
        return {};
    }
    try {
        const auto j = nlohmann::json::parse(trimmed);
        if (!j.is_array()) {
            return {};
        }
        std::vector<std::pair<double, double>> coords;
        coords.reserve(j.size());
        for (const auto& item : j) {
            if (item.is_array() && item.size() == 2 &&
                item[0].is_number() && item[1].is_number()) {
                coords.emplace_back(item[0].get<double>(), item[1].get<double>());
            }
        }
        return coords;
    } catch (...) {
        return {};
    }
}

std::optional<std::filesystem::path> find_csv_in_directory(const std::filesystem::path& dir) {
    std::vector<std::filesystem::path> candidates;
    std::error_code ec;
    for (const auto& entry : std::filesystem::directory_iterator(dir, ec)) {
        if (!entry.is_regular_file()) {
            continue;
        }
        const auto name = entry.path().filename().string();
        if (name.rfind("spot_counts", 0) == 0 && entry.path().extension() == ".csv") {
            candidates.push_back(entry.path());
        }
    }
    if (candidates.empty()) {
        return std::nullopt;
    }
    std::sort(candidates.begin(), candidates.end());
    return candidates.back();
}

}  // namespace

std::string EncodeInfo::display_text() const {
    std::string state_text = state;
    if (state == "hardware") state_text = "硬件编码";
    else if (state == "software") state_text = "软件编码";
    else if (state == "fallback_opencv") state_text = "OpenCV 回退";
    else if (state == "unavailable") state_text = "不可用";
    else if (state == "unknown") state_text = "未知";

    std::string out = "编码状态：" + state_text;
    std::string detail;
    if (!backend.empty()) detail += backend;
    if (!codec.empty()) {
        if (!detail.empty()) detail += " ";
        detail += codec;
    }
    if (!detail.empty()) out += " · " + detail;
    if (!reason.empty()) out += " · " + reason;
    return out;
}

std::optional<std::filesystem::path> resolve_session_video_path(
    const std::filesystem::path& output_directory) {
    const auto session_path = output_directory / "session.json";
    if (std::filesystem::is_regular_file(session_path)) {
        try {
            std::ifstream in(session_path, std::ios::binary);
            if (in) {
                const auto j = nlohmann::json::parse(in);
                if (j.is_object() && j.contains("files") && j["files"].is_object()) {
                    const auto& files = j["files"];
                    if (files.contains("video") && files["video"].is_string()) {
                        const std::string vname = trim(files["video"].get<std::string>());
                        if (!vname.empty()) {
                            const std::filesystem::path raw_path(vname);
                            const auto candidate = raw_path.is_absolute()
                                ? raw_path
                                : (output_directory / raw_path);
                            if (std::filesystem::is_regular_file(candidate)) {
                                return candidate;
                            }
                        }
                    }
                }
            }
        } catch (...) {
        }
    }
    const std::string dir_name = output_directory.filename().string();
    if (!dir_name.empty()) {
        for (const char* ext : {".mp4", ".avi"}) {
            const auto candidate = output_directory / (dir_name + ext);
            if (std::filesystem::is_regular_file(candidate)) {
                return candidate;
            }
        }
    }
    for (const char* fallback : {"recording.mp4", "recording.avi"}) {
        const auto candidate = output_directory / fallback;
        if (std::filesystem::is_regular_file(candidate)) {
            return candidate;
        }
    }
    return std::nullopt;
}

LoadedRecording load_recording(const std::filesystem::path& input_path) {
    if (!std::filesystem::exists(input_path)) {
        throw std::runtime_error("找不到记录文件或目录：" + input_path.string());
    }

    LoadedRecording result;
    std::filesystem::path csv_path;
    std::filesystem::path session_path;

    if (std::filesystem::is_directory(input_path)) {
        result.output_directory = input_path;
        if (std::filesystem::is_regular_file(input_path / "session.json")) {
            session_path = input_path / "session.json";
        }
    } else if (input_path.filename() == "session.json") {
        result.output_directory = input_path.parent_path();
        session_path = input_path;
    } else if (input_path.extension() == ".csv") {
        result.output_directory = input_path.parent_path();
        csv_path = input_path;
        if (std::filesystem::is_regular_file(result.output_directory / "session.json")) {
            session_path = result.output_directory / "session.json";
        }
    } else {
        throw std::runtime_error("不支持的记录文件类型：" + input_path.filename().string());
    }

    if (!session_path.empty()) {
        result.session_path = session_path;
        try {
            std::ifstream in(session_path, std::ios::binary);
            if (in) {
                const auto j = nlohmann::json::parse(in);
                if (j.is_object()) {
                    if (j.contains("duration_seconds") && j["duration_seconds"].is_number()) {
                        result.duration_seconds = j["duration_seconds"].get<double>();
                    }
                    if (j.contains("device") && j["device"].is_string()) {
                        result.device_name = j["device"].get<std::string>();
                    }
                    if (j.contains("status") && j["status"].is_string()) {
                        result.status = j["status"].get<std::string>();
                    }
                    if (csv_path.empty() && j.contains("files") && j["files"].is_object()) {
                        const auto& files = j["files"];
                        if (files.contains("csv") && files["csv"].is_string()) {
                            const auto candidate = result.output_directory / files["csv"].get<std::string>();
                            if (std::filesystem::is_regular_file(candidate)) {
                                csv_path = candidate;
                            }
                        }
                    }
                }
            }
        } catch (...) {
        }
    }

    if (csv_path.empty()) {
        auto found = find_csv_in_directory(result.output_directory);
        if (!found.has_value()) {
            throw std::runtime_error("目录中未找到 spot_counts CSV 文件：" + result.output_directory.string());
        }
        csv_path = *found;
    }

    result.csv_path = csv_path;
    result.video_path = resolve_session_video_path(result.output_directory);

    // Match Python result_loader: source_fps is strictly parsed from CSV filename
    try {
        const double parsed_fps = uv::core::parse_fps_from_csv_filename(csv_path);
        if (parsed_fps > 0.0) {
            result.source_fps = parsed_fps;
        }
    } catch (...) {
    }

    std::ifstream in(csv_path, std::ios::binary);
    if (!in) {
        throw std::runtime_error("无法打开 CSV 文件：" + csv_path.string());
    }

    std::string header_line;
    if (!std::getline(in, header_line)) {
        return result;
    }
    header_line = strip_utf8_bom(std::move(header_line));
    const auto headers = parse_csv_line(header_line);

    auto col_idx = [&](const std::string& name) -> int {
        for (size_t i = 0; i < headers.size(); ++i) {
            if (trim(headers[i]) == name) {
                return static_cast<int>(i);
            }
        }
        return -1;
    };

    const int idx_frame = col_idx("frame_index");
    const int idx_timestamp = col_idx("timestamp");
    const int idx_elapsed = col_idx("elapsed_seconds");
    const int idx_spots = col_idx("spot_count");
    const int idx_image = col_idx("image_path");
    const int idx_stream = col_idx("device_stream_id");
    const int idx_seq = col_idx("device_frame_seq");
    const int idx_coords = col_idx("spot_coordinates");

    if (idx_frame < 0 || idx_spots < 0) {
        throw std::runtime_error("CSV 缺少必需列（frame_index / spot_count）。");
    }

    std::string line;
    while (std::getline(in, line)) {
        if (trim(line).empty()) {
            continue;
        }
        const auto fields = parse_csv_line(line);
        auto get_field = [&](int idx) -> std::string {
            if (idx < 0 || static_cast<size_t>(idx) >= fields.size()) {
                return {};
            }
            return fields[static_cast<size_t>(idx)];
        };

        uv::core::FrameRecord rec;
        try {
            rec.frame_index = std::stoi(trim(get_field(idx_frame)));
            rec.spot_count = std::stoi(trim(get_field(idx_spots)));
        } catch (...) {
            continue;
        }
        rec.timestamp = trim(get_field(idx_timestamp));
        const std::string elapsed_str = trim(get_field(idx_elapsed));
        if (!elapsed_str.empty()) {
            try {
                rec.elapsed_seconds = std::stod(elapsed_str);
            } catch (...) {
                rec.elapsed_seconds = 0.0;
            }
        }
        rec.image_path = trim(get_field(idx_image));

        const std::string stream_str = trim(get_field(idx_stream));
        if (!stream_str.empty()) {
            try {
                rec.device_stream_id = std::stoull(stream_str);
            } catch (...) {
            }
        }
        const std::string seq_str = trim(get_field(idx_seq));
        if (!seq_str.empty()) {
            try {
                rec.device_frame_seq = static_cast<uint32_t>(std::stoul(seq_str));
            } catch (...) {
            }
        }
        if (idx_coords >= 0) {
            rec.spot_coordinates = parse_spot_coordinates(get_field(idx_coords));
        }

        result.records.push_back(std::move(rec));
    }

    return result;
}

}  // namespace uv::media
