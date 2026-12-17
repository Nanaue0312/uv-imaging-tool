#include "media/capture_pipeline.h"

#include <QCameraFormat>
#include <QImage>
#include <QMetaType>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstring>

#ifdef UV_HAS_OPENCV
#include <opencv2/imgproc.hpp>
#endif

namespace uv::media {

namespace {

constexpr size_t kPreviewQueueLimit = 2;
constexpr size_t kRecordingCaptureQueueLimit = 16;
constexpr size_t kRecorderQueueLimit = 32;

void convert_to_rgba_or_r8(const FramePacket& pkt, PreviewFrame& out) {
    out.width = pkt.width;
    out.height = pkt.height;
    if (pkt.format == uv::core::PixelFormat::Gray8) {
        out.channels = 1;
        out.pixels.resize(static_cast<size_t>(pkt.width) * static_cast<size_t>(pkt.height));
        for (int y = 0; y < pkt.height; ++y) {
            std::memcpy(out.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width),
                        pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride),
                        static_cast<size_t>(pkt.width));
        }
        return;
    }

    out.channels = 4;
    out.pixels.resize(static_cast<size_t>(pkt.width) * static_cast<size_t>(pkt.height) * 4ULL);
    if (pkt.format == uv::core::PixelFormat::Rgba8) {
        for (int y = 0; y < pkt.height; ++y) {
            std::memcpy(out.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width) * 4ULL,
                        pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride),
                        static_cast<size_t>(pkt.width) * 4ULL);
        }
    } else if (pkt.format == uv::core::PixelFormat::Bgra8) {
        for (int y = 0; y < pkt.height; ++y) {
            const uint8_t* src = pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride);
            uint8_t* dst = out.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width) * 4ULL;
            for (int x = 0; x < pkt.width; ++x) {
                dst[x * 4 + 0] = src[x * 4 + 2];
                dst[x * 4 + 1] = src[x * 4 + 1];
                dst[x * 4 + 2] = src[x * 4 + 0];
                dst[x * 4 + 3] = 255;
            }
        }
    } else if (pkt.format == uv::core::PixelFormat::Rgb8) {
        for (int y = 0; y < pkt.height; ++y) {
            const uint8_t* src = pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride);
            uint8_t* dst = out.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width) * 4ULL;
            for (int x = 0; x < pkt.width; ++x) {
                dst[x * 4 + 0] = src[x * 3 + 0];
                dst[x * 4 + 1] = src[x * 3 + 1];
                dst[x * 4 + 2] = src[x * 3 + 2];
                dst[x * 4 + 3] = 255;
            }
        }
    } else {  // Bgr8
        for (int y = 0; y < pkt.height; ++y) {
            const uint8_t* src = pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride);
            uint8_t* dst = out.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width) * 4ULL;
            for (int x = 0; x < pkt.width; ++x) {
                dst[x * 4 + 0] = src[x * 3 + 2];
                dst[x * 4 + 1] = src[x * 3 + 1];
                dst[x * 4 + 2] = src[x * 3 + 0];
                dst[x * 4 + 3] = 255;
            }
        }
    }
}

