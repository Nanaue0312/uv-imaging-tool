#pragma once

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <filesystem>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <vector>

namespace uv::calibration {

struct CaptureFrameRecord {
    std::string file;
    int64_t sequence = 0;
    double elapsed = 0.0;
};

struct FrameCaptureStats {
    int accepted_frames = 0;
    int saved_frames = 0;
    int pending_frames = 0;
    int queue_capacity = 64;
    int max_queue_depth = 0;
    double capture_fps = 0.0;
    double mean_encode_ms = 0.0;
    double mean_write_ms = 0.0;
    double written_mib = 0.0;
    bool image_fsync = false;
};

/**
 * Atomic file write helper: writes to a unique temp sibling in the same
 * directory, optionally flushes to disk, and atomically replaces the target.
 */
void atomic_write_bytes(const std::filesystem::path& path,
                        const uint8_t* data,
                        size_t size,
                        bool sync = true,
                        bool overwrite = true);

void atomic_write_bytes(const std::filesystem::path& path,
                        const std::vector<uint8_t>& data,
                        bool sync = true,
                        bool overwrite = true);

void atomic_write_text(const std::filesystem::path& path,
                       const std::string& text,
                       bool sync = true,
                       bool overwrite = true);

/**
 * Create a unique task directory under `root` named `<YYYYMMDD_HHMMSS>_<sanitized_device>`.
 */
std::filesystem::path create_task_directory(const std::filesystem::path& root,
                                            const std::string& device_name);

/**
 * Reserve a unique capture directory path under `root` named
 * `<YYYYMMDD_HHMMSS>_<sanitized_name>` (appending `-2`, `-3`, ... on collision)
 * without pre-creating it, suitable for passing directly to `FrameCapture`.
 */
std::filesystem::path next_capture_directory(const std::filesystem::path& root,
                                             const std::string& label_or_device);

/**
 * Generate a 12-hex-char random suffix for temp/work directories.
 */
std::string random_hex_12();

/**
 * Bounded, bit-exact lossless 1920x1080 video capture thread independent of UI preview.
 * Produces `<dir_name>.mp4` (libx264rgb -preset ultrafast -qp 0) and `capture.json` (version 1).
 */
class FrameCapture {
public:
    FrameCapture(std::filesystem::path directory,
                 double duration_sec,
                 std::string source_kind,
                 std::optional<std::string> source_identity,
                 int capacity = 64);
    ~FrameCapture();

    FrameCapture(const FrameCapture&) = delete;
    FrameCapture& operator=(const FrameCapture&) = delete;

    void start();
    void wait();
    bool is_running() const { return running_.load(); }

    /**
     * Submit a 1920x1080 8-bit RGB frame (tightly packed or strided).
     * Returns true if accepted into the bounded queue.
     */
    bool submit_rgb(const uint8_t* rgb_data,
                    int width,
                    int height,
                    int stride_bytes,
                    int64_t sequence,
                    std::chrono::steady_clock::time_point captured_at = std::chrono::steady_clock::now());

    /**
     * Submit an 8-bit grayscale or RGBA frame; automatically converts to 1920x1080 RGB.
     */
    bool submit_frame(const uint8_t* data,
                      int width,
                      int height,
                      int channels,
                      int stride_bytes,
                      int64_t sequence,
                      std::chrono::steady_clock::time_point captured_at = std::chrono::steady_clock::now());

    void finish(const std::string& error = {});

    FrameCaptureStats stats() const;
    double elapsed_seconds() const;
    double duration_seconds() const { return duration_; }
    const std::filesystem::path& directory() const { return directory_; }

    std::string error() const;
    std::vector<CaptureFrameRecord> frames() const;
    size_t saved_count() const;

private:
    struct QueuedFrame {
        std::vector<uint8_t> rgb;  // 1920*1080*3
        int64_t sequence = 0;
        std::chrono::steady_clock::time_point captured_at;
    };

    void run();

    std::filesystem::path directory_;
    double duration_ = 10.0;
    std::string source_kind_;
    std::optional<std::string> source_identity_;
    int capacity_ = 64;

    std::chrono::steady_clock::time_point started_at_;
    std::chrono::steady_clock::time_point deadline_;

    mutable std::mutex mtx_;
    std::condition_variable cv_;
    std::deque<QueuedFrame> queue_;
    bool closing_ = false;
    std::string error_;
    std::vector<CaptureFrameRecord> frames_;

    int accepted_count_ = 0;
    int max_queue_depth_ = 0;
    std::optional<std::chrono::steady_clock::time_point> first_frame_at_;
    std::optional<std::chrono::steady_clock::time_point> last_frame_at_;
    double encode_seconds_ = 0.0;
    double write_seconds_ = 0.0;
    uint64_t written_bytes_ = 0;

    std::atomic<bool> running_{false};
    std::thread worker_;
};

}  // namespace uv::calibration
