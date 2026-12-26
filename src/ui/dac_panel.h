#pragma once

#include "calibration/adb_deploy.h"
#include "core/dac_calibration.h"
#include "dac/dac_auto_calibrator.h"
#include "dac/dac_preview.h"
#include "dac/dac_session.h"

#include <QCameraDevice>
#include <QList>
#include <QSize>
#include <QThread>
#include <QTimer>
#include <QWidget>

#include <atomic>
#include <filesystem>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <vector>

class QCheckBox;
class QComboBox;
class QCustomPlot;
class QDoubleSpinBox;
class QFrame;
class QLabel;
class QProgressBar;
class QPushButton;
class QSlider;
class QSpinBox;
class QTableWidget;

namespace uv::ui {

class RhiVideoWidget;

/**
 * DAC brightness calibration workspace (Tab 2: "DAC 曲线标定").
 * Supports:
 * - Dual-camera real-time reference mode AND single-camera unified target brightness curve mode
 * - Whole-frame mean/stddev/clipping metering
 * - Automated sweep -> PAVA isotonic regression -> monotone inversion -> closed-loop refinement
 * - Per-node single-point auto-approach + manual fine-tuning & review
 * - Dual curve visualization (Transfer curve y(x) vs Brightness consistency L_ref(x) / L_tgt(x))
 * - 4096-entry LUT ZIP export + one-click ADB deployment (/userdata/dac_curve.bin) + reload + NORMAL-mode verification
 */
class DacPanel : public QWidget {
    Q_OBJECT

public:
    explicit DacPanel(const std::filesystem::path& output_root, QWidget* parent = nullptr);
    ~DacPanel() override;

    void set_output_root(const std::filesystem::path& root);
    void set_cameras(const QList<QCameraDevice>& cameras);
    void set_selected_target(const QCameraDevice& target_camera,
                             const std::string& native_serial = {});
    void ensure_scanned();

    bool is_connected() const { return !previews_.empty(); }
    bool is_active() const { return session_ && session_->is_active(); }
    bool is_busy() const { return job_ != nullptr; }
    uv::core::DacReferenceMode reference_mode() const { return ref_mode_; }

    /**
     * Open DAC preview & control connections:
     * - DualCamera mode: target (from top bar) + reference (from this tab)
     * - TargetCurve mode: target only
     * Throws std::runtime_error / std::invalid_argument on validation or hardware failure.
     */
    void open_target(const QCameraDevice& target_camera, const QSize& target_resolution = {});
    bool close_connection();
    bool confirm_close(QWidget* parent = nullptr);

signals:
    void state_changed();
    void status_message(const QString& message, int timeout_ms = 4000);

private slots:
    void on_reference_mode_changed();
    void on_reference_camera_changed();
    void on_reference_resolution_changed();
    void on_configure_target_curve();
    void on_save_curve_from_points();
    void on_load_target_curve();
    void on_scan_devices();
    void on_begin_calibration();
    void on_recover_modes();
    void on_cancel_calibration();
    void on_finish_calibration();
    void on_auto_calibrate();
    void on_cancel_auto_task();
    void on_refine_current_node();
    void on_select_point();
    void on_choose_row(int row);
    void on_adjust_target();
    void on_record_point();
    void on_next_node();
    void on_clear_points();
    void on_export_lut();
    void on_plot_mode_changed();
    void on_refresh_adb_devices();
    void on_deploy_adb();
    void on_reload_camera();
    void on_copy_recovery_command();
    void on_run_verification();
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
        AutoCalibrate,
        RefineNode,
        AdbDevices,
        AdbDeploy,
        AdbCheckReload,
        AdbReload,
        VerifyNormal,
    };

    enum class ReloadStage {
        None,
        Checking,
        Ready,
        Restarting,
        Done,
        Unavailable,
    };

    void run_job(JobKind kind, std::function<void()> action, bool cancellable = false);
    void close_streams();
    void connection_lost(const QString& text);
    void check_hotplug_disconnect(const QList<QCameraDevice>& cameras);
    void refresh_reference_resolutions();
    void update_resolution_displays();
    void update_target_curve_summary();
    void render_project();
    void render_curve_plot();
    void sync_table_selection(int row);
    void sync_current_node_ui(uint16_t x);
    void set_target_range(std::optional<uint16_t> limit);
    void update_controls();
    bool fresh_samples() const;
    bool can_record() const;
    bool can_auto_calibrate() const;
    void show_restore_result(const std::vector<std::string>& errors);
    void show_verification_dialog(const uv::dac::VerificationReport& report);
    uv::dac::LightAdjustAction prompt_light_intensity_adjustment(const uv::dac::LightAdjustRequest& req);
    struct PendingOpenRequest {
        QCameraDevice target_camera;
        QSize target_resolution;
    };
    void open_target_from_catalog(const QCameraDevice& target_camera, const QSize& target_resolution);
    std::optional<uv::dac::DacDeviceEndpoint> match_endpoint(const QCameraDevice& cam) const;
    std::optional<uv::calibration::AdbDevice> selected_adb_device() const;
    QString effective_target_name() const;
    std::string effective_target_serial() const;
    std::string effective_excluded_adb_serial() const;
    void update_adb_target_display();
    void refresh_adb_devices(bool silent);
    void reset_adb_deploy_state();
    uv::dac::AutoCalibrationOptions current_auto_options() const;
    int target_preview_index() const { return is_dual_mode() ? 1 : 0; }
    bool is_dual_mode() const { return ref_mode_ == uv::core::DacReferenceMode::DualCamera; }

