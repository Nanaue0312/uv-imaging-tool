#pragma once

#include "core/models.h"
#include "media/recording_types.h"
#include "media/video_encoder.h"

#include <atomic>
#include <chrono>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <memory>
#include <optional>
#include <string>
#include <vector>

namespace uv::media {

struct SessionOptions {
    std::filesystem::path output_root;
    uv::core::DetectionSettings settings;
    std::string device_name;
    double source_fps = 30.0;
    bool record_video = true;
    bool export_spot_coordinates = false;
    std::string video_encoder_mode = "auto";
    // Optional path to an existing source video (e.g. offline video analysis)
    // so session.json links to it for frame-by-frame inspection / frame unpacking.
    std::optional<std::filesystem::path> source_video_path;
};

/**
 * Noise-monitoring recording session writer.
 *
 * Produces session artifacts without writing per-frame JPEGs during recording
 * (frame images are unpacked on demand from the session video / source video):
 * - <output_dir>/spot_counts_fps_<N>.csv (UTF-8 BOM)
 * - <output_dir>/<session_name>.mp4 (when record_video == true)
 * - <output_dir>/session.json (written on stop(), never containing RTSP URLs/credentials)
 */
class SessionRecorder {
public:
    explicit SessionRecorder(SessionOptions options);
    ~SessionRecorder();

    SessionRecorder(const SessionRecorder&) = delete;
    SessionRecorder& operator=(const SessionRecorder&) = delete;

    /**
     * Pre-initialize the video encoder so startup latency happens before the first frame.
     */
    bool prepare_video_writer(int width, int height, std::string* error_out = nullptr);

    /**
     * Append one frame record.
     * `annotated_rgb` is expected as packed RGB24 (channels==3) or GRAY8 (channels==1).
     */
    uv::core::FrameRecord append(
        int spot_count,
        const uint8_t* frame_data,
        int width,
        int height,
        int stride_bytes,
        int channels,
        const std::vector<std::pair<double, double>>& spot_coordinates,
        std::optional<uint64_t> device_stream_id = std::nullopt,
        std::optional<uint32_t> device_frame_seq = std::nullopt,
        bool device_marker_checked = false,
        std::optional<double> elapsed_override_seconds = std::nullopt,
        std::string* error_out = nullptr);

    /**
     * Record queue / drop diagnostics reported by the caller (e.g. CapturePipeline).
     */
    void set_queue_diagnostics(int max_queue_depth,
                               int queue_capacity,
                               int64_t dropped_frames,
                               const std::optional<RecordingOverflowSnapshot>& overflow = std::nullopt);

    /**
     * Thread-safe name of the currently executing write stage ("video_write",
     * "csv_write", or "idle") for overflow diagnostics.
     */
    const char* active_stage() const;
    int64_t frames_recorded_count() const { return frames_recorded_.load(std::memory_order_relaxed); }

    /**
     * Finalize CSV, video encoder, and write session.json.
     */
    uv::core::SessionSummary stop(
        const std::string& device_label,
        std::optional<std::pair<int, int>> resolution = std::nullopt,
        const std::string& status = "completed",
        const std::string& source_kind = "usb",
        std::string* error_out = nullptr,
        const std::string& failure_reason = {});

    void abort();

    const std::filesystem::path& output_directory() const { return output_directory_; }
    const std::filesystem::path& csv_path() const { return csv_path_; }
    const std::filesystem::path& session_path() const { return session_path_; }
    const std::vector<uv::core::FrameRecord>& records() const { return records_; }
    const EncodeInfo& encode_info() const { return encode_info_; }
    RecordingPerformanceSnapshot performance_snapshot() const;
    double elapsed_seconds() const;

private:
    SessionOptions options_;
    std::filesystem::path output_directory_;
    std::filesystem::path csv_path_;
    std::filesystem::path session_path_;
    std::ofstream csv_stream_;

    std::chrono::steady_clock::time_point started_steady_;
    std::string started_iso_;
    int frame_counter_ = 0;
    bool stopped_ = false;

    std::vector<uv::core::FrameRecord> records_;
    VideoEncoder encoder_;
    bool encoder_attempted_ = false;
    EncodeInfo encode_info_;
    std::optional<std::filesystem::path> video_path_;

    std::atomic<int64_t> frames_recorded_{0};
    int64_t frames_dropped_ = 0;
    int max_queue_depth_ = 0;
    int queue_capacity_ = 0;
    double total_record_ms_ = 0.0;
    double max_record_ms_ = 0.0;
    RecordingStageStat video_write_stats_;
    RecordingStageStat csv_write_stats_;
    RecordingStageStat append_total_stats_;
    std::optional<RecordingOverflowSnapshot> overflow_snapshot_;
    std::atomic<const char*> active_stage_{"idle"};
};

}  // namespace uv::media
