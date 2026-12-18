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
constexpr size_t kRecorderQueueLimit = 64;

bool materialize_usb_video_frame(FramePacket& pkt) {
    if (!pkt.video_frame.isValid()) {
        return !pkt.pixels.empty();
    }
    QVideoFrame vf = std::move(pkt.video_frame);
    pkt.video_frame = QVideoFrame();

    const int w = vf.width();
    const int h = vf.height();
    if (w <= 0 || h <= 0) {
        return false;
    }
    pkt.width = w;
    pkt.height = h;

    const auto pf = vf.pixelFormat();
    if (vf.map(QVideoFrame::ReadOnly)) {
        if (pf == QVideoFrameFormat::Format_Y8) {
            pkt.format = uv::core::PixelFormat::Gray8;
            pkt.stride = vf.bytesPerLine(0);
            pkt.pixels.resize(static_cast<size_t>(pkt.stride) * static_cast<size_t>(h));
            std::memcpy(pkt.pixels.data(), vf.bits(0), pkt.pixels.size());
            vf.unmap();
            return true;
        }
        if (pf == QVideoFrameFormat::Format_RGBA8888 || pf == QVideoFrameFormat::Format_RGBX8888) {
            pkt.format = uv::core::PixelFormat::Rgba8;
            pkt.stride = vf.bytesPerLine(0);
            pkt.pixels.resize(static_cast<size_t>(pkt.stride) * static_cast<size_t>(h));
            std::memcpy(pkt.pixels.data(), vf.bits(0), pkt.pixels.size());
            vf.unmap();
            return true;
        }
        if (pf == QVideoFrameFormat::Format_BGRA8888 || pf == QVideoFrameFormat::Format_BGRX8888) {
            pkt.format = uv::core::PixelFormat::Bgra8;
            pkt.stride = vf.bytesPerLine(0);
            pkt.pixels.resize(static_cast<size_t>(pkt.stride) * static_cast<size_t>(h));
            std::memcpy(pkt.pixels.data(), vf.bits(0), pkt.pixels.size());
            vf.unmap();
            return true;
        }
#ifdef UV_HAS_OPENCV
        if (pf == QVideoFrameFormat::Format_NV12 && vf.planeCount() >= 2) {
            const int y_stride = vf.bytesPerLine(0);
            const int uv_stride = vf.bytesPerLine(1);
            const uint8_t* y_ptr = vf.bits(0);
            const uint8_t* uv_ptr = vf.bits(1);
            if (y_ptr && uv_ptr && y_stride >= w && uv_stride >= w) {
                pkt.format = uv::core::PixelFormat::Rgba8;
                pkt.stride = w * 4;
                pkt.pixels.resize(static_cast<size_t>(pkt.stride) * static_cast<size_t>(h));
                cv::Mat y_mat(h, w, CV_8UC1, const_cast<uint8_t*>(y_ptr), static_cast<size_t>(y_stride));
                cv::Mat uv_mat(h / 2, w / 2, CV_8UC2, const_cast<uint8_t*>(uv_ptr), static_cast<size_t>(uv_stride));
                cv::Mat rgba_mat(h, w, CV_8UC4, pkt.pixels.data(), static_cast<size_t>(pkt.stride));
                cv::cvtColorTwoPlane(y_mat, uv_mat, rgba_mat, cv::COLOR_YUV2RGBA_NV12);
                vf.unmap();
                return true;
            }
        }
        if (pf == QVideoFrameFormat::Format_NV21 && vf.planeCount() >= 2) {
            const int y_stride = vf.bytesPerLine(0);
            const int uv_stride = vf.bytesPerLine(1);
            const uint8_t* y_ptr = vf.bits(0);
            const uint8_t* uv_ptr = vf.bits(1);
            if (y_ptr && uv_ptr && y_stride >= w && uv_stride >= w) {
                pkt.format = uv::core::PixelFormat::Rgba8;
                pkt.stride = w * 4;
                pkt.pixels.resize(static_cast<size_t>(pkt.stride) * static_cast<size_t>(h));
                cv::Mat y_mat(h, w, CV_8UC1, const_cast<uint8_t*>(y_ptr), static_cast<size_t>(y_stride));
                cv::Mat uv_mat(h / 2, w / 2, CV_8UC2, const_cast<uint8_t*>(uv_ptr), static_cast<size_t>(uv_stride));
                cv::Mat rgba_mat(h, w, CV_8UC4, pkt.pixels.data(), static_cast<size_t>(pkt.stride));
                cv::cvtColorTwoPlane(y_mat, uv_mat, rgba_mat, cv::COLOR_YUV2RGBA_NV21);
                vf.unmap();
                return true;
            }
        }
        if (pf == QVideoFrameFormat::Format_YUYV && vf.bits(0) && vf.bytesPerLine(0) >= w * 2) {
            pkt.format = uv::core::PixelFormat::Rgba8;
            pkt.stride = w * 4;
            pkt.pixels.resize(static_cast<size_t>(pkt.stride) * static_cast<size_t>(h));
            cv::Mat yuyv_mat(h, w, CV_8UC2, const_cast<uint8_t*>(vf.bits(0)),
                             static_cast<size_t>(vf.bytesPerLine(0)));
            cv::Mat rgba_mat(h, w, CV_8UC4, pkt.pixels.data(), static_cast<size_t>(pkt.stride));
            cv::cvtColor(yuyv_mat, rgba_mat, cv::COLOR_YUV2RGBA_YUY2);
            vf.unmap();
            return true;
        }
        if (pf == QVideoFrameFormat::Format_UYVY && vf.bits(0) && vf.bytesPerLine(0) >= w * 2) {
            pkt.format = uv::core::PixelFormat::Rgba8;
            pkt.stride = w * 4;
            pkt.pixels.resize(static_cast<size_t>(pkt.stride) * static_cast<size_t>(h));
            cv::Mat uyvy_mat(h, w, CV_8UC2, const_cast<uint8_t*>(vf.bits(0)),
                             static_cast<size_t>(vf.bytesPerLine(0)));
            cv::Mat rgba_mat(h, w, CV_8UC4, pkt.pixels.data(), static_cast<size_t>(pkt.stride));
            cv::cvtColor(uyvy_mat, rgba_mat, cv::COLOR_YUV2RGBA_UYVY);
            vf.unmap();
            return true;
        }
#endif
        vf.unmap();
    }

    QImage img = vf.toImage();
    if (img.isNull()) {
        return false;
    }
    if (img.format() != QImage::Format_RGBA8888) {
        img = img.convertToFormat(QImage::Format_RGBA8888);
    }
    pkt.format = uv::core::PixelFormat::Rgba8;
    pkt.stride = static_cast<int>(img.bytesPerLine());
    pkt.pixels.resize(static_cast<size_t>(pkt.stride) * static_cast<size_t>(h));
    std::memcpy(pkt.pixels.data(), img.constBits(), pkt.pixels.size());
    return true;
}

