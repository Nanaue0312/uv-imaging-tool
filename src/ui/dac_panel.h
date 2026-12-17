#pragma once

#include "core/dac_calibration.h"
#include "dac/dac_preview.h"
#include "dac/dac_session.h"

#include <QCameraDevice>
#include <QList>
#include <QSize>
#include <QThread>
#include <QTimer>
#include <QWidget>

#include <filesystem>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <vector>

class QComboBox;
class QCustomPlot;
class QLabel;
class QPushButton;
class QSlider;
class QSpinBox;
class QTableWidget;

namespace uv::ui {

class RhiVideoWidget;

/**
 * Manual DAC brightness calibration workspace (Tab 2: "DAC 曲线标定").
 * Mirrors Python `noise_detect.ui.dac_panel.DacPanel`:
 * - Dual-camera QRhi preview (Reference + Target) with whole-frame mean gray readout
 * - Read-only `dac-mode-v1` XU + Saturation discovery
 * - Off-UI-thread serialized device control (`QThread` job)
 * - 17-point manual brightness calibration table + QCustomPlot transfer curve
 * - 4096-entry LUT ZIP (`dac-lut.zip`) export (no removed project.json flow)
 */
class DacPanel : public QWidget {
    Q_OBJECT

public:
    explicit DacPanel(const std::filesystem::path& output_root, QWidget* parent = nullptr);
    ~DacPanel() override;

    void set_output_root(const std::filesystem::path& root);
    void set_cameras(const QList<QCameraDevice>& cameras);

    bool is_connected() const { return !previews_.empty(); }
    bool is_active() const { return session_ && session_->is_active(); }
    bool is_busy() const { return job_ != nullptr; }

    /**
     * Open dual-camera preview & DAC control connections (target from top bar + reference from this tab).
     * Throws std::runtime_error / std::invalid_argument on validation or hardware failure.
     */
    void open_target(const QCameraDevice& target_camera, const QSize& target_resolution = {});
    bool close_connection();
    bool confirm_close(QWidget* parent = nullptr);

signals:
    void state_changed();
    void status_message(const QString& message, int timeout_ms = 4000);

private slots:
    void on_reference_camera_changed();
    void on_reference_resolution_changed();
    void on_scan_devices();
    void on_begin_calibration();
    void on_recover_modes();
    void on_cancel_calibration();
    void on_finish_calibration();
    void on_select_point();
    void on_choose_row(int row);
    void on_adjust_target();
    void on_record_point();
    void on_clear_points();
    void on_export_lut();
    void on_poll_previews();
    void on_job_finished();

private:
    enum class JobKind {
        None,
        Scan,
        Begin,
        Select,
        Adjust,
        Record,
        Stop,
        RecoverModes,
    };

    void run_job(JobKind kind, std::function<void()> action);
    void close_streams();
    void connection_lost(const QString& text);
    void check_hotplug_disconnect(const QList<QCameraDevice>& cameras);
    void refresh_reference_resolutions();
    void update_resolution_displays();
    void render_project();
    void render_curve_plot();
    void update_controls();
    bool fresh_samples() const;
    bool can_record() const;
    void show_restore_result(const std::vector<std::string>& errors);
    std::optional<uv::dac::DacDeviceEndpoint> match_endpoint(const QCameraDevice& cam) const;

    std::filesystem::path output_root_;
    QList<QCameraDevice> cameras_;
    std::vector<uv::dac::DacDeviceEndpoint> catalog_;
    std::map<std::string, QSize> ref_res_selections_;

    // Active dual-camera state (index 0 = reference, index 1 = target)
    std::vector<std::unique_ptr<uv::dac::DacCameraPreview>> previews_;
    std::shared_ptr<uv::dac::SetpointDevice> target_conn_;
    std::shared_ptr<uv::dac::SetpointDevice> reference_conn_;
    std::string target_identity_;
    std::string reference_identity_;
    std::map<int, uv::dac::BrightnessSample> samples_;
    std::map<int, QSize> actual_resolutions_;
    double opened_at_sec_ = 0.0;
    bool fault_ = false;

    // Calibration data & session
    std::map<uint16_t, uv::core::DacManualPoint> points_;
    std::unique_ptr<uv::dac::ManualDacSession> session_;

    // Serialized control job thread
    QThread* job_ = nullptr;
    JobKind job_kind_ = JobKind::None;
    QString job_error_;
    std::vector<uv::dac::DacDeviceEndpoint> job_scan_result_;
    std::vector<std::string> job_restore_errors_;

    QTimer poll_timer_;

    // UI widgets
    QComboBox* reference_combo_ = nullptr;
    QComboBox* reference_res_combo_ = nullptr;
    QLabel* reference_res_status_ = nullptr;
    QPushButton* scan_button_ = nullptr;
    QPushButton* clear_button_ = nullptr;
    QPushButton* export_button_ = nullptr;
    QLabel* output_dir_label_ = nullptr;

    RhiVideoWidget* preview_widgets_[2] = {nullptr, nullptr};
    QLabel* preview_res_labels_[2] = {nullptr, nullptr};
    QLabel* brightness_label_ = nullptr;

    QPushButton* begin_button_ = nullptr;
    QPushButton* cancel_button_ = nullptr;
    QPushButton* recover_mode_button_ = nullptr;
    QComboBox* point_combo_ = nullptr;
    QSpinBox* target_spin_ = nullptr;
    QSlider* target_slider_ = nullptr;
    QPushButton* apply_button_ = nullptr;
    QSpinBox* settle_spin_ = nullptr;
    QPushButton* record_button_ = nullptr;
    QPushButton* finish_button_ = nullptr;

    QTableWidget* table_ = nullptr;
    QCustomPlot* plot_ = nullptr;
    QLabel* status_label_ = nullptr;
};

}  // namespace uv::ui
