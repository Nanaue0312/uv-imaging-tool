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

struct RecordingPerformanceSnapshot {
    int64_t frames_recorded = 0;
    int64_t frames_dropped = 0;
    int64_t jpeg_saved = 0;
    double mean_record_ms = 0.0;
    double max_record_ms = 0.0;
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
 * then falling back to recording.mp4 / recording.avi).
 */
std::optional<std::filesystem::path> resolve_session_video_path(
    const std::filesystem::path& output_directory);

}  // namespace uv::media
