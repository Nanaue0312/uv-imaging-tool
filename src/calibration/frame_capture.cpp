#include "calibration/frame_capture.h"

#include "core/file_naming.h"
#include "media/video_encoder.h"

#include <nlohmann/json.hpp>

#ifdef UV_HAS_OPENCV
#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>
#endif

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <fstream>
#include <iomanip>
#include <random>
#include <sstream>
#include <stdexcept>

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <io.h>
#include <windows.h>
#else
#include <fcntl.h>
#include <unistd.h>
#endif

namespace uv::calibration {

namespace {

constexpr int kNativeWidth = 1920;
constexpr int kNativeHeight = 1080;

std::string format_timestamp_now() {
    const auto now = std::chrono::system_clock::now();
    const std::time_t tt = std::chrono::system_clock::to_time_t(now);
    std::tm tm_buf{};
#ifdef _WIN32
    localtime_s(&tm_buf, &tt);
#else
    localtime_r(&tt, &tm_buf);
#endif
    char buf[32]{};
    std::strftime(buf, sizeof(buf), "%Y%m%d_%H%M%S", &tm_buf);
    return buf;
}

}  // namespace

std::string random_hex_12() {
    static thread_local std::mt19937_64 rng([]() {
        std::random_device rd;
        return (static_cast<uint64_t>(rd()) << 32) ^ static_cast<uint64_t>(rd());
    }());
    const uint64_t val = rng() & 0xFFFFFFFFFFFFULL;
    char buf[16]{};
    std::snprintf(buf, sizeof(buf), "%012llx", static_cast<unsigned long long>(val));
    return buf;
}

void atomic_write_bytes(const std::filesystem::path& path,
                        const uint8_t* data,
                        size_t size,
                        bool sync,
                        bool overwrite) {
    if (!overwrite && std::filesystem::exists(path)) {
        throw std::runtime_error("目标文件已存在：" + path.string());
    }
    const auto parent = path.parent_path();
    if (!parent.empty()) {
        std::filesystem::create_directories(parent);
    }

    const auto tmp = parent / (".tmp_" + path.filename().string() + "_" + random_hex_12());
    try {
#ifdef _WIN32
        FILE* fp = _wfopen(tmp.c_str(), L"wb");
        if (!fp) {
            throw std::runtime_error("无法创建临时文件：" + tmp.string());
        }
        const size_t written = size > 0 ? std::fwrite(data, 1, size, fp) : 0;
        if (written != size || std::fflush(fp) != 0) {
            std::fclose(fp);
            throw std::runtime_error("写入临时文件失败：" + tmp.string());
        }
        if (sync) {
            _commit(_fileno(fp));
        }
        std::fclose(fp);

        const DWORD flags = overwrite ? (MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH) : 0;
        if (!MoveFileExW(tmp.c_str(), path.c_str(), flags)) {
            throw std::runtime_error("原子替换目标文件失败：" + path.string());
        }
#else
        const int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_EXCL, 0644);
        if (fd < 0) {
            throw std::runtime_error("无法创建临时文件：" + tmp.string());
        }
        size_t offset = 0;
        while (offset < size) {
            const ssize_t n = ::write(fd, data + offset, size - offset);
            if (n <= 0) {
                ::close(fd);
                throw std::runtime_error("写入临时文件失败：" + tmp.string());
            }
            offset += static_cast<size_t>(n);
        }
        if (sync) {
            ::fsync(fd);
        }
        ::close(fd);

        if (!overwrite && std::filesystem::exists(path)) {
            throw std::runtime_error("目标文件已存在：" + path.string());
        }
        std::filesystem::rename(tmp, path);
#endif
    } catch (...) {
        std::error_code ec;
        std::filesystem::remove(tmp, ec);
        throw;
    }
}

void atomic_write_bytes(const std::filesystem::path& path,
                        const std::vector<uint8_t>& data,
                        bool sync,
                        bool overwrite) {
    atomic_write_bytes(path, data.data(), data.size(), sync, overwrite);
}

