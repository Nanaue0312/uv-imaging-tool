#include "ui/main_window.h"

#include "core/version.h"
#include "media/recording_types.h"
#include "ui/dac_panel.h"
#include "ui/dataset_panel.h"
#include "ui/results_dialog.h"
#include "ui/rhi_video_widget.h"
#include "ui/theme.h"
#include "ui/usb_pu_control_widget.h"

#include <QCameraFormat>
#include <QCheckBox>
#include <QCloseEvent>
#include <QComboBox>
#include <QCoreApplication>
#include <QDoubleSpinBox>
#include <QFileDialog>
#include <QFormLayout>
#include <QFrame>
#include <QGridLayout>
#include <QGroupBox>
#include <QHBoxLayout>
#include <QLabel>
#include <QLineEdit>
#include <QMediaDevices>
#include <QMessageBox>
#include <QProgressBar>
#include <QPushButton>
#include <QScrollArea>
#include <QSpinBox>
#include <QStatusBar>
#include <QTabWidget>
#include <QVBoxLayout>
#if QT_CONFIG(permissions)
#include <QPermissions>
#endif

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <set>
#include <vector>

namespace uv::ui {

MainWindow::MainWindow(const uv::core::AppConfig& config, QWidget* parent)
    : QMainWindow(parent),
      config_(config),
      pipeline_(std::make_unique<uv::media::CapturePipeline>(this)),
      analysis_worker_(std::make_unique<uv::media::VideoAnalysisWorker>(this)) {
    setWindowTitle(QStringLiteral("UV Image 工具集 v%1 (%2)")
                       .arg(QString::fromUtf8(uv::core::kAppVersion.data(),
                                              static_cast<qsizetype>(uv::core::kAppVersion.size())),
                            QString::fromUtf8(uv::core::kAppGitSha.data(),
                                              static_cast<qsizetype>(uv::core::kAppGitSha.size()))));
    resize(1360, 840);
    build_ui();

    pipeline_->set_detection_settings(config_.detection);

    connect(pipeline_.get(), &uv::media::CapturePipeline::preview_ready,
            this, &MainWindow::on_preview_ready, Qt::QueuedConnection);
    connect(pipeline_.get(), &uv::media::CapturePipeline::decode_info_changed,
            this, [this](const QString& txt) { decode_info_label_->setText(txt); }, Qt::QueuedConnection);
    connect(pipeline_.get(), &uv::media::CapturePipeline::encode_info_changed,
            this, [this](const QString& txt) { encode_info_label_->setText(txt); }, Qt::QueuedConnection);
    connect(pipeline_.get(), &uv::media::CapturePipeline::recording_finished,
            this, &MainWindow::on_recording_finished, Qt::QueuedConnection);
    connect(pipeline_.get(), &uv::media::CapturePipeline::error_occurred,
            this, [this](const QString& msg) {
                statusBar()->showMessage(msg, 6000);
                QMessageBox::warning(this, QStringLiteral("采集/检测错误"), msg);
                update_control_states();
            }, Qt::QueuedConnection);

    connect(analysis_worker_.get(), &uv::media::VideoAnalysisWorker::progress_changed,
            this, &MainWindow::on_video_analysis_progress, Qt::QueuedConnection);
    connect(analysis_worker_.get(), &uv::media::VideoAnalysisWorker::finished,
            this, &MainWindow::on_video_analysis_finished, Qt::QueuedConnection);
    connect(analysis_worker_.get(), &uv::media::VideoAnalysisWorker::failed,
            this, &MainWindow::on_video_analysis_failed, Qt::QueuedConnection);

    hotplug_watcher_ = new uv::platform::DeviceHotplugWatcher(this, this);
    connect(hotplug_watcher_, &uv::platform::DeviceHotplugWatcher::devices_changed,
            this, &MainWindow::refresh_devices);

    elapsed_timer_.setInterval(100);
    connect(&elapsed_timer_, &QTimer::timeout, this, &MainWindow::update_recording_elapsed);

    refresh_devices();
    update_control_states();
}

MainWindow::~MainWindow() {
    if (pipeline_) {
        pipeline_->stop();
    }
    if (analysis_worker_) {
        analysis_worker_->cancel();
    }
}

bool MainWindow::nativeEvent(const QByteArray& eventType, void* message, qintptr* result) {
    if (hotplug_watcher_) {
        hotplug_watcher_->handle_native_event(eventType, message);
    }
    return QMainWindow::nativeEvent(eventType, message, result);
}

void MainWindow::closeEvent(QCloseEvent* event) {
    if (dac_panel_ && !dac_panel_->confirm_close(this)) {
        event->ignore();
        return;
    }
    if (dataset_panel_ && !dataset_panel_->confirm_discard(this)) {
        event->ignore();
        return;
    }
    save_config_silent();
    if (dac_panel_) {
        dac_panel_->close_connection();
    }
    if (dataset_panel_) {
        dataset_panel_->stop_all_tasks();
    }
    if (pipeline_) {
        pipeline_->stop();
    }
    if (analysis_worker_) {
        analysis_worker_->cancel();
    }
    QMainWindow::closeEvent(event);
}

void MainWindow::build_ui() {
    auto* central = new QWidget(this);
    auto* root = new QVBoxLayout(central);
    root->setContentsMargins(10, 8, 10, 8);
    root->setSpacing(8);

    // Top shared device toolbar
    auto* top_card = new QFrame(central);
    set_widget_property(top_card, "role", QStringLiteral("panelCard"));
    auto* top_layout = new QHBoxLayout(top_card);
    top_layout->setContentsMargins(10, 7, 10, 7);
    top_layout->setSpacing(8);

    source_mode_combo_ = new QComboBox(top_card);
    source_mode_combo_->addItem(QStringLiteral("USB 相机"), QStringLiteral("usb"));
    source_mode_combo_->addItem(QStringLiteral("RTSP 流"), QStringLiteral("rtsp"));
    source_mode_combo_->setMinimumWidth(132);
    source_mode_combo_->setSizeAdjustPolicy(QComboBox::AdjustToContents);
    connect(source_mode_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &MainWindow::on_source_mode_changed);

    device_combo_ = new QComboBox(top_card);
    device_combo_->setMinimumWidth(260);
    device_combo_->setSizeAdjustPolicy(QComboBox::AdjustToMinimumContentsLengthWithIcon);
    device_combo_->setMinimumContentsLength(22);
    connect(device_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &MainWindow::on_usb_device_changed);

    resolution_combo_ = new QComboBox(top_card);
    resolution_combo_->setMinimumWidth(150);
    resolution_combo_->setSizeAdjustPolicy(QComboBox::AdjustToContents);
    connect(resolution_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &MainWindow::on_usb_resolution_changed);

    rtsp_edit_ = new QLineEdit(top_card);
    rtsp_edit_->setPlaceholderText(QStringLiteral("rtsp://host:port/stream（凭据仅存内存，绝不落盘）"));
    rtsp_edit_->setMinimumWidth(360);
    rtsp_edit_->setVisible(false);

    refresh_btn_ = new QPushButton(QStringLiteral("刷新设备"), top_card);
    connect(refresh_btn_, &QPushButton::clicked, this, &MainWindow::refresh_devices);

    open_close_btn_ = new QPushButton(QStringLiteral("打开画面"), top_card);
    set_button_role(open_close_btn_, "primary");
    connect(open_close_btn_, &QPushButton::clicked, this, &MainWindow::toggle_stream);

    active_res_label_ = new QLabel(QString(), top_card);
    set_label_role(active_res_label_, "muted");
    active_res_label_->setVisible(false);

    fps_label_ = new QLabel(QStringLiteral("0.0 FPS"), top_card);
    set_label_role(fps_label_, "metricHighlight");

    backend_label_ = new QLabel(QStringLiteral("RHI: 待初始化"), top_card);
    set_label_role(backend_label_, "muted");

    top_layout->addWidget(source_mode_combo_);
    top_layout->addWidget(device_combo_);
    top_layout->addWidget(resolution_combo_);
    top_layout->addWidget(rtsp_edit_, 1);
    top_layout->addWidget(refresh_btn_);
    top_layout->addWidget(open_close_btn_);
    top_layout->addStretch(1);
    top_layout->addWidget(active_res_label_);
    top_layout->addWidget(fps_label_);
    top_layout->addWidget(backend_label_);
    root->addWidget(top_card);

    // Three mutually exclusive tabs matching active Python architecture
    tabs_ = new QTabWidget(central);
    tabs_->addTab(build_noise_monitor_tab(), QStringLiteral("噪声监测"));
    tabs_->addTab(build_dataset_calib_tab(), QStringLiteral("画面采集与校正"));
    tabs_->addTab(build_dac_calib_tab(), QStringLiteral("DAC 曲线标定"));
    connect(tabs_, &QTabWidget::currentChanged, this, [this](int idx) {
        update_control_states();
        if (idx == 2 && dac_panel_) {
            dac_panel_->ensure_scanned();
        }
    });
    root->addWidget(tabs_, 1);

    setCentralWidget(central);
    statusBar()->showMessage(QStringLiteral("输出目录：%1")
                                 .arg(QString::fromStdString(config_.output_directory.string())));
}

QWidget* MainWindow::build_noise_monitor_tab() {
    auto* page = new QWidget(this);
    auto* layout = new QHBoxLayout(page);
    layout->setContentsMargins(0, 8, 0, 0);
    layout->setSpacing(10);

    // Left: GPU video preview + telemetry bar
    auto* left_col = new QVBoxLayout();
    left_col->setSpacing(6);

    monitor_preview_ = new RhiVideoWidget(page);
    left_col->addWidget(monitor_preview_, 1);

    auto* info_bar = new QFrame(page);
    set_widget_property(info_bar, "role", QStringLiteral("panelCard"));
    auto* info_layout = new QHBoxLayout(info_bar);
    info_layout->setContentsMargins(10, 6, 10, 6);
    info_layout->setSpacing(14);

    live_spot_label_ = new QLabel(QStringLiteral("当前光斑：0"), info_bar);
    set_label_role(live_spot_label_, "metricHighlight");
    live_res_label_ = new QLabel(QStringLiteral("分辨率：--"), info_bar);
    set_label_role(live_res_label_, "muted");
    decode_info_label_ = new QLabel(QStringLiteral("解码状态：待机"), info_bar);
    set_label_role(decode_info_label_, "muted");
    encode_info_label_ = new QLabel(QStringLiteral("编码状态：待机"), info_bar);
    set_label_role(encode_info_label_, "muted");
    record_elapsed_label_ = new QLabel(QStringLiteral("录制：00:00.0"), info_bar);
    set_label_role(record_elapsed_label_, "statusNeutral");

    info_layout->addWidget(live_spot_label_);
    info_layout->addWidget(live_res_label_);
    info_layout->addWidget(decode_info_label_);
    info_layout->addWidget(encode_info_label_);
    info_layout->addStretch(1);
    info_layout->addWidget(record_elapsed_label_);
    left_col->addWidget(info_bar);

    layout->addLayout(left_col, 1);

    // Right: Scrollable control panel
    auto* scroll = new QScrollArea(page);
    scroll->setWidgetResizable(true);
    scroll->setFixedWidth(320);
    scroll->setFrameShape(QFrame::NoFrame);
    scroll->viewport()->setAutoFillBackground(false);

    auto* panel = new QWidget(scroll);
    panel->setAutoFillBackground(false);
    auto* panel_layout = new QVBoxLayout(panel);
    panel_layout->setContentsMargins(0, 0, 4, 0);
    panel_layout->setSpacing(10);

    // 1. Recording & Analysis group
    auto* rec_group = new QGroupBox(QStringLiteral("记录与离线分析"), panel);
    auto* rec_layout = new QVBoxLayout(rec_group);
    rec_layout->setSpacing(6);

    record_video_check_ = new QCheckBox(QStringLiteral("同步录制 MP4 视频"), rec_group);
    record_video_check_->setChecked(true);
    export_coords_check_ = new QCheckBox(QStringLiteral("CSV 导出光斑中心坐标"), rec_group);
    export_coords_check_->setChecked(config_.export_spot_coordinates);
    connect(export_coords_check_, &QCheckBox::toggled, this, [this](bool v) {
        config_.export_spot_coordinates = v;
        save_config_silent();
    });

    record_btn_ = new QPushButton(QStringLiteral("开始记录"), rec_group);
    set_button_role(record_btn_, "primary");
    connect(record_btn_, &QPushButton::clicked, this, &MainWindow::toggle_recording);

    auto* row_tools = new QHBoxLayout();
    analyze_video_btn_ = new QPushButton(QStringLiteral("分析本地视频"), rec_group);
    load_results_btn_ = new QPushButton(QStringLiteral("查看历史结果"), rec_group);
    connect(analyze_video_btn_, &QPushButton::clicked, this, &MainWindow::on_analyze_video_file);
    connect(load_results_btn_, &QPushButton::clicked, this, &MainWindow::on_open_history_results);
    row_tools->addWidget(analyze_video_btn_);
    row_tools->addWidget(load_results_btn_);

    auto* dir_row = new QHBoxLayout();
    output_dir_label_ = new QLabel(QString::fromStdString(config_.output_directory.string()), rec_group);
    set_label_role(output_dir_label_, "muted");
    output_dir_label_->setWordWrap(true);
    output_dir_btn_ = new QPushButton(QStringLiteral("目录..."), rec_group);
    output_dir_btn_->setFixedWidth(64);
    connect(output_dir_btn_, &QPushButton::clicked, this, &MainWindow::on_select_output_root);
    dir_row->addWidget(output_dir_label_, 1);
    dir_row->addWidget(output_dir_btn_);

    analysis_progress_ = new QProgressBar(rec_group);
    analysis_progress_->setVisible(false);

    rec_layout->addWidget(record_video_check_);
    rec_layout->addWidget(export_coords_check_);
    rec_layout->addWidget(record_btn_);
    rec_layout->addLayout(row_tools);
    rec_layout->addLayout(dir_row);
    rec_layout->addWidget(analysis_progress_);
    panel_layout->addWidget(rec_group);

    // 2. Spot Detection settings group
    auto* det_group = new QGroupBox(QStringLiteral("白色光斑检测参数"), panel);
    auto* det_form = new QFormLayout(det_group);
    det_form->setSpacing(6);

    threshold_spin_ = new QSpinBox(det_group);
    threshold_spin_->setRange(0, 255);
    threshold_spin_->setValue(config_.detection.white_threshold);

    min_area_spin_ = new QSpinBox(det_group);
    min_area_spin_->setRange(1, 100000);
    min_area_spin_->setValue(config_.detection.min_spot_area);

    max_area_spin_ = new QSpinBox(det_group);
    max_area_spin_->setRange(1, 500000);
    max_area_spin_->setValue(config_.detection.max_spot_area);

    blur_spin_ = new QSpinBox(det_group);
    blur_spin_->setRange(1, 31);
    blur_spin_->setSingleStep(2);
    blur_spin_->setValue(config_.detection.blur_kernel_size);

    morph_spin_ = new QSpinBox(det_group);
    morph_spin_->setRange(1, 31);
    morph_spin_->setSingleStep(2);
    morph_spin_->setValue(config_.detection.morphology_kernel_size);

    show_boxes_check_ = new QCheckBox(QStringLiteral("预览叠加光斑检测框"), det_group);
    show_boxes_check_->setChecked(true);

    for (QSpinBox* sp : {threshold_spin_, min_area_spin_, max_area_spin_, blur_spin_, morph_spin_}) {
        connect(sp, QOverload<int>::of(&QSpinBox::valueChanged),
                this, &MainWindow::on_detection_param_changed);
    }

    det_form->addRow(QStringLiteral("白色阈值："), threshold_spin_);
    det_form->addRow(QStringLiteral("最小面积 (px)："), min_area_spin_);
    det_form->addRow(QStringLiteral("最大面积 (px)："), max_area_spin_);
    det_form->addRow(QStringLiteral("高斯模糊核："), blur_spin_);
    det_form->addRow(QStringLiteral("形态学开运算核："), morph_spin_);
    det_form->addRow(show_boxes_check_);
    panel_layout->addWidget(det_group);

    // 3. USB PU hardware controls (strictly read-only on camera open; write only when user changes)
    monitor_pu_widget_ = new UsbPuControlWidget(panel);
    connect(monitor_pu_widget_, &UsbPuControlWidget::control_applied,
            this, [this](const std::string& key, bool enabled, double value) {
                apply_single_pu_control(key, enabled, value, /*from_dataset_panel=*/false);
            });
    panel_layout->addWidget(monitor_pu_widget_);
    panel_layout->addStretch(1);

    scroll->setWidget(panel);
    layout->addWidget(scroll);
    return page;
}

QWidget* MainWindow::build_dataset_calib_tab() {
    dataset_panel_ = new DatasetPanel(
        config_.module_output_directory(uv::core::kModuleImageCalib),
        pipeline_.get(),
        this);
    connect(dataset_panel_, &DatasetPanel::status_message,
            this, [this](const QString& msg, int ms) { statusBar()->showMessage(msg, ms); });
    connect(dataset_panel_, &DatasetPanel::capture_state_changed,
            this, [this](bool) { update_control_states(); });
    connect(dataset_panel_, &DatasetPanel::usb_pu_control_changed,
            this, [this](const std::string& key, bool enabled, double value) {
                apply_single_pu_control(key, enabled, value, /*from_dataset_panel=*/true);
            });
    dataset_panel_->set_preview_pause_resume_hooks(
        [this]() -> bool {
            if (!pipeline_->is_running()) {
                return false;
            }
            pipeline_->stop();
            monitor_preview_->clear_frame();
            dataset_panel_->clear_preview();
            reset_live_stream_indicators();
            update_control_states();
            return true;
        },
        [this]() {
            if (!pipeline_->is_running()) {
                toggle_stream();
            }
        });
    return dataset_panel_;
}

QWidget* MainWindow::build_dac_calib_tab() {
    dac_panel_ = new DacPanel(config_.module_output_directory(uv::core::kModuleDacCalib), this);
    connect(dac_panel_, &DacPanel::status_message,
            this, [this](const QString& msg, int ms) { statusBar()->showMessage(msg, ms); });
    connect(dac_panel_, &DacPanel::state_changed,
            this, [this]() { update_control_states(); });
    return dac_panel_;
}

void MainWindow::refresh_devices() {
    const QByteArray prev_id = device_combo_->currentData().toByteArray();
    qt_cameras_ = QMediaDevices::videoInputs();
    native_cameras_ = uv::platform::enumerate_usb_cameras();

    device_combo_->blockSignals(true);
    device_combo_->clear();
    if (qt_cameras_.isEmpty()) {
        device_combo_->addItem(QStringLiteral("未检测到 USB 相机"));
    } else {
        int restore_idx = 0;
        for (int i = 0; i < qt_cameras_.size(); ++i) {
            const auto& cam = qt_cameras_[i];
            device_combo_->addItem(cam.description(), cam.id());
            if (!prev_id.isEmpty() && cam.id() == prev_id) {
                restore_idx = i;
            }
        }
        device_combo_->setCurrentIndex(restore_idx);
    }
    device_combo_->blockSignals(false);
    if (dac_panel_) {
        dac_panel_->set_cameras(qt_cameras_);
    }
    on_usb_device_changed();
}

void MainWindow::on_source_mode_changed() {
    const bool is_rtsp = (source_mode_combo_->currentData().toString() == QStringLiteral("rtsp"));
    device_combo_->setVisible(!is_rtsp);
    resolution_combo_->setVisible(!is_rtsp);
    refresh_btn_->setVisible(!is_rtsp);
    rtsp_edit_->setVisible(is_rtsp);
}

std::string MainWindow::resolve_native_device_id(const QCameraDevice& cam) const {
    const std::string qt_id = QString::fromUtf8(cam.id()).toStdString();
    // On Windows QtMultimedia id is typically the KS symbolic link DevicePath;
    // try exact case-insensitive match first, then friendly name fallback.
    auto lower = [](std::string s) {
        std::transform(s.begin(), s.end(), s.begin(),
                       [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
        return s;
    };
    const std::string qt_id_low = lower(qt_id);
    for (const auto& nc : native_cameras_) {
        if (!nc.device_id.empty() && lower(nc.device_id) == qt_id_low) {
            return nc.device_id;
        }
    }
    const std::string desc = cam.description().toStdString();
    for (const auto& nc : native_cameras_) {
        if (!nc.friendly_name.empty() && nc.friendly_name == desc) {
            return nc.device_id;
        }
    }
    return qt_id;
}

void MainWindow::on_usb_device_changed() {
    resolution_combo_->blockSignals(true);
    resolution_combo_->clear();
    const int idx = device_combo_->currentIndex();
    if (idx < 0 || idx >= qt_cameras_.size()) {
        resolution_combo_->addItem(QStringLiteral("无可用分辨率"), QSize());
        resolution_combo_->blockSignals(false);
        load_pu_controls_for_selected_camera();
        sync_dac_panel_target();
        update_control_states();
        return;
    }

    const auto& cam = qt_cameras_[idx];
    std::set<std::pair<int, int>> seen;
    std::vector<QSize> sizes;
    for (const QCameraFormat& fmt : cam.videoFormats()) {
        const QSize sz = fmt.resolution();
        if (sz.isValid() && sz.width() > 0 && sz.height() > 0 &&
            seen.insert({sz.width(), sz.height()}).second) {
            sizes.push_back(sz);
        }
    }
    std::sort(sizes.begin(), sizes.end(), [](const QSize& a, const QSize& b) {
        const int64_t area_a = static_cast<int64_t>(a.width()) * a.height();
        const int64_t area_b = static_cast<int64_t>(b.width()) * b.height();
        if (area_a != area_b) return area_a > area_b;
        if (a.width() != b.width()) return a.width() > b.width();
        return a.height() > b.height();
    });

    if (sizes.empty()) {
        resolution_combo_->addItem(QStringLiteral("未报告分辨率"), QSize());
    } else {
        for (const QSize& sz : sizes) {
            resolution_combo_->addItem(
                QStringLiteral("%1 x %2").arg(sz.width()).arg(sz.height()), sz);
        }
    }

    int restore_idx = 0;
    const std::string key = QString::fromUtf8(cam.id()).toStdString();
    const auto it = usb_res_selections_.find(key);
    if (it != usb_res_selections_.end() && it->second.isValid()) {
        for (int i = 0; i < resolution_combo_->count(); ++i) {
            if (resolution_combo_->itemData(i).toSize() == it->second) {
                restore_idx = i;
                break;
            }
        }
    }
    resolution_combo_->setCurrentIndex(restore_idx);
    resolution_combo_->blockSignals(false);

    load_pu_controls_for_selected_camera();
    sync_dac_panel_target();
    update_control_states();
}

void MainWindow::reset_live_stream_indicators() {
    requested_usb_resolution_ = {};
    if (active_res_label_) {
        active_res_label_->clear();
        active_res_label_->setVisible(false);
    }
    fps_label_->setText(QStringLiteral("0.0 FPS"));
    live_spot_label_->setText(QStringLiteral("当前光斑：0"));
    live_res_label_->setText(QStringLiteral("分辨率：--"));
    set_label_role(live_res_label_, "muted");
    decode_info_label_->setText(QStringLiteral("解码状态：待机"));
}

void MainWindow::on_usb_resolution_changed() {
    const int idx = device_combo_->currentIndex();
    if (idx >= 0 && idx < qt_cameras_.size()) {
        const std::string key = QString::fromUtf8(qt_cameras_[idx].id()).toStdString();
        usb_res_selections_[key] = resolution_combo_->currentData().toSize();
    }
}

void MainWindow::load_pu_controls_for_selected_camera() {
    active_pu_states_.clear();

    const int idx = device_combo_->currentIndex();
    if (idx >= 0 && idx < qt_cameras_.size()) {
        const std::string dev_id = resolve_native_device_id(qt_cameras_[idx]);
        if (!dev_id.empty()) {
            // Strictly read-only query: never auto-writes saved PU controls on open!
            std::string pu_err;
            active_pu_states_ = uv::platform::read_pu_controls_readonly(dev_id, &pu_err);
            if (active_pu_states_.empty() && !pu_err.empty()) {
                statusBar()->showMessage(
                    QString::fromStdString("读取 PU 参数失败：" + pu_err), 5000);
            }
        }
    }

    if (monitor_pu_widget_) {
        monitor_pu_widget_->set_states(active_pu_states_);
    }
    if (dataset_panel_) {
        dataset_panel_->set_usb_pu_states(active_pu_states_);
    }
}

void MainWindow::apply_single_pu_control(const std::string& key,
                                         bool enabled,
                                         double raw_value,
                                         bool from_dataset_panel) {
    // Keep Tab 0 and Tab 1 PU control widgets synchronized
    if (from_dataset_panel) {
        if (monitor_pu_widget_) {
            monitor_pu_widget_->sync_control_value(key, enabled, raw_value);
        }
    } else {
        if (dataset_panel_) {
            dataset_panel_->sync_usb_pu_control(key, enabled, raw_value);
        }
    }

    if (!enabled) return;

    const int idx = device_combo_->currentIndex();
    if (idx < 0 || idx >= qt_cameras_.size()) return;

    const std::string dev_id = resolve_native_device_id(qt_cameras_[idx]);
    const int32_t value = static_cast<int32_t>(std::llround(raw_value));
    std::string err;
    if (!uv::platform::write_pu_control(dev_id, key, value, &err)) {
        statusBar()->showMessage(QString::fromStdString("PU 控制写入失败：" + err), 4000);
    } else {
        statusBar()->showMessage(
            QStringLiteral("已应用 PU 参数 %1 = %2").arg(QString::fromStdString(key)).arg(value), 2500);
    }
}

void MainWindow::ensure_camera_permission(std::function<void()> on_granted) {
#if QT_CONFIG(permissions)
    const QCameraPermission permission;
    switch (qApp->checkPermission(permission)) {
        case Qt::PermissionStatus::Granted:
            on_granted();
            return;
        case Qt::PermissionStatus::Denied:
            QMessageBox::warning(
                this,
                QStringLiteral("缺少摄像头权限"),
                QStringLiteral("无法访问摄像头。请在「系统设置 → 隐私与安全性 → 摄像头」中允许 UV Imaging Tool 访问相机后重试。"));
            update_control_states();
            return;
        case Qt::PermissionStatus::Undetermined:
            qApp->requestPermission(permission, this, [this, on_granted = std::move(on_granted)](const QPermission& perm) {
                if (perm.status() == Qt::PermissionStatus::Granted) {
                    on_granted();
                } else {
                    QMessageBox::warning(
                        this,
                        QStringLiteral("缺少摄像头权限"),
                        QStringLiteral("未授予摄像头访问权限。请在「系统设置 → 隐私与安全性 → 摄像头」中允许 UV Imaging Tool 访问相机后重试。"));
                    update_control_states();
                }
            });
            return;
    }
#endif
    on_granted();
}

void MainWindow::toggle_stream() {
    // Tab 2 (DAC Calibration) opens/closes dual USB cameras via DacPanel
    if (tabs_ && tabs_->currentIndex() == 2 && dac_panel_) {
        if (dac_panel_->is_connected()) {
            if (!dac_panel_->close_connection()) {
                QMessageBox::information(this, QStringLiteral("无法关闭设备"),
                                         QStringLiteral("请先停止或完成当前 DAC 标定会话。"));
            }
            update_control_states();
            return;
        }
        const bool is_rtsp = (source_mode_combo_->currentData().toString() == QStringLiteral("rtsp"));
        if (is_rtsp) {
            QMessageBox::warning(this, QStringLiteral("不支持 RTSP"),
                                 QStringLiteral("DAC 曲线标定仅支持 USB 相机设备，请先切换为 USB 模式。"));
            return;
        }
        const int idx = device_combo_->currentIndex();
        if (idx < 0 || idx >= qt_cameras_.size()) {
            QMessageBox::warning(this, QStringLiteral("无可用设备"), QStringLiteral("未检测到 USB 相机。"));
            return;
        }
        const QCameraDevice target_cam = qt_cameras_[idx];
        const QSize pref_res = resolution_combo_->currentData().toSize();
        ensure_camera_permission([this, target_cam, pref_res]() {
            if (pipeline_->is_running()) {
                pipeline_->stop();
                monitor_preview_->clear_frame();
                if (dataset_panel_) dataset_panel_->clear_preview();
                reset_live_stream_indicators();
            }
            try {
                dac_panel_->open_target(target_cam, pref_res);
            } catch (const std::exception& ex) {
                QMessageBox::warning(this, QStringLiteral("打开 DAC 标定设备失败"), QString::fromUtf8(ex.what()));
            }
            update_control_states();
        });
        return;
    }

    if (pipeline_->is_running()) {
        if (dataset_panel_ && dataset_panel_->is_capturing()) {
            dataset_panel_->stop_all_tasks();
        }
        pipeline_->stop();
        elapsed_timer_.stop();
        monitor_preview_->clear_frame();
        if (dataset_panel_) dataset_panel_->clear_preview();
        reset_live_stream_indicators();
        update_control_states();
        return;
    }

    const bool is_rtsp = (source_mode_combo_->currentData().toString() == QStringLiteral("rtsp"));
    if (is_rtsp) {
        pipeline_->set_detection_settings(current_detection_settings());
        QString err;
        if (!pipeline_->start_rtsp(rtsp_edit_->text(), &err)) {
            QMessageBox::warning(this, QStringLiteral("打开画面失败"), err);
        } else {
            requested_usb_resolution_ = {};
            active_res_label_->setText(QStringLiteral("等待首帧…"));
            set_label_role(active_res_label_, "muted");
            active_res_label_->setVisible(true);
        }
        update_control_states();
        return;
    }

    const int idx = device_combo_->currentIndex();
    if (idx < 0 || idx >= qt_cameras_.size()) {
        QMessageBox::warning(this, QStringLiteral("无可用设备"), QStringLiteral("未检测到 USB 相机。"));
        return;
    }
    const QCameraDevice selected_cam = qt_cameras_[idx];
    const QSize pref_res = resolution_combo_->currentData().toSize();
    const auto settings = current_detection_settings();
    ensure_camera_permission([this, selected_cam, pref_res, settings]() {
        pipeline_->set_detection_settings(settings);
        QString err;
        if (!pipeline_->start_usb(selected_cam, pref_res, &err)) {
            QMessageBox::warning(this, QStringLiteral("打开画面失败"), err);
        } else {
            requested_usb_resolution_ = pref_res;
            active_res_label_->setText(
                pref_res.isValid()
                    ? QStringLiteral("打开 %1×%2…").arg(pref_res.width()).arg(pref_res.height())
                    : QStringLiteral("等待首帧…"));
            set_label_role(active_res_label_, "muted");
            active_res_label_->setVisible(true);
        }
        update_control_states();
    });
}

void MainWindow::toggle_recording() {
    if (pipeline_->is_recording()) {
        pipeline_->stop_recording_async();
        record_btn_->setEnabled(false);
        record_btn_->setText(QStringLiteral("正在完成收尾..."));
        return;
    }

    uv::media::SessionOptions opts;
    opts.output_root = config_.module_output_directory(uv::core::kModuleNoiseDetect);
    opts.settings = current_detection_settings();
    opts.device_name = pipeline_->active_device_label().toStdString();
    opts.source_fps = pipeline_->current_source_fps();
    opts.record_video = record_video_check_->isChecked();
    opts.export_spot_coordinates = export_coords_check_->isChecked();

    QString err;
    if (!pipeline_->start_recording(opts, &err)) {
        QMessageBox::warning(this, QStringLiteral("无法开始记录"), err);
        return;
    }

    rec_started_at_ = std::chrono::steady_clock::now();
    set_label_role(record_elapsed_label_, "statusNeutral");
    elapsed_timer_.start();
    update_control_states();
}

void MainWindow::on_detection_param_changed() {
    // Enforce odd kernel sizes
    auto ensure_odd = [](QSpinBox* sp) {
        const int v = sp->value();
        if ((v % 2) == 0) {
            sp->blockSignals(true);
            sp->setValue(std::max(1, v - 1));
            sp->blockSignals(false);
        }
    };
    ensure_odd(blur_spin_);
    ensure_odd(morph_spin_);
    if (max_area_spin_->value() < min_area_spin_->value()) {
        max_area_spin_->blockSignals(true);
        max_area_spin_->setValue(min_area_spin_->value());
        max_area_spin_->blockSignals(false);
    }

    const auto s = current_detection_settings();
    config_.detection = s;
    pipeline_->set_detection_settings(s);
    save_config_silent();
}

uv::core::DetectionSettings MainWindow::current_detection_settings() const {
    uv::core::DetectionSettings s;
    s.white_threshold = threshold_spin_->value();
    s.min_spot_area = min_area_spin_->value();
    s.max_spot_area = max_area_spin_->value();
    s.blur_kernel_size = blur_spin_->value();
    s.morphology_kernel_size = morph_spin_->value();
    return s;
}

void MainWindow::on_select_output_root() {
    const QString picked = QFileDialog::getExistingDirectory(
        this, QStringLiteral("选择数据输出根目录"),
        QString::fromStdString(config_.output_directory.string()));
    if (picked.isEmpty()) return;
    config_.output_directory = std::filesystem::path(picked.toStdString());
    output_dir_label_->setText(picked);
    if (dataset_panel_) {
        dataset_panel_->set_output_root(config_.module_output_directory(uv::core::kModuleImageCalib));
    }
    if (dac_panel_) {
        dac_panel_->set_output_root(config_.module_output_directory(uv::core::kModuleDacCalib));
    }
    statusBar()->showMessage(QStringLiteral("输出目录已更新：%1").arg(picked), 4000);
    save_config_silent();
}

void MainWindow::on_analyze_video_file() {
    if (analysis_worker_->is_running()) {
        analysis_worker_->cancel();
        analyze_video_btn_->setText(QStringLiteral("正在取消..."));
        return;
    }

    const QString video_file = QFileDialog::getOpenFileName(
        this, QStringLiteral("选择待分析的本地视频文件"),
        QString::fromStdString(config_.output_directory.string()),
        QStringLiteral("视频文件 (*.mp4 *.avi *.mkv *.mov *.ts);;所有文件 (*.*)"));
    if (video_file.isEmpty()) return;

    uv::media::SessionOptions opts;
    opts.output_root = config_.module_output_directory(uv::core::kModuleNoiseDetect);
    opts.settings = current_detection_settings();
    opts.export_spot_coordinates = export_coords_check_->isChecked();
    opts.record_video = false;

    QString err;
    if (!analysis_worker_->start(std::filesystem::path(video_file.toStdString()), opts, &err)) {
        QMessageBox::warning(this, QStringLiteral("无法分析视频"), err);
        return;
    }
    analysis_progress_->setRange(0, 0);
    analysis_progress_->setVisible(true);
    analyze_video_btn_->setText(QStringLiteral("取消分析"));
}

void MainWindow::on_open_history_results() {
    const QString start_dir = last_results_path_.has_value()
        ? QString::fromStdString(last_results_path_->string())
        : QString::fromStdString(config_.module_output_directory(uv::core::kModuleNoiseDetect).string());

    const QString picked = QFileDialog::getExistingDirectory(
        this, QStringLiteral("选择历史记录目录（包含 spot_counts_*.csv）"), start_dir);
    if (picked.isEmpty()) return;

    try {
        auto loaded = uv::media::load_recording(std::filesystem::path(picked.toStdString()));
        last_results_path_ = loaded.output_directory;
        ResultsDialog dlg(std::move(loaded.records),
                          loaded.output_directory,
                          loaded.duration_seconds,
                          loaded.source_fps,
                          this);
        dlg.exec();
    } catch (const std::exception& ex) {
        QMessageBox::warning(this, QStringLiteral("加载历史结果失败"), QString::fromUtf8(ex.what()));
    }
}

void MainWindow::on_preview_ready(const std::shared_ptr<const uv::media::PreviewFrame>& frame) {
    if (!frame || frame->pixels.empty()) return;

    if (tabs_ && tabs_->currentIndex() == 1 && dataset_panel_) {
        dataset_panel_->present_preview(frame);
    } else {
        const auto fmt = (frame->channels == 1) ? VideoPixelFormat::Gray8 : VideoPixelFormat::Rgba8;
        const int stride = frame->width * frame->channels;
        monitor_preview_->present_frame(frame->pixels.data(), frame->width, frame->height, stride, fmt);
        monitor_preview_->set_bounding_boxes(frame->boxes, show_boxes_check_->isChecked());
    }

    fps_label_->setText(QStringLiteral("%1 FPS").arg(frame->live_fps, 0, 'f', 1));
    backend_label_->setText(QStringLiteral("RHI: %1").arg(monitor_preview_->rhi_backend_name()));
    live_spot_label_->setText(QStringLiteral("当前光斑：%1").arg(frame->spot_count));

    const bool is_usb = (pipeline_ && pipeline_->source_kind() == uv::media::SourceKind::UsbCamera);
    const QSize actual_sz(frame->width, frame->height);
    const bool mismatch = is_usb && requested_usb_resolution_.isValid() && actual_sz != requested_usb_resolution_;
    if (mismatch) {
        const QString warn = QStringLiteral("实际 %1×%2（请求 %3×%4）")
                                 .arg(frame->width).arg(frame->height)
                                 .arg(requested_usb_resolution_.width()).arg(requested_usb_resolution_.height());
        active_res_label_->setText(warn);
        set_label_role(active_res_label_, "statusWarning");
        live_res_label_->setText(warn);
        set_label_role(live_res_label_, "statusWarning");
    } else {
        active_res_label_->setText(QStringLiteral("当前 %1×%2").arg(frame->width).arg(frame->height));
        set_label_role(active_res_label_, "statusSuccess");
        live_res_label_->setText(QStringLiteral("分辨率：%1×%2").arg(frame->width).arg(frame->height));
        set_label_role(live_res_label_, "statusSuccess");
    }
    active_res_label_->setVisible(!tabs_ || tabs_->currentIndex() != 2);
}

void MainWindow::on_recording_finished(const uv::core::SessionSummary& summary,
                                       const std::vector<uv::core::FrameRecord>& records,
                                       double source_fps) {
    elapsed_timer_.stop();
    if (summary.status != "completed" || summary.dropped_frames > 0) {
        record_elapsed_label_->setText(
            QStringLiteral("录制：异常中止 (%1 帧，丢帧 %2)")
                .arg(summary.total_frames)
                .arg(summary.dropped_frames));
        set_label_role(record_elapsed_label_, "statusWarning");
        if (!summary.failure_reason.empty()) {
            statusBar()->showMessage(QString::fromStdString(summary.failure_reason), 8000);
        }
    } else {
        record_elapsed_label_->setText(QStringLiteral("录制：已完成 (%1 帧)").arg(summary.total_frames));
        set_label_role(record_elapsed_label_, "statusSuccess");
    }
    last_results_path_ = summary.output_directory;
    update_control_states();

    ResultsDialog dlg(records, summary.output_directory, summary.duration_seconds, source_fps, this);
    dlg.exec();
}

void MainWindow::on_video_analysis_progress(int processed, int total, int spots) {
    if (total > 0) {
        analysis_progress_->setRange(0, total);
        analysis_progress_->setValue(std::min(processed, total));
    }
    statusBar()->showMessage(
        QStringLiteral("正在分析视频：第 %1/%2 帧，当前光斑 %3").arg(processed).arg(total).arg(spots));
}

void MainWindow::on_video_analysis_finished(const uv::core::SessionSummary& summary,
                                            const std::vector<uv::core::FrameRecord>& records,
                                            double source_fps) {
    analysis_progress_->setVisible(false);
    analyze_video_btn_->setText(QStringLiteral("分析本地视频"));
    last_results_path_ = summary.output_directory;
    statusBar()->showMessage(
        QStringLiteral("视频分析完成：共 %1 帧，已保存到 %2")
            .arg(summary.total_frames)
            .arg(QString::fromStdString(summary.output_directory.string())),
        5000);

    ResultsDialog dlg(records, summary.output_directory, summary.duration_seconds, source_fps, this);
    dlg.exec();
}

void MainWindow::on_video_analysis_failed(const QString& message) {
    analysis_progress_->setVisible(false);
    analyze_video_btn_->setText(QStringLiteral("分析本地视频"));
    QMessageBox::warning(this, QStringLiteral("视频分析失败"), message);
}

void MainWindow::update_recording_elapsed() {
    const double sec = std::chrono::duration<double>(
        std::chrono::steady_clock::now() - rec_started_at_).count();
    const int mins = static_cast<int>(sec) / 60;
    const double rem = sec - static_cast<double>(mins * 60);
    record_elapsed_label_->setText(
        QStringLiteral("录制：%1:%2")
            .arg(mins, 2, 10, QLatin1Char('0'))
            .arg(rem, 4, 'f', 1, QLatin1Char('0')));
}

void MainWindow::update_control_states() {
    const bool on_dac_tab = (tabs_ && tabs_->currentIndex() == 2);
    const bool dac_connected = (dac_panel_ && dac_panel_->is_connected());
    const bool dac_busy = (dac_panel_ && (dac_panel_->is_active() || dac_panel_->is_busy()));
    const bool running = on_dac_tab ? dac_connected : pipeline_->is_running();
    const bool recording = pipeline_->is_recording();

    open_close_btn_->setText(running ? QStringLiteral("关闭画面") : QStringLiteral("打开画面"));
    open_close_btn_->setEnabled(!dac_busy);
    set_button_role(open_close_btn_, running ? "danger" : "primary");
    source_mode_combo_->setEnabled(!running && !dac_busy);
    device_combo_->setEnabled(!running && !dac_busy);
    const bool has_valid_res = resolution_combo_->currentData().toSize().isValid();
    resolution_combo_->setEnabled(!running && !dac_busy && has_valid_res);
    rtsp_edit_->setEnabled(!running && !dac_busy);
    if (active_res_label_) {
        active_res_label_->setVisible(!on_dac_tab && pipeline_->is_running());
    }

    if (tabs_) {
        const bool lock_tabs = recording || dac_connected || dac_busy ||
                               (dataset_panel_ && dataset_panel_->is_capturing());
        for (int i = 0; i < tabs_->count(); ++i) {
            tabs_->setTabEnabled(i, !lock_tabs || i == tabs_->currentIndex());
        }
    }

    record_btn_->setEnabled(pipeline_->is_running());
    record_btn_->setText(recording ? QStringLiteral("停止记录") : QStringLiteral("开始记录"));
    set_button_role(record_btn_, recording ? "danger" : "primary");
    record_video_check_->setEnabled(!recording);

    sync_dataset_panel_source();
}

std::optional<std::string> MainWindow::resolve_current_source_identity() const {
    if (!pipeline_ || !pipeline_->is_running()) return std::nullopt;
    if (pipeline_->source_kind() == uv::media::SourceKind::UsbCamera) {
        const int idx = device_combo_->currentIndex();
        if (idx >= 0 && idx < qt_cameras_.size()) {
            const std::string native_id = resolve_native_device_id(qt_cameras_[idx]);
            for (const auto& nc : native_cameras_) {
                if (nc.device_id == native_id && !nc.serial_number.empty()) {
                    return nc.serial_number;
                }
            }
            if (!native_id.empty()) return native_id;
        }
    } else if (pipeline_->source_kind() == uv::media::SourceKind::RtspStream) {
        // Security invariant: never expose raw RTSP URL (may hold credentials); use sanitized label.
        const std::string lbl = pipeline_->active_device_label().toStdString();
        if (!lbl.empty()) return lbl;
    }
    return std::nullopt;
}

void MainWindow::sync_dataset_panel_source() {
    if (!dataset_panel_) return;
    const bool running = pipeline_ && pipeline_->is_running();
    std::string kind = "usb";
    if (running && pipeline_->source_kind() == uv::media::SourceKind::RtspStream) {
        kind = "rtsp";
    }
    dataset_panel_->set_source_context(running, kind, resolve_current_source_identity());
}

void MainWindow::sync_dac_panel_target() {
    if (!dac_panel_) return;
    const int idx = device_combo_->currentIndex();
    if (idx < 0 || idx >= qt_cameras_.size()) {
        dac_panel_->set_selected_target(QCameraDevice{}, {});
        return;
    }
    const QCameraDevice cam = qt_cameras_[idx];
    const std::string native_id = resolve_native_device_id(cam);
    std::string serial;
    for (const auto& nc : native_cameras_) {
        if (nc.device_id == native_id && !nc.serial_number.empty()) {
            serial = nc.serial_number;
            break;
        }
    }
    dac_panel_->set_selected_target(cam, serial);
}

void MainWindow::save_config_silent() {
    try {
        config_.save();
    } catch (...) {
    }
}

}  // namespace uv::ui
