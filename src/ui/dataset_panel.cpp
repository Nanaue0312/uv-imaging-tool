#include "ui/dataset_panel.h"

#include "ui/calibration_deploy.h"
#include "ui/dataset_analysis.h"
#include "ui/rhi_video_widget.h"
#include "ui/theme.h"
#include "ui/usb_pu_control_widget.h"

#include <QButtonGroup>
#include <QComboBox>
#include <QDesktopServices>
#include <QDoubleSpinBox>
#include <QFrame>
#include <QHBoxLayout>
#include <QLabel>
#include <QLineEdit>
#include <QMessageBox>
#include <QProgressBar>
#include <QPushButton>
#include <QScrollArea>
#include <QStackedWidget>
#include <QToolButton>
#include <QUrl>
#include <QVBoxLayout>

#include <algorithm>
#include <cmath>

namespace uv::ui {

namespace {

struct CapturePreset {
    const char* label;
    const char* slug;
};

constexpr CapturePreset kCapturePresets[] = {
    {"均匀暗场（低亮）", "uniform_dark"},
    {"均匀中灰（中亮）", "uniform_mid"},
    {"均匀亮场（高亮）", "uniform_bright"},
    {"暗盖 / 零光（dark）", "dark_cap"},
    {"自定义名称…", ""},
};

QString sanitize_capture_label(const QString& raw) {
    QString out;
    out.reserve(raw.size());
    for (const QChar c : raw.trimmed()) {
        if (c.isLetterOrNumber() || c == QLatin1Char('_') || c == QLatin1Char('-')) {
            out.append(c);
        } else if (c.isSpace()) {
            out.append(QLatin1Char('_'));
        }
    }
    return out;
}

}  // namespace

DatasetPanel::DatasetPanel(const std::filesystem::path& output_root,
                           uv::media::CapturePipeline* pipeline,
                           QWidget* parent)
    : QWidget(parent),
      output_root_(output_root),
      pipeline_(pipeline) {
    auto* root = new QVBoxLayout(this);
    root->setContentsMargins(10, 8, 10, 8);
    root->setSpacing(8);

    build_stepper();
    auto* stepper_bar = new QFrame(this);
    set_widget_property(stepper_bar, "role", "panelCard");
    auto* step_row = new QHBoxLayout(stepper_bar);
    step_row->setContentsMargins(8, 6, 8, 6);
    step_row->setSpacing(6);
    for (int i = 0; i < 3; ++i) {
        step_row->addWidget(step_buttons_[i], 1);
        if (i < 2) {
            auto* arrow = new QLabel(QStringLiteral("→"), stepper_bar);
            arrow->setAlignment(Qt::AlignCenter);
            set_label_role(arrow, "muted");
            step_row->addWidget(arrow);
        }
    }
    root->addWidget(stepper_bar);

    stack_ = new QStackedWidget(this);
    stack_->addWidget(build_capture_page());

    analysis_widget_ = new DatasetAnalysisWidget(output_root_, this);
    deploy_widget_ = new CalibrationDeployWidget(output_root_, this);
    stack_->addWidget(analysis_widget_);
    stack_->addWidget(deploy_widget_);
    root->addWidget(stack_, 1);

    connect(analysis_widget_, &DatasetAnalysisWidget::asset_ready_for_deploy,
            this, &DatasetPanel::on_asset_ready_for_deploy);
    connect(analysis_widget_, &DatasetAnalysisWidget::busy_changed,
            this, [this](bool) { update_controls(); });
    connect(analysis_widget_, &DatasetAnalysisWidget::state_changed,
            this, [this]() { update_step_badges(); });

    connect(deploy_widget_, &CalibrationDeployWidget::busy_changed,
            this, [this](bool) { update_controls(); });
    connect(deploy_widget_, &CalibrationDeployWidget::state_changed,
            this, [this]() { update_step_badges(); });
    connect(deploy_widget_, &CalibrationDeployWidget::return_to_preview_requested,
            this, &DatasetPanel::on_return_to_preview);

    capture_timer_.setInterval(100);
    connect(&capture_timer_, &QTimer::timeout, this, &DatasetPanel::on_capture_poll);

    set_step(0);
    update_controls();
}

DatasetPanel::~DatasetPanel() {
    stop_all_tasks();
}

void DatasetPanel::build_stepper() {
    step_group_ = new QButtonGroup(this);
    step_group_->setExclusive(true);

    const char* titles[3] = {
        "① 采集无损帧集",
        "② 多数据集分析与复核",
        "③ 板端转换与 ADB 部署",
    };
    for (int i = 0; i < 3; ++i) {
        auto* btn = new QToolButton(this);
        btn->setCheckable(true);
        btn->setToolButtonStyle(Qt::ToolButtonTextOnly);
        btn->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Fixed);
        btn->setMinimumHeight(34);
        btn->setText(QString::fromUtf8(titles[i]));
        set_widget_property(btn, "stepTab", "true");
        step_group_->addButton(btn, i);
        step_buttons_[i] = btn;
    }
    connect(step_group_, &QButtonGroup::idClicked, this, &DatasetPanel::on_step_selected);
}

