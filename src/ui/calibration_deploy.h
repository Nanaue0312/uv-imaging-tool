#pragma once

#include "calibration/adb_deploy.h"
#include "calibration/flatfield.h"

#include <QThread>
#include <QWidget>

#include <filesystem>
#include <functional>
#include <optional>
#include <vector>

class QComboBox;
class QFrame;
class QLabel;
class QLineEdit;
class QPlainTextEdit;
class QProgressBar;
class QPushButton;
class QVBoxLayout;

namespace uv::ui {

/**
 * NPZ -> UVCRGN1 .bin conversion and ADB board deployment workspace.
 * Mirrors Python `noise_detect.ui.calibration_deploy.CalibrationDeployWidget`.
 */
class CalibrationDeployWidget : public QWidget {
    Q_OBJECT

public:
    explicit CalibrationDeployWidget(const std::filesystem::path& output_root,
                                     QWidget* parent = nullptr);
    ~CalibrationDeployWidget() override;

    void set_output_root(const std::filesystem::path& root);
    void set_preview_pause_resume_hooks(std::function<bool()> pause_hook,
                                        std::function<void()> resume_hook);

    bool is_busy() const { return task_ != nullptr; }
    void ensure_devices_loaded();
    void load_asset_object(const uv::core::FlatfieldAssetData& asset, const QString& label);
    void load_file(const std::filesystem::path& path);

    std::pair<QString, bool> status_badge_text() const;

signals:
    void busy_changed(bool busy);
    void state_changed();
    void return_to_preview_requested();

private slots:
    void on_browse_file();
    void on_save_npz_copy();
    void on_preview_npz();
    void on_refresh_devices();
    void on_device_changed();
    void on_upload_to_device();
    void on_delete_device_bin();
    void on_reload_camera_service();
    void on_pull_device_bin();
    void on_export_bin();
    void on_copy_recovery_command();
    void on_toggle_log_expanded();
    void on_clear_log();
    void on_task_finished();

private:
    enum class TaskKind {
        None,
        Devices,
        Deploy,
        DeleteBin,
        PullBin,
        CheckReload,
        Reload,
    };

    enum class ReloadStage {
        None,
        Checking,
        Ready,
        Restarting,
        Done,
        Unavailable,
    };

    void start_task(TaskKind kind, std::function<void()> action, const QString& status_msg);
    void reset_receipt();
    void append_log(const QString& message);
    void set_log_expanded(bool expanded);
    void update_controls();
    std::optional<uv::calibration::AdbDevice> selected_device() const;

    std::filesystem::path output_root_;
    uv::calibration::AdbClient adb_;
    std::function<bool()> pause_preview_hook_;
    std::function<void()> resume_preview_hook_;
    bool preview_paused_for_reload_ = false;

    std::optional<uv::core::FlatfieldAssetData> asset_;
    std::optional<uv::calibration::AssetSummary> asset_summary_;
    std::optional<std::pair<int, int>> missing_donor_;
    std::vector<uint8_t> bin_bytes_;
    std::optional<uv::core::RegionTableInfo> bin_info_;
    QString source_label_;

    std::vector<uv::calibration::AdbDevice> online_devices_;
    bool devices_loaded_once_ = false;
    std::optional<uv::calibration::DeployReceipt> receipt_;
    std::optional<uv::calibration::AdbDevice> published_device_;
    ReloadStage reload_stage_ = ReloadStage::None;
    bool log_expanded_ = false;

    // Background task state
    QThread* task_ = nullptr;
    TaskKind task_kind_ = TaskKind::None;
    QString task_error_;
    std::vector<uv::calibration::AdbDevice> task_devices_result_;
    std::optional<uv::calibration::DeployReceipt> task_receipt_result_;
    std::filesystem::path task_pull_dest_;
    std::vector<uint8_t> task_pulled_bytes_;

    // UI widgets
    QVBoxLayout* root_layout_ = nullptr;
    QPushButton* open_file_button_ = nullptr;
    QPushButton* save_npz_copy_button_ = nullptr;
    QPushButton* preview_npz_button_ = nullptr;
    QLabel* file_label_ = nullptr;
    QLabel* summary_label_ = nullptr;

    QComboBox* device_combo_ = nullptr;
    QPushButton* refresh_button_ = nullptr;
    QComboBox* domain_combo_ = nullptr;
    QLabel* blocker_banner_ = nullptr;

    QFrame* step_upload_card_ = nullptr;
    QLabel* upload_hint_label_ = nullptr;
    QPushButton* upload_button_ = nullptr;
    QPushButton* delete_bin_button_ = nullptr;

    QFrame* step_reload_card_ = nullptr;
    QLabel* reload_hint_label_ = nullptr;
    QPushButton* reload_button_ = nullptr;
    QPushButton* verify_preview_button_ = nullptr;

    QProgressBar* deploy_progress_ = nullptr;
    QFrame* receipt_card_ = nullptr;
    QLabel* receipt_summary_label_ = nullptr;
    QPushButton* copy_recovery_button_ = nullptr;

    QLineEdit* target_serial_edit_ = nullptr;
    QPushButton* pull_device_bin_button_ = nullptr;
    QPushButton* export_bin_button_ = nullptr;

    QFrame* log_card_ = nullptr;
    QLabel* latest_log_label_ = nullptr;
    QPushButton* toggle_log_button_ = nullptr;
    QPushButton* clear_log_button_ = nullptr;
    QPlainTextEdit* log_output_ = nullptr;
    QWidget* bottom_spacer_ = nullptr;
};

}  // namespace uv::ui