void build_rgb24_for_recording(const FramePacket& pkt,
                               const std::vector<uv::core::BoundingBox>& boxes,
                               std::vector<uint8_t>& rgb_out) {
    const size_t n_pixels = static_cast<size_t>(pkt.width) * static_cast<size_t>(pkt.height);
    rgb_out.resize(n_pixels * 3ULL);

    if (pkt.format == uv::core::PixelFormat::Rgb8) {
        for (int y = 0; y < pkt.height; ++y) {
            std::memcpy(rgb_out.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width) * 3ULL,
                        pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride),
                        static_cast<size_t>(pkt.width) * 3ULL);
        }
    } else if (pkt.format == uv::core::PixelFormat::Gray8) {
        for (int y = 0; y < pkt.height; ++y) {
            const uint8_t* src = pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride);
            uint8_t* dst = rgb_out.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width) * 3ULL;
            for (int x = 0; x < pkt.width; ++x) {
                const uint8_t v = src[x];
                dst[x * 3 + 0] = v;
                dst[x * 3 + 1] = v;
                dst[x * 3 + 2] = v;
            }
        }
    } else if (pkt.format == uv::core::PixelFormat::Rgba8) {
        for (int y = 0; y < pkt.height; ++y) {
            const uint8_t* src = pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride);
            uint8_t* dst = rgb_out.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width) * 3ULL;
            for (int x = 0; x < pkt.width; ++x) {
                dst[x * 3 + 0] = src[x * 4 + 0];
                dst[x * 3 + 1] = src[x * 4 + 1];
                dst[x * 3 + 2] = src[x * 4 + 2];
            }
        }
    } else if (pkt.format == uv::core::PixelFormat::Bgra8) {
        for (int y = 0; y < pkt.height; ++y) {
            const uint8_t* src = pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride);
            uint8_t* dst = rgb_out.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width) * 3ULL;
            for (int x = 0; x < pkt.width; ++x) {
                dst[x * 3 + 0] = src[x * 4 + 2];
                dst[x * 3 + 1] = src[x * 4 + 1];
                dst[x * 3 + 2] = src[x * 4 + 0];
            }
        }
    } else {  // Bgr8
        for (int y = 0; y < pkt.height; ++y) {
            const uint8_t* src = pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride);
            uint8_t* dst = rgb_out.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width) * 3ULL;
            for (int x = 0; x < pkt.width; ++x) {
                dst[x * 3 + 0] = src[x * 3 + 2];
                dst[x * 3 + 1] = src[x * 3 + 1];
                dst[x * 3 + 2] = src[x * 3 + 0];
            }
        }
    }

#ifdef UV_HAS_OPENCV
    if (!boxes.empty()) {
        cv::Mat mat(pkt.height, pkt.width, CV_8UC3, rgb_out.data());
        uv::core::SpotDetector::draw_annotations_rgb(mat, boxes);
    }
#else
    (void)boxes;
#endif
}

}  // namespace

CapturePipeline::CapturePipeline(QObject* parent) : QObject(parent) {
    qRegisterMetaType<std::shared_ptr<const uv::media::PreviewFrame>>();
    qRegisterMetaType<uv::core::SessionSummary>();
    qRegisterMetaType<std::vector<uv::core::FrameRecord>>();
}

CapturePipeline::~CapturePipeline() {
    stop();
}

bool CapturePipeline::start_usb(const QCameraDevice& device,
                                const QSize& preferred_resolution,
                                QString* error_out) {
    stop();
    if (device.isNull()) {
        if (error_out) *error_out = QStringLiteral("未选择有效的 USB 摄像头设备。");
        return false;
    }

    source_kind_ = SourceKind::UsbCamera;
    active_device_label_ = device.description();
    capture_seq_.store(0);

    camera_ = std::make_unique<QCamera>(device);
    capture_session_ = std::make_unique<QMediaCaptureSession>();
    video_sink_ = std::make_unique<QVideoSink>();

    if (preferred_resolution.isValid()) {
        const auto formats = device.videoFormats();
        QCameraFormat best;
        float best_fps = 0.0f;
        for (const auto& fmt : formats) {
            if (fmt.resolution() == preferred_resolution && fmt.maxFrameRate() >= best_fps) {
                best = fmt;
                best_fps = fmt.maxFrameRate();
            }
        }
        if (!best.isNull()) {
            camera_->setCameraFormat(best);
            if (best.maxFrameRate() > 0.0f) {
                cur_fps_.store(best.maxFrameRate());
            }
        }
    }

    connect(video_sink_.get(), &QVideoSink::videoFrameChanged,
            this, &CapturePipeline::on_usb_video_frame);
    connect(camera_.get(), &QCamera::errorOccurred, this,
            [this](QCamera::Error, const QString& err_str) {
                emit error_occurred(QStringLiteral("USB 相机错误：") + err_str);
            });

    capture_session_->setCamera(camera_.get());
    capture_session_->setVideoSink(video_sink_.get());

    start_analysis_thread();
    camera_->start();
    emit decode_info_changed(QStringLiteral("解码状态：QtMultimedia 原生 USB 采集"));
    return true;
}

