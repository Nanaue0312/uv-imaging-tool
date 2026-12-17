#include "calibration/frame_capture.h"

#include "core/file_naming.h"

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

std::string format_frame_filename(size_t index_1based) {
    char buf[32]{};
    std::snprintf(buf, sizeof(buf), "frame-%06zu.bmp", index_1based);
    return buf;
}

std::vector<uint8_t> encode_rgb_to_bmp(const uint8_t* rgb, int width, int height) {
    // Write uncompressed 24-bit bottom-up Windows BMP directly (faster than cv::imencode
    // and zero dependency on OpenCV codecs, identical byte format).
    const int row_bytes = width * 3;
    const int padded_row = (row_bytes + 3) & ~3;
    const uint32_t pixel_data_size = static_cast<uint32_t>(padded_row) * static_cast<uint32_t>(height);
    const uint32_t file_size = 54u + pixel_data_size;

    std::vector<uint8_t> out(file_size, 0);
    // BITMAPFILEHEADER (14 bytes)
    out[0] = 'B';
    out[1] = 'M';
    std::memcpy(out.data() + 2, &file_size, 4);
    const uint32_t pixel_offset = 54u;
    std::memcpy(out.data() + 10, &pixel_offset, 4);

    // BITMAPINFOHEADER (40 bytes)
    const uint32_t info_size = 40u;
    const int32_t w32 = width;
    const int32_t h32 = height;  // positive = bottom-up
    const uint16_t planes = 1;
    const uint16_t bpp = 24;
    std::memcpy(out.data() + 14, &info_size, 4);
    std::memcpy(out.data() + 18, &w32, 4);
    std::memcpy(out.data() + 22, &h32, 4);
    std::memcpy(out.data() + 26, &planes, 2);
    std::memcpy(out.data() + 28, &bpp, 2);
    std::memcpy(out.data() + 34, &pixel_data_size, 4);

    // Pixel data: RGB -> BGR bottom-up
    uint8_t* dst_base = out.data() + 54;
    for (int y = 0; y < height; ++y) {
        const uint8_t* src_row = rgb + static_cast<size_t>(height - 1 - y) * static_cast<size_t>(row_bytes);
        uint8_t* dst_row = dst_base + static_cast<size_t>(y) * static_cast<size_t>(padded_row);
        for (int x = 0; x < width; ++x) {
            dst_row[x * 3 + 0] = src_row[x * 3 + 2];
            dst_row[x * 3 + 1] = src_row[x * 3 + 1];
            dst_row[x * 3 + 2] = src_row[x * 3 + 0];
        }
    }
    return out;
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
        error_ = "图片保存队列已满（" + std::to_string(capacity_) +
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
    return submit_rgb(rgb.data(), width, height, width * 3, sequence, captured_at);
}

void FrameCapture::finish(const std::string& error) {
    std::lock_guard<std::mutex> lock(mtx_);
    if (!closing_ && std::chrono::steady_clock::now() < deadline_) {
        if (error_.empty()) {
            error_ = error.empty() ? "采集提前停止；已保存的图片会保留。" : error;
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

            size_t next_idx = 0;
            {
                std::lock_guard<std::mutex> lock(mtx_);
                next_idx = frames_.size() + 1;
            }
            const std::string name = format_frame_filename(next_idx);
            const auto t0 = std::chrono::steady_clock::now();
            auto encoded = encode_rgb_to_bmp(item.rgb.data(), kNativeWidth, kNativeHeight);
            const auto t1 = std::chrono::steady_clock::now();
            atomic_write_bytes(directory_ / name, encoded, /*sync=*/false, /*overwrite=*/true);
            const auto t2 = std::chrono::steady_clock::now();

            std::lock_guard<std::mutex> lock(mtx_);
            encode_seconds_ += std::chrono::duration<double>(t1 - t0).count();
            write_seconds_ += std::chrono::duration<double>(t2 - t1).count();
            written_bytes_ += encoded.size();
            frames_.push_back(CaptureFrameRecord{
                name,
                item.sequence,
                std::chrono::duration<double>(item.captured_at - started_at_).count(),
            });
        }
    } catch (const std::exception&) {
        std::lock_guard<std::mutex> lock(mtx_);
        if (error_.empty()) {
            error_ = "图片写入失败；采集不完整，已写入图片会保留。";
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
    for (const auto& f : frames_copy) {
        frames_json.push_back({
            {"file", f.file},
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
        error_ = "帧集清单保存失败；已写入的 BMP 图片仍保留。";
    }

    running_.store(false);
}

}  // namespace uv::calibration
