#include "media/session_recorder.h"

#include "core/file_naming.h"
#include "core/metrics.h"

#include <nlohmann/json.hpp>

#include <algorithm>
#include <cmath>
#include <ctime>
#include <iomanip>
#include <sstream>
#include <stdexcept>

namespace uv::media {

namespace {

std::tm local_tm_now() {
    const auto now = std::chrono::system_clock::now();
    const std::time_t tt = std::chrono::system_clock::to_time_t(now);
    std::tm tm_val{};
#ifdef _WIN32
    localtime_s(&tm_val, &tt);
#else
    localtime_r(&tt, &tm_val);
#endif
    return tm_val;
}

std::string format_iso_now() {
    const auto now = std::chrono::system_clock::now();
    const auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        now.time_since_epoch()) % 1000;
    const std::tm tm_val = local_tm_now();
    std::ostringstream oss;
    oss << std::put_time(&tm_val, "%Y-%m-%dT%H:%M:%S")
        << '.' << std::setw(3) << std::setfill('0') << ms.count();
    return oss.str();
}

std::string format_session_dir_stamp() {
    const std::tm tm_val = local_tm_now();
    std::ostringstream oss;
    oss << std::put_time(&tm_val, "%Y%m%d_%H%M%S");
    return oss.str();
}

std::string csv_escape(const std::string& value) {
    if (value.find_first_of(",\"\r\n") == std::string::npos) {
        return value;
    }
    std::string out = "\"";
    for (char c : value) {
        if (c == '"') {
            out += "\"\"";
        } else {
            out.push_back(c);
        }
    }
    out.push_back('"');
    return out;
}

std::string format_spot_coordinates_json(
    const std::vector<std::pair<double, double>>& coords) {
    if (coords.empty()) {
        return {};
    }
    nlohmann::json arr = nlohmann::json::array();
    for (const auto& [x, y] : coords) {
        const double rx = std::round(x * 100.0) / 100.0;
        const double ry = std::round(y * 100.0) / 100.0;
        arr.push_back(nlohmann::json::array({rx, ry}));
    }
    return arr.dump();
}

std::filesystem::path create_unique_session_dir(const std::filesystem::path& root,
                                                const std::string& device_name) {
    std::filesystem::create_directories(root);
    const std::string stamp = format_session_dir_stamp();
    const std::string safe_device = uv::core::sanitize_device_name(device_name);
    const std::string base = safe_device.empty() ? stamp : (stamp + "_" + safe_device);

    std::filesystem::path candidate = root / base;
    int suffix = 1;
    while (std::filesystem::exists(candidate)) {
        candidate = root / (base + "_" + std::to_string(suffix++));
    }
    std::filesystem::create_directories(candidate);
    return candidate;
}

}  // namespace

SessionRecorder::SessionRecorder(SessionOptions options)
    : options_(std::move(options)),
      started_steady_(std::chrono::steady_clock::now()),
      started_iso_(format_iso_now()) {
    options_.settings.validate();

    output_directory_ = create_unique_session_dir(options_.output_root, options_.device_name);

    csv_path_ = output_directory_ / uv::core::build_csv_filename(options_.source_fps);
    session_path_ = output_directory_ / "session.json";

    csv_stream_.open(csv_path_, std::ios::binary | std::ios::trunc);
    if (!csv_stream_) {
        throw std::runtime_error("无法创建 CSV 记录文件：" + csv_path_.string());
    }
    // UTF-8 BOM matching Python utf-8-sig
    csv_stream_.write("\xEF\xBB\xBF", 3);
    csv_stream_ << "frame_index,timestamp,elapsed_seconds,spot_count,image_path,device_stream_id,device_frame_seq";
    if (options_.export_spot_coordinates) {
        csv_stream_ << ",spot_coordinates";
    }
    csv_stream_ << "\n";
    csv_stream_.flush();
}

SessionRecorder::~SessionRecorder() {
    abort();
}

double SessionRecorder::elapsed_seconds() const {
    const auto now = std::chrono::steady_clock::now();
    return std::chrono::duration<double>(now - started_steady_).count();
}

bool SessionRecorder::prepare_video_writer(int width, int height, std::string* error_out) {
    if (!options_.record_video) {
        return true;
    }
    if (encoder_.is_open()) {
        return true;
    }
    encoder_attempted_ = true;
    const std::string dir_name = output_directory_.filename().string();
    const std::string stem_name = dir_name.empty() ? std::string("recording") : dir_name;
    const auto stem = output_directory_ / stem_name;
    const bool ok = encoder_.open(stem, width, height, options_.source_fps,
                                  options_.video_encoder_mode, error_out);
    encode_info_ = encoder_.encode_info();
    if (ok) {
        video_path_ = encoder_.output_path();
    }
    return ok;
}

