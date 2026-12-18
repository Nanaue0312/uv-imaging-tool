#pragma once

#include "media/recording_types.h"

#include <cstdint>
#include <filesystem>
#include <memory>
#include <optional>
#include <string>

namespace uv::media {

/**
 * In-process FFmpeg C API H.264 hardware/software video encoder.
 *
 * Features:
 * - Runtime 1-frame probe across platform encoder priority:
 *   Windows: h264_nvenc -> h264_qsv -> h264_amf -> h264_mf -> libx264 -> mpeg4
 *   macOS:   h264_videotoolbox -> libx264 -> mpeg4
 *   Override via NOISE_DETECT_VIDEO_ENCODER (auto/nvenc/qsv/amf/mf/videotoolbox/software).
 * - Full-range 0..255 luma preservation (AVCOL_RANGE_JPEG + BT.709 + h264_metadata BSF).
 * - Crash-resilient fragmented MP4 writing during recording, followed by lossless
 *   faststart remux on close for files <= 256 MB.
 * - Accepts packed RGB24 or GRAY8 frames directly with zero subprocess pipe overhead.
 */
class VideoEncoder {
public:
    VideoEncoder();
    ~VideoEncoder();

    VideoEncoder(const VideoEncoder&) = delete;
    VideoEncoder& operator=(const VideoEncoder&) = delete;

    /**
     * Open encoder and output container.
     * `output_stem` should be the directory / "recording" without extension;
     * the actual output path (.mp4) is returned via `output_path()`.
     * Supported `preferred_mode` values:
     *   "auto", "nvenc", "qsv", "amf", "mf", "videotoolbox", "software",
     *   "lossless" (bit-exact RGB24 lossless encoding via libx264rgb -preset ultrafast -qp 0).
     */
    bool open(const std::filesystem::path& output_stem,
              int width,
              int height,
              double fps,
              const std::string& preferred_mode = "auto",
              std::string* error_out = nullptr);

    /**
     * Write one RGB24 (channels==3), RGBA (channels==4), or GRAY8 (channels==1) frame.
     * When `pts_seconds` is provided, real elapsed timestamps are encoded on a high-precision
     * timebase so variable-FPS cameras never distort output duration or playback speed.
     */
    bool write_frame(const uint8_t* data,
                     int width,
                     int height,
                     int stride_bytes,
                     int channels,
                     std::string* error_out = nullptr,
                     std::optional<double> pts_seconds = std::nullopt);

    /**
     * Flush encoder, finalize container, and run faststart remux if small enough.
     */
    bool close(std::string* error_out = nullptr);

    void abort();

    bool is_open() const;
    const EncodeInfo& encode_info() const;
    const std::filesystem::path& output_path() const;

    /**
     * Clear the cached runtime probe results (useful in tests or after GPU change).
     */
    static void clear_probe_cache();

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace uv::media