bool CapturePipeline::start_rtsp(const QString& rtsp_url, QString* error_out) {
    stop();
    const std::string url = rtsp_url.trimmed().toStdString();
    if (url.empty()) {
        if (error_out) *error_out = QStringLiteral("请输入有效的 RTSP 地址。");
        return false;
    }

    source_kind_ = SourceKind::RtspStream;
    active_device_label_ = QString::fromStdString(FfmpegDecoder::sanitize_rtsp_label(url));
    capture_seq_.store(0);

    start_analysis_thread();
    capture_running_.store(true);
    capture_thread_ = std::thread(&CapturePipeline::rtsp_loop, this, url);
    return true;
}

bool CapturePipeline::start_synthetic(int width, int height, int fps) {
    stop();
    source_kind_ = SourceKind::SyntheticTest;
    active_device_label_ = QStringLiteral("合成测试流 (%1x%2 @ %3fps)").arg(width).arg(height).arg(fps);
    capture_seq_.store(0);
    cur_width_.store(width);
    cur_height_.store(height);
    cur_fps_.store(static_cast<double>(fps));

    start_analysis_thread();
    capture_running_.store(true);
    capture_thread_ = std::thread(&CapturePipeline::synthetic_loop, this, width, height, fps);
    emit decode_info_changed(QStringLiteral("解码状态：合成测试帧 (R8 零拷贝)"));
    return true;
}

void CapturePipeline::stop() {
    // Stop active recording first
    if (recording_active_.load()) {
        recording_stopping_.store(true);
        rec_cv_.notify_all();
    }
    if (recorder_thread_.joinable()) {
        recorder_thread_.join();
    }

    // Stop USB camera
    if (camera_) {
        camera_->stop();
    }
    if (capture_session_) {
        capture_session_->setVideoSink(nullptr);
        capture_session_->setCamera(nullptr);
    }
    video_sink_.reset();
    capture_session_.reset();
    camera_.reset();

    // Stop RTSP / synthetic capture thread
    capture_running_.store(false);
    if (rtsp_decoder_) {
        rtsp_decoder_->request_interrupt();
    }
    if (capture_thread_.joinable()) {
        capture_thread_.join();
    }
    rtsp_decoder_.reset();

    stop_analysis_thread();
}

bool CapturePipeline::is_running() const {
    return analysis_running_.load();
}

QSize CapturePipeline::current_resolution() const {
    return QSize(cur_width_.load(), cur_height_.load());
}

double CapturePipeline::current_source_fps() const {
    return cur_fps_.load();
}

void CapturePipeline::set_detection_settings(const uv::core::DetectionSettings& settings) {
    std::lock_guard<std::mutex> lock(settings_mtx_);
    detection_settings_ = settings;
}

void CapturePipeline::set_detection_enabled(bool enabled) {
    detection_enabled_.store(enabled);
}

bool CapturePipeline::start_recording(const SessionOptions& options, QString* error_out) {
    if (!is_running()) {
        if (error_out) *error_out = QStringLiteral("请先打开摄像头或 RTSP 画面再开始记录。");
        return false;
    }
    if (recording_active_.load()) {
        if (error_out) *error_out = QStringLiteral("当前正在记录中。");
        return false;
    }
    if (recorder_thread_.joinable()) {
        recorder_thread_.join();
    }

    try {
        recorder_ = std::make_unique<SessionRecorder>(options);
    } catch (const std::exception& ex) {
        if (error_out) *error_out = QString::fromUtf8(ex.what());
        return false;
    }

    const int w = cur_width_.load();
    const int h = cur_height_.load();
    if (options.record_video && w > 0 && h > 0) {
        std::string err;
        recorder_->prepare_video_writer(w, h, &err);
        emit encode_info_changed(QString::fromStdString(recorder_->encode_info().display_text()));
    }

    recording_source_fps_ = options.source_fps;
    recording_device_label_ = active_device_label_.toStdString();
    recording_source_kind_ = (source_kind_ == SourceKind::RtspStream)
        ? "rtsp"
        : (source_kind_ == SourceKind::SyntheticTest ? "synthetic" : "usb");

    {
        std::lock_guard<std::mutex> lock(rec_mtx_);
        rec_queue_.clear();
    }
    recording_stopping_.store(false);
    recording_active_.store(true);
    recorder_thread_ = std::thread(&CapturePipeline::recorder_loop, this);
    return true;
}

void CapturePipeline::stop_recording_async() {
    if (!recording_active_.load()) {
        return;
    }
    recording_stopping_.store(true);
    rec_cv_.notify_all();
}

