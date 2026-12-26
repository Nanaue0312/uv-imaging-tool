#pragma once

#include "dac/dac_session.h"

#include <QCamera>
#include <QCameraDevice>
#include <QMediaCaptureSession>
#include <QObject>
#include <QSize>
#include <QString>
#include <QVideoFrame>
#include <QVideoSink>

#include <cstdint>
#include <memory>
#include <mutex>
#include <optional>
#include <utility>
#include <vector>

namespace uv::dac {

struct DacPreviewFrame {
    std::vector<uint8_t> pixels;  // Gray8 or RGBA8
    int width = 0;
    int height = 0;
    int channels = 4;             // 1 or 4
    BrightnessSample sample;
};

/**
 * Lightweight single-camera QtMultimedia preview with latest-frame slot and exact capture-time
 * monotonic timestamping + whole-frame mean/stddev/clipping gray calculation.
 */
class DacCameraPreview : public QObject {
    Q_OBJECT

public:
    explicit DacCameraPreview(const QCameraDevice& device,
                              const QSize& requested_resolution = {},
                              QObject* parent = nullptr);
    ~DacCameraPreview() override;

    void start();
    void close();

    QString device_id() const { return device_id_; }
    QSize requested_resolution() const { return requested_resolution_; }
    QSize selected_resolution() const { return selected_resolution_; }
    bool resolution_matched() const { return resolution_matched_; }
    QSize actual_resolution() const;

    std::optional<DacPreviewFrame> take_latest();
    /**
     * Thread-safe snapshot of the most recent BrightnessSample without consuming the display frame.
     * Safe to poll from off-UI calibration worker threads.
     */
    std::optional<BrightnessSample> peek_latest_sample() const;

signals:
    void failed(const QString& message);

private slots:
    void on_video_frame(const QVideoFrame& frame);

private:
    QString device_id_;
    QSize requested_resolution_;
    QSize selected_resolution_;
    bool resolution_matched_ = true;

    std::unique_ptr<QCamera> camera_;
    std::unique_ptr<QMediaCaptureSession> capture_;
    std::unique_ptr<QVideoSink> sink_;

    mutable std::mutex mtx_;
    bool closed_ = false;
    QSize actual_resolution_;
    std::optional<DacPreviewFrame> latest_;
    std::optional<BrightnessSample> latest_sample_;
    std::optional<std::pair<double, double>> last_spot_center_;
};

}  // namespace uv::dac