uv::core::FrameRecord SessionRecorder::append(
    int spot_count,
    const uint8_t* frame_data,
    int width,
    int height,
    int stride_bytes,
    int channels,
    const std::vector<std::pair<double, double>>& spot_coordinates,
    std::optional<uint64_t> device_stream_id,
    std::optional<uint32_t> device_frame_seq,
    bool device_marker_checked,
    std::optional<double> elapsed_override_seconds,
    std::string* error_out) {
    (void)device_marker_checked;
    const auto t0 = std::chrono::steady_clock::now();

    ++frame_counter_;
    uv::core::FrameRecord rec;
    rec.frame_index = frame_counter_;
    rec.timestamp = format_iso_now();
    rec.elapsed_seconds = elapsed_override_seconds.value_or(elapsed_seconds());
    rec.spot_count = spot_count;
    rec.spot_coordinates = spot_coordinates;
    rec.device_stream_id = device_stream_id;
    rec.device_frame_seq = device_frame_seq;

    if (options_.record_video && frame_data && width > 0 && height > 0) {
        if (!encoder_attempted_) {
            prepare_video_writer(width, height, error_out);
        }
        if (encoder_.is_open()) {
            active_stage_.store("video_write", std::memory_order_relaxed);
            const auto tv0 = std::chrono::steady_clock::now();
            encoder_.write_frame(
                frame_data, width, height, stride_bytes, channels, error_out, rec.elapsed_seconds);
            const double tv_ms = std::chrono::duration<double, std::milli>(
                std::chrono::steady_clock::now() - tv0).count();
            video_write_stats_.record(tv_ms);
        }
    }

    active_stage_.store("csv_write", std::memory_order_relaxed);
    const auto tc0 = std::chrono::steady_clock::now();
    std::ostringstream elapsed_fmt;
    elapsed_fmt << std::fixed << std::setprecision(4) << rec.elapsed_seconds;

    csv_stream_ << rec.frame_index << ','
                << csv_escape(rec.timestamp) << ','
                << elapsed_fmt.str() << ','
                << rec.spot_count << ','
                << csv_escape(rec.image_path) << ','
                << (rec.device_stream_id.has_value() ? std::to_string(*rec.device_stream_id) : "") << ','
                << (rec.device_frame_seq.has_value() ? std::to_string(*rec.device_frame_seq) : "");
    if (options_.export_spot_coordinates) {
        csv_stream_ << ',' << csv_escape(format_spot_coordinates_json(rec.spot_coordinates));
    }
    csv_stream_ << '\n';
    if ((frame_counter_ % 30) == 0) {
        csv_stream_.flush();
    }
    const double tc_ms = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - tc0).count();
    csv_write_stats_.record(tc_ms);
    active_stage_.store("idle", std::memory_order_relaxed);

    records_.push_back(rec);

    const double dt_ms = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - t0).count();
    frames_recorded_.fetch_add(1, std::memory_order_relaxed);
    total_record_ms_ += dt_ms;
    max_record_ms_ = std::max(max_record_ms_, dt_ms);
    append_total_stats_.record(dt_ms);

    return rec;
}

void SessionRecorder::set_queue_diagnostics(int max_queue_depth,
                                            int queue_capacity,
                                            int64_t dropped_frames,
                                            const std::optional<RecordingOverflowSnapshot>& overflow) {
    max_queue_depth_ = std::max(max_queue_depth_, max_queue_depth);
    queue_capacity_ = std::max(queue_capacity_, queue_capacity);
    frames_dropped_ = std::max<int64_t>(0, dropped_frames);
    if (overflow.has_value()) {
        overflow_snapshot_ = overflow;
    }
}

const char* SessionRecorder::active_stage() const {
    return active_stage_.load(std::memory_order_relaxed);
}

