#include "dac/dac_preview.h"

#include <QCameraFormat>
#include <QImage>

#include <algorithm>
#include <cmath>
#include <cstring>

namespace uv::dac {

namespace {

void compute_gray_stats(const uint8_t* base,
                        int stride,
                        int width,
                        int height,
                        BrightnessSample& sample) {
    const size_t total = static_cast<size_t>(std::max(0, width)) *
                         static_cast<size_t>(std::max(0, height));
    if (total == 0) {
        sample.mean = 0.0;
        sample.stddev = 0.0;
        sample.clipped_low_ratio = 0.0;
        sample.clipped_high_ratio = 0.0;
        return;
    }

    uint64_t sum = 0;
    uint64_t sum_sq = 0;
    uint64_t clip_low = 0;
    uint64_t clip_high = 0;
    for (int y = 0; y < height; ++y) {
        const uint8_t* row = base + static_cast<size_t>(y) * static_cast<size_t>(stride);
        for (int x = 0; x < width; ++x) {
            const uint8_t v = row[x];
            sum += v;
            sum_sq += static_cast<uint64_t>(v) * static_cast<uint64_t>(v);
            if (v == 0) ++clip_low;
            if (v == 255) ++clip_high;
        }
    }
    const double n = static_cast<double>(total);
    const double mean = static_cast<double>(sum) / n;
    const double var = std::max(0.0, static_cast<double>(sum_sq) / n - mean * mean);
    sample.mean = mean;
    sample.stddev = std::sqrt(var);
    sample.clipped_low_ratio = static_cast<double>(clip_low) / n;
    sample.clipped_high_ratio = static_cast<double>(clip_high) / n;
}

}  // namespace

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

    {
        std::lock_guard<std::mutex> lock(mtx_);
        if (closed_) return;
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
        compute_gray_stats(bits, stride, w, h, out.sample);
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

        compute_gray_stats(gray.constBits(), static_cast<int>(gray.bytesPerLine()), w, h, out.sample);
    }

    std::lock_guard<std::mutex> lock(mtx_);
    if (!closed_) {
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
