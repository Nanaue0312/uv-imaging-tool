#pragma once

#include "calibration/flatfield.h"

#include <QDialog>
#include <QThread>

#include <atomic>
#include <filesystem>
#include <optional>
#include <vector>

class QCheckBox;
class QLabel;
class QPushButton;
class QSlider;
class QWidget;

namespace uv::ui {

class RhiDefectCanvas;

/**
 * PC-only replay and batch export dialog for reviewed FlatfieldAssetData (.npz).
 * Mirrors Python `noise_detect.ui.flatfield_replay_dialog.ReplayDialog`.
 */
class FlatfieldReplayDialog : public QDialog {
    Q_OBJECT

public:
    explicit FlatfieldReplayDialog(
        QWidget* parent = nullptr,
        const std::optional<uv::core::FlatfieldAssetData>& asset = std::nullopt,
        const std::optional<uv::calibration::ImageRgb8>& initial_rgb = std::nullopt,
        const std::filesystem::path& default_dir = {});
    ~FlatfieldReplayDialog() override;

    void set_asset(const uv::core::FlatfieldAssetData& asset,
                   const std::optional<uv::calibration::ImageRgb8>& initial_rgb = std::nullopt);

protected:
    void reject() override;

private slots:
    void on_open_asset();
    void on_preview_image();
    void on_toggle_corrected(bool checked);
    void on_prev_video_frame();
    void on_next_video_frame();
    void on_video_slider_changed(int value);
    void on_video_slider_released();
    void on_batch_export();
    void on_batch_finished();

private:
    void clear_video_state();
    void load_video_file(const std::filesystem::path& path);
    void load_video_frame(int frame_index_1based, bool fit_view);
    void render_current();
    void sync_auto_contrast_for_new_frame();
    void update_controls();

    std::optional<uv::core::FlatfieldAssetData> asset_;
    uv::calibration::ImageRgb8 original_rgb_;
    uv::calibration::ImageRgb8 corrected_rgb_;
    bool has_frames_ = false;
    std::filesystem::path last_media_dir_;
    std::optional<std::filesystem::path> video_path_;
    int video_total_frames_ = 0;
    int video_current_frame_ = 1;

    QPushButton* open_btn_ = nullptr;
    QLabel* asset_label_ = nullptr;
    RhiDefectCanvas* canvas_ = nullptr;
    QWidget* video_bar_ = nullptr;
    QPushButton* prev_frame_btn_ = nullptr;
    QSlider* frame_slider_ = nullptr;
    QLabel* frame_info_label_ = nullptr;
    QPushButton* next_frame_btn_ = nullptr;
    QLabel* status_label_ = nullptr;
    QPushButton* preview_btn_ = nullptr;
    QCheckBox* toggle_check_ = nullptr;
    QCheckBox* auto_contrast_check_ = nullptr;
    bool user_toggled_contrast_ = false;
    QPushButton* batch_btn_ = nullptr;
    QPushButton* close_btn_ = nullptr;

    QThread* batch_thread_ = nullptr;
    std::atomic<bool> batch_cancel_{false};
    int batch_exported_count_ = 0;
    QString batch_error_;
    std::filesystem::path batch_dest_;
};

}  // namespace uv::ui
