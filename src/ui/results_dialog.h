#pragma once

#include "core/models.h"

#include <QDialog>
#include <QString>

#include <filesystem>
#include <optional>
#include <vector>

class QComboBox;
class QLabel;
class QPushButton;
class QCustomPlot;
class QCPGraph;
class QCPItemLine;
class QCPItemTracer;
class QCPItemText;

namespace uv::ui {

/**
 * Interactive recording results dialog powered by QCustomPlot.
 *
 * Mirrors Python ResultsDialog:
 * - 8 metric cards (total frames, active rate, total spots, spots/s, spots/min,
 *   nonzero median, nonzero P95, spike frames/rate)
 * - Interactive pan/zoom QCustomPlot line chart with per-screen paging
 *   (50 / 100 / 250 / 500 / 1000 / All) and min-max decimation for large series
 * - Spike threshold reference line
 * - Hover readout showing frame_index, spot_count, elapsed_seconds
 * - Double-click any point to open the corresponding frame image (from frames/
 *   JPEG or extracted on-demand from recording.mp4 via FfmpegDecoder)
 */
class ResultsDialog : public QDialog {
    Q_OBJECT

public:
    ResultsDialog(std::vector<uv::core::FrameRecord> records,
                  std::filesystem::path output_directory,
                  std::optional<double> duration_seconds = std::nullopt,
                  std::optional<double> source_fps = std::nullopt,
                  QWidget* parent = nullptr);

private slots:
    void on_window_size_changed();
    void on_previous_window();
    void on_next_window();
    void on_window_jump_changed(int index);
    void on_reset_zoom();
    void on_export_png();
    void on_open_folder();
    void on_plot_mouse_move(QMouseEvent* event);
    void on_plot_double_click(QMouseEvent* event);

private:
    void build_ui();
    void render_chart();
    void update_navigation();
    int window_size() const;
    int window_count() const;
    const uv::core::FrameRecord* find_nearest_visible_record(double x_key) const;
    void open_frame_preview(size_t record_index);
    QImage load_record_image(const uv::core::FrameRecord& record, QString* source_note_out) const;

    std::vector<uv::core::FrameRecord> records_;
    std::filesystem::path output_directory_;
    std::optional<std::filesystem::path> video_path_;
    std::optional<double> duration_seconds_;
    std::optional<double> source_fps_;

    int window_index_ = 0;
    size_t visible_start_ = 0;
    size_t visible_end_ = 0;
    int spike_threshold_ = 5;

    QCustomPlot* plot_ = nullptr;
    QCPGraph* line_graph_ = nullptr;
    QCPItemLine* spike_line_ = nullptr;
    QCPItemTracer* hover_tracer_ = nullptr;

    QComboBox* window_size_combo_ = nullptr;
    QComboBox* window_jump_combo_ = nullptr;
    QPushButton* prev_btn_ = nullptr;
    QPushButton* next_btn_ = nullptr;
    QLabel* range_label_ = nullptr;
    QLabel* hover_label_ = nullptr;
};

}  // namespace uv::ui