void convert_to_rgba_or_r8(const FramePacket& pkt, PreviewFrame& out) {
    out.width = pkt.width;
    out.height = pkt.height;
    if (pkt.format == uv::core::PixelFormat::Gray8) {
        out.channels = 1;
        out.pixels.resize(static_cast<size_t>(pkt.width) * static_cast<size_t>(pkt.height));
        if (pkt.stride == pkt.width) {
            std::memcpy(out.pixels.data(), pkt.pixels.data(), out.pixels.size());
        } else {
            for (int y = 0; y < pkt.height; ++y) {
                std::memcpy(out.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width),
                            pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride),
                            static_cast<size_t>(pkt.width));
            }
        }
        return;
    }

    out.channels = 4;
    out.pixels.resize(static_cast<size_t>(pkt.width) * static_cast<size_t>(pkt.height) * 4ULL);
    if (pkt.format == uv::core::PixelFormat::Rgba8) {
        const size_t tight_row = static_cast<size_t>(pkt.width) * 4ULL;
        if (static_cast<size_t>(pkt.stride) == tight_row) {
            std::memcpy(out.pixels.data(), pkt.pixels.data(), out.pixels.size());
        } else {
            for (int y = 0; y < pkt.height; ++y) {
                std::memcpy(out.pixels.data() + static_cast<size_t>(y) * tight_row,
                            pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride),
                            tight_row);
            }
        }
    } else if (pkt.format == uv::core::PixelFormat::Bgra8) {
#ifdef UV_HAS_OPENCV
        cv::Mat src(pkt.height, pkt.width, CV_8UC4,
                    const_cast<uint8_t*>(pkt.pixels.data()), static_cast<size_t>(pkt.stride));
        cv::Mat dst(pkt.height, pkt.width, CV_8UC4, out.pixels.data());
        cv::cvtColor(src, dst, cv::COLOR_BGRA2RGBA);
#else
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
#endif
    } else if (pkt.format == uv::core::PixelFormat::Rgb8) {
#ifdef UV_HAS_OPENCV
        cv::Mat src(pkt.height, pkt.width, CV_8UC3,
                    const_cast<uint8_t*>(pkt.pixels.data()), static_cast<size_t>(pkt.stride));
        cv::Mat dst(pkt.height, pkt.width, CV_8UC4, out.pixels.data());
        cv::cvtColor(src, dst, cv::COLOR_RGB2RGBA);
#else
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
#endif
    } else {  // Bgr8
#ifdef UV_HAS_OPENCV
        cv::Mat src(pkt.height, pkt.width, CV_8UC3,
                    const_cast<uint8_t*>(pkt.pixels.data()), static_cast<size_t>(pkt.stride));
        cv::Mat dst(pkt.height, pkt.width, CV_8UC4, out.pixels.data());
        cv::cvtColor(src, dst, cv::COLOR_BGR2RGBA);
#else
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
#endif
    }
}