void atomic_write_text(const std::filesystem::path& path,
                       const std::string& text,
                       bool sync,
                       bool overwrite) {
    atomic_write_bytes(path, reinterpret_cast<const uint8_t*>(text.data()), text.size(), sync, overwrite);
}

std::filesystem::path create_task_directory(const std::filesystem::path& root,
                                            const std::string& device_name) {
    std::filesystem::create_directories(root);
    const auto resolved_root = std::filesystem::weakly_canonical(root);
    const std::string clean_name = uv::core::sanitize_device_name(device_name);
    const std::string stamp = format_timestamp_now();
    const std::string prefix = clean_name.empty() ? stamp : (stamp + "_" + clean_name);

    for (int number = 1;; ++number) {
        const std::string candidate_name = (number == 1) ? prefix : (prefix + "-" + std::to_string(number));
        const auto candidate = resolved_root / candidate_name;
        std::error_code ec;
        if (std::filesystem::create_directory(candidate, ec) && !ec) {
            return candidate;
        }
        if (ec && std::filesystem::exists(candidate)) {
            continue;
        }
        if (ec) {
            throw std::runtime_error("创建采集任务目录失败：" + ec.message());
        }
    }
}

std::filesystem::path next_capture_directory(const std::filesystem::path& root,
                                             const std::string& label_or_device) {
    std::filesystem::create_directories(root);
    const auto resolved_root = std::filesystem::weakly_canonical(root);
    const std::string clean_name = uv::core::sanitize_device_name(label_or_device);
    const std::string stamp = format_timestamp_now();
    const std::string prefix = clean_name.empty() ? stamp : (stamp + "_" + clean_name);

    for (int number = 1;; ++number) {
        const std::string candidate_name = (number == 1) ? prefix : (prefix + "-" + std::to_string(number));
        const auto candidate = resolved_root / candidate_name;
        std::error_code ec;
        if (!std::filesystem::exists(candidate, ec) && !ec) {
            return candidate;
        }
    }
}

FrameCapture::FrameCapture(std::filesystem::path directory,
                           double duration_sec,
                           std::string source_kind,
                           std::optional<std::string> source_identity,
                           int capacity)
    : directory_(std::move(directory)),
      duration_(duration_sec),
      source_kind_(std::move(source_kind)),
      source_identity_(std::move(source_identity)),
      capacity_(capacity) {
    if (!std::isfinite(duration_) || duration_ <= 0.0 || capacity_ < 1) {
        throw std::invalid_argument("采集时长和队列容量必须大于零。");
    }
    if (std::filesystem::exists(directory_)) {
        throw std::runtime_error("采集目录已存在：" + directory_.string());
    }
    std::filesystem::create_directories(directory_);
    started_at_ = std::chrono::steady_clock::now();
    deadline_ = started_at_ + std::chrono::duration_cast<std::chrono::steady_clock::duration>(
                                  std::chrono::duration<double>(duration_));
}

FrameCapture::~FrameCapture() {
    finish();
    wait();
}

void FrameCapture::start() {
    if (running_.exchange(true)) {
        return;
    }
    worker_ = std::thread(&FrameCapture::run, this);
}

void FrameCapture::wait() {
    if (worker_.joinable()) {
        worker_.join();
    }
}