bool CapturePipeline::is_recording() const {
    return recording_active_.load();
}

void CapturePipeline::set_raw_frame_tap(std::shared_ptr<uv::calibration::FrameCapture> capture) {
    std::lock_guard<std::mutex> lock(tap_mtx_);
    raw_frame_tap_ = std::move(capture);
}

void CapturePipeline::clear_raw_frame_tap() {
    std::lock_guard<std::mutex> lock(tap_mtx_);
    raw_frame_tap_.reset();
}

void CapturePipeline::on_usb_video_frame(const QVideoFrame& frame) {
    if (!frame.isValid() || !analysis_running_.load()) {
        return;
    }
    QVideoFrame copy = frame;
    if (!copy.map(QVideoFrame::ReadOnly)) {
        return;
    }

    const int w = copy.width();
    const int h = copy.height();
    cur_width_.store(w);
    cur_height_.store(h);

    FramePacket pkt;
    pkt.width = w;
    pkt.height = h;
    pkt.source_fps = cur_fps_.load();
    pkt.frame_seq = ++capture_seq_;

    const auto pf = copy.pixelFormat();
    if (pf == QVideoFrameFormat::Format_Y8) {
        pkt.format = uv::core::PixelFormat::Gray8;
        pkt.stride = copy.bytesPerLine(0);
        pkt.pixels.resize(static_cast<size_t>(pkt.stride) * static_cast<size_t>(h));
        std::memcpy(pkt.pixels.data(), copy.bits(0), pkt.pixels.size());
        copy.unmap();
    } else if (pf == QVideoFrameFormat::Format_NV12 || pf == QVideoFrameFormat::Format_YUV420P) {
        // Fast path for monochrome UV cameras delivered as NV12/I420:
        // Y plane is already full-resolution 8-bit grayscale!
        // For color scenes, convert via toImage() only when needed.
        // Here we extract full RGBA via toImage() to preserve color USB cameras faithfully.
        copy.unmap();
        QImage img = frame.toImage();
        if (img.isNull()) return;
        if (img.format() != QImage::Format_RGBA8888) {
            img = img.convertToFormat(QImage::Format_RGBA8888);
        }
        pkt.format = uv::core::PixelFormat::Rgba8;
        pkt.stride = static_cast<int>(img.bytesPerLine());
        pkt.pixels.resize(static_cast<size_t>(pkt.stride) * static_cast<size_t>(h));
        std::memcpy(pkt.pixels.data(), img.constBits(), pkt.pixels.size());
    } else {
        copy.unmap();
        QImage img = frame.toImage();
        if (img.isNull()) return;
        if (img.format() != QImage::Format_RGBA8888) {
            img = img.convertToFormat(QImage::Format_RGBA8888);
        }
        pkt.format = uv::core::PixelFormat::Rgba8;
        pkt.stride = static_cast<int>(img.bytesPerLine());
        pkt.pixels.resize(static_cast<size_t>(pkt.stride) * static_cast<size_t>(h));
        std::memcpy(pkt.pixels.data(), img.constBits(), pkt.pixels.size());
    }

    enqueue_capture_frame(std::move(pkt));
}

void CapturePipeline::enqueue_capture_frame(FramePacket&& packet) {
    {
        std::shared_ptr<uv::calibration::FrameCapture> tap;
        {
            std::lock_guard<std::mutex> lock(tap_mtx_);
            tap = raw_frame_tap_;
        }
        if (tap && tap->is_running()) {
            const int channels = (packet.format == uv::core::PixelFormat::Gray8)
                ? 1
                : (packet.format == uv::core::PixelFormat::Rgba8 ? 4 : 3);
            tap->submit_frame(packet.pixels.data(),
                              packet.width,
                              packet.height,
                              channels,
                              packet.stride,
                              packet.frame_seq);
        }
    }

    const size_t limit = recording_active_.load() ? kRecordingCaptureQueueLimit : kPreviewQueueLimit;
    {
        std::lock_guard<std::mutex> lock(capture_mtx_);
        while (capture_queue_.size() >= limit) {
            capture_queue_.pop_front();
        }
        capture_queue_.push_back(std::move(packet));
    }
    capture_cv_.notify_one();
}