void build_rgb24_for_recording(const FramePacket& pkt,
                               const std::vector<uv::core::BoundingBox>& boxes,
                               std::vector<uint8_t>& rgb_out) {
    const size_t n_pixels = static_cast<size_t>(pkt.width) * static_cast<size_t>(pkt.height);
    rgb_out.resize(n_pixels * 3ULL);

    if (pkt.format == uv::core::PixelFormat::Rgb8) {
        const size_t tight_row = static_cast<size_t>(pkt.width) * 3ULL;
        if (static_cast<size_t>(pkt.stride) == tight_row) {
            std::memcpy(rgb_out.data(), pkt.pixels.data(), rgb_out.size());
        } else {
            for (int y = 0; y < pkt.height; ++y) {
                std::memcpy(rgb_out.data() + static_cast<size_t>(y) * tight_row,
                            pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride),
                            tight_row);
            }
        }
    } else if (pkt.format == uv::core::PixelFormat::Gray8) {
#ifdef UV_HAS_OPENCV
        cv::Mat src(pkt.height, pkt.width, CV_8UC1,
                    const_cast<uint8_t*>(pkt.pixels.data()), static_cast<size_t>(pkt.stride));
        cv::Mat dst(pkt.height, pkt.width, CV_8UC3, rgb_out.data());
        cv::cvtColor(src, dst, cv::COLOR_GRAY2RGB);
#else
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
#endif
    } else if (pkt.format == uv::core::PixelFormat::Rgba8) {
#ifdef UV_HAS_OPENCV
        cv::Mat src(pkt.height, pkt.width, CV_8UC4,
                    const_cast<uint8_t*>(pkt.pixels.data()), static_cast<size_t>(pkt.stride));
        cv::Mat dst(pkt.height, pkt.width, CV_8UC3, rgb_out.data());
        cv::cvtColor(src, dst, cv::COLOR_RGBA2RGB);
#else
        for (int y = 0; y < pkt.height; ++y) {
            const uint8_t* src = pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride);
            uint8_t* dst = rgb_out.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width) * 3ULL;
            for (int x = 0; x < pkt.width; ++x) {
                dst[x * 3 + 0] = src[x * 4 + 0];
                dst[x * 3 + 1] = src[x * 4 + 1];
                dst[x * 3 + 2] = src[x * 4 + 2];
            }
        }
