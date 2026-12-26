#include "dac/dac_preview.h"

#include <QCameraFormat>
#include <QImage>

#include <algorithm>
#include <cmath>
#include <cstring>

namespace uv::dac {

DacCameraPreview::DacCameraPreview(const QCameraDevice& device,
                                   const QSize& requested_resolution,
                                   QObject* parent)
    : QObject(parent),
      device_id_(QString::fromUtf8(device.id())),
      requested_resolution_(requested_resolution) {
    camera_ = std::make_unique<QCamera>(device, this);

    const auto formats = device.videoFormats();
    std::optional<QCameraFormat> chosen;
    if (requested_resolution_.isValid() && !requested_resolution_.isEmpty()) {
        float best_fps = -1.0f;
        for (const auto& fmt : formats) {
            if (fmt.resolution() == requested_resolution_ && fmt.maxFrameRate() > best_fps) {
                best_fps = fmt.maxFrameRate();
                chosen = fmt;
            }
        }
        if (!chosen.has_value()) {
            resolution_matched_ = false;
        }
    }
    if (!chosen.has_value()) {
        // Default: width >= 640, smallest area, highest fps
        int best_area = INT_MAX;
        float best_fps = -1.0f;
        for (const auto& fmt : formats) {
            const QSize r = fmt.resolution();
            if (r.width() < 640) continue;
            const int area = r.width() * r.height();
            if (area < best_area || (area == best_area && fmt.maxFrameRate() > best_fps)) {
                best_area = area;
                best_fps = fmt.maxFrameRate();
                chosen = fmt;
            }
        }
    }
    if (chosen.has_value()) {
        camera_->setCameraFormat(*chosen);
        selected_resolution_ = chosen->resolution();
    }

    sink_ = std::make_unique<QVideoSink>(this);
    capture_ = std::make_unique<QMediaCaptureSession>(this);
    capture_->setCamera(camera_.get());
    capture_->setVideoSink(sink_.get());

    // DirectConnection captures the monotonic timestamp on the delivery thread immediately
    connect(sink_.get(), &QVideoSink::videoFrameChanged,
            this, &DacCameraPreview::on_video_frame, Qt::DirectConnection);
    connect(camera_.get(), &QCamera::errorOccurred,
            this, [this](QCamera::Error, const QString& text) { emit failed(text); });
}

DacCameraPreview::~DacCameraPreview() {
    close();
}

void DacCameraPreview::start() {
    if (camera_) {
        camera_->start();
    }
}

void DacCameraPreview::close() {
    {
        std::lock_guard<std::mutex> lock(mtx_);
        closed_ = true;
        latest_.reset();
        latest_sample_.reset();
        last_spot_center_.reset();
    }
    if (camera_) {
        camera_->stop();
    }
    if (capture_) {
        capture_->setCamera(nullptr);
        capture_->setVideoSink(nullptr);
    }
}

QSize DacCameraPreview::actual_resolution() const {
    std::lock_guard<std::mutex> lock(mtx_);
    return actual_resolution_;
}

void DacCameraPreview::on_video_frame(const QVideoFrame& frame) {
    const double captured_at = ManualDacSession::default_monotonic_seconds();
    if (!frame.isValid()) return;

    std::optional<std::pair<double, double>> fallback_center;
    {
        std::lock_guard<std::mutex> lock(mtx_);
        if (closed_) return;
        fallback_center = last_spot_center_;
    }

    QVideoFrame copy = frame;
    const auto pf = copy.pixelFormat();
    DacPreviewFrame out;
    out.sample.captured_at_sec = captured_at;

    if (pf == QVideoFrameFormat::Format_Y8 && copy.map(QVideoFrame::ReadOnly)) {
        const int w = copy.width();
        const int h = copy.height();
        const int stride = copy.bytesPerLine(0);
        const uint8_t* bits = copy.bits(0);
        out.width = w;
        out.height = h;
        out.channels = 1;
        out.pixels.resize(static_cast<size_t>(w) * static_cast<size_t>(h));
        for (int y = 0; y < h; ++y) {
            const uint8_t* row = bits + static_cast<size_t>(y) * static_cast<size_t>(stride);
            std::memcpy(out.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(w),
                        row, static_cast<size_t>(w));
        }
        analyze_point_source_frame(bits, w, h, stride, out.sample, {}, fallback_center);
        copy.unmap();
    } else {
        QImage img = frame.toImage();
        if (img.isNull()) return;
        const int w = img.width();
        const int h = img.height();
        QImage rgba = (img.format() == QImage::Format_RGBA8888)
            ? img
            : img.convertToFormat(QImage::Format_RGBA8888);
        QImage gray = (img.format() == QImage::Format_Grayscale8)
            ? img
            : img.convertToFormat(QImage::Format_Grayscale8);

        out.width = w;
        out.height = h;
        out.channels = 4;
        out.pixels.resize(static_cast<size_t>(w) * static_cast<size_t>(h) * 4u);
        for (int y = 0; y < h; ++y) {
            std::memcpy(out.pixels.data() + static_cast<size_t>(y) * static_cast<size_t>(w) * 4u,
                        rgba.constScanLine(y),
                        static_cast<size_t>(w) * 4u);
        }

        analyze_point_source_frame(
            gray.constBits(), w, h, static_cast<int>(gray.bytesPerLine()), out.sample, {}, fallback_center);
    }

    std::lock_guard<std::mutex> lock(mtx_);
    if (!closed_) {
        if (out.sample.has_point_source_metrics && out.sample.spot_count >= 1) {
            last_spot_center_ = {
                out.sample.roi_x + out.sample.roi_width * 0.5,
                out.sample.roi_y + out.sample.roi_height * 0.5,
            };
        }
        actual_resolution_ = QSize(out.width, out.height);
        latest_sample_ = out.sample;
        latest_ = std::move(out);
    }
}

std::optional<DacPreviewFrame> DacCameraPreview::take_latest() {
    std::lock_guard<std::mutex> lock(mtx_);
    if (!latest_.has_value()) return std::nullopt;
    auto pkt = std::move(*latest_);
    latest_.reset();
    return pkt;
}

std::optional<BrightnessSample> DacCameraPreview::peek_latest_sample() const {
    std::lock_guard<std::mutex> lock(mtx_);
    return latest_sample_;
}

}  // namespace uv::dac