QWidget* DatasetPanel::build_capture_page() {
    auto* page = new QWidget(this);
    auto* layout = new QVBoxLayout(page);
    layout->setContentsMargins(0, 0, 0, 0);
    layout->setSpacing(8);

    // Top main row: Left preview card | Right scrollable USB PU control sidebar
    auto* top_row = new QHBoxLayout();
    top_row->setSpacing(10);

    // Preview card
    auto* preview_card = new QFrame(page);
    set_widget_property(preview_card, "role", "panelCard");
    auto* preview_layout = new QVBoxLayout(preview_card);
    preview_layout->setContentsMargins(8, 8, 8, 8);
    preview_layout->setSpacing(6);

    preview_widget_ = new RhiVideoWidget(preview_card);
    preview_widget_->setMinimumSize(480, 300);
    preview_layout->addWidget(preview_widget_, 1);

    auto* status_row = new QHBoxLayout();
    status_row->setSpacing(10);
    preview_info_label_ = new QLabel(QStringLiteral("画面：未打开（请先在顶部栏打开相机或 RTSP 流）"), preview_card);
    set_label_role(preview_info_label_, "muted");
    capture_status_label_ = new QLabel(QStringLiteral("就绪：建议采集 2~3 组不同均匀亮度画面（无损视频）"), preview_card);
    set_label_role(capture_status_label_, "statusSuccess");
    status_row->addWidget(preview_info_label_, 1);
    status_row->addWidget(capture_status_label_, 2);
    preview_layout->addLayout(status_row);

    capture_progress_ = new QProgressBar(preview_card);
    capture_progress_->setRange(0, 1000);
    capture_progress_->setVisible(false);
    preview_layout->addWidget(capture_progress_);
    top_row->addWidget(preview_card, 1);

    // Right: Scrollable USB PU hardware control panel (matches Tab 0 sidebar)
    auto* pu_scroll = new QScrollArea(page);
    pu_scroll->setWidgetResizable(true);
    pu_scroll->setFixedWidth(320);
    pu_scroll->setFrameShape(QFrame::NoFrame);
    pu_scroll->viewport()->setAutoFillBackground(false);

    auto* pu_container = new QWidget(pu_scroll);
    pu_container->setAutoFillBackground(false);
    auto* pu_layout = new QVBoxLayout(pu_container);
    pu_layout->setContentsMargins(0, 0, 4, 0);
    pu_layout->setSpacing(8);

    pu_control_widget_ = new UsbPuControlWidget(pu_container);
    connect(pu_control_widget_, &UsbPuControlWidget::control_applied,
            this, &DatasetPanel::usb_pu_control_changed);
    pu_layout->addWidget(pu_control_widget_);
    pu_layout->addStretch(1);

    pu_scroll->setWidget(pu_container);
    top_row->addWidget(pu_scroll);
    layout->addLayout(top_row, 1);

    // Control strip
    auto* ctrl_card = new QFrame(page);
    set_widget_property(ctrl_card, "role", "panelCard");
    auto* ctrl_layout = new QVBoxLayout(ctrl_card);
    ctrl_layout->setContentsMargins(10, 8, 10, 8);
    ctrl_layout->setSpacing(6);

    auto* row1 = new QHBoxLayout();
    row1->setSpacing(8);
    row1->addWidget(new QLabel(QStringLiteral("光照状态预设："), ctrl_card));
    preset_combo_ = new QComboBox(ctrl_card);
    for (const auto& p : kCapturePresets) {
        preset_combo_->addItem(QString::fromUtf8(p.label), QString::fromUtf8(p.slug));
    }
    connect(preset_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &DatasetPanel::on_capture_preset_changed);

    custom_name_edit_ = new QLineEdit(ctrl_card);
    custom_name_edit_->setPlaceholderText(QStringLiteral("可选：帧集名称后缀（仅字母/数字/_/-）"));
    custom_name_edit_->setText(QStringLiteral("uniform_dark"));
    connect(custom_name_edit_, &QLineEdit::textChanged, this, &DatasetPanel::on_capture_name_edited);

    row1->addWidget(preset_combo_);
    row1->addWidget(custom_name_edit_, 1);
    row1->addWidget(new QLabel(QStringLiteral("采集时长 (秒)："), ctrl_card));
    duration_spin_ = new QDoubleSpinBox(ctrl_card);
    duration_spin_->setRange(1.0, 120.0);
    duration_spin_->setSingleStep(1.0);
    duration_spin_->setDecimals(1);
    duration_spin_->setValue(5.0);
    row1->addWidget(duration_spin_);

    capture_button_ = new QPushButton(QStringLiteral("开始采集无损帧集"), ctrl_card);
    set_button_role(capture_button_, "primary");
    connect(capture_button_, &QPushButton::clicked, this, &DatasetPanel::on_toggle_capture);
    row1->addWidget(capture_button_);

    open_root_button_ = new QPushButton(QStringLiteral("打开保存目录"), ctrl_card);
    set_button_role(open_root_button_, "subtle");
    connect(open_root_button_, &QPushButton::clicked, this, &DatasetPanel::on_open_capture_root);
    row1->addWidget(open_root_button_);

    go_analysis_button_ = new QPushButton(QStringLiteral("前往多数据集分析 →"), ctrl_card);
    set_button_role(go_analysis_button_, "success");
    connect(go_analysis_button_, &QPushButton::clicked, this, &DatasetPanel::on_go_to_analysis);
    row1->addWidget(go_analysis_button_);
    ctrl_layout->addLayout(row1);

    // Session captured chips bar
    chips_bar_ = new QFrame(ctrl_card);
    chips_layout_ = new QHBoxLayout(chips_bar_);
    chips_layout_->setContentsMargins(0, 2, 0, 0);
    chips_layout_->setSpacing(6);
    chips_empty_label_ = new QLabel(
        QStringLiteral("本次采集的帧集将自动加入「② 多数据集分析与复核」列表。"), chips_bar_);
    set_label_role(chips_empty_label_, "muted");
    chips_layout_->addWidget(chips_empty_label_);
    chips_layout_->addStretch(1);
    ctrl_layout->addWidget(chips_bar_);

    layout->addWidget(ctrl_card);
    return page;
}

