#pragma once

#include <cstdint>
#include <filesystem>
#include <memory>
#include <optional>
#include <string>
#include <vector>

namespace uv::media {

struct DecodeInfo {
    std::string state = "unknown";   // hardware | software | unknown
    std::string backend;             // D3D11VA | QSV | VideoToolbox | CPU
    std::string codec;               // h264 | hevc | ...
    std::string detail;

    std::string display_text() const;
};

struct DecodedFrame {
    std::vector<uint8_t> data;       // packed RGB24 or GRAY8
    int width = 0;
    int height = 0;
    int stride = 0;
    int channels = 3;                // 3 = RGB24, 1 = GRAY8
    double pts_seconds = 0.0;
};

/**
 * In-process FFmpeg C API decoder for RTSP streams and local video files.
 *
 * - RTSP: uses TCP transport by default, probes hardware acceleration
 *   (Windows: D3D11VA -> QSV; macOS: VideoToolbox) with automatic CPU fallback.
 * - Security: URL is kept strictly in process memory; `sanitize_rtsp_label()`
 *   extracts only `host:port` for display / logging / session.json.
 * - Video file: supports sequential reading (offline analysis) and random
 *   single-frame extraction by 1-based frame_index (ResultsDialog double-click).
 */
class FfmpegDecoder {
public:
    FfmpegDecoder();
    ~FfmpegDecoder();

    FfmpegDecoder(const FfmpegDecoder&) = delete;
    FfmpegDecoder& operator=(const FfmpegDecoder&) = delete;

    bool open_rtsp(const std::string& rtsp_url,
                   bool prefer_hwaccel = true,
                   int timeout_ms = 5000,
                   std::string* error_out = nullptr);

    bool open_file(const std::filesystem::path& file_path,
                   bool prefer_hwaccel = false,
                   std::string* error_out = nullptr);

    /**
     * Read next frame as RGB24 (or GRAY8 if grayscale_only == true).
     * Returns false on EOF or error (check `eof_out` to distinguish).
     */
    bool read_frame(DecodedFrame& out,
                    bool grayscale_only = false,
                    bool* eof_out = nullptr,
                    std::string* error_out = nullptr);

    void close();
    void request_interrupt();

    bool is_open() const;
    double fps() const;
    int width() const;
    int height() const;
    int64_t estimated_total_frames() const;
    const DecodeInfo& decode_info() const;

    /**
     * Extract a single RGB24 frame by 1-based frame index (and optional elapsed timestamp
     * for variable-FPS recordings) from a recorded MP4/AVI file.
     */
    static std::optional<DecodedFrame> extract_frame_rgb(
        const std::filesystem::path& video_path,
        int frame_index_1based,
        std::optional<double> target_elapsed_seconds = std::nullopt);

    /**
     * Sanitize an RTSP URL into a credential-free `RTSP (host:port)` label.
     * Never returns usernames, passwords, query strings, or paths.
     */
    static std::string sanitize_rtsp_label(const std::string& rtsp_url);

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace uv::media
