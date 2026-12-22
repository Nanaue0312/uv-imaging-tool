#include "ui/dataset_analysis.h"

#include "core/npz_io.h"
#include "ui/flatfield_replay_dialog.h"
#include "ui/rhi_defect_canvas.h"
#include "ui/theme.h"

#include <QAbstractItemView>
#include <QButtonGroup>
#include <QCheckBox>
#include <QComboBox>
#include <QDesktopServices>
#include <QDir>
#include <QDragEnterEvent>
#include <QDropEvent>
#include <QFileDialog>
#include <QFrame>
#include <QHBoxLayout>
#include <QHeaderView>
#include <QLabel>
#include <QListWidget>
#include <QMessageBox>
#include <QMimeData>
#include <QProgressBar>
#include <QPushButton>
#include <QSpinBox>
#include <QSplitter>
#include <QTableWidget>
#include <QUrl>
#include <QVBoxLayout>

#include <algorithm>
#include <cmath>
#include <unordered_map>

namespace uv::ui {

namespace {

QString kind_display_name(const std::string& kind) {
    if (kind == "bright") return QStringLiteral("亮异常");
    if (kind == "dark") return QStringLiteral("暗异常");
    if (kind == "soft") return QStringLiteral("软斑区域");
    if (kind == "manual") return QStringLiteral("手动标记");
    return QStringLiteral("待复核");
}

}  // namespace

DatasetAnalysisWidget::DatasetAnalysisWidget(const std::filesystem::path& output_root,
                                             QWidget* parent)
    : QWidget(parent), output_root_(output_root) {
    auto* root = new QVBoxLayout(this);
    root->setContentsMargins(0, 4, 0, 0);
    root->setSpacing(8);

    // Card 1: Collapsible Dataset Selection
    auto* dataset_card = new QFrame(this);
    set_widget_property(dataset_card, "role", "panelCard");
    auto* dataset_layout = new QVBoxLayout(dataset_card);
    dataset_layout->setContentsMargins(10, 8, 10, 8);
    dataset_layout->setSpacing(6);

    auto* header_row = new QHBoxLayout();
    header_row->setSpacing(8);
    auto* ds_title = new QLabel(QStringLiteral("数据集列表"), dataset_card);
    set_label_role(ds_title, "sectionTitle");
    dataset_summary_label_ = new QLabel(QStringLiteral("未添加数据集（支持点击添加或直接拖拽文件夹）"), dataset_card);
    set_label_role(dataset_summary_label_, "muted");
    toggle_dataset_btn_ = new QPushButton(QStringLiteral("收起"), dataset_card);
    set_button_role(toggle_dataset_btn_, "subtle");
    connect(toggle_dataset_btn_, &QPushButton::clicked, this, &DatasetAnalysisWidget::on_toggle_datasets_collapsed);

    sample_spin_ = new QSpinBox(dataset_card);
    sample_spin_->setRange(uv::calibration::kFlatfieldMinFrames, uv::calibration::kFlatfieldMaxFrames);
    sample_spin_->setValue(64);
    sample_spin_->setSuffix(QStringLiteral(" 帧"));
    sample_spin_->setToolTip(QStringLiteral("每组等距抽取用于统计浮点稳健均值与帧间噪声的最大帧数（5~160 帧）"));

    run_button_ = new QPushButton(QStringLiteral("开始分析"), dataset_card);
    set_button_role(run_button_, "primary");
    connect(run_button_, &QPushButton::clicked, this, &DatasetAnalysisWidget::on_toggle_analysis);

    header_row->addWidget(ds_title);
    header_row->addWidget(dataset_summary_label_, 1);
    header_row->addWidget(toggle_dataset_btn_);
    header_row->addWidget(new QLabel(QStringLiteral("每组抽样："), dataset_card));
    header_row->addWidget(sample_spin_);
    header_row->addWidget(run_button_);
    dataset_layout->addLayout(header_row);

    dataset_body_ = new QWidget(dataset_card);
    auto* body_layout = new QVBoxLayout(dataset_body_);
    body_layout->setContentsMargins(0, 2, 0, 0);
    body_layout->setSpacing(6);

    auto* toolbar = new QHBoxLayout();
    toolbar->setSpacing(6);
    add_button_ = new QPushButton(QStringLiteral("添加目录…"), dataset_body_);
    connect(add_button_, &QPushButton::clicked, this, &DatasetAnalysisWidget::on_browse);
    remove_button_ = new QPushButton(QStringLiteral("移除所选"), dataset_body_);
    connect(remove_button_, &QPushButton::clicked, this, &DatasetAnalysisWidget::on_remove_selected);
    clear_button_ = new QPushButton(QStringLiteral("清空"), dataset_body_);
    set_button_role(clear_button_, "subtle");
    connect(clear_button_, &QPushButton::clicked, this, &DatasetAnalysisWidget::on_clear_datasets);
    auto* drag_hint = new QLabel(QStringLiteral("支持将图片目录或采集目录直接拖入下方列表（双击行可打开目录）"), dataset_body_);
    set_label_role(drag_hint, "muted");

    toolbar->addWidget(add_button_);
    toolbar->addWidget(remove_button_);
    toolbar->addWidget(clear_button_);
    toolbar->addSpacing(6);
    toolbar->addWidget(drag_hint, 1);
    body_layout->addLayout(toolbar);

    dataset_table_ = new QTableWidget(0, 6, dataset_body_);
    dataset_table_->setHorizontalHeaderLabels({
        QStringLiteral("数据集"), QStringLiteral("帧数"), QStringLiteral("尺寸"),
        QStringLiteral("类型"), QStringLiteral("实测灰度"), QStringLiteral("完整路径"),
    });
    dataset_table_->setEditTriggers(QAbstractItemView::NoEditTriggers);
    dataset_table_->setSelectionBehavior(QAbstractItemView::SelectRows);
    dataset_table_->setSelectionMode(QAbstractItemView::ExtendedSelection);
    dataset_table_->setAlternatingRowColors(true);
    dataset_table_->verticalHeader()->setVisible(false);
    dataset_table_->setAcceptDrops(true);
    dataset_table_->viewport()->setAcceptDrops(true);
    dataset_table_->installEventFilter(this);
    dataset_table_->viewport()->installEventFilter(this);
    connect(dataset_table_, &QTableWidget::cellDoubleClicked, this, &DatasetAnalysisWidget::on_open_dataset_row);
    connect(dataset_table_, &QTableWidget::itemSelectionChanged, this, &DatasetAnalysisWidget::update_controls);

    auto* hdr = dataset_table_->horizontalHeader();
    for (int col = 0; col < 5; ++col) {
        hdr->setSectionResizeMode(col, QHeaderView::ResizeToContents);
    }
    hdr->setSectionResizeMode(5, QHeaderView::Stretch);
    dataset_table_->setMinimumHeight(92);
    dataset_table_->setMaximumHeight(140);
    body_layout->addWidget(dataset_table_);

    dataset_layout->addWidget(dataset_body_);
    root->addWidget(dataset_card);

    // Card 2: Interactive Review & NPZ Export
    auto* review_card = new QFrame(this);
    set_widget_property(review_card, "role", "panelCard");
    auto* review_layout = new QVBoxLayout(review_card);
    review_layout->setContentsMargins(10, 8, 10, 8);
    review_layout->setSpacing(6);

    auto* review_header = new QHBoxLayout();
    review_header->setSpacing(10);
    auto* review_title = new QLabel(QStringLiteral("候选复核与效果对照"), review_card);
    set_label_role(review_title, "sectionTitle");
    auto* legend = new QLabel(
        QStringLiteral("<span style=\"color:#ef4444;\">●</span> 亮异常 &nbsp; "
                       "<span style=\"color:#06b6d4;\">●</span> 暗异常 &nbsp; "
                       "<span style=\"color:#22c55e;\">●</span> 软斑区域 &nbsp; "
                       "<span style=\"color:#f59e0b;\">●</span> 待复核 &nbsp; "
                       "<span style=\"color:#d946ef;\">●</span> 手动标记"),
        review_card);
    legend->setTextFormat(Qt::RichText);
    set_label_role(legend, "muted");
    analysis_progress_ = new QProgressBar(review_card);
    analysis_progress_->setRange(0, 0);
    analysis_progress_->setFixedWidth(180);
    analysis_progress_->setFormat(QStringLiteral("正在抽样分析…"));
    analysis_progress_->setVisible(false);

    review_header->addWidget(review_title);
    review_header->addWidget(legend);
    review_header->addStretch(1);
    review_header->addWidget(analysis_progress_);
    review_layout->addLayout(review_header);

    auto* splitter = new QSplitter(Qt::Horizontal, review_card);

    // Left: GPU defect review canvas + controls
    auto* left_pane = new QWidget(splitter);
    auto* left_layout = new QVBoxLayout(left_pane);
    left_layout->setContentsMargins(0, 0, 0, 0);
    left_layout->setSpacing(4);

    canvas_ = new RhiDefectCanvas(left_pane);
    connect(canvas_, &RhiDefectCanvas::zoom_changed, this, &DatasetAnalysisWidget::on_canvas_zoom_changed);
    connect(canvas_, &RhiDefectCanvas::candidate_clicked, this, &DatasetAnalysisWidget::on_canvas_candidate_clicked);
    connect(canvas_, &RhiDefectCanvas::manual_stroke_applied, this, &DatasetAnalysisWidget::on_canvas_manual_stroke);
    connect(canvas_, &RhiDefectCanvas::hover_pixel_changed, this, &DatasetAnalysisWidget::on_canvas_hover_pixel);
    left_layout->addWidget(canvas_, 1);

    // Manual pixel marking toolbar (handles missed defects)
    auto* manual_bar = new QHBoxLayout();
    manual_bar->setSpacing(4);
    tool_mode_group_ = new QButtonGroup(this);
    tool_mode_group_->setExclusive(true);

    tool_pan_btn_ = new QPushButton(QStringLiteral("浏览/点选"), left_pane);
    tool_paint_btn_ = new QPushButton(QStringLiteral("手动标记"), left_pane);
    tool_erase_btn_ = new QPushButton(QStringLiteral("擦除标记"), left_pane);
    tool_pan_btn_->setToolTip(QStringLiteral("左键拖拽平移画布，单击选中候选异常"));
    tool_paint_btn_->setToolTip(QStringLiteral("左键单击或涂抹标记漏检像素（右键直接擦除，按住 Shift+左键 或中键拖拽平移）"));
    tool_erase_btn_->setToolTip(QStringLiteral("左键单击或涂抹擦除已手动标记的像素"));

    QPushButton* tool_btns[3] = {tool_pan_btn_, tool_paint_btn_, tool_erase_btn_};
    for (int i = 0; i < 3; ++i) {
        tool_btns[i]->setCheckable(true);
        set_button_role(tool_btns[i], "segment");
        tool_mode_group_->addButton(tool_btns[i], i);
        connect(tool_btns[i], &QPushButton::clicked, this, [this, i]() { on_tool_mode_changed(i); });
        manual_bar->addWidget(tool_btns[i]);
    }
    tool_pan_btn_->setChecked(true);

    manual_bar->addSpacing(6);
    manual_bar->addWidget(new QLabel(QStringLiteral("画笔："), left_pane));
    brush_size_combo_ = new QComboBox(left_pane);
    brush_size_combo_->addItem(QStringLiteral("1 px (单像素)"), 0);
    brush_size_combo_->addItem(QStringLiteral("3×3 (半径 1)"), 1);
    brush_size_combo_->addItem(QStringLiteral("5×5 (半径 2)"), 2);
    brush_size_combo_->addItem(QStringLiteral("9×9 (半径 4)"), 4);
    brush_size_combo_->addItem(QStringLiteral("13×13 (半径 6)"), 6);
    brush_size_combo_->setCurrentIndex(1);
    brush_size_combo_->setMinimumWidth(116);
    connect(brush_size_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &DatasetAnalysisWidget::on_brush_radius_changed);
    manual_bar->addWidget(brush_size_combo_);

    undo_manual_btn_ = new QPushButton(QStringLiteral("撤销"), left_pane);
    set_button_role(undo_manual_btn_, "subtle");
    connect(undo_manual_btn_, &QPushButton::clicked, this, &DatasetAnalysisWidget::on_undo_manual);

    clear_manual_btn_ = new QPushButton(QStringLiteral("清空手动"), left_pane);
    set_button_role(clear_manual_btn_, "subtle");
    connect(clear_manual_btn_, &QPushButton::clicked, this, &DatasetAnalysisWidget::on_clear_manual);

    cursor_coord_label_ = new QLabel(QStringLiteral("像素：—"), left_pane);
    set_label_role(cursor_coord_label_, "muted");
    cursor_coord_label_->setAlignment(Qt::AlignRight | Qt::AlignVCenter);

    manual_bar->addWidget(undo_manual_btn_);
    manual_bar->addWidget(clear_manual_btn_);
    manual_bar->addStretch(1);
    manual_bar->addWidget(cursor_coord_label_);
    left_layout->addLayout(manual_bar);

    auto* canvas_bar = new QHBoxLayout();
    canvas_bar->setSpacing(4);
    view_mode_group_ = new QButtonGroup(this);
    view_mode_group_->setExclusive(true);

    view_overlay_btn_ = new QPushButton(QStringLiteral("标注叠加"), left_pane);
    view_original_btn_ = new QPushButton(QStringLiteral("原图"), left_pane);
    view_corrected_btn_ = new QPushButton(QStringLiteral("校正后效果"), left_pane);
    QPushButton* mode_btns[3] = {view_overlay_btn_, view_original_btn_, view_corrected_btn_};
    for (int i = 0; i < 3; ++i) {
        mode_btns[i]->setCheckable(true);
        set_button_role(mode_btns[i], "segment");
        view_mode_group_->addButton(mode_btns[i], i);
        connect(mode_btns[i], &QPushButton::clicked, this, [this, i]() { set_canvas_view_mode(i); });
        canvas_bar->addWidget(mode_btns[i]);
    }
    view_overlay_btn_->setChecked(true);

    canvas_bar->addSpacing(8);
    zoom_out_btn_ = new QPushButton(QStringLiteral("−"), left_pane);
    zoom_out_btn_->setFixedWidth(30);
    set_button_role(zoom_out_btn_, "subtle");
    connect(zoom_out_btn_, &QPushButton::clicked, this, [this]() { canvas_->zoom_by(0.8); });

    zoom_label_ = new QLabel(QStringLiteral("100%"), left_pane);
    zoom_label_->setAlignment(Qt::AlignCenter);
    zoom_label_->setMinimumWidth(46);
    set_label_role(zoom_label_, "muted");

    zoom_in_btn_ = new QPushButton(QStringLiteral("+"), left_pane);
    zoom_in_btn_->setFixedWidth(30);
    set_button_role(zoom_in_btn_, "subtle");
    connect(zoom_in_btn_, &QPushButton::clicked, this, [this]() { canvas_->zoom_by(1.25); });

    fit_button_ = new QPushButton(QStringLiteral("适应画面"), left_pane);
    set_button_role(fit_button_, "subtle");
    connect(fit_button_, &QPushButton::clicked, canvas_, &RhiDefectCanvas::fit_image);

    actual_button_ = new QPushButton(QStringLiteral("1:1"), left_pane);
    set_button_role(actual_button_, "subtle");
    connect(actual_button_, &QPushButton::clicked, canvas_, &RhiDefectCanvas::actual_size);

    auto_focus_check_ = new QCheckBox(QStringLiteral("选中自动放大"), left_pane);
    auto_focus_check_->setChecked(false);
    auto_focus_check_->setSizePolicy(QSizePolicy::Fixed, QSizePolicy::Fixed);

    auto_contrast_check_ = new QCheckBox(QStringLiteral("显示增强"), left_pane);
    auto_contrast_check_->setChecked(false);
    auto_contrast_check_->setSizePolicy(QSizePolicy::Fixed, QSizePolicy::Fixed);
    auto_contrast_check_->setToolTip(QStringLiteral("仅对预览画面按参考图 p0.5~p99.5 做对比度拉伸，方便复核暗画面缺陷与残边，不影响导出与板端参数"));
    connect(auto_contrast_check_, &QCheckBox::toggled, this, [this](bool checked) {
        user_toggled_contrast_ = true;
        if (canvas_) canvas_->set_auto_contrast(checked);
    });

    canvas_bar->addWidget(zoom_out_btn_);
    canvas_bar->addWidget(zoom_label_);
    canvas_bar->addWidget(zoom_in_btn_);
    canvas_bar->addWidget(fit_button_);
    canvas_bar->addWidget(actual_button_);
    canvas_bar->addSpacing(6);
    canvas_bar->addWidget(auto_focus_check_);
    canvas_bar->addSpacing(14);
    canvas_bar->addWidget(auto_contrast_check_);
    canvas_bar->addStretch(1);
    left_layout->addLayout(canvas_bar);
    splitter->addWidget(left_pane);

    // Right: Candidate list + filter + details
    auto* right_pane = new QWidget(splitter);
    auto* right_layout = new QVBoxLayout(right_pane);
    right_layout->setContentsMargins(0, 0, 0, 0);
    right_layout->setSpacing(5);

    auto* filter_bar = new QHBoxLayout();
    filter_bar->setSpacing(6);
    kind_filter_combo_ = new QComboBox(right_pane);
    kind_filter_combo_->addItem(QStringLiteral("全部类型"), QString());
    kind_filter_combo_->addItem(QStringLiteral("亮异常"), QStringLiteral("bright"));
    kind_filter_combo_->addItem(QStringLiteral("暗异常"), QStringLiteral("dark"));
    kind_filter_combo_->addItem(QStringLiteral("软斑区域"), QStringLiteral("soft"));
    kind_filter_combo_->addItem(QStringLiteral("待复核"), QStringLiteral("review"));
    kind_filter_combo_->addItem(QStringLiteral("手动标记"), QStringLiteral("manual"));
    connect(kind_filter_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &DatasetAnalysisWidget::on_kind_filter_changed);

    select_recommended_btn_ = new QPushButton(QStringLiteral("仅选推荐"), right_pane);
    set_button_role(select_recommended_btn_, "subtle");
    connect(select_recommended_btn_, &QPushButton::clicked, this, &DatasetAnalysisWidget::on_select_recommended);

    filter_bar->addWidget(kind_filter_combo_, 1);
    filter_bar->addWidget(select_recommended_btn_);
    right_layout->addLayout(filter_bar);

    auto* select_bar = new QHBoxLayout();
    select_bar->setSpacing(6);
    select_all_button_ = new QPushButton(QStringLiteral("全选"), right_pane);
    set_button_role(select_all_button_, "subtle");
    connect(select_all_button_, &QPushButton::clicked, this, [this]() { set_all_checked(true); });

    unselect_all_button_ = new QPushButton(QStringLiteral("全不选"), right_pane);
    set_button_role(unselect_all_button_, "subtle");
    connect(unselect_all_button_, &QPushButton::clicked, this, [this]() { set_all_checked(false); });

    selected_count_label_ = new QLabel(QStringLiteral("未分析"), right_pane);
    set_label_role(selected_count_label_, "muted");

    select_bar->addWidget(select_all_button_);
    select_bar->addWidget(unselect_all_button_);
    select_bar->addWidget(selected_count_label_, 1);
    right_layout->addLayout(select_bar);

    items_ = new QListWidget(right_pane);
    connect(items_, &QListWidget::currentRowChanged, this, &DatasetAnalysisWidget::on_row_changed);
    connect(items_, &QListWidget::itemDoubleClicked, this, &DatasetAnalysisWidget::on_item_double_clicked);
    connect(items_, &QListWidget::itemChanged, this, &DatasetAnalysisWidget::on_selection_changed);
    right_layout->addWidget(items_, 1);

    auto* detail_card = new QFrame(right_pane);
    set_widget_property(detail_card, "role", "infoCard");
    auto* detail_layout = new QVBoxLayout(detail_card);
    detail_layout->setContentsMargins(8, 6, 8, 6);
    detail_label_ = new QLabel(QStringLiteral("选中候选后可在此查看中心/背景灰度及检出依据（双击列表项放大查看）。"), detail_card);
    detail_label_->setWordWrap(true);
    set_label_role(detail_label_, "muted");
    detail_layout->addWidget(detail_label_);
    right_layout->addWidget(detail_card);

    splitter->addWidget(right_pane);
    splitter->setSizes({680, 340});
    review_layout->addWidget(splitter, 1);

    warning_banner_ = new QLabel(review_card);
    warning_banner_->setWordWrap(true);
    set_label_role(warning_banner_, "warningBanner");
    warning_banner_->setVisible(false);
    review_layout->addWidget(warning_banner_);

    auto* actions = new QHBoxLayout();
    actions->setSpacing(6);
    status_label_ = new QLabel(QStringLiteral("请添加 1 个或多个包含图像的数据集目录后点击「开始分析」。"), review_card);
    status_label_->setWordWrap(true);
    status_label_->setTextInteractionFlags(Qt::TextSelectableByMouse);

    preview_button_ = new QPushButton(QStringLiteral("独立图对照 / 批处理…"), review_card);
    set_button_role(preview_button_, "subtle");
    connect(preview_button_, &QPushButton::clicked, this, &DatasetAnalysisWidget::on_preview_effect);

    save_button_ = new QPushButton(QStringLiteral("保存为 NPZ…"), review_card);
    connect(save_button_, &QPushButton::clicked, this, &DatasetAnalysisWidget::on_save_npz);

    forward_button_ = new QPushButton(QStringLiteral("发送到板端部署 →"), review_card);
    set_button_role(forward_button_, "primary");
    connect(forward_button_, &QPushButton::clicked, this, &DatasetAnalysisWidget::on_forward_to_deploy);

    actions->addWidget(status_label_, 1);
    actions->addWidget(preview_button_);
    actions->addWidget(save_button_);
    actions->addWidget(forward_button_);
    review_layout->addLayout(actions);
    root->addWidget(review_card, 1);

    update_controls();
}

DatasetAnalysisWidget::~DatasetAnalysisWidget() {
    cancel_flag_.store(true);
    if (worker_) {
        worker_->wait();
        delete worker_;
        worker_ = nullptr;
    }
}

bool DatasetAnalysisWidget::eventFilter(QObject* watched, QEvent* event) {
    if (watched == dataset_table_ || watched == dataset_table_->viewport()) {
        if (event->type() == QEvent::DragEnter || event->type() == QEvent::DragMove) {
            auto* drag = static_cast<QDragEnterEvent*>(event);
            const QMimeData* mime = drag->mimeData();
            if (mime && mime->hasUrls()) {
                for (const QUrl& u : mime->urls()) {
                    if (u.isLocalFile()) {
                        drag->acceptProposedAction();
                        return true;
                    }
                }
            }
        } else if (event->type() == QEvent::Drop) {
            auto* drop = static_cast<QDropEvent*>(event);
            if (!worker_ && drop->mimeData() && drop->mimeData()->hasUrls()) {
                std::vector<std::filesystem::path> cands;
                for (const QUrl& u : drop->mimeData()->urls()) {
                    if (!u.isLocalFile()) continue;
                    const std::filesystem::path p(u.toLocalFile().toStdWString());
                    if (std::filesystem::is_directory(p)) {
                        auto found = uv::calibration::discover_datasets(p);
                        if (found.empty()) cands.push_back(p);
                        else cands.insert(cands.end(), found.begin(), found.end());
                    }
                }
                if (cands.empty()) {
                    status_label_->setText(QStringLiteral("未识别到有效文件夹；请拖入包含图像或采集清单的目录。"));
                } else {
                    auto [added, errs] = add_paths(cands);
                    if (added > 0 && !errs.empty()) {
                        status_label_->setText(QStringLiteral("已拖入添加 %1 个数据集，另有 %2 个跳过：%3")
                                                   .arg(added)
                                                   .arg(errs.size())
                                                   .arg(QString::fromUtf8(errs[0].c_str())));
                    } else if (added == 0 && !errs.empty()) {
                        status_label_->setText(QStringLiteral("未能添加拖入目录：") +
                                               QString::fromUtf8(errs[0].c_str()));
                    }
                }
                drop->acceptProposedAction();
                return true;
            }
        }
    }
    return QWidget::eventFilter(watched, event);
}

void DatasetAnalysisWidget::set_output_root(const std::filesystem::path& root) {
    output_root_ = root;
}

bool DatasetAnalysisWidget::cancel_if_running() {
    if (!worker_) return true;
    cancel_flag_.store(true);
    status_label_->setText(QStringLiteral("正在取消分析任务，请稍候……"));
    return false;
}

std::pair<int, std::vector<std::string>> DatasetAnalysisWidget::add_paths(
    const std::vector<std::filesystem::path>& paths) {
    if (worker_) {
        return {0, {"分析进行中，不能修改数据集列表。"}};
    }
    int added = 0;
    std::vector<std::string> errors;
    std::set<std::filesystem::path> existing(dataset_paths_.begin(), dataset_paths_.end());

    for (const auto& raw : paths) {
        std::filesystem::path resolved;
        try {
            resolved = std::filesystem::canonical(raw);
        } catch (const std::exception& ex) {
            errors.push_back(raw.string() + "：" + ex.what());
            continue;
        }
        if (existing.contains(resolved)) continue;
        try {
            auto info = uv::calibration::inspect_dataset(resolved);
            dataset_paths_.push_back(resolved);
            dataset_infos_[resolved] = std::move(info);
            existing.insert(resolved);
            ++added;
        } catch (const std::exception& ex) {
            errors.push_back(resolved.filename().string() + "：" + ex.what());
        }
    }

    if (added > 0) {
        dataset_levels_.clear();
        rebuild_dataset_table();
        invalidate_result();
        set_datasets_collapsed(false);
    } else if (!errors.empty()) {
        status_label_->setText(QStringLiteral("部分目录未添加：") + QString::fromUtf8(errors[0].c_str()));
    }
    update_controls();
    emit state_changed();
    return {added, errors};
}

bool DatasetAnalysisWidget::remove_path(const std::filesystem::path& path) {
    if (worker_) return false;
    std::error_code ec;
    const auto resolved = std::filesystem::weakly_canonical(path, ec);
    auto it = std::find(dataset_paths_.begin(), dataset_paths_.end(), resolved);
    if (it == dataset_paths_.end()) return false;
    dataset_paths_.erase(it);
    dataset_infos_.erase(resolved);
    dataset_levels_.erase(resolved);
    rebuild_dataset_table();
    invalidate_result();
    if (dataset_paths_.empty()) set_datasets_collapsed(false);
    update_controls();
    emit state_changed();
    return true;
}

void DatasetAnalysisWidget::on_browse() {
    if (worker_) return;
    const QString start = std::filesystem::exists(output_root_)
        ? QString::fromStdWString(output_root_.wstring())
        : QDir::currentPath();
    const QString dir = QFileDialog::getExistingDirectory(
        this, QStringLiteral("选择图片目录、采集目录或输出根目录"), start);
    if (dir.isEmpty()) return;
    const auto cands = uv::calibration::discover_datasets(std::filesystem::path(dir.toStdWString()));
    if (cands.empty()) {
        status_label_->setText(QStringLiteral("所选目录下未找到可用图像数据集（需包含 BMP/PNG/JPG/TIF 图像或 capture.json）。"));
        return;
    }
    auto [added, errs] = add_paths(cands);
    if (added > 0 && !errs.empty()) {
        status_label_->setText(QStringLiteral("已添加 %1 个数据集，另有 %2 个目录跳过：%3")
                                   .arg(added)
                                   .arg(errs.size())
                                   .arg(QString::fromUtf8(errs[0].c_str())));
    } else if (added == 0 && !errs.empty()) {
        status_label_->setText(QStringLiteral("未能添加数据集：") + QString::fromUtf8(errs[0].c_str()));
    } else if (added == 0) {
        status_label_->setText(QStringLiteral("所选数据集已在列表中，未重复添加。"));
    }
}

void DatasetAnalysisWidget::on_remove_selected() {
    if (worker_) return;
    std::set<int, std::greater<int>> rows;
    if (auto* sm = dataset_table_->selectionModel()) {
        for (const auto& idx : sm->selectedRows()) {
            rows.insert(idx.row());
        }
    }
    if (rows.empty()) return;
    for (int r : rows) {
        if (r >= 0 && r < static_cast<int>(dataset_paths_.size())) {
            const auto p = dataset_paths_[static_cast<size_t>(r)];
            dataset_paths_.erase(dataset_paths_.begin() + r);
            dataset_infos_.erase(p);
            dataset_levels_.erase(p);
        }
    }
    rebuild_dataset_table();
    invalidate_result();
    if (dataset_paths_.empty()) set_datasets_collapsed(false);
    update_controls();
    emit state_changed();
}

void DatasetAnalysisWidget::on_clear_datasets() {
    if (worker_ || dataset_paths_.empty()) return;
    dataset_paths_.clear();
    dataset_infos_.clear();
    dataset_levels_.clear();
    rebuild_dataset_table();
    invalidate_result();
    set_datasets_collapsed(false);
    update_controls();
    emit state_changed();
}

void DatasetAnalysisWidget::on_toggle_datasets_collapsed() {
    set_datasets_collapsed(!datasets_collapsed_);
}

void DatasetAnalysisWidget::set_datasets_collapsed(bool collapsed) {
    datasets_collapsed_ = collapsed;
    dataset_body_->setVisible(!collapsed);
    toggle_dataset_btn_->setText(collapsed ? QStringLiteral("展开管理") : QStringLiteral("收起"));
    update_dataset_summary();
}

void DatasetAnalysisWidget::update_dataset_summary() {
    const size_t count = dataset_paths_.size();
    if (count == 0) {
        dataset_summary_label_->setText(QStringLiteral("未添加数据集（支持点击添加或直接拖拽文件夹）"));
        return;
    }
    std::vector<double> lvs;
    for (const auto& p : dataset_paths_) {
        auto it = dataset_levels_.find(p);
        if (it != dataset_levels_.end()) lvs.push_back(it->second);
    }
    if (!lvs.empty()) {
        std::sort(lvs.begin(), lvs.end());
        QString lv_text;
        if (lvs.size() <= 6) {
            QStringList parts;
            for (double v : lvs) parts << QString::number(std::llround(v));
            lv_text = parts.join(QStringLiteral(" / "));
        } else {
            lv_text = QStringLiteral("%1–%2")
                          .arg(std::llround(lvs.front()))
                          .arg(std::llround(lvs.back()));
        }
        dataset_summary_label_->setText(
            QStringLiteral("已加载 %1 组 · 实测灰度 %2").arg(count).arg(lv_text));
    } else {
        int total_frames = 0;
        for (const auto& p : dataset_paths_) {
            auto it = dataset_infos_.find(p);
            if (it != dataset_infos_.end()) total_frames += it->second.frame_count;
        }
        dataset_summary_label_->setText(
            QStringLiteral("已加载 %1 组 · 共 %2 帧（待分析）").arg(count).arg(total_frames));
    }
}

void DatasetAnalysisWidget::rebuild_dataset_table() {
    dataset_table_->setRowCount(static_cast<int>(dataset_paths_.size()));
    for (int row = 0; row < static_cast<int>(dataset_paths_.size()); ++row) {
        const auto& p = dataset_paths_[static_cast<size_t>(row)];
        const auto& info = dataset_infos_.at(p);
        const QString kind_text = (info.has_manifest && !info.manifest_error.has_value())
            ? QStringLiteral("采集目录")
            : (info.has_manifest ? QStringLiteral("采集目录(未完整)") : QStringLiteral("普通图片目录"));
        const auto lv_it = dataset_levels_.find(p);
        const QString lv_text = (lv_it != dataset_levels_.end())
            ? QString::number(lv_it->second, 'f', 1)
            : QStringLiteral("—");
        const QString full_path = QString::fromStdWString(p.wstring());
        const QString cols[6] = {
            QString::fromStdWString(p.filename().wstring()),
            QString::number(info.frame_count),
            QStringLiteral("%1×%2").arg(info.width).arg(info.height),
            kind_text,
            lv_text,
            full_path,
        };
        for (int col = 0; col < 6; ++col) {
            auto* item = new QTableWidgetItem(cols[col]);
            item->setToolTip(full_path);
            dataset_table_->setItem(row, col, item);
        }
    }
    update_dataset_summary();
}

void DatasetAnalysisWidget::invalidate_result() {
    result_.reset();
    reference_rgb_ = {};
    manual_pixels_.clear();
    manual_undo_stack_.clear();
    combined_candidates_.clear();
    manual_region_checked_.clear();
    has_corrected_cache_ = false;
    corrected_cache_key_.clear();
    corrected_cache_manual_.clear();
    corrected_cache_rgb_ = {};
    region_counts_.clear();
    region_modes_.clear();

    items_->blockSignals(true);
    items_->clear();
    items_->blockSignals(false);

    tool_pan_btn_->setChecked(true);
    canvas_->set_tool_mode(CanvasToolMode::PanSelect);
    canvas_->clear_view();
    view_overlay_btn_->setChecked(true);
    cursor_coord_label_->setText(QStringLiteral("像素：—"));
    warning_banner_->setVisible(false);
    warning_banner_->clear();
    detail_label_->setText(QStringLiteral("选中候选后可在此查看中心/背景灰度及检出依据（双击列表项放大查看）。"));
    selected_count_label_->setText(QStringLiteral("未分析"));
    if (!dataset_paths_.empty()) {
        status_label_->setText(
            QStringLiteral("已加入 %1 个数据集。点击「开始分析」自动按实测亮度排序并识别异常像素。")
                .arg(dataset_paths_.size()));
    } else {
        status_label_->setText(QStringLiteral("请添加 1 个或多个包含图像的数据集目录后点击「开始分析」。"));
    }
    update_dataset_summary();
}

void DatasetAnalysisWidget::on_open_dataset_row(int row, int) {
    if (row >= 0 && row < static_cast<int>(dataset_paths_.size())) {
        QDesktopServices::openUrl(QUrl::fromLocalFile(
            QString::fromStdWString(dataset_paths_[static_cast<size_t>(row)].wstring())));
    }
}

void DatasetAnalysisWidget::on_toggle_analysis() {
    if (worker_) {
        cancel_if_running();
        update_controls();
        return;
    }
    if (dataset_paths_.empty()) return;

    const auto paths = dataset_paths_;
    const int sample_count = sample_spin_->value();
    dataset_levels_.clear();
    rebuild_dataset_table();
    invalidate_result();
    status_label_->setText(QStringLiteral("正在抽样并联合分析所选数据集……"));

    cancel_flag_.store(false);
    pending_scan_.reset();
    pending_ref_rgb_ = {};
    pending_error_.clear();

    worker_ = QThread::create([this, paths, sample_count]() {
        try {
            auto scan_out = uv::calibration::scan_datasets(
                paths,
                /*geometry_confirmed=*/true,
                /*allow_mixed_sources=*/true,
                sample_count,
                [this]() { return cancel_flag_.load(); });
            const auto& ref_dir = scan_out.ordered_paths[scan_out.ordered_paths.size() / 2];
            auto rgb = uv::calibration::load_reference_frame(ref_dir);
            if (rgb.width != scan_out.result.asset.width || rgb.height != scan_out.result.asset.height) {
                throw std::runtime_error("参考画面尺寸与分析结果不符，请检查目录中的图像文件。");
            }
            pending_scan_ = std::move(scan_out);
            pending_ref_rgb_ = std::move(rgb);
        } catch (const uv::calibration::ScanCancelled&) {
            pending_error_ = QStringLiteral("分析已取消，未生成结果。");
        } catch (const std::exception& ex) {
            pending_error_ = QString::fromUtf8(ex.what());
        }
    });
    connect(worker_, &QThread::finished, this, &DatasetAnalysisWidget::on_analysis_finished);
    emit busy_changed(true);
    update_controls();
    worker_->start();
}

void DatasetAnalysisWidget::on_analysis_finished() {
    if (worker_) {
        worker_->deleteLater();
        worker_ = nullptr;
    }

    if (!pending_error_.isEmpty() || !pending_scan_.has_value()) {
        status_label_->setText(pending_error_.isEmpty()
                                   ? QStringLiteral("分析已取消，未生成结果。")
                                   : pending_error_);
        emit busy_changed(false);
        update_controls();
        emit state_changed();
        return;
    }

    auto scan = std::move(*pending_scan_);
    pending_scan_.reset();
    result_ = std::move(scan.result);
    reference_rgb_ = std::move(pending_ref_rgb_);
    has_corrected_cache_ = false;

    for (size_t i = 0; i < scan.ordered_paths.size() && i < scan.levels.size(); ++i) {
        dataset_levels_[scan.ordered_paths[i]] = scan.levels[i];
    }
    rebuild_dataset_table();

    region_counts_.clear();
    region_modes_.clear();
    const auto& asset = result_->asset;
    if (!asset.region.empty()) {
        std::unordered_map<int32_t, std::pair<int, int>> counts;  // rid -> (total, interp)
        for (size_t i = 0; i < asset.region.size(); ++i) {
            auto& entry = counts[asset.region[i]];
            entry.first += 1;
            if (!asset.interpolate.empty() && asset.interpolate[i] != 0) {
                entry.second += 1;
            }
        }
        for (const auto& [rid, ci] : counts) {
            const int rx = rid % asset.width;
            const int ry = rid / asset.width;
            region_counts_[{rx, ry}] = ci.first;
            if (ci.second == 0) region_modes_[{rx, ry}] = QStringLiteral("仿射");
            else if (ci.second == ci.first) region_modes_[{rx, ry}] = QStringLiteral("插值");
            else region_modes_[{rx, ry}] = QStringLiteral("仿射+插值");
        }
    }

    if (!result_->warnings.empty()) {
        QStringList wlist;
        for (const auto& w : result_->warnings) wlist << QString::fromUtf8(w.c_str());
        warning_banner_->setText(QStringLiteral("提示：") + wlist.join(QStringLiteral("；")));
        warning_banner_->setVisible(true);
    } else {
        warning_banner_->setVisible(false);
    }

    view_overlay_btn_->setChecked(true);
    kind_filter_combo_->blockSignals(true);
    kind_filter_combo_->setCurrentIndex(0);
    kind_filter_combo_->blockSignals(false);

    manual_pixels_.clear();
    manual_undo_stack_.clear();
    manual_region_checked_.clear();

    if (!result_->candidates.empty()) {
        set_datasets_collapsed(true);
    }
    canvas_->set_result(reference_rgb_, *result_);
    if (!user_toggled_contrast_) {
        const bool enable_enhance = canvas_->is_reference_dark();
        auto_contrast_check_->blockSignals(true);
        auto_contrast_check_->setChecked(enable_enhance);
        auto_contrast_check_->blockSignals(false);
        canvas_->set_auto_contrast(enable_enhance);
    }
    rebuild_candidate_list_preserving_state();
    if (items_->count() > 0) {
        items_->blockSignals(true);
        items_->setCurrentRow(0);
        items_->blockSignals(false);
        canvas_->highlight_candidate(0);
        update_detail_for_row(0);
    }

    QString summary;
    if (scan.levels.size() <= 8) {
        QStringList parts;
        for (double v : scan.levels) parts << QString::number(std::llround(v));
        summary = parts.join(QStringLiteral("、"));
    } else if (!scan.levels.empty()) {
        summary = QStringLiteral("%1–%2")
                      .arg(std::llround(scan.levels.front()))
                      .arg(std::llround(scan.levels.back()));
    }
    status_label_->setText(
        QStringLiteral("已分析 %1 组（实测灰度 %2）：检出 %3 个候选（共 %4 像素）；如有漏检可切换上方「手动标记」直接涂抹补充。")
            .arg(dataset_paths_.size())
            .arg(summary)
            .arg(result_->candidates.size())
            .arg(result_->asset.x.size()));

    emit busy_changed(false);
    update_controls();
    emit state_changed();
}

void DatasetAnalysisWidget::rebuild_candidate_list_preserving_state() {
    if (!result_.has_value()) return;

    // Remember check state of existing auto candidates
    const size_t auto_count = result_->candidates.size();
    std::vector<Qt::CheckState> auto_states(auto_count, Qt::Unchecked);
    const bool had_auto_items = (items_->count() >= static_cast<int>(auto_count)) &&
                                (!combined_candidates_.empty());
    if (had_auto_items) {
        for (size_t i = 0; i < auto_count; ++i) {
            auto_states[i] = items_->item(static_cast<int>(i))->checkState();
        }
    } else {
        for (size_t i = 0; i < auto_count; ++i) {
            auto_states[i] = (result_->candidates[i].kind != "review") ? Qt::Checked : Qt::Unchecked;
        }
    }

    // Also snapshot manual region checked states before rebuild
    for (int i = static_cast<int>(auto_count); i < items_->count() && i < static_cast<int>(combined_candidates_.size()); ++i) {
        const auto& c = combined_candidates_[static_cast<size_t>(i)];
        manual_region_checked_[{c.x, c.y}] = (items_->item(i)->checkState() == Qt::Checked);
    }

    // Build manual candidate clusters
    const std::vector<std::pair<int, int>> manual_vec(manual_pixels_.begin(), manual_pixels_.end());
    const auto manual_cands = uv::calibration::build_manual_candidates(
        result_->asset.width, result_->asset.height, manual_vec, &reference_rgb_);

    combined_candidates_ = result_->candidates;
    for (const auto& [mc, cnt] : manual_cands) {
        combined_candidates_.push_back(mc);
        (void)cnt;
    }

    const int prev_row = items_->currentRow();
    items_->blockSignals(true);
    items_->clear();

    for (size_t i = 0; i < auto_count; ++i) {
        const auto& c = result_->candidates[i];
        const auto it = region_counts_.find({c.x, c.y});
        const int px_count = (it != region_counts_.end()) ? it->second : 0;
        const QString mode = (px_count > 0) ? region_modes_[{c.x, c.y}] : QString();
        const QString suffix = (px_count > 0)
            ? QStringLiteral(" · %1 px [%2]").arg(px_count).arg(mode)
            : QString();
        auto* item = new QListWidgetItem(
            QStringLiteral("%1  (%2, %3)%4").arg(kind_display_name(c.kind)).arg(c.x).arg(c.y).arg(suffix));

        QStringList ev;
        for (size_t k = 0; k < c.centers.size() && k < c.backgrounds.size(); ++k) {
            ev << QStringLiteral("%1/%2").arg(std::llround(c.centers[k])).arg(std::llround(c.backgrounds[k]));
        }
        item->setToolTip(QString::fromUtf8(c.reason.c_str()) +
                         QStringLiteral("\n各组中心灰度/估计背景：") + ev.join(QStringLiteral("、")));
        if (px_count > 0) {
            item->setFlags(Qt::ItemIsEnabled | Qt::ItemIsSelectable | Qt::ItemIsUserCheckable);
            item->setCheckState(auto_states[i]);
        } else {
            item->setFlags(Qt::ItemIsEnabled | Qt::ItemIsSelectable);
        }
        items_->addItem(item);
    }

    for (const auto& [mc, cnt] : manual_cands) {
        auto* item = new QListWidgetItem(
            QStringLiteral("%1  (%2, %3) · %4 px [插值]")
                .arg(kind_display_name(mc.kind))
                .arg(mc.x)
                .arg(mc.y)
                .arg(cnt));
        item->setToolTip(QString::fromUtf8(mc.reason.c_str()));
        item->setFlags(Qt::ItemIsEnabled | Qt::ItemIsSelectable | Qt::ItemIsUserCheckable);
        const auto cit = manual_region_checked_.find({mc.x, mc.y});
        const bool checked = (cit != manual_region_checked_.end()) ? cit->second : true;
        item->setCheckState(checked ? Qt::Checked : Qt::Unchecked);
        items_->addItem(item);
    }

    items_->blockSignals(false);
    on_kind_filter_changed();
    if (prev_row >= 0 && prev_row < items_->count()) {
        items_->blockSignals(true);
        items_->setCurrentRow(prev_row);
        items_->blockSignals(false);
        update_detail_for_row(prev_row);
    }
    on_selection_changed();
}

void DatasetAnalysisWidget::sync_canvas_overlay() {
    if (!result_.has_value()) return;
    canvas_->set_manual_overlay(active_manual_pixels(), combined_candidates_, checked_indices());
}

void DatasetAnalysisWidget::on_tool_mode_changed(int mode_id) {
    if (mode_id == 1) {
        canvas_->set_tool_mode(CanvasToolMode::ManualPaint);
        if (view_original_btn_->isChecked() || view_corrected_btn_->isChecked()) {
            view_overlay_btn_->setChecked(true);
            set_canvas_view_mode(0);
        }
        status_label_->setText(
            QStringLiteral("手动标记模式：左键点击或涂抹添加漏检像素，右键直接擦除，Shift+左键 或中键拖拽平移，滚轮缩放。"));
    } else if (mode_id == 2) {
        canvas_->set_tool_mode(CanvasToolMode::ManualErase);
        if (view_original_btn_->isChecked() || view_corrected_btn_->isChecked()) {
            view_overlay_btn_->setChecked(true);
            set_canvas_view_mode(0);
        }
        status_label_->setText(
            QStringLiteral("擦除模式：左键点击或涂抹擦除已手动标记的像素（不影响自动检出结果）。"));
    } else {
        canvas_->set_tool_mode(CanvasToolMode::PanSelect);
    }
}

void DatasetAnalysisWidget::on_brush_radius_changed(int) {
    const int r = brush_size_combo_->currentData().toInt();
    canvas_->set_brush_radius(r);
}

void DatasetAnalysisWidget::on_canvas_manual_stroke(const std::vector<std::pair<int, int>>& pixels, bool erase) {
    if (!result_.has_value() || pixels.empty()) return;

    bool changed = false;
    std::set<std::pair<int, int>> next = manual_pixels_;
    if (erase) {
        for (const auto& pt : pixels) {
            if (next.erase(pt) > 0) changed = true;
        }
    } else {
        for (const auto& pt : pixels) {
            if (next.insert(pt).second) changed = true;
        }
    }
    if (!changed) return;

    // Push undo snapshot (keep last 40 steps)
    if (manual_undo_stack_.size() >= 40) {
        manual_undo_stack_.erase(manual_undo_stack_.begin());
    }
    manual_undo_stack_.push_back(manual_pixels_);
    manual_pixels_ = std::move(next);

    // Ensure newly painted regions default to checked
    if (!erase) {
        manual_region_checked_.clear();
    }
    rebuild_candidate_list_preserving_state();
}

void DatasetAnalysisWidget::on_canvas_hover_pixel(int x, int y, bool inside) {
    if (!inside || reference_rgb_.empty() || x < 0 || x >= reference_rgb_.width || y < 0 || y >= reference_rgb_.height) {
        cursor_coord_label_->setText(QStringLiteral("像素：—"));
        return;
    }
    const size_t off = (static_cast<size_t>(y) * static_cast<size_t>(reference_rgb_.width) +
                        static_cast<size_t>(x)) * 3u;
    const double lum = 0.299 * reference_rgb_.data[off] +
                       0.587 * reference_rgb_.data[off + 1] +
                       0.114 * reference_rgb_.data[off + 2];
    cursor_coord_label_->setText(QStringLiteral("(%1, %2) 灰度 %3").arg(x).arg(y).arg(std::llround(lum)));
}

void DatasetAnalysisWidget::on_undo_manual() {
    if (!result_.has_value() || manual_undo_stack_.empty()) return;
    manual_pixels_ = std::move(manual_undo_stack_.back());
    manual_undo_stack_.pop_back();
    rebuild_candidate_list_preserving_state();
}

void DatasetAnalysisWidget::on_clear_manual() {
    if (!result_.has_value() || manual_pixels_.empty()) return;
    if (manual_undo_stack_.size() >= 40) {
        manual_undo_stack_.erase(manual_undo_stack_.begin());
    }
    manual_undo_stack_.push_back(manual_pixels_);
    manual_pixels_.clear();
    manual_region_checked_.clear();
    rebuild_candidate_list_preserving_state();
}

void DatasetAnalysisWidget::on_canvas_zoom_changed(double zoom) {
    zoom_label_->setText(QStringLiteral("%1%").arg(std::llround(zoom * 100.0)));
}

void DatasetAnalysisWidget::set_canvas_view_mode(int mode) {
    if (!result_.has_value() || reference_rgb_.empty()) return;
    if (mode == 2) {
        auto asset = selected_asset();
        if (!asset.has_value() || asset->x.empty()) {
            view_overlay_btn_->setChecked(true);
            canvas_->set_view_mode(DefectViewMode::Overlay);
            return;
        }
        const auto key = selected_centers();
        const auto mpts = active_manual_pixels();
        if (!has_corrected_cache_ || corrected_cache_key_ != key || corrected_cache_manual_ != mpts) {
            corrected_cache_rgb_ = uv::calibration::apply_asset_rgb(reference_rgb_, *asset, asset->domain);
            corrected_cache_key_ = key;
            corrected_cache_manual_ = mpts;
            has_corrected_cache_ = true;
        }
        canvas_->set_view_mode(DefectViewMode::Corrected, &corrected_cache_rgb_);
    } else if (mode == 1) {
        canvas_->set_view_mode(DefectViewMode::Original);
    } else {
        canvas_->set_view_mode(DefectViewMode::Overlay);
    }
}

void DatasetAnalysisWidget::on_kind_filter_changed() {
    if (!result_.has_value()) return;
    const QString target = kind_filter_combo_->currentData().toString();
    for (int i = 0; i < items_->count() && i < static_cast<int>(combined_candidates_.size()); ++i) {
        const auto& c = combined_candidates_[static_cast<size_t>(i)];
        items_->item(i)->setHidden(!target.isEmpty() && QString::fromStdString(c.kind) != target);
    }
}

void DatasetAnalysisWidget::on_canvas_candidate_clicked(int index) {
    if (!result_.has_value() || index < 0 || index >= items_->count()) return;
    if (items_->item(index)->isHidden()) {
        kind_filter_combo_->setCurrentIndex(0);
    }
    items_->setCurrentRow(index);
}

void DatasetAnalysisWidget::on_item_double_clicked(QListWidgetItem* item) {
    const int row = items_->row(item);
    if (row >= 0 && row < items_->count()) {
        canvas_->focus_candidate(row, 6.0);
    }
}

void DatasetAnalysisWidget::update_detail_for_row(int row) {
    if (result_.has_value() && row >= 0 && row < static_cast<int>(combined_candidates_.size())) {
        const auto& c = combined_candidates_[static_cast<size_t>(row)];
        QStringList lvs;
        for (size_t k = 0; k < c.centers.size() && k < c.backgrounds.size(); ++k) {
            lvs << QStringLiteral("%1/%2")
                       .arg(c.centers[k], 0, 'f', 1)
                       .arg(c.backgrounds[k], 0, 'f', 1);
        }
        const QString lv_str = lvs.isEmpty() ? QStringLiteral("—") : lvs.join(QStringLiteral(" · "));
        detail_label_->setText(
            QStringLiteral("(%1, %2) %3 · 置信度 %4 · 中心/背景：%5 · %6")
                .arg(c.x)
                .arg(c.y)
                .arg(kind_display_name(c.kind))
                .arg(c.confidence, 0, 'f', 2)
                .arg(lv_str)
                .arg(QString::fromUtf8(c.reason.c_str())));
    } else {
        detail_label_->setText(QStringLiteral("选中候选后可在此查看中心/背景灰度及检出依据（双击列表项放大查看）。"));
    }
}

void DatasetAnalysisWidget::on_row_changed(int row) {
    if (result_.has_value() && row >= 0 && row < static_cast<int>(combined_candidates_.size())) {
        if (auto_focus_check_->isChecked()) {
            canvas_->focus_candidate(row, 4.0);
        } else {
            canvas_->highlight_candidate(row);
        }
    }
    update_detail_for_row(row);
}

void DatasetAnalysisWidget::on_select_recommended() {
    if (!result_.has_value()) return;
    items_->blockSignals(true);
    for (int i = 0; i < items_->count() && i < static_cast<int>(combined_candidates_.size()); ++i) {
        auto* item = items_->item(i);
        if (item->flags() & Qt::ItemIsUserCheckable) {
            const bool keep = combined_candidates_[static_cast<size_t>(i)].kind != "review";
            item->setCheckState(keep ? Qt::Checked : Qt::Unchecked);
        }
    }
    items_->blockSignals(false);
    on_selection_changed();
}

void DatasetAnalysisWidget::set_all_checked(bool checked) {
    items_->blockSignals(true);
    for (int i = 0; i < items_->count(); ++i) {
        auto* item = items_->item(i);
        if (item->flags() & Qt::ItemIsUserCheckable) {
            item->setCheckState(checked ? Qt::Checked : Qt::Unchecked);
        }
    }
    items_->blockSignals(false);
    on_selection_changed();
}

std::set<int> DatasetAnalysisWidget::checked_indices() const {
    std::set<int> out;
    for (int i = 0; i < items_->count(); ++i) {
        const auto* item = items_->item(i);
        if ((item->flags() & Qt::ItemIsUserCheckable) && item->checkState() == Qt::Checked) {
            out.insert(i);
        }
    }
    return out;
}

std::vector<std::pair<int, int>> DatasetAnalysisWidget::selected_centers() const {
    std::vector<std::pair<int, int>> out;
    if (!result_.has_value()) return out;
    const size_t auto_count = result_->candidates.size();
    for (int i = 0; i < items_->count() && i < static_cast<int>(auto_count); ++i) {
        const auto* item = items_->item(i);
        if ((item->flags() & Qt::ItemIsUserCheckable) && item->checkState() == Qt::Checked) {
            const auto& c = result_->candidates[static_cast<size_t>(i)];
            out.emplace_back(c.x, c.y);
        }
    }
    return out;
}

std::vector<std::pair<int, int>> DatasetAnalysisWidget::active_manual_pixels() const {
    if (!result_.has_value() || manual_pixels_.empty()) return {};

    const size_t auto_count = result_->candidates.size();
    std::set<int32_t> checked_manual_rids;
    for (int i = static_cast<int>(auto_count);
         i < items_->count() && i < static_cast<int>(combined_candidates_.size());
         ++i) {
        const auto* item = items_->item(i);
        if ((item->flags() & Qt::ItemIsUserCheckable) && item->checkState() == Qt::Checked) {
            const auto& c = combined_candidates_[static_cast<size_t>(i)];
            checked_manual_rids.insert(c.y * result_->asset.width + c.x);
        }
    }
    if (checked_manual_rids.empty()) return {};

    // Build empty base with dimensions to reuse exact component grouping
    uv::core::FlatfieldAssetData empty_base;
    empty_base.width = result_->asset.width;
    empty_base.height = result_->asset.height;
    empty_base.domain = result_->asset.domain;
    const std::vector<std::pair<int, int>> all_manual(manual_pixels_.begin(), manual_pixels_.end());
    const auto grouped = uv::calibration::merge_manual_pixels(empty_base, all_manual);

    std::vector<std::pair<int, int>> active;
    active.reserve(grouped.x.size());
    for (size_t i = 0; i < grouped.x.size(); ++i) {
        if (checked_manual_rids.contains(grouped.region[i])) {
            active.emplace_back(grouped.x[i], grouped.y[i]);
        }
    }
    return active;
}

std::optional<uv::core::FlatfieldAssetData> DatasetAnalysisWidget::selected_asset() const {
    if (!result_.has_value()) return std::nullopt;
    const auto chosen = selected_centers();
    const auto mpts = active_manual_pixels();
    if (chosen.empty() && mpts.empty()) return std::nullopt;

    uv::core::FlatfieldAssetData base;
    if (!chosen.empty()) {
        base = uv::calibration::select_soft_regions(result_->asset, chosen);
    } else {
        base.width = result_->asset.width;
        base.height = result_->asset.height;
        base.domain = result_->asset.domain;
        base.source_kind = result_->asset.source_kind;
        base.source_identity = result_->asset.source_identity;
        base.geometry_confirmed = result_->asset.geometry_confirmed;
        base.version = 1;
    }
    return uv::calibration::merge_manual_pixels(base, mpts);
}

void DatasetAnalysisWidget::on_selection_changed() {
    has_corrected_cache_ = false;
    if (!result_.has_value()) {
        selected_count_label_->setText(QStringLiteral("未分析"));
    } else {
        const auto checked = checked_indices();
        sync_canvas_overlay();
        int checkable = 0;
        for (int i = 0; i < items_->count(); ++i) {
            if (items_->item(i)->flags() & Qt::ItemIsUserCheckable) ++checkable;
        }
        const auto asset = selected_asset();
        const size_t pixel_total = asset.has_value() ? asset->x.size() : 0;
        const size_t manual_px = active_manual_pixels().size();
        QString label_text = QStringLiteral("已选 %1 / %2 项 · %3 像素")
                                 .arg(checked.size())
                                 .arg(checkable)
                                 .arg(pixel_total);
        if (manual_px > 0) {
            label_text += QStringLiteral("（含手动 %1 px）").arg(manual_px);
        }
        selected_count_label_->setText(label_text);
        if (view_corrected_btn_->isChecked()) {
            set_canvas_view_mode(2);
        }
    }
    update_controls();
    emit state_changed();
}

void DatasetAnalysisWidget::update_controls() {
    const bool busy = (worker_ != nullptr);
    const bool has_datasets = !dataset_paths_.empty();
    const bool has_sel = dataset_table_->selectionModel() && !dataset_table_->selectionModel()->selectedRows().isEmpty();
    const auto asset = busy ? std::nullopt : selected_asset();
    const bool has_asset = asset.has_value() && !asset->x.empty();

    analysis_progress_->setVisible(busy);
    toggle_dataset_btn_->setEnabled(!busy);
    add_button_->setEnabled(!busy);
    remove_button_->setEnabled(!busy && has_sel);
    clear_button_->setEnabled(!busy && has_datasets);
    sample_spin_->setEnabled(!busy);
    dataset_table_->setEnabled(!busy);

    run_button_->setEnabled(busy || has_datasets);
    run_button_->setText(busy ? QStringLiteral("取消分析") : QStringLiteral("开始分析"));
    set_button_role(run_button_, busy ? "danger" : "primary");

    const bool has_canvas = result_.has_value() && !busy;
    tool_pan_btn_->setEnabled(has_canvas);
    tool_paint_btn_->setEnabled(has_canvas);
    tool_erase_btn_->setEnabled(has_canvas && !manual_pixels_.empty());
    brush_size_combo_->setEnabled(has_canvas);
    undo_manual_btn_->setEnabled(has_canvas && !manual_undo_stack_.empty());
    clear_manual_btn_->setEnabled(has_canvas && !manual_pixels_.empty());

    view_overlay_btn_->setEnabled(has_canvas);
    view_original_btn_->setEnabled(has_canvas);
    view_corrected_btn_->setEnabled(has_canvas && has_asset);
    zoom_out_btn_->setEnabled(has_canvas);
    zoom_in_btn_->setEnabled(has_canvas);
    fit_button_->setEnabled(has_canvas);
    actual_button_->setEnabled(has_canvas);
    auto_focus_check_->setEnabled(has_canvas);
    auto_contrast_check_->setEnabled(has_canvas);
    kind_filter_combo_->setEnabled(has_canvas);

    bool checkable_exists = false;
    for (int i = 0; i < items_->count(); ++i) {
        if (items_->item(i)->flags() & Qt::ItemIsUserCheckable) {
            checkable_exists = true;
            break;
        }
    }
    select_recommended_btn_->setEnabled(!busy && checkable_exists);
    select_all_button_->setEnabled(!busy && checkable_exists);
    unselect_all_button_->setEnabled(!busy && checkable_exists);
    preview_button_->setEnabled(has_asset);
    save_button_->setEnabled(has_asset);
    forward_button_->setEnabled(has_asset);
}

std::pair<QString, bool> DatasetAnalysisWidget::status_badge_text() const {
    if (worker_) return {QStringLiteral("分析中…"), false};
    if (result_.has_value()) {
        const auto asset = selected_asset();
        const auto checked = checked_indices();
        if (asset.has_value() && !asset->x.empty()) {
            return {QStringLiteral("已选 %1 项 · %2 px").arg(checked.size()).arg(asset->x.size()), true};
        }
        return {QStringLiteral("已分析 · 未勾选"), false};
    }
    if (!dataset_paths_.empty()) {
        return {QStringLiteral("%1 组待分析").arg(dataset_paths_.size()), false};
    }
    return {QStringLiteral("未开始"), false};
}

void DatasetAnalysisWidget::on_preview_effect() {
    auto asset = selected_asset();
    if (!asset.has_value()) return;
    FlatfieldReplayDialog dlg(this, asset, reference_rgb_, output_root_);
    dlg.exec();
}

void DatasetAnalysisWidget::on_save_npz() {
    auto asset = selected_asset();
    if (!asset.has_value()) return;
    std::error_code ec;
    std::filesystem::create_directories(output_root_, ec);
    const QString def_path = QString::fromStdWString((output_root_ / "flatfield.npz").wstring());
    const QString name = QFileDialog::getSaveFileName(
        this, QStringLiteral("保存校正包 NPZ"), def_path, QStringLiteral("校正包 (*.npz)"));
    if (name.isEmpty()) return;
    std::filesystem::path p(name.toStdWString());
    if (p.extension() != ".npz" && p.extension() != ".NPZ") {
        p.replace_extension(".npz");
    }
    try {
        uv::core::save_flatfield_npz(p, *asset);
        status_label_->setText(QStringLiteral("已保存校正包 NPZ：") + QString::fromStdWString(p.wstring()));
    } catch (const std::exception& ex) {
        QMessageBox::warning(this, QStringLiteral("保存 NPZ 失败"), QString::fromUtf8(ex.what()));
    }
}

void DatasetAnalysisWidget::on_forward_to_deploy() {
    auto asset = selected_asset();
    if (!asset.has_value()) return;
    const auto checked = checked_indices();
    const size_t manual_px = active_manual_pixels().size();
    QString label = QStringLiteral("来自数据集分析（%1 个区域 · %2 像素")
                        .arg(checked.size())
                        .arg(asset->x.size());
    if (manual_px > 0) {
        label += QStringLiteral("，含手动 %1 像素").arg(manual_px);
    }
    label += QStringLiteral("）");
    emit asset_ready_for_deploy(*asset, label);
}

}  // namespace uv::ui