void DatasetPanel::set_output_root(const std::filesystem::path& root) {
    output_root_ = root;
    if (analysis_widget_) analysis_widget_->set_output_root(root);
    if (deploy_widget_) deploy_widget_->set_output_root(root);
}

void DatasetPanel::set_source_context(bool stream_open,
                                      const std::string& source_kind,
                                      const std::optional<std::string>& source_identity) {
    stream_open_ = stream_open;
    source_kind_ = source_kind;
    source_identity_ = source_identity;
    if (!stream_open && active_capture_) {
        stop_capture("画面流已关闭，采集提前结束");
    }
    if (!stream_open) {
        preview_info_label_->setText(QStringLiteral("画面：未打开（请先在顶部栏打开相机或 RTSP 流）"));
    }
    update_controls();
}

void DatasetPanel::set_preview_pause_resume_hooks(std::function<bool()> pause_hook,
                                                  std::function<void()> resume_hook) {
    if (deploy_widget_) {
        deploy_widget_->set_preview_pause_resume_hooks(std::move(pause_hook), std::move(resume_hook));
    }
}

void DatasetPanel::set_usb_pu_states(
    const std::map<std::string, uv::platform::PuControlState>& states) {
    if (pu_control_widget_) {
        pu_control_widget_->set_states(states);
    }
}

void DatasetPanel::sync_usb_pu_control(const std::string& key, bool enabled, double value) {
    if (pu_control_widget_) {
        pu_control_widget_->sync_control_value(key, enabled, value);
    }
}