#endif
    } else if (pkt.format == uv::core::PixelFormat::Bgra8) {
#ifdef UV_HAS_OPENCV
        cv::Mat src(pkt.height, pkt.width, CV_8UC4,
                    const_cast<uint8_t*>(pkt.pixels.data()), static_cast<size_t>(pkt.stride));
        cv::Mat dst(pkt.height, pkt.width, CV_8UC3, rgb_out.data());
        cv::cvtColor(src, dst, cv::COLOR_BGRA2RGB);
#else
        for (int y = 0; y < pkt.height; ++y) {
            const uint8_t* src = pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride);
            uint8_t* dst = rgb_out.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width) * 3ULL;
            for (int x = 0; x < pkt.width; ++x) {
                dst[x * 3 + 0] = src[x * 4 + 2];
                dst[x * 3 + 1] = src[x * 4 + 1];
                dst[x * 3 + 2] = src[x * 4 + 0];
            }
        }
#endif
    } else {  // Bgr8
#ifdef UV_HAS_OPENCV
        cv::Mat src(pkt.height, pkt.width, CV_8UC3,
                    const_cast<uint8_t*>(pkt.pixels.data()), static_cast<size_t>(pkt.stride));
        cv::Mat dst(pkt.height, pkt.width, CV_8UC3, rgb_out.data());
        cv::cvtColor(src, dst, cv::COLOR_BGR2RGB);
#else
        for (int y = 0; y < pkt.height; ++y) {
            const uint8_t* src = pkt.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.stride);
            uint8_t* dst = rgb_out.data() + static_cast<size_t>(y) * static_cast<size_t>(pkt.width) * 3ULL;
            for (int x = 0; x < pkt.width; ++x) {
                dst[x * 3 + 0] = src[x * 3 + 2];
                dst[x * 3 + 1] = src[x * 3 + 1];
                dst[x * 3 + 2] = src[x * 3 + 0];
            }
        }
#endif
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
        recording_overflow_snapshot_.reset();
        recording_failure_reason_.clear();
    }
    recording_dropped_.store(0);
    recording_max_queue_depth_.store(0);
    recording_overflowed_.store(false);
    recording_record_video_.store(options.record_video);
    recording_started_at_ = std::chrono::steady_clock::now();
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
    const int w = frame.width();
    const int h = frame.height();
    if (w <= 0 || h <= 0) {
        return;
    }
    cur_width_.store(w);
    cur_height_.store(h);

    FramePacket pkt;
    pkt.video_frame = frame;
    pkt.width = w;
    pkt.height = h;
    pkt.source_fps = cur_fps_.load();
    pkt.frame_seq = ++capture_seq_;
    pkt.captured_at = std::chrono::steady_clock::now();

    enqueue_capture_frame(std::move(pkt));
}