    std::filesystem::path output_root_;
    QList<QCameraDevice> cameras_;
    std::vector<uv::dac::DacDeviceEndpoint> catalog_;
    std::optional<PendingOpenRequest> pending_open_;
    std::map<std::string, QSize> ref_res_selections_;

    // Reference mode & target brightness curve
    uv::core::DacReferenceMode ref_mode_ = uv::core::DacReferenceMode::DualCamera;
    uv::core::TargetBrightnessCurve target_curve_ = uv::core::TargetBrightnessCurve::make_linear(15.0, 230.0);

    // Active preview & hardware state:
    // DualCamera mode: previews_[0] = reference, previews_[1] = target
    // TargetCurve mode: previews_[0] = target
    QCameraDevice selected_target_camera_;
    QString selected_target_name_;
    std::string selected_target_serial_;
    std::vector<std::unique_ptr<uv::dac::DacCameraPreview>> previews_;
    std::shared_ptr<uv::dac::SetpointDevice> target_conn_;
    std::shared_ptr<uv::dac::SetpointDevice> reference_conn_;
    std::string target_identity_;
    QString target_name_;
    std::string target_serial_;
    std::string reference_identity_;
    std::string reference_serial_;
    std::map<int, uv::dac::BrightnessSample> samples_;
    std::map<int, QSize> actual_resolutions_;
    double opened_at_sec_ = 0.0;
    bool fault_ = false;
    std::atomic<bool> fault_flag_{false};

    // Calibration data, session & verification summary
    std::map<uint16_t, uv::core::DacManualPoint> points_;
    std::unique_ptr<uv::dac::ManualDacSession> session_;
    std::optional<uv::dac::VerificationReport> last_verification_;

    // ADB deploy state
    uv::calibration::AdbClient adb_;
    std::optional<uv::calibration::AdbDevice> matched_adb_device_;
    bool adb_scanned_ = false;
    bool adb_refresh_silent_ = false;
    size_t last_adb_online_count_ = 0;
    std::optional<uv::calibration::AdbDevice> deployed_adb_device_;
    std::optional<uv::calibration::DeployReceipt> deploy_receipt_;
    ReloadStage reload_stage_ = ReloadStage::None;

    // Serialized control job thread
    QThread* job_ = nullptr;
    JobKind job_kind_ = JobKind::None;
    bool job_cancellable_ = false;
    std::atomic<bool> cancel_flag_{false};
    QString job_error_;
    std::unique_ptr<uv::dac::ManualDacSession> job_new_session_;
    std::vector<uv::dac::DacDeviceEndpoint> job_scan_result_;
    std::vector<std::string> job_restore_errors_;
    std::optional<uv::dac::AutoCalibrationReport> job_auto_report_;
    std::optional<uv::dac::SinglePointRefineResult> job_refine_result_;
    std::vector<uv::calibration::AdbDevice> job_adb_devices_;
    std::optional<uv::calibration::DeployReceipt> job_deploy_receipt_;
    std::optional<uv::dac::VerificationReport> job_verify_report_;

    QTimer poll_timer_;

    // Top compact configuration bar
    QComboBox* ref_mode_combo_ = nullptr;

    QWidget* dual_ref_container_ = nullptr;
    QComboBox* reference_combo_ = nullptr;
    QComboBox* reference_res_combo_ = nullptr;

    QWidget* target_curve_container_ = nullptr;
    QLabel* target_curve_label_ = nullptr;
    QPushButton* config_curve_button_ = nullptr;
    QPushButton* load_curve_button_ = nullptr;
    QPushButton* save_curve_button_ = nullptr;

    // Preview widgets
    QWidget* ref_preview_container_ = nullptr;
    RhiVideoWidget* preview_widgets_[2] = {nullptr, nullptr};
    QLabel* preview_res_labels_[2] = {nullptr, nullptr};
    QLabel* brightness_label_ = nullptr;

    // Calibration control widgets
    QPushButton* begin_button_ = nullptr;
    QPushButton* auto_calib_button_ = nullptr;
    QPushButton* cancel_auto_button_ = nullptr;
    QPushButton* cancel_button_ = nullptr;
    QPushButton* recover_mode_button_ = nullptr;

    QComboBox* sweep_density_combo_ = nullptr;
    QSpinBox* steady_frames_spin_ = nullptr;
    QDoubleSpinBox* tolerance_spin_ = nullptr;
    QCheckBox* refine_check_ = nullptr;
    QProgressBar* auto_progress_bar_ = nullptr;

    QComboBox* point_combo_ = nullptr;
    QLabel* target_range_label_ = nullptr;
    QSpinBox* target_spin_ = nullptr;
    QSlider* target_slider_ = nullptr;
    QPushButton* apply_button_ = nullptr;
    QPushButton* refine_node_button_ = nullptr;
    QSpinBox* settle_spin_ = nullptr;
    QPushButton* record_button_ = nullptr;
    QPushButton* next_node_button_ = nullptr;
    QPushButton* finish_button_ = nullptr;

    // Table + plot widgets
    QTableWidget* table_ = nullptr;
    QComboBox* plot_mode_combo_ = nullptr;
    QCustomPlot* plot_ = nullptr;

    // Export / ADB deploy / verification widgets
    QPushButton* clear_button_ = nullptr;
    QPushButton* export_button_ = nullptr;
    QLabel* adb_target_label_ = nullptr;
    QPushButton* adb_refresh_button_ = nullptr;
    QPushButton* adb_deploy_button_ = nullptr;
    QPushButton* adb_reload_button_ = nullptr;
    QPushButton* verify_button_ = nullptr;
    QPushButton* copy_recovery_button_ = nullptr;

    QLabel* status_label_ = nullptr;
};

}  // namespace uv::ui