uv::core::SessionSummary SessionRecorder::stop(
    const std::string& device_label,
    std::optional<std::pair<int, int>> resolution,
    const std::string& status,
    const std::string& source_kind,
    std::string* error_out,
    const std::string& failure_reason) {
    if (stopped_) {
        uv::core::SessionSummary s;
        s.output_directory = output_directory_;
        s.csv_path = csv_path_;
        s.session_path = session_path_;
        s.total_frames = static_cast<int>(records_.size());
        s.dropped_frames = frames_dropped_;
        s.duration_seconds = elapsed_seconds();
        s.status = status;
        s.failure_reason = failure_reason;
        return s;
    }
    stopped_ = true;

    if (csv_stream_.is_open()) {
        csv_stream_.flush();
        csv_stream_.close();
    }

    if (encoder_.is_open()) {
        encoder_.close(error_out);
    }

    const double duration = elapsed_seconds();
    const auto metrics = uv::core::calculate_metrics(records_, duration, options_.source_fps);

    auto stage_to_json = [](const RecordingStageStat& st) -> nlohmann::json {
        return {
            {"samples", st.samples},
            {"mean_ms", st.mean_ms()},
            {"max_ms", st.max_ms},
            {"total_ms", st.total_ms},
        };
    };

    nlohmann::json j;
    j["started_at"] = started_iso_;
    j["ended_at"] = format_iso_now();
    j["status"] = status;
    if (!failure_reason.empty()) {
        j["error"] = failure_reason;
    }
    j["device"] = device_label;
    j["source_kind"] = source_kind;
    j["source_fps"] = options_.source_fps;
    j["duration_seconds"] = duration;
    j["total_frames"] = static_cast<int>(records_.size());
    j["dropped_frames"] = frames_dropped_;
    j["export_spot_coordinates"] = options_.export_spot_coordinates;
    if (resolution.has_value()) {
        j["resolution"] = nlohmann::json::array({resolution->first, resolution->second});
    } else {
        j["resolution"] = nullptr;
    }
    j["detection_settings"] = {
        {"white_threshold", options_.settings.white_threshold},
        {"min_spot_area", options_.settings.min_spot_area},
        {"max_spot_area", options_.settings.max_spot_area},
        {"blur_kernel_size", options_.settings.blur_kernel_size},
        {"morphology_kernel_size", options_.settings.morphology_kernel_size},
    };
    j["metrics"] = {
        {"total_frames", metrics.total_frames},
        {"active_frames", metrics.active_frames},
        {"active_rate", metrics.active_rate},
        {"nonzero_median", metrics.nonzero_median},
        {"nonzero_p95", metrics.nonzero_p95},
        {"spike_threshold", metrics.spike_threshold},
        {"spike_frames", metrics.spike_frames},
        {"spike_rate", metrics.spike_rate},
        {"total_spots", metrics.total_spots},
        {"spots_per_second", metrics.spots_per_second},
        {"spots_per_minute", metrics.spots_per_minute},
    };
    j["encode_info"] = {
        {"state", encode_info_.state},
        {"backend", encode_info_.backend},
        {"codec", encode_info_.codec},
        {"pixel_format", encode_info_.pixel_format},
        {"color_range", encode_info_.color_range},
        {"reason", encode_info_.reason},
    };
    const int64_t recorded_count = frames_recorded_.load(std::memory_order_relaxed);
    nlohmann::json perf = {
        {"frames_recorded", recorded_count},
        {"frames_dropped", frames_dropped_},
        {"max_queue_depth", max_queue_depth_},
        {"queue_capacity", queue_capacity_},
        {"mean_record_ms", recorded_count > 0 ? total_record_ms_ / static_cast<double>(recorded_count) : 0.0},
        {"max_record_ms", max_record_ms_},
        {"stages", {
            {"video_write", stage_to_json(video_write_stats_)},
            {"csv_write", stage_to_json(csv_write_stats_)},
            {"append_total", stage_to_json(append_total_stats_)},
        }},
    };
    if (overflow_snapshot_.has_value()) {
        perf["overflow"] = {
            {"queue_depth", overflow_snapshot_->queue_depth},
            {"queue_capacity", overflow_snapshot_->queue_capacity},
            {"saved_frames", overflow_snapshot_->saved_frames},
            {"rejected_frame_seq", overflow_snapshot_->rejected_frame_seq},
            {"elapsed_seconds", overflow_snapshot_->elapsed_seconds},
            {"active_stage", overflow_snapshot_->active_stage},
        };
    }
    j["performance"] = perf;

    nlohmann::json files;
    files["csv"] = csv_path_.filename().string();
    if (video_path_.has_value() && std::filesystem::is_regular_file(*video_path_)) {
        files["video"] = video_path_->filename().string();
    } else if (options_.source_video_path.has_value() &&
               std::filesystem::is_regular_file(*options_.source_video_path)) {
        files["video"] = options_.source_video_path->string();
    } else {
        files["video"] = nullptr;
    }
    j["files"] = files;

    std::ofstream out(session_path_, std::ios::binary | std::ios::trunc);
    if (out) {
        out << j.dump(2) << '\n';
    }

    uv::core::SessionSummary summary;
    summary.output_directory = output_directory_;
    summary.csv_path = csv_path_;
    summary.session_path = session_path_;
    summary.total_frames = static_cast<int>(records_.size());
    summary.dropped_frames = frames_dropped_;
    summary.duration_seconds = duration;
    summary.status = status;
    summary.failure_reason = failure_reason;
    return summary;
}

void SessionRecorder::abort() {
    if (csv_stream_.is_open()) {
        csv_stream_.flush();
        csv_stream_.close();
    }
    encoder_.abort();
    stopped_ = true;
}

RecordingPerformanceSnapshot SessionRecorder::performance_snapshot() const {
    RecordingPerformanceSnapshot snap;
    const int64_t recorded_count = frames_recorded_.load(std::memory_order_relaxed);
    snap.frames_recorded = recorded_count;
    snap.frames_dropped = frames_dropped_;
    snap.max_queue_depth = max_queue_depth_;
    snap.queue_capacity = queue_capacity_;
    snap.mean_record_ms = recorded_count > 0
        ? total_record_ms_ / static_cast<double>(recorded_count)
        : 0.0;
    snap.max_record_ms = max_record_ms_;
    snap.video_write = video_write_stats_;
    snap.csv_write = csv_write_stats_;
    snap.append_total = append_total_stats_;
    snap.overflow = overflow_snapshot_;
    return snap;
}

}  // namespace uv::media