void DatasetPanel::present_preview(const std::shared_ptr<const uv::media::PreviewFrame>& frame) {
    if (!frame || frame->pixels.empty() || !preview_widget_) return;
    if (stack_->currentIndex() != 0) return;  // Skip GPU upload when Step 0 is hidden
    const auto fmt = (frame->channels == 1) ? VideoPixelFormat::Gray8 : VideoPixelFormat::Rgba8;
    const int stride = frame->width * frame->channels;
    preview_widget_->present_frame(frame->pixels.data(), frame->width, frame->height, stride, fmt);
    preview_info_label_->setText(
        QStringLiteral("画面：%1×%2 · %3 FPS · 无损直采通道")
            .arg(frame->width)
            .arg(frame->height)
            .arg(frame->live_fps, 0, 'f', 1));
}

void DatasetPanel::clear_preview() {
    if (preview_widget_) preview_widget_->clear_frame();
}

bool DatasetPanel::is_busy() const {
    return active_capture_ != nullptr ||
           (analysis_widget_ && analysis_widget_->is_busy()) ||
           (deploy_widget_ && deploy_widget_->is_busy());
}

bool DatasetPanel::confirm_discard(QWidget* parent) {
    if (!is_busy()) return true;
    const auto reply = QMessageBox::question(
        parent ? parent : this,
        QStringLiteral("确认中断任务"),
        QStringLiteral("「画面采集与校正」仍有正在进行的采集、分析或部署任务，确定要中断并关闭吗？"),
        QMessageBox::Yes | QMessageBox::No,
        QMessageBox::No);
    if (reply != QMessageBox::Yes) return false;
    stop_all_tasks();
    return true;
}

void DatasetPanel::stop_all_tasks() {
    if (active_capture_) {
        stop_capture("窗口关闭，采集已停止");
    }
    if (analysis_widget_) {
        analysis_widget_->cancel_if_running();
    }
}

void DatasetPanel::set_step(int step_index) {
    step_index = std::clamp(step_index, 0, 2);
    stack_->setCurrentIndex(step_index);
    if (step_buttons_[step_index]) {
        step_buttons_[step_index]->setChecked(true);
    }
    if (step_index == 2 && deploy_widget_) {
        deploy_widget_->ensure_devices_loaded();
    }
    update_step_badges();
}

void DatasetPanel::on_step_selected(int step_index) {
    if (active_capture_ && step_index != 0) {
        QMessageBox::information(this, QStringLiteral("正在采集帧集"),
                                 QStringLiteral("请先等待当前无损视频采集结束或点击「停止采集」。"));
        step_buttons_[0]->setChecked(true);
        return;
    }
    set_step(step_index);
}

void DatasetPanel::on_capture_preset_changed(int index) {
    if (index < 0 || index >= preset_combo_->count()) return;
    const QString slug = preset_combo_->itemData(index).toString();
    if (!slug.isEmpty()) {
        custom_name_edit_->setText(slug);
    } else {
        custom_name_edit_->clear();
        custom_name_edit_->setFocus();
    }
}

void DatasetPanel::on_capture_name_edited() {
    // No-op beyond allowing live edit; sanitized when capture starts.
}

void DatasetPanel::on_toggle_capture() {
    if (active_capture_) {
        stop_capture();
    } else {
        start_capture();
    }
}

void DatasetPanel::start_capture() {
    if (!stream_open_ || !pipeline_ || !pipeline_->is_running()) {
        QMessageBox::warning(this, QStringLiteral("未打开画面"),
                             QStringLiteral("请先在顶部工具栏打开 USB 相机、RTSP 流或合成测试流，再开始无损采集。"));
        return;
    }
    if (active_capture_) return;

    const double duration = duration_spin_->value();
    const QString label = sanitize_capture_label(custom_name_edit_->text());
    try {
        std::filesystem::create_directories(output_root_);
        const std::string tag = label.isEmpty() ? std::string("capture") : label.toStdString();
        const auto capture_dir = uv::calibration::next_capture_directory(output_root_, tag);

        auto cap = std::make_shared<uv::calibration::FrameCapture>(
            capture_dir, duration, source_kind_, source_identity_, /*capacity=*/64);
        cap->start();
        active_capture_ = cap;
        capture_duration_sec_ = duration;
        pipeline_->set_raw_frame_tap(cap);

        capture_progress_->setRange(0, 1000);
        capture_progress_->setValue(0);
        capture_progress_->setVisible(true);
        capture_timer_.start();
        emit capture_state_changed(true);
        emit status_message(
            QStringLiteral("正在采集无损视频帧集 → %1").arg(QString::fromStdWString(capture_dir.filename().wstring())),
            3000);
        update_controls();
    } catch (const std::exception& ex) {
        QMessageBox::warning(this, QStringLiteral("无法开始采集"), QString::fromUtf8(ex.what()));
    }
}

