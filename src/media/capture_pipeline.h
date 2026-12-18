#pragma once

#include "calibration/frame_capture.h"
#include "core/models.h"
#include "core/spot_detector.h"
#include "media/ffmpeg_decoder.h"
#include "media/session_recorder.h"

#include <QCamera>
#include <QCameraDevice>
#include <QMediaCaptureSession>
#include <QObject>
#include <QSize>
#include <QString>
#include <QVideoFrame>
#include <QVideoSink>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <memory>
#include <mutex>
#include <optional>
#include <thread>
#include <vector>

namespace uv::media {

enum class SourceKind {
    UsbCamera,
    RtspStream,
    SyntheticTest,
};

struct FramePacket {
    std::vector<uint8_t> pixels;
    QVideoFrame video_frame;       // Deferred USB decode/conversion off the GUI thread when valid
    int width = 0;
    int height = 0;
    int stride = 0;
    uv::core::PixelFormat format = uv::core::PixelFormat::Rgb8;
    double source_fps = 30.0;
    int64_t frame_seq = 0;
    std::chrono::steady_clock::time_point captured_at{};
};

struct PreviewFrame {
    std::vector<uint8_t> pixels;  // R8 or RGBA8 ready for RhiVideoWidget
    int width = 0;
    int height = 0;
    int channels = 1;             // 1 = R8, 4 = RGBA8
    int spot_count = 0;
    std::vector<uv::core::BoundingBox> boxes;
    double live_fps = 0.0;
    std::optional<uv::core::FrameMarker> marker;
};

/**
 * 3-stage bounded-queue capture, detection, preview, and background recording pipeline.
 *
 * Stage 1 (Capture):
 *   - USB: QtMultimedia QCamera + QVideoSink (strictly read-only for PU controls)
 *   - RTSP: Dedicated thread running in-process FfmpegDecoder (D3D11VA/QSV/VideoToolbox)
 *   - Synthetic: 60fps 1080p noise generator for N100 UI/pipeline verification without hardware
 * Stage 2 (Analysis thread):
 *   - Bounded latest-frame queue (capacity 2 during preview, capacity 16 during recording)
 *   - Reusable SpotDetector buffers (zero steady-state heap allocation)
 *   - Emits throttled preview frame (~30-60 Hz) to RhiVideoWidget
 * Stage 3 (Background Recording thread):
 *   - Bounded queue (capacity 32) feeding SessionRecorder (CSV + spots_only JPEG + VideoEncoder)
 */
class CapturePipeline : public QObject {
    Q_OBJECT

public:
    explicit CapturePipeline(QObject* parent = nullptr);
    ~CapturePipeline() override;

    bool start_usb(const QCameraDevice& device,
                   const QSize& preferred_resolution = {},
                   QString* error_out = nullptr);

    bool start_rtsp(const QString& rtsp_url, QString* error_out = nullptr);

    bool start_synthetic(int width = 1920, int height = 1080, int fps = 60);

    void stop();

    bool is_running() const;
    SourceKind source_kind() const { return source_kind_; }
    QString active_device_label() const { return active_device_label_; }
    QSize current_resolution() const;
    double current_source_fps() const;

    void set_detection_settings(const uv::core::DetectionSettings& settings);
    void set_detection_enabled(bool enabled);

    bool start_recording(const SessionOptions& options, QString* error_out = nullptr);
    void stop_recording_async();
    bool is_recording() const;

    void set_raw_frame_tap(std::shared_ptr<uv::calibration::FrameCapture> capture);
    void clear_raw_frame_tap();

signals:
    void preview_ready(const std::shared_ptr<const uv::media::PreviewFrame>& frame);
    void decode_info_changed(const QString& text);
    void encode_info_changed(const QString& text);
    void recording_finished(const uv::core::SessionSummary& summary,
                            const std::vector<uv::core::FrameRecord>& records,
                            double source_fps);
    void error_occurred(const QString& message);

private slots:
    void on_usb_video_frame(const QVideoFrame& frame);

private:
    void start_analysis_thread();
    void stop_analysis_thread();
    void analysis_loop();
    void rtsp_loop(std::string url);
    void synthetic_loop(int width, int height, int fps);
    void recorder_loop();
    void enqueue_capture_frame(FramePacket&& packet);

    SourceKind source_kind_ = SourceKind::UsbCamera;
    QString active_device_label_;

    // QtMultimedia USB capture (lives on GUI thread)
    std::unique_ptr<QCamera> camera_;
    std::unique_ptr<QMediaCaptureSession> capture_session_;
    std::unique_ptr<QVideoSink> video_sink_;

    // RTSP / Synthetic capture thread
    std::atomic<bool> capture_running_{false};
    std::thread capture_thread_;
    std::unique_ptr<FfmpegDecoder> rtsp_decoder_;

    // Analysis thread & bounded queue
    std::atomic<bool> analysis_running_{false};
    std::thread analysis_thread_;
    std::mutex capture_mtx_;
    std::condition_variable capture_cv_;
    std::deque<FramePacket> capture_queue_;

    // Detection config
    std::mutex settings_mtx_;
    uv::core::DetectionSettings detection_settings_;
    std::atomic<bool> detection_enabled_{true};

    // Telemetry
    std::atomic<int> cur_width_{0};
    std::atomic<int> cur_height_{0};
    std::atomic<double> cur_fps_{30.0};
    std::atomic<int64_t> capture_seq_{0};

    // Recording thread & bounded queue
    struct RecordTask {
        std::vector<uint8_t> rgb_pixels;
        int width = 0;
        int height = 0;
        int stride = 0;
        int channels = 3;
        int spot_count = 0;
        std::vector<uv::core::BoundingBox> boxes;
        std::vector<std::pair<double, double>> spot_coords;
        std::optional<uint64_t> stream_id;
        std::optional<uint32_t> frame_seq;
        bool marker_checked = false;
        double elapsed_seconds = 0.0;
    };

    std::atomic<bool> recording_active_{false};
    std::atomic<bool> recording_stopping_{false};
    std::atomic<bool> recording_record_video_{false};
    std::atomic<bool> recording_overflowed_{false};
    std::atomic<int64_t> recording_dropped_{0};
    std::atomic<int> recording_max_queue_depth_{0};
    std::chrono::steady_clock::time_point recording_started_at_{};
    std::mutex rec_mtx_;
    std::condition_variable rec_cv_;
    std::deque<RecordTask> rec_queue_;
    std::optional<RecordingOverflowSnapshot> recording_overflow_snapshot_;
    std::string recording_failure_reason_;
    std::unique_ptr<SessionRecorder> recorder_;
    std::thread recorder_thread_;
    double recording_source_fps_ = 30.0;
    std::string recording_device_label_;
    std::string recording_source_kind_;

    // Optional lossless BMP FrameCapture tap (attached during M2 capture)
    std::mutex tap_mtx_;
    std::shared_ptr<uv::calibration::FrameCapture> raw_frame_tap_;
};

}  // namespace uv::media

Q_DECLARE_METATYPE(std::shared_ptr<const uv::media::PreviewFrame>)
Q_DECLARE_METATYPE(uv::core::SessionSummary)
Q_DECLARE_METATYPE(std::vector<uv::core::FrameRecord>)
