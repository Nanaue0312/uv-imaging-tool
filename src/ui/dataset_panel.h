#pragma once

#include "calibration/frame_capture.h"
#include "core/region_table.h"
#include "media/capture_pipeline.h"
#include "platform/device_control.h"

#include <QTimer>
#include <QWidget>

#include <filesystem>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <vector>

class QButtonGroup;
class QComboBox;
class QDoubleSpinBox;
class QFrame;
class QHBoxLayout;
class QLabel;
class QLineEdit;
class QProgressBar;
class QPushButton;
class QStackedWidget;
class QToolButton;

namespace uv::ui {

class CalibrationDeployWidget;
class DatasetAnalysisWidget;
class RhiVideoWidget;
class UsbPuControlWidget;

/**
 * Unified 3-step Flatfield Calibration Workspace:
 *   Step 0: Lossless 1080p BMP Capture (FrameCapture + RhiVideoWidget)
 *   Step 1: Multi-Dataset Analysis & Candidate Review (DatasetAnalysisWidget)
 *   Step 2: NPZ -> UVCRGN1 .bin Conversion & ADB Board Deployment (CalibrationDeployWidget)
 * Mirrors Python `noise_detect.ui.dataset_panel.DatasetPanel`.
 */
class DatasetPanel : public QWidget {
    Q_OBJECT

public:
    DatasetPanel(const std::filesystem::path& output_root,
                 uv::media::CapturePipeline* pipeline,
                 QWidget* parent = nullptr);
    ~DatasetPanel() override;

    void set_output_root(const std::filesystem::path& root);
    void set_source_context(bool stream_open,
                            const std::string& source_kind,
                            const std::optional<std::string>& source_identity);
    void set_preview_pause_resume_hooks(std::function<bool()> pause_hook,
                                        std::function<void()> resume_hook);
    void set_usb_pu_states(const std::map<std::string, uv::platform::PuControlState>& states);
    void sync_usb_pu_control(const std::string& key, bool enabled, double value);

    void present_preview(const std::shared_ptr<const uv::media::PreviewFrame>& frame);
    void clear_preview();

    bool is_capturing() const { return active_capture_ != nullptr; }
    bool is_busy() const;
    bool confirm_discard(QWidget* parent);
    void stop_all_tasks();

signals:
    void capture_state_changed(bool active);
    void status_message(const QString& message, int timeout_ms = 4000);
    void usb_pu_control_changed(const std::string& key, bool enabled, double value);

private slots:
    void on_step_selected(int step_index);
    void on_toggle_capture();
    void on_capture_poll();
    void on_capture_name_edited();
    void on_capture_preset_changed(int index);
    void on_open_capture_root();
    void on_go_to_analysis();
    void on_asset_ready_for_deploy(const uv::core::FlatfieldAssetData& asset, const QString& label);
    void on_return_to_preview();

private:
    void build_stepper();
    QWidget* build_capture_page();
    void start_capture();
    void stop_capture(const std::string& error = {});
    void finalize_capture(const std::shared_ptr<uv::calibration::FrameCapture>& cap);
    void add_session_chip(const std::filesystem::path& directory, int saved_frames);
    void remove_session_chip(const std::filesystem::path& directory);
    void rebuild_session_chips();
    void update_controls();
    void update_step_badges();
    void set_step(int step_index);

    std::filesystem::path output_root_;
    uv::media::CapturePipeline* pipeline_ = nullptr;
    bool stream_open_ = false;
    std::string source_kind_ = "usb";
    std::optional<std::string> source_identity_;

    // Active lossless BMP capture
    std::shared_ptr<uv::calibration::FrameCapture> active_capture_;
    double capture_duration_sec_ = 0.0;
    QTimer capture_timer_;

    struct CapturedChip {
        std::filesystem::path path;
        int saved_frames = 0;
    };
    std::vector<CapturedChip> session_captures_;

    // Stepper & Pages
    QButtonGroup* step_group_ = nullptr;
    QToolButton* step_buttons_[3] = {nullptr, nullptr, nullptr};
    QStackedWidget* stack_ = nullptr;

    // Step 0: Capture page widgets
    RhiVideoWidget* preview_widget_ = nullptr;
    QLabel* preview_info_label_ = nullptr;
    QLabel* capture_status_label_ = nullptr;
    QComboBox* preset_combo_ = nullptr;
    QLineEdit* custom_name_edit_ = nullptr;
    QDoubleSpinBox* duration_spin_ = nullptr;
    QPushButton* capture_button_ = nullptr;
    QProgressBar* capture_progress_ = nullptr;
    QPushButton* open_root_button_ = nullptr;
    QPushButton* go_analysis_button_ = nullptr;
    QFrame* chips_bar_ = nullptr;
    QHBoxLayout* chips_layout_ = nullptr;
    QLabel* chips_empty_label_ = nullptr;
    UsbPuControlWidget* pu_control_widget_ = nullptr;

    // Step 1 & Step 2 widgets
    DatasetAnalysisWidget* analysis_widget_ = nullptr;
    CalibrationDeployWidget* deploy_widget_ = nullptr;
};

}  // namespace uv::ui
