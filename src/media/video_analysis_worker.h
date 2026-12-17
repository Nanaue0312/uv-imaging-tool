#pragma once

#include "core/models.h"
#include "core/spot_detector.h"
#include "media/ffmpeg_decoder.h"
#include "media/session_recorder.h"

#include <QObject>
#include <QString>

#include <atomic>
#include <filesystem>
#include <thread>
#include <vector>

namespace uv::media {

/**
 * Background worker for offline video file noise analysis.
 * Decodes local video files with in-process FfmpegDecoder, runs SpotDetector,
 * writes SessionRecorder outputs, and reports progress to the UI.
 */
class VideoAnalysisWorker : public QObject {
    Q_OBJECT

public:
    explicit VideoAnalysisWorker(QObject* parent = nullptr);
    ~VideoAnalysisWorker() override;

    bool start(const std::filesystem::path& video_path,
               const SessionOptions& session_options,
               QString* error_out = nullptr);

    void cancel();
    bool is_running() const { return running_.load(); }

signals:
    void progress_changed(int processed_frames, int total_frames, int current_spots);
    void finished(const uv::core::SessionSummary& summary,
                  const std::vector<uv::core::FrameRecord>& records,
                  double source_fps);
    void failed(const QString& message);

private:
    void run_loop(std::filesystem::path video_path, SessionOptions options);

    std::atomic<bool> running_{false};
    std::atomic<bool> cancel_requested_{false};
    std::thread worker_thread_;
};

}  // namespace uv::media
