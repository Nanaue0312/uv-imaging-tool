#include "media/video_analysis_worker.h"

#include <chrono>

#ifdef UV_HAS_OPENCV
#include <opencv2/core.hpp>
#endif

namespace uv::media {

VideoAnalysisWorker::VideoAnalysisWorker(QObject* parent) : QObject(parent) {}

VideoAnalysisWorker::~VideoAnalysisWorker() {
    cancel();
    if (worker_thread_.joinable()) {
        worker_thread_.join();
    }
}

bool VideoAnalysisWorker::start(const std::filesystem::path& video_path,
                                const SessionOptions& session_options,
                                QString* error_out) {
    if (running_.load()) {
        if (error_out) *error_out = QStringLiteral("视频分析任务已在运行。");
        return false;
    }
    if (worker_thread_.joinable()) {
        worker_thread_.join();
    }
    if (!std::filesystem::is_regular_file(video_path)) {
        if (error_out) *error_out = QStringLiteral("指定的视频文件不存在。");
        return false;
    }

    cancel_requested_.store(false);
    running_.store(true);
    worker_thread_ = std::thread(&VideoAnalysisWorker::run_loop, this, video_path, session_options);
    return true;
}

void VideoAnalysisWorker::cancel() {
    cancel_requested_.store(true);
}

void VideoAnalysisWorker::run_loop(std::filesystem::path video_path, SessionOptions options) {
    FfmpegDecoder decoder;
    std::string err;
    if (!decoder.open_file(video_path, false, &err)) {
        running_.store(false);
        emit failed(QString::fromStdString("无法打开视频文件：" + err));
        return;
    }

    const double fps = decoder.fps() > 0.0 ? decoder.fps() : 30.0;
    const int total_est = static_cast<int>(std::max<int64_t>(0, decoder.estimated_total_frames()));
    options.source_fps = fps;
    options.record_video = false;  // Offline analysis does not re-encode the source video
    if (options.device_name.empty()) {
        options.device_name = video_path.stem().string();
    }

    std::unique_ptr<SessionRecorder> recorder;
    try {
        recorder = std::make_unique<SessionRecorder>(options);
    } catch (const std::exception& ex) {
        running_.store(false);
        emit failed(QString::fromUtf8(ex.what()));
        return;
    }

    uv::core::SpotDetector detector;
    DecodedFrame frame;
    int processed = 0;
    auto last_progress = std::chrono::steady_clock::now();

    while (!cancel_requested_.load()) {
        bool eof = false;
        std::string read_err;
        if (!decoder.read_frame(frame, false, &eof, &read_err)) {
            if (!eof && !read_err.empty()) {
                recorder->stop(video_path.filename().string(),
                               std::make_pair(decoder.width(), decoder.height()),
                               "failed", "video_file");
                running_.store(false);
                emit failed(QString::fromStdString("视频解码失败：" + read_err));
                return;
            }
            break;
        }

        const auto det = detector.detect(
            frame.data.data(), frame.width, frame.height, frame.stride,
            frame.channels == 1 ? uv::core::PixelFormat::Gray8 : uv::core::PixelFormat::Rgb8,
            options.settings);

        // Draw bounding boxes only if we will save this frame JPEG
        const bool will_save = (options.frame_image_policy == "all" || det.spot_count > 0);
#ifdef UV_HAS_OPENCV
        if (will_save && !det.bounding_boxes.empty() && frame.channels == 3) {
            cv::Mat rgb(frame.height, frame.width, CV_8UC3, frame.data.data(),
                        static_cast<size_t>(frame.stride));
            uv::core::SpotDetector::draw_annotations_rgb(rgb, det.bounding_boxes);
        }
#else
        (void)will_save;
#endif

        const double elapsed_sec = static_cast<double>(processed) / fps;
        recorder->append(
            det.spot_count,
            frame.data.data(),
            frame.width,
            frame.height,
            frame.stride,
            frame.channels,
            det.spot_coordinates(),
            det.device_marker ? std::optional<uint64_t>(det.device_marker->stream_id) : std::nullopt,
            det.device_marker ? std::optional<uint32_t>(det.device_marker->frame_seq) : std::nullopt,
            det.device_marker_checked,
            elapsed_sec);

        ++processed;
        const auto now = std::chrono::steady_clock::now();
        if (now - last_progress >= std::chrono::milliseconds(80)) {
            emit progress_changed(processed, total_est, det.spot_count);
            last_progress = now;
        }
    }

    const std::string status = cancel_requested_.load() ? "cancelled" : "completed";
    const auto summary = recorder->stop(
        video_path.filename().string(),
        std::make_pair(decoder.width(), decoder.height()),
        status,
        "video_file");
    const auto records = recorder->records();

    running_.store(false);
    emit progress_changed(processed, std::max(total_est, processed), 0);
    emit finished(summary, records, fps);
}

}  // namespace uv::media