bool FrameCapture::submit_rgb(const uint8_t* rgb_data,
                              int width,
                              int height,
                              int stride_bytes,
                              int64_t sequence,
                              std::chrono::steady_clock::time_point captured_at) {
    std::lock_guard<std::mutex> lock(mtx_);
    if (closing_ || captured_at < started_at_) {
        return false;
    }
    if (captured_at >= deadline_) {
        closing_ = true;
        cv_.notify_all();
        return false;
    }
    if (!rgb_data || width != kNativeWidth || height != kNativeHeight) {
        error_ = "输入不再是 1920×1080 RGB 画面；采集不完整。";
        closing_ = true;
        cv_.notify_all();
        return false;
    }
    if (static_cast<int>(queue_.size()) >= capacity_) {
        error_ = "无损视频写入队列已满（" + std::to_string(capacity_) +
                 " 帧）；采集不完整，已保留接受的帧。请查看采集 FPS 与编码/写入耗时。";
        closing_ = true;
        cv_.notify_all();
        return false;
    }

    QueuedFrame item;
    item.sequence = sequence;
    item.captured_at = captured_at;
    const size_t tight_row = static_cast<size_t>(width) * 3u;
    item.rgb.resize(tight_row * static_cast<size_t>(height));
    if (stride_bytes == static_cast<int>(tight_row)) {
        std::memcpy(item.rgb.data(), rgb_data, item.rgb.size());
    } else {
        for (int y = 0; y < height; ++y) {
            std::memcpy(item.rgb.data() + static_cast<size_t>(y) * tight_row,
                        rgb_data + static_cast<size_t>(y) * static_cast<size_t>(stride_bytes),
                        tight_row);
        }
    }
    queue_.push_back(std::move(item));
    ++accepted_count_;
    max_queue_depth_ = std::max(max_queue_depth_, static_cast<int>(queue_.size()));
    if (!first_frame_at_.has_value()) {
        first_frame_at_ = captured_at;
    }
    last_frame_at_ = captured_at;
    cv_.notify_one();
    return true;
}

bool FrameCapture::submit_frame(const uint8_t* data,
                                int width,
                                int height,
                                int channels,
                                int stride_bytes,
                                int64_t sequence,
                                std::chrono::steady_clock::time_point captured_at) {
    if (channels == 3) {
        return submit_rgb(data, width, height, stride_bytes, sequence, captured_at);
    }
    if (!data || width != kNativeWidth || height != kNativeHeight || (channels != 1 && channels != 4)) {
        return submit_rgb(nullptr, width, height, 0, sequence, captured_at);
    }
    std::vector<uint8_t> rgb(static_cast<size_t>(width) * static_cast<size_t>(height) * 3u);
#ifdef UV_HAS_OPENCV
    cv::Mat dst_mat(height, width, CV_8UC3, rgb.data());
    if (channels == 1) {
        cv::Mat src_mat(height, width, CV_8UC1, const_cast<uint8_t*>(data), static_cast<size_t>(stride_bytes));
        cv::cvtColor(src_mat, dst_mat, cv::COLOR_GRAY2RGB);
    } else {
        cv::Mat src_mat(height, width, CV_8UC4, const_cast<uint8_t*>(data), static_cast<size_t>(stride_bytes));
        cv::cvtColor(src_mat, dst_mat, cv::COLOR_RGBA2RGB);
    }
#else
    if (channels == 1) {
        for (int y = 0; y < height; ++y) {
            const uint8_t* src = data + static_cast<size_t>(y) * static_cast<size_t>(stride_bytes);
            uint8_t* dst = rgb.data() + static_cast<size_t>(y) * static_cast<size_t>(width) * 3u;
            for (int x = 0; x < width; ++x) {
                const uint8_t v = src[x];
                dst[x * 3 + 0] = v;
                dst[x * 3 + 1] = v;
                dst[x * 3 + 2] = v;
            }
        }
    } else {
        for (int y = 0; y < height; ++y) {
            const uint8_t* src = data + static_cast<size_t>(y) * static_cast<size_t>(stride_bytes);
            uint8_t* dst = rgb.data() + static_cast<size_t>(y) * static_cast<size_t>(width) * 3u;
            for (int x = 0; x < width; ++x) {
                dst[x * 3 + 0] = src[x * 4 + 0];
                dst[x * 3 + 1] = src[x * 4 + 1];
                dst[x * 3 + 2] = src[x * 4 + 2];
            }
        }
    }
#endif
    return submit_rgb(rgb.data(), width, height, width * 3, sequence, captured_at);
}