void DatasetPanel::stop_capture(const std::string& error) {
    if (!active_capture_) return;
    capture_timer_.stop();
    if (pipeline_) {
        pipeline_->clear_raw_frame_tap();
    }
    auto cap = std::move(active_capture_);
    cap->finish(error);
    cap->wait();
    finalize_capture(cap);
}

void DatasetPanel::on_capture_poll() {
    if (!active_capture_) {
        capture_timer_.stop();
        return;
    }
    const auto st = active_capture_->stats();
    const double elapsed = active_capture_->elapsed_seconds();
    const double ratio = (capture_duration_sec_ > 0.0)
        ? std::clamp(elapsed / capture_duration_sec_, 0.0, 1.0)
        : 0.0;
    capture_progress_->setValue(static_cast<int>(std::lround(ratio * 1000.0)));
    capture_status_label_->setText(
        QStringLiteral("采集中：%1 / %2 秒 · 已写 %3 帧 · 待写 %4 · 采集 %5 FPS")
            .arg(elapsed, 0, 'f', 1)
            .arg(capture_duration_sec_, 0, 'f', 1)
            .arg(st.saved_frames)
            .arg(st.pending_frames)
            .arg(st.capture_fps, 0, 'f', 1));

    const std::string err = active_capture_->error();
    if (!err.empty()) {
        stop_capture(err);
        return;
    }
    if (!active_capture_->is_running() || elapsed >= capture_duration_sec_) {
        stop_capture();
    }
}

void DatasetPanel::finalize_capture(const std::shared_ptr<uv::calibration::FrameCapture>& cap) {
    capture_progress_->setVisible(false);
    emit capture_state_changed(false);

    const std::string err = cap->error();
    const int saved = static_cast<int>(cap->saved_count());
    const double elapsed = cap->elapsed_seconds();
    const auto dir = cap->directory();

    if (!err.empty()) {
        set_label_role(capture_status_label_, "statusWarning");
        capture_status_label_->setText(
            QStringLiteral("采集中断（已保存 %1 帧）：%2")
                .arg(saved)
                .arg(QString::fromUtf8(err.c_str())));
    } else if (saved <= 0) {
        set_label_role(capture_status_label_, "statusWarning");
        capture_status_label_->setText(QStringLiteral("采集完成，但未收到符合 1920×1080 的视频帧。"));
    } else {
        set_label_role(capture_status_label_, "statusSuccess");
        capture_status_label_->setText(
            QStringLiteral("✓ 已保存 %1 帧无损视频（耗时 %2 秒）→ %3")
                .arg(saved)
                .arg(elapsed, 0, 'f', 1)
                .arg(QString::fromStdWString(dir.filename().wstring())));
        add_session_chip(dir, saved);
        if (analysis_widget_) {
            analysis_widget_->add_paths({dir});
        }
        emit status_message(
            QStringLiteral("帧集已保存并自动加入分析列表：%1（%2 帧）")
                .arg(QString::fromStdWString(dir.filename().wstring()))
                .arg(saved),
            4000);
    }
    update_controls();
}

void DatasetPanel::add_session_chip(const std::filesystem::path& directory, int saved_frames) {
    session_captures_.push_back(CapturedChip{directory, saved_frames});
    rebuild_session_chips();
}

void DatasetPanel::remove_session_chip(const std::filesystem::path& directory) {
    session_captures_.erase(
        std::remove_if(session_captures_.begin(), session_captures_.end(),
                       [&](const CapturedChip& c) { return c.path == directory; }),
        session_captures_.end());
    if (analysis_widget_) {
        analysis_widget_->remove_path(directory);
    }
    rebuild_session_chips();
    update_step_badges();
}

