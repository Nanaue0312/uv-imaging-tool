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
        const std::optional<uv::calibration::ImageRgb8>& initial_rgb = std::nullopt);
    ~FlatfieldReplayDialog() override;

    void set_asset(const uv::core::FlatfieldAssetData& asset,
                   const std::optional<uv::calibration::ImageRgb8>& initial_rgb = std::nullopt);

protected:
    void reject() override;

private slots:
    void on_open_asset();
    void on_preview_image();
    void on_toggle_corrected(bool checked);
    void on_batch_export();
    void on_batch_finished();

private:
    void render_current();
    void update_controls();

    std::optional<uv::core::FlatfieldAssetData> asset_;
    uv::calibration::ImageRgb8 original_rgb_;
    uv::calibration::ImageRgb8 corrected_rgb_;
    bool has_frames_ = false;

    QPushButton* open_btn_ = nullptr;
    QLabel* asset_label_ = nullptr;
    RhiDefectCanvas* canvas_ = nullptr;
    QLabel* status_label_ = nullptr;
    QPushButton* preview_btn_ = nullptr;
    QCheckBox* toggle_check_ = nullptr;
    QPushButton* batch_btn_ = nullptr;
    QPushButton* close_btn_ = nullptr;

    QThread* batch_thread_ = nullptr;
    std::atomic<bool> batch_cancel_{false};
    int batch_exported_count_ = 0;
    QString batch_error_;
    std::filesystem::path batch_dest_;
};

}  // namespace uv::ui