void FrameCapture::finish(const std::string& error) {
    std::lock_guard<std::mutex> lock(mtx_);
    if (!closing_ && std::chrono::steady_clock::now() < deadline_) {
        if (error_.empty()) {
            error_ = error.empty() ? "采集提前停止；已保存的无损视频会保留。" : error;
        }
    }
    closing_ = true;
    cv_.notify_all();
}

FrameCaptureStats FrameCapture::stats() const {
    std::lock_guard<std::mutex> lock(mtx_);
    FrameCaptureStats s;
    const int saved = static_cast<int>(frames_.size());
    s.accepted_frames = accepted_count_;
    s.saved_frames = saved;
    s.pending_frames = static_cast<int>(queue_.size());
    s.queue_capacity = capacity_;
    s.max_queue_depth = max_queue_depth_;
    if (first_frame_at_.has_value() && last_frame_at_.has_value()) {
        const double span = std::chrono::duration<double>(*last_frame_at_ - *first_frame_at_).count();
        s.capture_fps = (span > 0.0 && accepted_count_ > 1) ? static_cast<double>(accepted_count_ - 1) / span : 0.0;
    }
    s.mean_encode_ms = saved > 0 ? (encode_seconds_ * 1000.0 / static_cast<double>(saved)) : 0.0;
    s.mean_write_ms = saved > 0 ? (write_seconds_ * 1000.0 / static_cast<double>(saved)) : 0.0;
    s.written_mib = static_cast<double>(written_bytes_) / (1024.0 * 1024.0);
    s.image_fsync = false;
    return s;
}

double FrameCapture::elapsed_seconds() const {
    const double e = std::chrono::duration<double>(std::chrono::steady_clock::now() - started_at_).count();
    return std::clamp(e, 0.0, duration_);
}

std::string FrameCapture::error() const {
    std::lock_guard<std::mutex> lock(mtx_);
    return error_;
}

std::vector<CaptureFrameRecord> FrameCapture::frames() const {
    std::lock_guard<std::mutex> lock(mtx_);
    return frames_;
}

size_t FrameCapture::saved_count() const {
    std::lock_guard<std::mutex> lock(mtx_);
    return frames_.size();
}

