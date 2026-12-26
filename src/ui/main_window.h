#pragma once

#include "core/config.h"
#include "media/capture_pipeline.h"
#include "media/video_analysis_worker.h"
#include "platform/device_control.h"
#include "platform/hotplug_watcher.h"

#include <QCameraDevice>
#include <QMainWindow>
#include <QTimer>

#include <chrono>
#include <filesystem>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <vector>

class QCheckBox;
class QComboBox;
class QDoubleSpinBox;
class QLabel;
class QLineEdit;
class QProgressBar;
class QPushButton;
class QSpinBox;
class QTabWidget;

namespace uv::ui {

class DacPanel;
class DatasetPanel;
class RhiVideoWidget;
class UsbPuControlWidget;

class MainWindow : public QMainWindow {
    Q_OBJECT

public:
    explicit MainWindow(const uv::core::AppConfig& config, QWidget* parent = nullptr);
    ~MainWindow() override;

protected:
    bool nativeEvent(const QByteArray& eventType, void* message, qintptr* result) override;
    void closeEvent(QCloseEvent* event) override;

private slots:
    void refresh_devices();
    void on_source_mode_changed();
    void on_usb_device_changed();
    void on_usb_resolution_changed();
    void toggle_stream();
    void toggle_recording();
    void on_detection_param_changed();
    void on_select_output_root();
    void on_analyze_video_file();
    void on_open_history_results();
    void on_preview_ready(const std::shared_ptr<const uv::media::PreviewFrame>& frame);
    void on_recording_finished(const uv::core::SessionSummary& summary,
                               const std::vector<uv::core::FrameRecord>& records,
                               double source_fps);
    void on_video_analysis_progress(int processed, int total, int spots);
    void on_video_analysis_finished(const uv::core::SessionSummary& summary,
                                    const std::vector<uv::core::FrameRecord>& records,
                                    double source_fps);
    void on_video_analysis_failed(const QString& message);
    void update_recording_elapsed();

private:
    void build_ui();
    QWidget* build_noise_monitor_tab();
    QWidget* build_dataset_calib_tab();
    QWidget* build_dac_calib_tab();
    void load_pu_controls_for_selected_camera();
    void apply_single_pu_control(const std::string& key, bool enabled, double value, bool from_dataset_panel);
    void reset_live_stream_indicators();
    void update_control_states();
    void sync_dataset_panel_source();
    void sync_dac_panel_target();
    void ensure_camera_permission(std::function<void()> on_granted);
    void save_config_silent();
    uv::core::DetectionSettings current_detection_settings() const;
    std::string resolve_native_device_id(const QCameraDevice& cam) const;
    std::optional<std::string> resolve_current_source_identity() const;

    uv::core::AppConfig config_;
    std::unique_ptr<uv::media::CapturePipeline> pipeline_;
    std::unique_ptr<uv::media::VideoAnalysisWorker> analysis_worker_;
    uv::platform::DeviceHotplugWatcher* hotplug_watcher_ = nullptr;

    QList<QCameraDevice> qt_cameras_;
    std::vector<uv::platform::UsbCameraDescriptor> native_cameras_;
    std::map<std::string, uv::platform::PuControlState> active_pu_states_;
    std::map<std::string, QSize> usb_res_selections_;
    QSize requested_usb_resolution_;

    // Top bar
    QComboBox* source_mode_combo_ = nullptr;
    QComboBox* device_combo_ = nullptr;
    QComboBox* resolution_combo_ = nullptr;
    QLineEdit* rtsp_edit_ = nullptr;
    QPushButton* refresh_btn_ = nullptr;
    QPushButton* open_close_btn_ = nullptr;
    QLabel* active_res_label_ = nullptr;
    QLabel* fps_label_ = nullptr;
    QLabel* backend_label_ = nullptr;

    // Tabs
    QTabWidget* tabs_ = nullptr;
    DatasetPanel* dataset_panel_ = nullptr;
    DacPanel* dac_panel_ = nullptr;

    // Tab 0: Noise Monitor
    RhiVideoWidget* monitor_preview_ = nullptr;
    QLabel* live_spot_label_ = nullptr;
    QLabel* live_res_label_ = nullptr;
    QLabel* decode_info_label_ = nullptr;
    QLabel* encode_info_label_ = nullptr;
    QLabel* record_elapsed_label_ = nullptr;

    QSpinBox* threshold_spin_ = nullptr;
    QSpinBox* min_area_spin_ = nullptr;
    QSpinBox* max_area_spin_ = nullptr;
    QSpinBox* blur_spin_ = nullptr;
    QSpinBox* morph_spin_ = nullptr;
    QCheckBox* show_boxes_check_ = nullptr;
    QCheckBox* record_video_check_ = nullptr;
    QCheckBox* export_coords_check_ = nullptr;

    QPushButton* record_btn_ = nullptr;
    QPushButton* analyze_video_btn_ = nullptr;
    QPushButton* load_results_btn_ = nullptr;
    QPushButton* output_dir_btn_ = nullptr;
    QLabel* output_dir_label_ = nullptr;
    QProgressBar* analysis_progress_ = nullptr;

    UsbPuControlWidget* monitor_pu_widget_ = nullptr;

    QTimer elapsed_timer_;
    std::chrono::steady_clock::time_point rec_started_at_;
    std::optional<std::filesystem::path> last_results_path_;
};

}  // namespace uv::ui
