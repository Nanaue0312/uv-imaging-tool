#pragma once

#include "calibration/flatfield.h"

#include <QThread>
#include <QWidget>

#include <atomic>
#include <filesystem>
#include <map>
#include <optional>
#include <set>
#include <utility>
#include <vector>

class QButtonGroup;
class QCheckBox;
class QComboBox;
class QLabel;
class QListWidget;
class QListWidgetItem;
class QProgressBar;
class QPushButton;
class QSpinBox;
class QTableWidget;

namespace uv::ui {

class RhiDefectCanvas;

/**
 * Embedded multi-dataset analysis, interactive GPU candidate review, and NPZ export widget.
 * Mirrors Python `noise_detect.ui.dataset_analysis.DatasetAnalysisWidget`.
 */
class DatasetAnalysisWidget : public QWidget {
    Q_OBJECT

public:
    explicit DatasetAnalysisWidget(const std::filesystem::path& output_root,
                                   QWidget* parent = nullptr);
    ~DatasetAnalysisWidget() override;

    void set_output_root(const std::filesystem::path& root);
    std::vector<std::filesystem::path> dataset_paths() const { return dataset_paths_; }
    bool is_busy() const { return worker_ != nullptr; }
    bool cancel_if_running();

    std::pair<int, std::vector<std::string>> add_paths(const std::vector<std::filesystem::path>& paths);
    bool remove_path(const std::filesystem::path& path);

    std::pair<QString, bool> status_badge_text() const;

signals:
    void asset_ready_for_deploy(const uv::core::FlatfieldAssetData& asset, const QString& label);
    void busy_changed(bool busy);
    void state_changed();

protected:
    bool eventFilter(QObject* watched, QEvent* event) override;

private slots:
    void on_browse();
    void on_remove_selected();
    void on_clear_datasets();
    void on_toggle_datasets_collapsed();
    void on_toggle_analysis();
    void on_analysis_finished();
    void on_open_dataset_row(int row, int col);
    void on_canvas_zoom_changed(double zoom);
    void on_canvas_candidate_clicked(int index);
    void on_canvas_manual_stroke(const std::vector<std::pair<int, int>>& pixels, bool erase);
    void on_canvas_hover_pixel(int x, int y, bool inside);
    void on_tool_mode_changed(int mode_id);
    void on_brush_radius_changed(int index);
    void on_undo_manual();
    void on_clear_manual();
    void on_kind_filter_changed();
    void on_row_changed(int row);
    void on_item_double_clicked(QListWidgetItem* item);
    void on_selection_changed();
    void on_select_recommended();
    void on_preview_effect();
    void on_save_npz();
    void on_forward_to_deploy();

private:
    void set_datasets_collapsed(bool collapsed);
    void update_dataset_summary();
    void rebuild_dataset_table();
    void invalidate_result();
    void set_canvas_view_mode(int mode);
    void set_all_checked(bool checked);
    std::set<int> checked_indices() const;
    std::vector<std::pair<int, int>> selected_centers() const;
    std::vector<std::pair<int, int>> active_manual_pixels() const;
    std::optional<uv::core::FlatfieldAssetData> selected_asset() const;
    void rebuild_candidate_list_preserving_state();
    void update_detail_for_row(int row);
    void sync_canvas_overlay();
    void update_controls();

    std::filesystem::path output_root_;
    std::vector<std::filesystem::path> dataset_paths_;
    std::map<std::filesystem::path, uv::calibration::DatasetInfo> dataset_infos_;
    std::map<std::filesystem::path, double> dataset_levels_;

    std::optional<uv::calibration::ScanResult> result_;
    uv::calibration::ImageRgb8 reference_rgb_;
    std::map<std::pair<int, int>, int> region_counts_;
    std::map<std::pair<int, int>, QString> region_modes_;

    // Manual pixel marking state (for defects missed by automatic scan)
    std::set<std::pair<int, int>> manual_pixels_;
    std::vector<std::set<std::pair<int, int>>> manual_undo_stack_;
    std::vector<uv::calibration::Candidate> combined_candidates_;
    std::map<std::pair<int, int>, bool> manual_region_checked_;
    std::vector<std::pair<int, int>> corrected_cache_manual_;
    std::vector<std::pair<int, int>> corrected_cache_key_;
    uv::calibration::ImageRgb8 corrected_cache_rgb_;
    bool has_corrected_cache_ = false;
    bool datasets_collapsed_ = false;

    // Worker state
    QThread* worker_ = nullptr;
    std::atomic<bool> cancel_flag_{false};
    std::optional<uv::calibration::DatasetScanOutput> pending_scan_;
    uv::calibration::ImageRgb8 pending_ref_rgb_;
    QString pending_error_;

    // UI widgets
    QLabel* dataset_summary_label_ = nullptr;
    QPushButton* toggle_dataset_btn_ = nullptr;
    QSpinBox* sample_spin_ = nullptr;
    QPushButton* run_button_ = nullptr;
    QWidget* dataset_body_ = nullptr;
    QPushButton* add_button_ = nullptr;
    QPushButton* remove_button_ = nullptr;
    QPushButton* clear_button_ = nullptr;
    QTableWidget* dataset_table_ = nullptr;

    QProgressBar* analysis_progress_ = nullptr;
    RhiDefectCanvas* canvas_ = nullptr;
    QButtonGroup* view_mode_group_ = nullptr;
    QPushButton* view_overlay_btn_ = nullptr;
    QPushButton* view_original_btn_ = nullptr;
    QPushButton* view_corrected_btn_ = nullptr;
    QPushButton* zoom_out_btn_ = nullptr;
    QLabel* zoom_label_ = nullptr;
    QPushButton* zoom_in_btn_ = nullptr;
    QPushButton* fit_button_ = nullptr;
    QPushButton* actual_button_ = nullptr;
    QCheckBox* auto_focus_check_ = nullptr;
    QCheckBox* auto_contrast_check_ = nullptr;
    bool user_toggled_contrast_ = false;

    // Manual marking toolbar
    QButtonGroup* tool_mode_group_ = nullptr;
    QPushButton* tool_pan_btn_ = nullptr;
    QPushButton* tool_paint_btn_ = nullptr;
    QPushButton* tool_erase_btn_ = nullptr;
    QComboBox* brush_size_combo_ = nullptr;
    QPushButton* undo_manual_btn_ = nullptr;
    QPushButton* clear_manual_btn_ = nullptr;
    QLabel* cursor_coord_label_ = nullptr;

    QComboBox* kind_filter_combo_ = nullptr;
    QPushButton* select_recommended_btn_ = nullptr;
    QPushButton* select_all_button_ = nullptr;
    QPushButton* unselect_all_button_ = nullptr;
    QLabel* selected_count_label_ = nullptr;
    QListWidget* items_ = nullptr;
    QLabel* detail_label_ = nullptr;
    QLabel* warning_banner_ = nullptr;
    QLabel* status_label_ = nullptr;
    QPushButton* preview_button_ = nullptr;
    QPushButton* save_button_ = nullptr;
    QPushButton* forward_button_ = nullptr;
};

}  // namespace uv::ui