void FrameCapture::run() {
    uv::media::VideoEncoder encoder;
    std::filesystem::path video_path;
    std::string codec_name;
    std::string pixel_format;
    bool encoder_opened = false;

    try {
        while (true) {
            QueuedFrame item;
            {
                std::unique_lock<std::mutex> lock(mtx_);
                if (std::chrono::steady_clock::now() >= deadline_) {
                    closing_ = true;
                }
                if (queue_.empty()) {
                    if (closing_) {
                        break;
                    }
                    cv_.wait_for(lock, std::chrono::milliseconds(25));
                    continue;
                }
                item = std::move(queue_.front());
                queue_.pop_front();
            }

            if (!encoder_opened) {
                std::string open_err;
                const std::string dir_name = directory_.filename().string();
                const std::string stem_name = dir_name.empty() ? std::string("capture") : dir_name;
                if (!encoder.open(directory_ / stem_name, kNativeWidth, kNativeHeight, 30.0, "lossless", &open_err)) {
                    throw std::runtime_error(open_err.empty() ? "无损视频编码器初始化失败" : open_err);
                }
                video_path = encoder.output_path();
                codec_name = encoder.encode_info().codec;
                pixel_format = encoder.encode_info().pixel_format;
                encoder_opened = true;
            }

            const double elapsed = std::max(0.0, std::chrono::duration<double>(item.captured_at - started_at_).count());
            const auto t0 = std::chrono::steady_clock::now();
            std::string write_err;
            if (!encoder.write_frame(item.rgb.data(),
                                     kNativeWidth,
                                     kNativeHeight,
                                     kNativeWidth * 3,
                                     3,
                                     &write_err,
                                     elapsed)) {
                throw std::runtime_error(write_err.empty() ? "无损视频写入失败" : write_err);
            }
            const auto t1 = std::chrono::steady_clock::now();

            std::lock_guard<std::mutex> lock(mtx_);
            const double sec = std::chrono::duration<double>(t1 - t0).count();
            encode_seconds_ += sec;
            write_seconds_ += sec;
            frames_.push_back(CaptureFrameRecord{
                video_path.filename().string(),
                item.sequence,
                elapsed,
            });
        }
    } catch (const std::exception& ex) {
        std::lock_guard<std::mutex> lock(mtx_);
        if (error_.empty()) {
            error_ = std::string("无损视频写入失败：") + ex.what();
        }
    }

    if (encoder_opened) {
        std::string close_err;
        if (!encoder.close(&close_err)) {
            std::lock_guard<std::mutex> lock(mtx_);
            if (error_.empty()) {
                error_ = "无损视频封装完成失败：" + close_err;
            }
        }
        std::error_code ec;
        const auto sz = std::filesystem::file_size(video_path, ec);
        if (!ec) {
            std::lock_guard<std::mutex> lock(mtx_);
            written_bytes_ = sz;
        }
    }

    finish();
    {
        std::lock_guard<std::mutex> lock(mtx_);
        queue_.clear();
        if (frames_.empty() && error_.empty()) {
            error_ = "指定时间内未收到有效画面。";
        }
    }

    // Write capture.json manifest with fsync
    const auto s = stats();
    std::string err_copy;
    std::vector<CaptureFrameRecord> frames_copy;
    {
        std::lock_guard<std::mutex> lock(mtx_);
        err_copy = error_;
        frames_copy = frames_;
    }

    nlohmann::json frames_json = nlohmann::json::array();
    for (size_t idx = 0; idx < frames_copy.size(); ++idx) {
        const auto& f = frames_copy[idx];
        frames_json.push_back({
            {"index", static_cast<int64_t>(idx)},
            {"sequence", f.sequence},
            {"elapsed", f.elapsed},
        });
    }

    nlohmann::json payload = {
        {"version", 1},
        {"duration", duration_},
        {"source_kind", source_kind_},
        {"source_identity", source_identity_.has_value() ? nlohmann::json(*source_identity_) : nlohmann::json(nullptr)},
        {"error", err_copy.empty() ? nlohmann::json(nullptr) : nlohmann::json(err_copy)},
        {"video", (!video_path.empty() && !frames_copy.empty()) ? nlohmann::json(video_path.filename().string()) : nlohmann::json(nullptr)},
        {"width", kNativeWidth},
        {"height", kNativeHeight},
        {"channels", 3},
        {"lossless", true},
        {"codec", codec_name.empty() ? nlohmann::json(nullptr) : nlohmann::json(codec_name)},
        {"pixel_format", pixel_format.empty() ? nlohmann::json(nullptr) : nlohmann::json(pixel_format)},
        {"frames", std::move(frames_json)},
        {"stats", {
            {"accepted_frames", s.accepted_frames},
            {"saved_frames", s.saved_frames},
            {"pending_frames", s.pending_frames},
            {"queue_capacity", s.queue_capacity},
            {"max_queue_depth", s.max_queue_depth},
            {"capture_fps", s.capture_fps},
            {"mean_encode_ms", s.mean_encode_ms},
            {"mean_write_ms", s.mean_write_ms},
            {"written_mib", s.written_mib},
            {"image_fsync", s.image_fsync},
        }},
    };

    try {
        atomic_write_text(directory_ / "capture.json", payload.dump(2), /*sync=*/true, /*overwrite=*/true);
    } catch (const std::exception&) {
        std::lock_guard<std::mutex> lock(mtx_);
        error_ = "帧集清单保存失败；已写入的无损视频仍保留。";
    }

    running_.store(false);
}

}  // namespace uv::calibration