void CapturePipeline::enqueue_capture_frame(FramePacket&& packet) {
    if (packet.captured_at == std::chrono::steady_clock::time_point{}) {
        packet.captured_at = std::chrono::steady_clock::now();
    }

    const size_t limit = recording_active_.load() ? kRecordingCaptureQueueLimit : kPreviewQueueLimit;
    {
        std::lock_guard<std::mutex> lock(capture_mtx_);
        while (capture_queue_.size() >= limit) {
            if (recording_active_.load() && !recording_stopping_.load()) {
                recording_dropped_.fetch_add(1, std::memory_order_relaxed);
            }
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

        if (!materialize_usb_video_frame(pkt)) {
            continue;
        }

        {
            std::shared_ptr<uv::calibration::FrameCapture> tap;
            {
                std::lock_guard<std::mutex> lock(tap_mtx_);
                tap = raw_frame_tap_;
            }
            if (tap && tap->is_running()) {
                const int channels = (pkt.format == uv::core::PixelFormat::Gray8)
                    ? 1
                    : (pkt.format == uv::core::PixelFormat::Rgba8 ? 4 : 3);
                tap->submit_frame(pkt.pixels.data(),
                                  pkt.width,
                                  pkt.height,
                                  channels,
                                  pkt.stride,
                                  pkt.frame_seq,
                                  pkt.captured_at);
            }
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
            const double frame_elapsed = std::max(
                0.0,
                std::chrono::duration<double>(pkt.captured_at - recording_started_at_).count());

            RecordTask task;
            task.width = pkt.width;
            task.height = pkt.height;
            task.spot_count = det.spot_count;
            task.boxes = det.bounding_boxes;
            task.spot_coords = det.spot_coordinates();
            if (det.device_marker.has_value()) {
                task.stream_id = det.device_marker->stream_id;
                task.frame_seq = det.device_marker->frame_seq;
            }
            task.marker_checked = det.device_marker_checked;
            task.elapsed_seconds = frame_elapsed;
            if (recording_record_video_.load(std::memory_order_relaxed)) {
                task.stride = pkt.width * 3;
                task.channels = 3;
                build_rgb24_for_recording(pkt, det.bounding_boxes, task.rgb_pixels);
            } else {
                task.stride = 0;
                task.channels = 0;
            }

            bool overflow_triggered = false;
            QString overflow_message;
            {
                std::lock_guard<std::mutex> lock(rec_mtx_);
                if (!recording_stopping_.load()) {
                    if (rec_queue_.size() < kRecorderQueueLimit) {
                        rec_queue_.push_back(std::move(task));
                        const int depth = static_cast<int>(rec_queue_.size());
                        int prev_max = recording_max_queue_depth_.load(std::memory_order_relaxed);
                        while (depth > prev_max &&
                               !recording_max_queue_depth_.compare_exchange_weak(
                                   prev_max, depth, std::memory_order_relaxed)) {
                        }
                    } else {
                        recording_dropped_.fetch_add(1, std::memory_order_relaxed);
                        if (!recording_overflowed_.exchange(true)) {
                            RecordingOverflowSnapshot snap;
                            snap.queue_depth = static_cast<int>(rec_queue_.size());
                            snap.queue_capacity = static_cast<int>(kRecorderQueueLimit);
                            snap.saved_frames = recorder_ ? recorder_->frames_recorded_count() : 0;
                            snap.rejected_frame_seq = pkt.frame_seq;
                            snap.elapsed_seconds = frame_elapsed;
                            snap.active_stage = recorder_ ? recorder_->active_stage() : "unknown";
                            recording_overflow_snapshot_ = snap;
                            recording_failure_reason_ =
                                "录像写入队列已满（" + std::to_string(kRecorderQueueLimit) +
                                " 帧，卡顿阶段：" + snap.active_stage +
                                "），已停止新帧入队并排空保存队列中已接收的帧。";
                            overflow_message = QString::fromStdString(recording_failure_reason_);
                            recording_stopping_.store(true);
                            overflow_triggered = true;
                        }
                    }
                }
            }
            rec_cv_.notify_one();
            if (overflow_triggered) {
                emit error_occurred(overflow_message);
            }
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
                task.rgb_pixels.empty() ? nullptr : task.rgb_pixels.data(),
                task.width,
                task.height,
                task.stride,
                task.channels,
                task.spot_coords,
                task.stream_id,
                task.frame_seq,
                task.marker_checked,
                task.elapsed_seconds,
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
        std::optional<RecordingOverflowSnapshot> overflow_snap;
        std::string failure_reason;
        {
            std::lock_guard<std::mutex> lock(rec_mtx_);
            overflow_snap = recording_overflow_snapshot_;
            failure_reason = recording_failure_reason_;
        }
        const int64_t dropped = recording_dropped_.load(std::memory_order_relaxed);
        const int max_depth = recording_max_queue_depth_.load(std::memory_order_relaxed);
        recorder_->set_queue_diagnostics(
            max_depth, static_cast<int>(kRecorderQueueLimit), dropped, overflow_snap);

        const std::string status = recording_overflowed_.load() ? "failed" : "completed";
        summary = recorder_->stop(
            recording_device_label_, res, status, recording_source_kind_, &last_err, failure_reason);
        records = recorder_->records();
        recorder_.reset();
    }

    recording_active_.store(false);
    recording_stopping_.store(false);
    emit recording_finished(summary, records, recording_source_fps_);
}

}  // namespace uv::media