void DatasetPanel::rebuild_session_chips() {
    while (chips_layout_->count() > 0) {
        auto* item = chips_layout_->takeAt(0);
        if (item->widget() && item->widget() != chips_empty_label_) {
            item->widget()->deleteLater();
        }
        delete item;
    }

    if (session_captures_.empty()) {
        chips_empty_label_->setVisible(true);
        chips_layout_->addWidget(chips_empty_label_);
        chips_layout_->addStretch(1);
        return;
    }
    chips_empty_label_->setVisible(false);

    auto* prefix = new QLabel(QStringLiteral("已采帧集："), chips_bar_);
    set_label_role(prefix, "muted");
    chips_layout_->addWidget(prefix);

    for (const auto& chip : session_captures_) {
        auto* box = new QFrame(chips_bar_);
        set_widget_property(box, "role", "infoCard");
        auto* row = new QHBoxLayout(box);
        row->setContentsMargins(6, 2, 4, 2);
        row->setSpacing(4);
        const QString name = QString::fromStdWString(chip.path.filename().wstring());
        auto* lbl = new QLabel(QStringLiteral("%1 (%2 帧)").arg(name).arg(chip.saved_frames), box);
        lbl->setToolTip(QString::fromStdWString(chip.path.wstring()));
        auto* rm = new QToolButton(box);
        rm->setText(QStringLiteral("×"));
        rm->setAutoRaise(true);
        rm->setToolTip(QStringLiteral("从分析列表移除（不删除磁盘文件）"));
        const auto dir_copy = chip.path;
        connect(rm, &QToolButton::clicked, this, [this, dir_copy]() { remove_session_chip(dir_copy); });
        row->addWidget(lbl);
        row->addWidget(rm);
        chips_layout_->addWidget(box);
    }
    chips_layout_->addStretch(1);
}

void DatasetPanel::on_open_capture_root() {
    std::error_code ec;
    std::filesystem::create_directories(output_root_, ec);
    QDesktopServices::openUrl(QUrl::fromLocalFile(QString::fromStdWString(output_root_.wstring())));
}

void DatasetPanel::on_go_to_analysis() {
    set_step(1);
}

void DatasetPanel::on_asset_ready_for_deploy(const uv::core::FlatfieldAssetData& asset,
                                             const QString& label) {
    if (deploy_widget_) {
        deploy_widget_->load_asset_object(asset, label);
    }
    set_step(2);
}

void DatasetPanel::on_return_to_preview() {
    set_step(0);
}

void DatasetPanel::update_controls() {
    const bool capturing = (active_capture_ != nullptr);
    preset_combo_->setEnabled(!capturing);
    custom_name_edit_->setEnabled(!capturing);
    duration_spin_->setEnabled(!capturing);

    capture_button_->setEnabled(capturing || stream_open_);
    capture_button_->setText(capturing ? QStringLiteral("停止采集") : QStringLiteral("开始采集无损帧集"));
    set_button_role(capture_button_, capturing ? "danger" : "primary");
    go_analysis_button_->setEnabled(!capturing);

    update_step_badges();
}

void DatasetPanel::update_step_badges() {
    QString s0;
    if (active_capture_) {
        s0 = QStringLiteral("① 采集无损帧集  [采集中…]");
    } else if (!session_captures_.empty()) {
        s0 = QStringLiteral("① 采集无损帧集  [本次 %1 组]").arg(session_captures_.size());
    } else {
        s0 = QStringLiteral("① 采集无损帧集");
    }
    step_buttons_[0]->setText(s0);

    if (analysis_widget_) {
        const auto [badge, done] = analysis_widget_->status_badge_text();
        step_buttons_[1]->setText(
            QStringLiteral("② 多数据集分析与复核  [%1%2]").arg(done ? QStringLiteral("✓ ") : QString()).arg(badge));
    }
    if (deploy_widget_) {
        const auto [badge, done] = deploy_widget_->status_badge_text();
        step_buttons_[2]->setText(
            QStringLiteral("③ 板端转换与 ADB 部署  [%1%2]").arg(done ? QStringLiteral("✓ ") : QString()).arg(badge));
    }
}

}  // namespace uv::ui