void CapturePipeline::start_analysis_thread() {
    stop_analysis_thread();
    {
        std::lock_guard<std::mutex> lock(capture_mtx_);
        capture_queue_.clear();
    }
    analysis_running_.store(true);
    analysis_thread_ = std::thread(&CapturePipeline::analysis_loop, this);
}

void CapturePipeline::stop_analysis_thread() {
    analysis_running_.store(false);
    capture_cv_.notify_all();
    if (analysis_thread_.joinable()) {
        analysis_thread_.join();
    }
}

void CapturePipeline::rtsp_loop(std::string url) {
    auto decoder = std::make_unique<FfmpegDecoder>();
    std::string err;
    if (!decoder->open_rtsp(url, true, 5000, &err)) {
        emit error_occurred(QString::fromStdString("RTSP 连接失败：" + err));
        return;
    }

    cur_width_.store(decoder->width());
    cur_height_.store(decoder->height());
    cur_fps_.store(decoder->fps());
    emit decode_info_changed(QString::fromStdString(decoder->decode_info().display_text()));

    rtsp_decoder_ = std::move(decoder);

    DecodedFrame decoded;
    while (capture_running_.load()) {
        bool eof = false;
        std::string read_err;
        if (!rtsp_decoder_->read_frame(decoded, false, &eof, &read_err)) {
            if (!capture_running_.load()) {
                break;
            }
            if (!eof && !read_err.empty()) {
                emit error_occurred(QString::fromStdString("RTSP 流中断：" + read_err));
            }
            break;
        }
        cur_width_.store(decoded.width);
        cur_height_.store(decoded.height);

        FramePacket pkt;
        pkt.pixels = std::move(decoded.data);
        pkt.width = decoded.width;
        pkt.height = decoded.height;
        pkt.stride = decoded.stride;
        pkt.format = (decoded.channels == 1)
            ? uv::core::PixelFormat::Gray8
            : uv::core::PixelFormat::Rgb8;
        pkt.source_fps = rtsp_decoder_->fps();
        pkt.frame_seq = ++capture_seq_;
        enqueue_capture_frame(std::move(pkt));
    }
}

void CapturePipeline::synthetic_loop(int width, int height, int fps) {
    const auto interval = std::chrono::microseconds(1'000'000 / std::max(1, fps));
    int phase = 0;
    while (capture_running_.load()) {
        const auto t0 = std::chrono::steady_clock::now();
        FramePacket pkt;
        pkt.width = width;
        pkt.height = height;
        pkt.stride = width;
        pkt.format = uv::core::PixelFormat::Gray8;
        pkt.source_fps = static_cast<double>(fps);
        pkt.frame_seq = ++capture_seq_;
        pkt.pixels.assign(static_cast<size_t>(width) * static_cast<size_t>(height), 18);

        // Draw 4 moving synthetic bright noise spots (6x6 -> area 36)
        for (int s = 0; s < 4; ++s) {
            const int cx = 200 + ((phase * (3 + s) + s * 320) % std::max(1, width - 400));
            const int cy = 150 + ((phase * (2 + s) + s * 190) % std::max(1, height - 300));
            for (int dy = -3; dy <= 3; ++dy) {
                std::memset(pkt.pixels.data() + static_cast<size_t>(cy + dy) * static_cast<size_t>(width) + (cx - 3),
                            252, 7);
            }
        }
        ++phase;
        enqueue_capture_frame(std::move(pkt));

        const auto elapsed = std::chrono::steady_clock::now() - t0;
        if (elapsed < interval) {
            std::this_thread::sleep_for(interval - elapsed);
        }
    }
}

