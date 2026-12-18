#pragma once

#include "core/models.h"

#include <cstdint>
#include <filesystem>
#include <fstream>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <vector>

namespace uv::media {

struct EncodeInfo {
    std::string state = "unknown";      // hardware | software | fallback_opencv | unavailable | unknown
    std::string backend = "unknown";    // FFmpeg / QSV | FFmpeg / NVENC | FFmpeg / VideoToolbox | FFmpeg / x264 ...
    std::string codec;                  // h264_qsv, h264_nvenc, libx264, ...
    std::string pixel_format;           // nv12, yuv420p, ...
    std::string color_range;            // full
    std::string reason;

    std::string display_text() const;
};

struct RecordingStageStat {
    int64_t samples = 0;
    double total_ms = 0.0;
    double max_ms = 0.0;

    void record(double ms) {
        ++samples;
        total_ms += ms;
        if (ms > max_ms) {
            max_ms = ms;
        }
    }

    double mean_ms() const {
        return samples > 0 ? (total_ms / static_cast<double>(samples)) : 0.0;
    }
};

struct RecordingOverflowSnapshot {
    int queue_depth = 0;
    int queue_capacity = 0;
    int64_t saved_frames = 0;
    int64_t rejected_frame_seq = 0;
    double elapsed_seconds = 0.0;
    std::string active_stage;
};

struct RecordingPerformanceSnapshot {
    int64_t frames_recorded = 0;
    int64_t frames_dropped = 0;
    int max_queue_depth = 0;
    int queue_capacity = 0;
    double mean_record_ms = 0.0;
    double max_record_ms = 0.0;
    RecordingStageStat video_write;
    RecordingStageStat csv_write;
    RecordingStageStat append_total;
    std::optional<RecordingOverflowSnapshot> overflow;
};

struct LoadedRecording {
    std::vector<uv::core::FrameRecord> records;
    std::filesystem::path output_directory;
    std::optional<std::filesystem::path> csv_path;
    std::optional<std::filesystem::path> session_path;
    std::optional<std::filesystem::path> video_path;
    std::optional<double> duration_seconds;
    std::optional<double> source_fps;
    std::string device_name;
    std::string status;
};

/**
 * Load a recorded session from a directory, session.json, or spot_counts_fps_*.csv.
 * Compatible with Python noise_detect.recording.result_loader.load_recording.
 */
LoadedRecording load_recording(const std::filesystem::path& path);

/**
 * Resolve the video file inside an output directory (checking session.json first,
 * then falling back to <dir_name>.mp4/.avi and legacy recording.mp4 / recording.avi).
 */
std::optional<std::filesystem::path> resolve_session_video_path(
    const std::filesystem::path& output_directory);

}  // namespace uv::media