void CapturePipeline::analysis_loop() {
    uv::core::SpotDetector detector;
    auto fps_window_start = std::chrono::steady_clock::now();
    int fps_frames = 0;
    double measured_fps = cur_fps_.load();
    auto last_preview_emit = std::chrono::steady_clock::now() - std::chrono::seconds(1);

    while (analysis_running_.load()) {
        FramePacket pkt;
        {
            std::unique_lock<std::mutex> lock(capture_mtx_);
            capture_cv_.wait(lock, [this]() {
                return !analysis_running_.load() || !capture_queue_.empty();
            });
            if (!analysis_running_.load() && capture_queue_.empty()) {
                break;
            }
            if (capture_queue_.empty()) {
                continue;
            }
            pkt = std::move(capture_queue_.front());
            capture_queue_.pop_front();
        }

        uv::core::DetectionSettings settings;
        {
            std::lock_guard<std::mutex> lock(settings_mtx_);
            settings = detection_settings_;
        }

        uv::core::SpotDetectionResult det;
        if (detection_enabled_.load()) {
            try {
                det = detector.detect(pkt.pixels.data(), pkt.width, pkt.height,
                                      pkt.stride, pkt.format, settings);
            } catch (const std::exception& ex) {
                emit error_occurred(QString::fromUtf8(ex.what()));
                continue;
            }
        }

        ++fps_frames;
        const auto now = std::chrono::steady_clock::now();
        const double window_sec = std::chrono::duration<double>(now - fps_window_start).count();
        if (window_sec >= 0.5) {
            measured_fps = static_cast<double>(fps_frames) / window_sec;
            cur_fps_.store(measured_fps);
            fps_frames = 0;
            fps_window_start = now;
        }

        // Submit to recording queue if active
        if (recording_active_.load() && !recording_stopping_.load()) {
            RecordTask task;
            task.width = pkt.width;
            task.height = pkt.height;
            task.stride = pkt.width * 3;
            task.channels = 3;
            task.spot_count = det.spot_count;
            task.boxes = det.bounding_boxes;
            task.spot_coords = det.spot_coordinates();
            if (det.device_marker.has_value()) {
                task.stream_id = det.device_marker->stream_id;
                task.frame_seq = det.device_marker->frame_seq;
            }
            task.marker_checked = det.device_marker_checked;
            build_rgb24_for_recording(pkt, det.bounding_boxes, task.rgb_pixels);

            {
                std::lock_guard<std::mutex> lock(rec_mtx_);
                if (rec_queue_.size() < kRecorderQueueLimit) {
                    rec_queue_.push_back(std::move(task));
                }
            }
            rec_cv_.notify_one();
        }

        // Throttle preview emits to <= 60 Hz so the Qt event queue never backs up on N100
        if (now - last_preview_emit >= std::chrono::milliseconds(16)) {
            auto preview = std::make_shared<PreviewFrame>();
            convert_to_rgba_or_r8(pkt, *preview);
            preview->spot_count = det.spot_count;
            preview->boxes = std::move(det.bounding_boxes);
            preview->live_fps = measured_fps;
            preview->marker = det.device_marker;
            emit preview_ready(preview);
            last_preview_emit = now;
        }
    }
}

void CapturePipeline::recorder_loop() {
    std::string last_err;
    bool encoder_notified = false;
    int last_w = 0;
    int last_h = 0;

    while (true) {
        RecordTask task;
        {
            std::unique_lock<std::mutex> lock(rec_mtx_);
            rec_cv_.wait(lock, [this]() {
                return recording_stopping_.load() || !rec_queue_.empty();
            });
            if (rec_queue_.empty() && recording_stopping_.load()) {
                break;
            }
            task = std::move(rec_queue_.front());
            rec_queue_.pop_front();
        }

        last_w = task.width;
        last_h = task.height;
        if (recorder_) {
            recorder_->append(
                task.spot_count,
                task.rgb_pixels.data(),
                task.width,
                task.height,
                task.stride,
                task.channels,
                task.spot_coords,
                task.stream_id,
                task.frame_seq,
                task.marker_checked,
                std::nullopt,
                &last_err);
            if (!encoder_notified && !recorder_->encode_info().codec.empty()) {
                encoder_notified = true;
                emit encode_info_changed(QString::fromStdString(recorder_->encode_info().display_text()));
            }
        }
    }

    uv::core::SessionSummary summary;
    std::vector<uv::core::FrameRecord> records;
    if (recorder_) {
        std::optional<std::pair<int, int>> res;
        if (last_w > 0 && last_h > 0) {
            res = std::make_pair(last_w, last_h);
        }
        summary = recorder_->stop(recording_device_label_, res, "completed", recording_source_kind_, &last_err);
        records = recorder_->records();
        recorder_.reset();
    }

    recording_active_.store(false);
    recording_stopping_.store(false);
    emit recording_finished(summary, records, recording_source_fps_);
}

}  // namespace uv::media
