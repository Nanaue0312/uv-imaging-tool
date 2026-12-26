#include "ui/dac_panel.h"

#include "calibration/frame_capture.h"
#include "ui/rhi_video_widget.h"
#include "ui/theme.h"

#include <qcustomplot.h>

#include <QAbstractItemView>
#include <QApplication>
#include <QCameraFormat>
#include <QCheckBox>
#include <QClipboard>
#include <QComboBox>
#include <QDialog>
#include <QDialogButtonBox>
#include <QDir>
#include <QDoubleSpinBox>
#include <QFileDialog>
#include <QFormLayout>
#include <QFrame>
#include <QGridLayout>
#include <QGroupBox>
#include <QHBoxLayout>
#include <QHeaderView>
#include <QItemSelectionModel>
#include <QLabel>
#include <QLineEdit>
#include <QMessageBox>
#include <QMetaObject>
#include <QProgressBar>
#include <QPushButton>
#include <QSizePolicy>
#include <QSlider>
#include <QSpinBox>
#include <QSplitter>
#include <QTableWidget>
#include <QTableWidgetItem>
#include <QVBoxLayout>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <set>
#include <sstream>

namespace uv::ui {

namespace {

std::string camera_key(const QCameraDevice& cam) {
    return QString::fromUtf8(cam.id()).toStdString();
}

std::string lower_copy(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return s;
}

std::string video_key(const std::string& value) {
    std::string low = lower_copy(value);
    const std::string prefix = "@device:pnp:";
    if (low.rfind(prefix, 0) == 0) {
        low.erase(0, prefix.size());
    }
    const size_t node_pos = low.find("#node=");
    if (node_pos != std::string::npos) {
        low.resize(node_pos);
    }
    const size_t guid_pos = low.find("#{");
    if (guid_pos != std::string::npos) {
        low.resize(guid_pos);
    }
    return low;
}

QList<QSize> unique_resolutions(const QCameraDevice& cam) {
    std::vector<QSize> out;
    std::set<std::pair<int, int>> seen;
    for (const auto& fmt : cam.videoFormats()) {
        const QSize r = fmt.resolution();
        if (r.width() > 0 && r.height() > 0 && seen.insert({r.width(), r.height()}).second) {
            out.push_back(r);
        }
    }
    std::sort(out.begin(), out.end(), [](const QSize& a, const QSize& b) {
        const int64_t area_a = static_cast<int64_t>(a.width()) * a.height();
        const int64_t area_b = static_cast<int64_t>(b.width()) * b.height();
        if (area_a != area_b) return area_a > area_b;
        if (a.width() != b.width()) return a.width() > b.width();
        return a.height() > b.height();
    });
    QList<QSize> qlist;
    for (const auto& s : out) qlist.push_back(s);
    return qlist;
}

QString point_status_text(const uv::core::DacManualPoint& pt) {
    QString base;
    switch (pt.source) {
        case uv::core::DacPointSource::Manual: base = QStringLiteral("人工"); break;
        case uv::core::DacPointSource::AutoSweep: base = QStringLiteral("拟合"); break;
        case uv::core::DacPointSource::AutoRefined: base = QStringLiteral("精修"); break;
    }
    if (pt.saturation == uv::core::DacSaturationFlag::ClampedLow) {
        base += QStringLiteral("·暗饱");
    } else if (pt.saturation == uv::core::DacSaturationFlag::ClampedHigh) {
        base += QStringLiteral("·亮饱");
    }
    return base;
}

}  // namespace

DacPanel::DacPanel(const std::filesystem::path& output_root, QWidget* parent)
    : QWidget(parent), output_root_(output_root) {
    auto* root = new QVBoxLayout(this);
    root->setContentsMargins(8, 6, 8, 6);
    root->setSpacing(6);

    // ---------------------------------------------------------------------
    // Compact single-line top configuration bar
    // ---------------------------------------------------------------------
    auto* top_card = new QFrame(this);
    set_widget_property(top_card, "role", "panelCard");
    auto* top_row = new QHBoxLayout(top_card);
    top_row->setContentsMargins(8, 5, 8, 5);
    top_row->setSpacing(6);

    top_row->addWidget(new QLabel(QStringLiteral("基准："), top_card));
    ref_mode_combo_ = new QComboBox(top_card);
    ref_mode_combo_->addItem(QStringLiteral("双机参考对比"),
                             static_cast<int>(uv::core::DacReferenceMode::DualCamera));
    ref_mode_combo_->addItem(QStringLiteral("单机目标曲线"),
                             static_cast<int>(uv::core::DacReferenceMode::TargetCurve));
    ref_mode_combo_->setMinimumWidth(120);
    connect(ref_mode_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &DacPanel::on_reference_mode_changed);
    top_row->addWidget(ref_mode_combo_);

    // Dual-camera reference controls (inline)
    dual_ref_container_ = new QWidget(top_card);
    auto* dual_lay = new QHBoxLayout(dual_ref_container_);
    dual_lay->setContentsMargins(0, 0, 0, 0);
    dual_lay->setSpacing(6);
    dual_lay->addWidget(new QLabel(QStringLiteral("参考设备："), dual_ref_container_));
    reference_combo_ = new QComboBox(dual_ref_container_);
    reference_combo_->setMinimumWidth(180);
    connect(reference_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &DacPanel::on_reference_camera_changed);
    dual_lay->addWidget(reference_combo_, 1);

    dual_lay->addWidget(new QLabel(QStringLiteral("分辨率："), dual_ref_container_));
    reference_res_combo_ = new QComboBox(dual_ref_container_);
    reference_res_combo_->addItem(QStringLiteral("无可用分辨率"), QSize());
    reference_res_combo_->setMinimumWidth(96);
    connect(reference_res_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &DacPanel::on_reference_resolution_changed);
    dual_lay->addWidget(reference_res_combo_);
    top_row->addWidget(dual_ref_container_, 1);

    // Target-curve controls (inline)
    target_curve_container_ = new QWidget(top_card);
    auto* curve_lay = new QHBoxLayout(target_curve_container_);
    curve_lay->setContentsMargins(0, 0, 0, 0);
    curve_lay->setSpacing(5);
    target_curve_label_ = new QLabel(target_curve_container_);
    set_label_role(target_curve_label_, "pathBadge");
    curve_lay->addWidget(target_curve_label_, 1);

    config_curve_button_ = new QPushButton(QStringLiteral("编辑曲线…"), target_curve_container_);
    connect(config_curve_button_, &QPushButton::clicked, this, &DacPanel::on_configure_target_curve);
    load_curve_button_ = new QPushButton(QStringLiteral("加载 JSON"), target_curve_container_);
    connect(load_curve_button_, &QPushButton::clicked, this, &DacPanel::on_load_target_curve);
    curve_lay->addWidget(config_curve_button_);
    curve_lay->addWidget(load_curve_button_);
    top_row->addWidget(target_curve_container_, 1);

    save_curve_button_ = new QPushButton(QStringLiteral("存为基准"), top_card);
    save_curve_button_->setToolTip(QStringLiteral("将当前目标曲线或双机 17 点参考亮度另存为标准 JSON 曲线"));
    connect(save_curve_button_, &QPushButton::clicked, this, &DacPanel::on_save_curve_from_points);
    top_row->addWidget(save_curve_button_);


    root->addWidget(top_card);

    // ---------------------------------------------------------------------
    // Body: Left previews (wider) | Right narrow & compact operation workspace
    // ---------------------------------------------------------------------
    auto* body = new QSplitter(Qt::Horizontal, this);
    body->setChildrenCollapsible(false);
    body->setHandleWidth(6);

    auto* images_card = new QFrame(body);
    set_widget_property(images_card, "role", "panelCard");
    auto* images_layout = new QVBoxLayout(images_card);
    images_layout->setContentsMargins(8, 6, 8, 6);
    images_layout->setSpacing(5);

    // Reference preview container (hidden in TargetCurve mode)
    ref_preview_container_ = new QWidget(images_card);
    auto* ref_preview_layout = new QVBoxLayout(ref_preview_container_);
    ref_preview_layout->setContentsMargins(0, 0, 0, 0);
    ref_preview_layout->setSpacing(3);
    {
        auto* hdr = new QHBoxLayout();
        auto* title_lbl = new QLabel(QStringLiteral("参考设备画面（基准）"), ref_preview_container_);
        set_label_role(title_lbl, "sectionTitle");
        auto* res_lbl = new QLabel(QStringLiteral("未连接"), ref_preview_container_);
        set_label_role(res_lbl, "muted");
        res_lbl->setAlignment(Qt::AlignRight | Qt::AlignVCenter);
        hdr->addWidget(title_lbl);
        hdr->addWidget(res_lbl, 1);
        ref_preview_layout->addLayout(hdr);

        auto* rhi = new RhiVideoWidget(ref_preview_container_);
        rhi->setMinimumSize(320, 150);
        ref_preview_layout->addWidget(rhi, 1);
        preview_widgets_[0] = rhi;
        preview_res_labels_[0] = res_lbl;
    }
    images_layout->addWidget(ref_preview_container_, 1);

    // Target preview (always visible)
    {
        auto* hdr = new QHBoxLayout();
        auto* title_lbl = new QLabel(QStringLiteral("目标设备画面（待标定）"), images_card);
        set_label_role(title_lbl, "sectionTitle");
        auto* res_lbl = new QLabel(QStringLiteral("未连接"), images_card);
        set_label_role(res_lbl, "muted");
        res_lbl->setAlignment(Qt::AlignRight | Qt::AlignVCenter);
        hdr->addWidget(title_lbl);
        hdr->addWidget(res_lbl, 1);
        images_layout->addLayout(hdr);

        auto* rhi = new RhiVideoWidget(images_card);
        rhi->setMinimumSize(320, 150);
        images_layout->addWidget(rhi, 1);
        preview_widgets_[1] = rhi;
        preview_res_labels_[1] = res_lbl;
    }

    brightness_label_ = new QLabel(QStringLiteral("平均灰度：参考 —  |  目标 —  |  差值 —"), images_card);
    set_label_role(brightness_label_, "metricValue");
    images_layout->addWidget(brightness_label_);
    body->addWidget(images_card);

    // ---------------------------------------------------------------------
    // Right compact column (narrower width, crisp readable controls)
    // ---------------------------------------------------------------------
    auto* right_pane = new QWidget(body);
    right_pane->setMinimumWidth(430);
    right_pane->setMaximumWidth(520);
    auto* right_col = new QVBoxLayout(right_pane);
    right_col->setContentsMargins(0, 0, 0, 0);
    right_col->setSpacing(6);

    // Card 1: Compact calibration controls (2 clean button rows + 2-row param grid + manual adjust)
    auto* ctrl_card = new QFrame(right_pane);
    set_widget_property(ctrl_card, "role", "panelCard");
    auto* ctrl_layout = new QVBoxLayout(ctrl_card);
    ctrl_layout->setContentsMargins(8, 6, 8, 6);
    ctrl_layout->setSpacing(5);

    // Row 1: Primary session actions
    auto* start_row1 = new QHBoxLayout();
    start_row1->setSpacing(5);
    begin_button_ = new QPushButton(QStringLiteral("开始标定"), ctrl_card);
    set_button_role(begin_button_, "success");
    connect(begin_button_, &QPushButton::clicked, this, &DacPanel::on_begin_calibration);

    auto_calib_button_ = new QPushButton(QStringLiteral("一键自动标定"), ctrl_card);
    set_button_role(auto_calib_button_, "primary");
    auto_calib_button_->setToolTip(QStringLiteral("自动扫点 → 保序单调反演 → 闭环精修 17 点"));
    connect(auto_calib_button_, &QPushButton::clicked, this, &DacPanel::on_auto_calibrate);

    cancel_auto_button_ = new QPushButton(QStringLiteral("停止"), ctrl_card);
    set_button_role(cancel_auto_button_, "danger");
    cancel_auto_button_->setVisible(false);
    connect(cancel_auto_button_, &QPushButton::clicked, this, &DacPanel::on_cancel_auto_task);

    start_row1->addWidget(begin_button_, 1);
    start_row1->addWidget(auto_calib_button_, 2);
    start_row1->addWidget(cancel_auto_button_);
    ctrl_layout->addLayout(start_row1);

    // Row 2: Secondary session recovery actions
    auto* start_row2 = new QHBoxLayout();
    start_row2->setSpacing(5);
    finish_button_ = new QPushButton(QStringLiteral("完成恢复"), ctrl_card);
    set_button_role(finish_button_, "success");
    connect(finish_button_, &QPushButton::clicked, this, &DacPanel::on_finish_calibration);

    cancel_button_ = new QPushButton(QStringLiteral("取消恢复"), ctrl_card);
    set_button_role(cancel_button_, "danger");
    connect(cancel_button_, &QPushButton::clicked, this, &DacPanel::on_cancel_calibration);

    recover_mode_button_ = new QPushButton(QStringLiteral("恢复正常模式"), ctrl_card);
    connect(recover_mode_button_, &QPushButton::clicked, this, &DacPanel::on_recover_modes);

    start_row2->addWidget(finish_button_, 1);
    start_row2->addWidget(cancel_button_, 1);
    start_row2->addWidget(recover_mode_button_, 1);
    ctrl_layout->addLayout(start_row2);

    // Row 3: Auto parameters (compact 2-row grid so spinboxes have readable widths)
    auto* param_grid = new QGridLayout();
    param_grid->setContentsMargins(0, 0, 0, 0);
    param_grid->setHorizontalSpacing(6);
    param_grid->setVerticalSpacing(4);

    sweep_density_combo_ = new QComboBox(ctrl_card);
    sweep_density_combo_->addItem(QStringLiteral("17 点"), 17);
    sweep_density_combo_->addItem(QStringLiteral("33 点"), 33);
    sweep_density_combo_->addItem(QStringLiteral("65 点"), 65);
    sweep_density_combo_->setCurrentIndex(1);
    sweep_density_combo_->setMinimumWidth(78);

    steady_frames_spin_ = new QSpinBox(ctrl_card);
    steady_frames_spin_->setRange(1, 20);
    steady_frames_spin_->setValue(5);
    steady_frames_spin_->setSuffix(QStringLiteral(" 帧"));
    steady_frames_spin_->setMinimumWidth(82);

    tolerance_spin_ = new QDoubleSpinBox(ctrl_card);
    tolerance_spin_->setRange(0.1, 10.0);
    tolerance_spin_->setSingleStep(0.1);
    tolerance_spin_->setDecimals(1);
    tolerance_spin_->setValue(0.5);
    tolerance_spin_->setMinimumWidth(78);

    settle_spin_ = new QSpinBox(ctrl_card);
    settle_spin_->setRange(0, 30000);
    settle_spin_->setValue(350);
    settle_spin_->setSuffix(QStringLiteral(" ms"));
    settle_spin_->setMinimumWidth(94);
    connect(settle_spin_, QOverload<int>::of(&QSpinBox::valueChanged), this, [this](int ms) {
        if (session_ && !is_busy()) {
            session_->set_settle_seconds(static_cast<double>(ms) / 1000.0);
        }
    });

    refine_check_ = new QCheckBox(QStringLiteral("闭环精修"), ctrl_card);
    refine_check_->setChecked(true);
    refine_check_->setToolTip(QStringLiteral("扫点反演后再做 17 点实测闭环逼近"));

    param_grid->addWidget(new QLabel(QStringLiteral("扫点:"), ctrl_card), 0, 0);
    param_grid->addWidget(sweep_density_combo_, 0, 1);
    param_grid->addWidget(new QLabel(QStringLiteral("均值:"), ctrl_card), 0, 2);
    param_grid->addWidget(steady_frames_spin_, 0, 3);
    param_grid->addWidget(refine_check_, 0, 4);

    param_grid->addWidget(new QLabel(QStringLiteral("容差:"), ctrl_card), 1, 0);
    param_grid->addWidget(tolerance_spin_, 1, 1);
    param_grid->addWidget(new QLabel(QStringLiteral("等待:"), ctrl_card), 1, 2);
    param_grid->addWidget(settle_spin_, 1, 3, 1, 2);
    param_grid->setColumnStretch(1, 1);
    param_grid->setColumnStretch(3, 1);
    ctrl_layout->addLayout(param_grid);

    auto_progress_bar_ = new QProgressBar(ctrl_card);
    auto_progress_bar_->setRange(0, 100);
    auto_progress_bar_->setValue(0);
    auto_progress_bar_->setMaximumHeight(16);
    auto_progress_bar_->setVisible(false);
    ctrl_layout->addWidget(auto_progress_bar_);

    // Row 4: Manual point selection + output code + apply/refine/record/next (2 tight rows + slider)
    auto* node_row = new QHBoxLayout();
    node_row->setSpacing(5);
    point_combo_ = new QComboBox(ctrl_card);
    for (uint16_t x : uv::core::kDacNodeX) {
        point_combo_->addItem(QString::number(x), static_cast<int>(x));
    }
    point_combo_->setMinimumWidth(84);
    connect(point_combo_, QOverload<int>::of(&QComboBox::activated), this, &DacPanel::on_select_point);

    target_spin_ = new QSpinBox(ctrl_card);
    target_spin_->setRange(0, 0);
    target_spin_->setMinimumWidth(88);

    apply_button_ = new QPushButton(QStringLiteral("应用"), ctrl_card);
    set_button_role(apply_button_, "primary");
    connect(apply_button_, &QPushButton::clicked, this, &DacPanel::on_adjust_target);

    node_row->addWidget(new QLabel(QStringLiteral("设定 x:"), ctrl_card));
    node_row->addWidget(point_combo_, 1);
    target_range_label_ = new QLabel(QStringLiteral("输出 y: —"), ctrl_card);
    node_row->addWidget(target_range_label_);
    node_row->addWidget(target_spin_, 1);
    node_row->addWidget(apply_button_);
    ctrl_layout->addLayout(node_row);

    target_slider_ = new QSlider(Qt::Horizontal, ctrl_card);
    target_slider_->setRange(0, 0);
    connect(target_slider_, &QSlider::valueChanged, target_spin_, &QSpinBox::setValue);
    connect(target_spin_, QOverload<int>::of(&QSpinBox::valueChanged), target_slider_, &QSlider::setValue);
    connect(target_spin_, QOverload<int>::of(&QSpinBox::valueChanged), this, [this](int) { update_controls(); });
    ctrl_layout->addWidget(target_slider_);

    auto* node_act_row = new QHBoxLayout();
    node_act_row->setSpacing(5);
    refine_node_button_ = new QPushButton(QStringLiteral("单点逼近"), ctrl_card);
    refine_node_button_->setToolTip(QStringLiteral("对当前设定值 x 自动逼近基准亮度并记录"));
    connect(refine_node_button_, &QPushButton::clicked, this, &DacPanel::on_refine_current_node);

    record_button_ = new QPushButton(QStringLiteral("记录当前点"), ctrl_card);
    connect(record_button_, &QPushButton::clicked, this, &DacPanel::on_record_point);

    next_node_button_ = new QPushButton(QStringLiteral("下一点→"), ctrl_card);
    next_node_button_->setToolTip(QStringLiteral("优先跳转到未标定或误差超标节点"));
    connect(next_node_button_, &QPushButton::clicked, this, &DacPanel::on_next_node);

    node_act_row->addWidget(refine_node_button_, 1);
    node_act_row->addWidget(record_button_, 1);
    node_act_row->addWidget(next_node_button_, 1);
    ctrl_layout->addLayout(node_act_row);

    right_col->addWidget(ctrl_card);

    // Card 2: Table + Curve plot (main expanding region)
    auto* data_card = new QFrame(right_pane);
    set_widget_property(data_card, "role", "panelCard");
    auto* data_layout = new QVBoxLayout(data_card);
    data_layout->setContentsMargins(8, 6, 8, 6);
    data_layout->setSpacing(5);

    table_ = new QTableWidget(static_cast<int>(uv::core::kDacNodeCount), 6, data_card);
    table_->setHorizontalHeaderLabels({
        QStringLiteral("x"),
        QStringLiteral("y"),
        QStringLiteral("基准"),
        QStringLiteral("目标"),
        QStringLiteral("ΔL"),
        QStringLiteral("状态"),
    });
    table_->setAlternatingRowColors(true);
    table_->setEditTriggers(QAbstractItemView::NoEditTriggers);
    table_->setSelectionBehavior(QAbstractItemView::SelectRows);
    table_->setSelectionMode(QAbstractItemView::SingleSelection);
    table_->horizontalHeader()->setSectionResizeMode(QHeaderView::Stretch);
    table_->verticalHeader()->hide();
    table_->verticalHeader()->setDefaultSectionSize(20);
    for (int r = 0; r < static_cast<int>(uv::core::kDacNodeCount); ++r) {
        auto* item = new QTableWidgetItem(QString::number(uv::core::kDacNodeX[static_cast<size_t>(r)]));
        item->setTextAlignment(Qt::AlignCenter);
        table_->setItem(r, 0, item);
    }
    table_->setMinimumHeight(130);
    connect(table_, &QTableWidget::cellClicked, this, [this](int r, int) { on_choose_row(r); });
    data_layout->addWidget(table_, 3);

    auto* plot_hdr = new QHBoxLayout();
    plot_hdr->setSpacing(4);
    plot_mode_combo_ = new QComboBox(data_card);
    plot_mode_combo_->addItem(QStringLiteral("传递曲线 y(x)"), 0);
    plot_mode_combo_->addItem(QStringLiteral("亮度对比 L(x)"), 1);
    plot_mode_combo_->setMinimumWidth(122);
    connect(plot_mode_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &DacPanel::on_plot_mode_changed);

    clear_button_ = new QPushButton(QStringLiteral("清空"), data_card);
    set_button_role(clear_button_, "subtle");
    connect(clear_button_, &QPushButton::clicked, this, &DacPanel::on_clear_points);

    export_button_ = new QPushButton(QStringLiteral("导出 ZIP"), data_card);
    set_button_role(export_button_, "primary");
    export_button_->setToolTip(QStringLiteral("导出 4096 点 LUT 压缩包至目录：%1")
                                   .arg(QString::fromStdWString(output_root_.wstring())));
    connect(export_button_, &QPushButton::clicked, this, &DacPanel::on_export_lut);

    verify_button_ = new QPushButton(QStringLiteral("回测"), data_card);
    set_button_role(verify_button_, "success");
    verify_button_->setToolTip(QStringLiteral("在 NORMAL 模式下测试多组设定值 x，验证目标与基准亮度残差 ΔL"));
    connect(verify_button_, &QPushButton::clicked, this, &DacPanel::on_run_verification);

    plot_hdr->addWidget(plot_mode_combo_, 1);
    plot_hdr->addWidget(clear_button_);
    plot_hdr->addWidget(export_button_);
    plot_hdr->addWidget(verify_button_);
    data_layout->addLayout(plot_hdr);

    plot_ = new QCustomPlot(data_card);
    plot_->setBackground(Qt::white);
    plot_->setMinimumHeight(120);
    plot_->addGraph();  // 0: reference line / L_ref curve
    plot_->addGraph();  // 1: transfer curve / L_tgt curve
    plot_->addGraph();  // 2: scatter points
    data_layout->addWidget(plot_, 2);

    right_col->addWidget(data_card, 1);

    // Card 3: Compact 2-row ADB deploy card (fits narrow right pane cleanly)
    auto* deploy_card = new QFrame(right_pane);
    set_widget_property(deploy_card, "role", "panelCard");
    auto* deploy_lay = new QVBoxLayout(deploy_card);
    deploy_lay->setContentsMargins(8, 5, 8, 5);
    deploy_lay->setSpacing(4);

    auto* adb_dev_row = new QHBoxLayout();
    adb_dev_row->setSpacing(5);
    adb_dev_row->addWidget(new QLabel(QStringLiteral("目标 ADB:"), deploy_card));
    adb_target_label_ = new QLabel(deploy_card);
    set_label_role(adb_target_label_, "pathBadge");
    adb_target_label_->setMinimumWidth(120);
    adb_target_label_->setSizePolicy(QSizePolicy::Ignored, QSizePolicy::Preferred);
    adb_target_label_->setTextInteractionFlags(Qt::TextSelectableByMouse);

    adb_refresh_button_ = new QPushButton(QStringLiteral("刷新"), deploy_card);
    adb_refresh_button_->setToolTip(QStringLiteral("检测当前目标相机对应的在线 ADB 设备"));
    connect(adb_refresh_button_, &QPushButton::clicked, this, &DacPanel::on_refresh_adb_devices);

    adb_dev_row->addWidget(adb_target_label_, 1);
    adb_dev_row->addWidget(adb_refresh_button_);
    deploy_lay->addLayout(adb_dev_row);

    auto* adb_act_row = new QHBoxLayout();
    adb_act_row->setSpacing(5);
    adb_deploy_button_ = new QPushButton(QStringLiteral("推送 dac_curve.bin"), deploy_card);
    set_button_role(adb_deploy_button_, "success");
    adb_deploy_button_->setToolTip(
        QStringLiteral("推送 8192 字节 LUT 至 /userdata/dac_curve.bin（自动备份 + 双次 SHA-256 校验）"));
    connect(adb_deploy_button_, &QPushButton::clicked, this, &DacPanel::on_deploy_adb);

    adb_reload_button_ = new QPushButton(QStringLiteral("重载服务"), deploy_card);
    set_button_role(adb_reload_button_, "primary");
    connect(adb_reload_button_, &QPushButton::clicked, this, &DacPanel::on_reload_camera);

    copy_recovery_button_ = new QPushButton(QStringLiteral("回滚命令"), deploy_card);
    set_button_role(copy_recovery_button_, "subtle");
    copy_recovery_button_->setVisible(false);
    connect(copy_recovery_button_, &QPushButton::clicked, this, &DacPanel::on_copy_recovery_command);

    adb_act_row->addWidget(adb_deploy_button_, 2);
    adb_act_row->addWidget(adb_reload_button_, 1);
    adb_act_row->addWidget(copy_recovery_button_);
    deploy_lay->addLayout(adb_act_row);

    right_col->addWidget(deploy_card);

    body->addWidget(right_pane);
    body->setStretchFactor(0, 7);
    body->setStretchFactor(1, 3);
    body->setSizes({760, 440});
    root->addWidget(body, 1);

    status_label_ = new QLabel(
        QStringLiteral("选择基准模式后点击顶部「打开画面」即可自动检测 DAC 接口并开始标定。"),
        this);
    set_label_role(status_label_, "infoBanner");
    status_label_->setWordWrap(true);
    root->addWidget(status_label_);

    poll_timer_.setInterval(50);
    connect(&poll_timer_, &QTimer::timeout, this, &DacPanel::on_poll_previews);

    update_target_curve_summary();
    on_reference_mode_changed();
    render_project();
    sync_table_selection(point_combo_->currentIndex());
    update_adb_target_display();
    update_controls();
}

DacPanel::~DacPanel() {
    cancel_flag_.store(true, std::memory_order_relaxed);
    poll_timer_.stop();
    if (job_) {
        job_->wait();
        delete job_;
        job_ = nullptr;
    }
    if (session_ && session_->is_active()) {
        session_->stop();
    }
    close_streams();
}

void DacPanel::set_output_root(const std::filesystem::path& root) {
    output_root_ = root;
    if (export_button_) {
        export_button_->setToolTip(QStringLiteral("导出 4096 点 LUT 压缩包至目录：%1")
                                       .arg(QString::fromStdWString(output_root_.wstring())));
    }
}

void DacPanel::set_cameras(const QList<QCameraDevice>& cameras) {
    check_hotplug_disconnect(cameras);
    cameras_ = cameras;
    if (is_connected() || is_active() || is_busy()) {
        return;
    }

    catalog_.clear();
    const QByteArray prev_id = reference_combo_->currentData().toByteArray();
    reference_combo_->blockSignals(true);
    reference_combo_->clear();
    reference_combo_->addItem(QStringLiteral("请选择参考设备"), QByteArray());
    for (const auto& cam : cameras_) {
        const std::string key = camera_key(cam);
        const std::vector<uint8_t> kb(key.begin(), key.end());
        const QString hash8 = QString::fromStdString(uv::calibration::sha256_hex(kb).substr(0, 8));
        reference_combo_->addItem(QStringLiteral("%1 [%2]").arg(cam.description()).arg(hash8), cam.id());
        reference_combo_->setItemData(reference_combo_->count() - 1, QString::fromStdString(key), Qt::ToolTipRole);
        if (!prev_id.isEmpty() && cam.id() == prev_id) {
            reference_combo_->setCurrentIndex(reference_combo_->count() - 1);
        }
    }
    reference_combo_->blockSignals(false);
    refresh_reference_resolutions();
    update_controls();
    if (isVisible() && !cameras_.isEmpty()) {
        on_scan_devices();
    }
}

void DacPanel::on_reference_mode_changed() {
    if (is_connected() || is_active() || is_busy()) return;
    ref_mode_ = static_cast<uv::core::DacReferenceMode>(ref_mode_combo_->currentData().toInt());
    const bool dual = is_dual_mode();
    dual_ref_container_->setVisible(dual);
    target_curve_container_->setVisible(!dual);
    ref_preview_container_->setVisible(dual);
    update_target_curve_summary();
    render_curve_plot();
    update_controls();
}

void DacPanel::update_target_curve_summary() {
    if (!target_curve_label_) return;
    const auto nodes = target_curve_.evaluate_nodes();
    QString kind_str;
    switch (target_curve_.kind) {
        case uv::core::TargetCurveKind::Linear: kind_str = QStringLiteral("线性"); break;
        case uv::core::TargetCurveKind::Gamma:
            kind_str = QStringLiteral("γ=%1").arg(target_curve_.gamma, 0, 'f', 2);
            break;
        case uv::core::TargetCurveKind::CustomNodes: kind_str = QStringLiteral("17点"); break;
    }
    target_curve_label_->setText(
        QStringLiteral("%1 (%2, %3→%4)")
            .arg(QString::fromUtf8(target_curve_.name.c_str()))
            .arg(kind_str)
            .arg(nodes.front(), 0, 'f', 1)
            .arg(nodes.back(), 0, 'f', 1));
}

void DacPanel::on_configure_target_curve() {
    if (is_active() || is_busy()) return;

    QDialog dlg(this);
    dlg.setWindowTitle(QStringLiteral("编辑统一目标亮度曲线 L*(x)"));
    dlg.resize(440, 480);
    auto* lay = new QVBoxLayout(&dlg);

    auto* form = new QFormLayout();
    auto* name_edit = new QLineEdit(QString::fromUtf8(target_curve_.name.c_str()), &dlg);
    auto* kind_combo = new QComboBox(&dlg);
    kind_combo->addItem(QStringLiteral("线性（L_min → L_max）"), static_cast<int>(uv::core::TargetCurveKind::Linear));
    kind_combo->addItem(QStringLiteral("幂函数（Gamma 曲线）"), static_cast<int>(uv::core::TargetCurveKind::Gamma));
    kind_combo->addItem(QStringLiteral("自定义 17 节点亮度表"), static_cast<int>(uv::core::TargetCurveKind::CustomNodes));
    kind_combo->setCurrentIndex(static_cast<int>(target_curve_.kind));

    auto* min_spin = new QDoubleSpinBox(&dlg);
    min_spin->setRange(0.0, 255.0);
    min_spin->setDecimals(1);
    min_spin->setValue(target_curve_.min_brightness);

    auto* max_spin = new QDoubleSpinBox(&dlg);
    max_spin->setRange(0.0, 255.0);
    max_spin->setDecimals(1);
    max_spin->setValue(target_curve_.max_brightness);

    auto* gamma_spin = new QDoubleSpinBox(&dlg);
    gamma_spin->setRange(0.1, 5.0);
    gamma_spin->setSingleStep(0.05);
    gamma_spin->setDecimals(2);
    gamma_spin->setValue(target_curve_.gamma);

    form->addRow(QStringLiteral("曲线名称："), name_edit);
    form->addRow(QStringLiteral("曲线类型："), kind_combo);
    form->addRow(QStringLiteral("最低亮度 L_min："), min_spin);
    form->addRow(QStringLiteral("最高亮度 L_max："), max_spin);
    form->addRow(QStringLiteral("Gamma 指数："), gamma_spin);
    lay->addLayout(form);

    auto* node_table = new QTableWidget(static_cast<int>(uv::core::kDacNodeCount), 2, &dlg);
    node_table->setHorizontalHeaderLabels({QStringLiteral("设定值 x"), QStringLiteral("目标亮度 L*(x) (0..255)")});
    node_table->horizontalHeader()->setSectionResizeMode(QHeaderView::Stretch);
    node_table->verticalHeader()->hide();
    node_table->verticalHeader()->setDefaultSectionSize(22);

    const auto init_nodes = target_curve_.evaluate_nodes();
    for (int r = 0; r < static_cast<int>(uv::core::kDacNodeCount); ++r) {
        auto* x_item = new QTableWidgetItem(QString::number(uv::core::kDacNodeX[static_cast<size_t>(r)]));
        x_item->setFlags(Qt::ItemIsEnabled);
        x_item->setTextAlignment(Qt::AlignCenter);
        node_table->setItem(r, 0, x_item);

        auto* l_item = new QTableWidgetItem(QString::number(init_nodes[static_cast<size_t>(r)], 'f', 2));
        l_item->setTextAlignment(Qt::AlignCenter);
        node_table->setItem(r, 1, l_item);
    }
    lay->addWidget(node_table, 1);

    auto refresh_preview = [&]() {
        const auto kind = static_cast<uv::core::TargetCurveKind>(kind_combo->currentData().toInt());
        const bool is_custom = (kind == uv::core::TargetCurveKind::CustomNodes);
        min_spin->setEnabled(!is_custom);
        max_spin->setEnabled(!is_custom);
        gamma_spin->setEnabled(kind == uv::core::TargetCurveKind::Gamma);
        node_table->setEditTriggers(is_custom ? QAbstractItemView::AllEditTriggers : QAbstractItemView::NoEditTriggers);

        if (!is_custom && min_spin->value() <= max_spin->value()) {
            try {
                const auto tmp = (kind == uv::core::TargetCurveKind::Linear)
                    ? uv::core::TargetBrightnessCurve::make_linear(min_spin->value(), max_spin->value())
                    : uv::core::TargetBrightnessCurve::make_gamma(min_spin->value(), max_spin->value(), gamma_spin->value());
                const auto ns = tmp.evaluate_nodes();
                for (int r = 0; r < static_cast<int>(uv::core::kDacNodeCount); ++r) {
                    node_table->item(r, 1)->setText(QString::number(ns[static_cast<size_t>(r)], 'f', 2));
                }
            } catch (...) {
            }
        }
    };
    connect(kind_combo, QOverload<int>::of(&QComboBox::currentIndexChanged), &dlg, [&](int) { refresh_preview(); });
    connect(min_spin, QOverload<double>::of(&QDoubleSpinBox::valueChanged), &dlg, [&](double) { refresh_preview(); });
    connect(max_spin, QOverload<double>::of(&QDoubleSpinBox::valueChanged), &dlg, [&](double) { refresh_preview(); });
    connect(gamma_spin, QOverload<double>::of(&QDoubleSpinBox::valueChanged), &dlg, [&](double) { refresh_preview(); });
    refresh_preview();

    auto* btns = new QDialogButtonBox(QDialogButtonBox::Ok | QDialogButtonBox::Cancel, &dlg);
    connect(btns, &QDialogButtonBox::accepted, &dlg, &QDialog::accept);
    connect(btns, &QDialogButtonBox::rejected, &dlg, &QDialog::reject);
    lay->addWidget(btns);

    if (dlg.exec() != QDialog::Accepted) return;

    try {
        const auto kind = static_cast<uv::core::TargetCurveKind>(kind_combo->currentData().toInt());
        const std::string cname = name_edit->text().trimmed().toUtf8().toStdString();
        if (kind == uv::core::TargetCurveKind::Linear) {
            target_curve_ = uv::core::TargetBrightnessCurve::make_linear(min_spin->value(), max_spin->value(), cname);
        } else if (kind == uv::core::TargetCurveKind::Gamma) {
            target_curve_ = uv::core::TargetBrightnessCurve::make_gamma(
                min_spin->value(), max_spin->value(), gamma_spin->value(), cname);
        } else {
            std::array<double, uv::core::kDacNodeCount> vals{};
            for (size_t i = 0; i < uv::core::kDacNodeCount; ++i) {
                bool ok = false;
                const double v = node_table->item(static_cast<int>(i), 1)->text().toDouble(&ok);
                if (!ok) throw std::invalid_argument("节点亮度包含无效数字。");
                vals[i] = v;
            }
            target_curve_ = uv::core::TargetBrightnessCurve::from_node_brightness(vals, cname);
        }
        update_target_curve_summary();
        render_curve_plot();
        status_label_->setText(QStringLiteral("已更新目标亮度曲线：%1").arg(QString::fromUtf8(target_curve_.name.c_str())));
    } catch (const std::exception& ex) {
        QMessageBox::warning(this, QStringLiteral("目标曲线参数无效"), QString::fromUtf8(ex.what()));
    }
}

void DacPanel::on_load_target_curve() {
    if (is_active() || is_busy()) return;
    const QString start = std::filesystem::exists(output_root_)
        ? QString::fromStdWString(output_root_.wstring())
        : QDir::currentPath();
    const QString chosen = QFileDialog::getOpenFileName(
        this, QStringLiteral("加载目标亮度曲线 (JSON)"), start, QStringLiteral("JSON 曲线 (*.json)"));
    if (chosen.isEmpty()) return;

    try {
        std::ifstream ifs(std::filesystem::path(chosen.toStdWString()), std::ios::binary);
        if (!ifs) throw std::runtime_error("无法读取文件。");
        std::ostringstream oss;
        oss << ifs.rdbuf();
        target_curve_ = uv::core::TargetBrightnessCurve::from_json_string(oss.str());
        update_target_curve_summary();
        render_curve_plot();
        status_label_->setText(QStringLiteral("已加载目标亮度曲线：%1").arg(chosen));
    } catch (const std::exception& ex) {
        QMessageBox::warning(this, QStringLiteral("加载目标亮度曲线失败"), QString::fromUtf8(ex.what()));
    }
}

void DacPanel::on_save_curve_from_points() {
    if (is_busy()) return;
    uv::core::TargetBrightnessCurve to_save = target_curve_;
    if (is_dual_mode()) {
        if (points_.size() != uv::core::kDacNodeCount) {
            QMessageBox::information(
                this,
                QStringLiteral("需要完整 17 点参考亮度"),
                QStringLiteral("双机模式下，请先完成全部 17 个标定点的采集，再将参考机的实测亮度保存为统一标准曲线 JSON。"));
            return;
        }
        std::array<double, uv::core::kDacNodeCount> ref_nodes{};
        for (size_t i = 0; i < uv::core::kDacNodeCount; ++i) {
            ref_nodes[i] = points_.at(uv::core::kDacNodeX[i]).reference_mean;
            if (i > 0 && ref_nodes[i] < ref_nodes[i - 1]) {
                ref_nodes[i] = ref_nodes[i - 1];
            }
        }
        const std::string cname = reference_identity_.empty()
            ? std::string("黄金参考相机基准曲线")
            : ("参考机基准 (" + reference_identity_ + ")");
        to_save = uv::core::TargetBrightnessCurve::from_node_brightness(ref_nodes, cname);
    }

    try {
        const std::string json_str = to_save.to_json_string();
        std::error_code ec;
        std::filesystem::create_directories(output_root_, ec);
        const QString def_path = QString::fromStdWString((output_root_ / "target-brightness-curve.json").wstring());
        const QString chosen = QFileDialog::getSaveFileName(
            this, QStringLiteral("保存目标亮度曲线 (JSON)"), def_path, QStringLiteral("JSON 曲线 (*.json)"));
        if (chosen.isEmpty()) return;
        std::filesystem::path out_path(chosen.toStdWString());
        if (out_path.extension() != ".json" && out_path.extension() != ".JSON") {
            out_path.replace_extension(".json");
        }
        const std::vector<uint8_t> bytes(json_str.begin(), json_str.end());
        uv::calibration::atomic_write_bytes(out_path, bytes, /*sync=*/true, /*overwrite=*/true);
        status_label_->setText(QStringLiteral("✓ 已保存统一目标亮度曲线：%1").arg(QString::fromStdWString(out_path.wstring())));
    } catch (const std::exception& ex) {
        QMessageBox::warning(this, QStringLiteral("保存目标亮度曲线失败"), QString::fromUtf8(ex.what()));
    }
}

void DacPanel::check_hotplug_disconnect(const QList<QCameraDevice>& cameras) {
    if (!is_connected()) return;
    std::set<QString> ids;
    for (const auto& c : cameras) ids.insert(QString::fromUtf8(c.id()));
    for (const auto& p : previews_) {
        if (ids.find(p->device_id()) == ids.end()) {
            connection_lost(QStringLiteral("设备已断开或移除"));
            break;
        }
    }
}

void DacPanel::on_reference_camera_changed() {
    refresh_reference_resolutions();
    update_controls();
}

void DacPanel::refresh_reference_resolutions() {
    const QByteArray id = reference_combo_->currentData().toByteArray();
    const std::string key = QString::fromUtf8(id).toStdString();
    const auto it = ref_res_selections_.find(key);

    reference_res_combo_->blockSignals(true);
    reference_res_combo_->clear();
    for (const auto& cam : cameras_) {
        if (cam.id() == id) {
            for (const auto& sz : unique_resolutions(cam)) {
                reference_res_combo_->addItem(QStringLiteral("%1×%2").arg(sz.width()).arg(sz.height()), sz);
            }
            break;
        }
    }
    if (reference_res_combo_->count() == 0) {
        reference_res_combo_->addItem(
            id.isEmpty() ? QStringLiteral("无可用分辨率") : QStringLiteral("未报告分辨率"),
            QSize());
    }
    int restore = 0;
    if (it != ref_res_selections_.end() && it->second.isValid()) {
        for (int i = 0; i < reference_res_combo_->count(); ++i) {
            if (reference_res_combo_->itemData(i).toSize() == it->second) {
                restore = i;
                break;
            }
        }
    }
    reference_res_combo_->setCurrentIndex(restore);
    reference_res_combo_->blockSignals(false);
    update_resolution_displays();
}

void DacPanel::on_reference_resolution_changed() {
    const QByteArray id = reference_combo_->currentData().toByteArray();
    if (!id.isEmpty()) {
        ref_res_selections_[QString::fromUtf8(id).toStdString()] = reference_res_combo_->currentData().toSize();
    }
    update_resolution_displays();
}

std::optional<uv::dac::DacDeviceEndpoint> DacPanel::match_endpoint(const QCameraDevice& cam) const {
    const std::string qt_key = video_key(camera_key(cam));
    std::optional<uv::dac::DacDeviceEndpoint> matched;
    for (const auto& ep : catalog_) {
        if (video_key(ep.device_id) == qt_key) {
            if (matched.has_value()) return std::nullopt;  // ambiguous
            matched = ep;
        }
    }
    return matched;
}

void DacPanel::ensure_scanned() {
    if (is_active() || is_connected() || is_busy()) return;
    if (!catalog_.empty() || cameras_.isEmpty()) return;
    on_scan_devices();
}

void DacPanel::on_scan_devices() {
    if (is_active() || is_connected() || is_busy()) return;
    pending_open_.reset();
    catalog_.clear();
    status_label_->setText(QStringLiteral("正在以只读方式检测 DAC 控制接口……"));
    run_job(JobKind::Scan, [this]() { job_scan_result_ = uv::dac::discover_dac_devices(); });
}

void DacPanel::open_target(const QCameraDevice& target_camera, const QSize& target_resolution) {
    if (is_connected() || is_busy() || is_active()) return;
    if (target_camera.isNull()) {
        throw std::invalid_argument("请先在顶部选择目标 USB 相机。");
    }

    QCameraDevice ref_camera;
    if (is_dual_mode()) {
        const QByteArray ref_id = reference_combo_->currentData().toByteArray();
        if (ref_id.isEmpty()) {
            throw std::invalid_argument("双机模式下，请先在本页选择参考设备（或切换为「单机目标曲线」模式）。");
        }
        if (target_camera.id() == ref_id) {
            throw std::invalid_argument("目标设备与参考设备不可为同一台相机。");
        }
        for (const auto& c : cameras_) {
            if (c.id() == ref_id) {
                ref_camera = c;
                break;
            }
        }
        if (ref_camera.isNull()) {
            throw std::invalid_argument("所选参考设备当前不可用，请刷新设备列表。");
        }
    }

    const bool has_target_ep = match_endpoint(target_camera).has_value();
    const bool has_ref_ep = !is_dual_mode() || match_endpoint(ref_camera).has_value();
    if (has_target_ep && has_ref_ep) {
        open_target_from_catalog(target_camera, target_resolution);
        return;
    }

    pending_open_ = PendingOpenRequest{target_camera, target_resolution};
    catalog_.clear();
    status_label_->setText(QStringLiteral("正在自动检测 DAC 控制接口并打开画面……"));
    run_job(JobKind::Scan, [this]() { job_scan_result_ = uv::dac::discover_dac_devices(); });
}

void DacPanel::open_target_from_catalog(const QCameraDevice& target_camera, const QSize& target_resolution) {
    const auto target_ep = match_endpoint(target_camera);
    if (!target_ep.has_value()) {
        throw std::invalid_argument("目标设备未检测到支持 dac-mode-v1 的 DAC 控制接口，请确认设备连接及固件版本。");
    }

    QCameraDevice ref_camera;
    std::optional<uv::dac::DacDeviceEndpoint> ref_ep;
    if (is_dual_mode()) {
        const QByteArray ref_id = reference_combo_->currentData().toByteArray();
        if (ref_id.isEmpty()) {
            throw std::invalid_argument("双机模式下，请先在本页选择参考设备（或切换为「单机目标曲线」模式）。");
        }
        if (target_camera.id() == ref_id) {
            throw std::invalid_argument("目标设备与参考设备不可为同一台相机。");
        }
        for (const auto& c : cameras_) {
            if (c.id() == ref_id) {
                ref_camera = c;
                break;
            }
        }
        if (ref_camera.isNull()) {
            throw std::invalid_argument("所选参考设备当前不可用，请刷新设备列表。");
        }
        ref_ep = match_endpoint(ref_camera);
        if (!ref_ep.has_value()) {
            throw std::invalid_argument("参考设备未检测到支持 dac-mode-v1 的 DAC 控制接口，请确认设备连接及固件版本。");
        }
        if (target_ep->device_id == ref_ep->device_id || target_ep->identity == ref_ep->identity ||
            (!target_ep->serial_number.empty() && target_ep->serial_number == ref_ep->serial_number)) {
            throw std::invalid_argument("所选两路设备身份重复或关联至同一 USB 物理设备，无法安全开展标定。");
        }
    }

    target_conn_ = uv::dac::open_platform_dac_device(*target_ep);
    const QString new_target_name = !target_camera.description().isEmpty()
        ? target_camera.description()
        : QString::fromStdString(target_ep->friendly_name);
    const bool target_changed =
        (target_serial_ != target_ep->serial_number) ||
        (target_name_ != new_target_name);
    target_identity_ = target_ep->identity;
    target_name_ = new_target_name;
    target_serial_ = target_ep->serial_number;
    if (is_dual_mode()) {
        reference_conn_ = uv::dac::open_platform_dac_device(*ref_ep);
        reference_identity_ = ref_ep->identity;
        reference_serial_ = ref_ep->serial_number;
    } else {
        reference_conn_.reset();
        reference_identity_ = "curve:" + target_curve_.name;
        reference_serial_.clear();
    }
    if (target_changed) {
        reset_adb_deploy_state();
    }

    fault_ = false;
    fault_flag_.store(false, std::memory_order_relaxed);
    samples_.clear();
    actual_resolutions_.clear();
    opened_at_sec_ = uv::dac::ManualDacSession::default_monotonic_seconds();

    try {
        if (is_dual_mode()) {
            const QSize ref_res = reference_res_combo_->currentData().toSize();
            auto ref_preview = std::make_unique<uv::dac::DacCameraPreview>(ref_camera, ref_res, this);
            connect(ref_preview.get(), &uv::dac::DacCameraPreview::failed, this, &DacPanel::connection_lost);
            previews_.push_back(std::move(ref_preview));
        }
        auto tgt_preview = std::make_unique<uv::dac::DacCameraPreview>(target_camera, target_resolution, this);
        connect(tgt_preview.get(), &uv::dac::DacCameraPreview::failed, this, &DacPanel::connection_lost);
        previews_.push_back(std::move(tgt_preview));

        for (auto& p : previews_) p->start();
    } catch (...) {
        close_streams();
        target_conn_.reset();
        reference_conn_.reset();
        throw;
    }

    set_target_range(target_ep->calibration_max);
    poll_timer_.start();
    status_label_->setText(
        is_dual_mode()
            ? QStringLiteral("双路画面已连接；点击「开始标定」后可使用「一键自动标定」拟合 17 点，再逐点复核微调。")
            : QStringLiteral("单机目标曲线模式已连接；点击「开始标定」后可使用「一键自动标定」对齐目标亮度曲线。"));
    update_resolution_displays();
    update_adb_target_display();
    update_controls();
}

void DacPanel::set_target_range(std::optional<uint16_t> limit) {
    const int maximum = limit.value_or(0);
    // A range change can clamp the value. Do not emit a user edit on disconnect.
    const bool spin_blocked = target_spin_->blockSignals(true);
    const bool slider_blocked = target_slider_->blockSignals(true);
    target_spin_->setRange(0, maximum);
    target_slider_->setRange(0, maximum);
    target_spin_->blockSignals(spin_blocked);
    target_slider_->blockSignals(slider_blocked);
    target_range_label_->setText(limit ? QStringLiteral("输出 y: 0–%1").arg(maximum)
                                       : QStringLiteral("输出 y: —"));
}

bool DacPanel::close_connection() {
    if (is_active() || is_busy()) return false;
    close_streams();
    target_conn_.reset();
    reference_conn_.reset();
    pending_open_.reset();
    update_controls();
    return true;
}

bool DacPanel::confirm_close(QWidget* parent) {
    QWidget* owner = parent ? parent : this;
    if (is_busy()) {
        QMessageBox::information(owner, QStringLiteral("设备操作进行中"),
                                 QStringLiteral("请等待当前设备控制及状态恢复操作完成后，再关闭窗口。"));
        return false;
    }
    if (is_active()) {
        if (QMessageBox::question(
                owner,
                QStringLiteral("确认结束标定"),
                QStringLiteral("当前正在进行 DAC 亮度标定，是否立即取消并恢复设备的原始输入与映射模式？（待恢复完成后请再次关闭窗口）"),
                QMessageBox::Yes | QMessageBox::No,
                QMessageBox::No) == QMessageBox::Yes) {
            on_cancel_calibration();
        }
        return false;
    }
    return true;
}

void DacPanel::close_streams() {
    poll_timer_.stop();
    set_target_range(std::nullopt);
    for (auto& p : previews_) {
        if (p) p->close();
    }
    previews_.clear();
    samples_.clear();
    actual_resolutions_.clear();
    for (int i = 0; i < 2; ++i) {
        if (preview_widgets_[i]) {
            preview_widgets_[i]->clear_frame();
        }
    }
    brightness_label_->setText(QStringLiteral("平均灰度：参考 —  |  目标 —  |  差值 —"));
    update_resolution_displays();
}

void DacPanel::connection_lost(const QString& text) {
    cancel_flag_.store(true, std::memory_order_relaxed);
    pending_open_.reset();
    catalog_.clear();
    fault_ = true;
    fault_flag_.store(true, std::memory_order_relaxed);
    status_label_->setText(QStringLiteral("视频预览连接异常或已断开：") + text);
    close_streams();
    if (!is_busy() && is_active()) {
        on_cancel_calibration();
    }
    update_controls();
}

void DacPanel::on_poll_previews() {
    bool res_changed = false;
    for (int i = 0; i < static_cast<int>(previews_.size()); ++i) {
        auto pkt = previews_[static_cast<size_t>(i)]->take_latest();
        if (!pkt.has_value()) continue;
        samples_[i] = pkt->sample;
        const QSize actual(pkt->width, pkt->height);
        if (actual_resolutions_[i] != actual) {
            actual_resolutions_[i] = actual;
            res_changed = true;
        }
        const auto fmt = (pkt->channels == 1) ? VideoPixelFormat::Gray8 : VideoPixelFormat::Rgba8;
        const int widget_idx = is_dual_mode() ? i : 1;
        preview_widgets_[widget_idx]->present_frame(
            pkt->pixels.data(), pkt->width, pkt->height, pkt->width * pkt->channels, fmt);
        if (is_dual_mode() && pkt->sample.has_point_source_metrics &&
            pkt->sample.roi_width > 0 && pkt->sample.roi_height > 0) {
            const auto st = uv::dac::evaluate_point_source(pkt->sample);
            QColor color(34, 197, 94);  // green
            QString label;
            bool dashed = false;
            switch (st) {
                case uv::dac::PointSourceState::Valid:
                    color = QColor(34, 197, 94);
                    label = QStringLiteral("ROI %1").arg(pkt->sample.roi_mean, 0, 'f', 1);
                    break;
                case uv::dac::PointSourceState::MultipleSpots:
                    color = QColor(56, 189, 248);  // cyan
                    label = QStringLiteral("ROI %1 (主斑)").arg(pkt->sample.roi_mean, 0, 'f', 1);
                    break;
                case uv::dac::PointSourceState::AreaTooLarge:
                    color = QColor(239, 68, 68);  // red
                    label = QStringLiteral("ROI 过曝 %1%").arg(pkt->sample.bright_area_ratio * 100.0, 0, 'f', 1);
                    dashed = true;
                    break;
                case uv::dac::PointSourceState::NoSpot:
                    color = QColor(251, 191, 36);  // amber
                    label = QStringLiteral("ROI %1 (无光斑)").arg(pkt->sample.roi_mean, 0, 'f', 1);
                    dashed = true;
                    break;
            }
            preview_widgets_[widget_idx]->set_roi_overlay(
                QRect(pkt->sample.roi_x, pkt->sample.roi_y, pkt->sample.roi_width, pkt->sample.roi_height),
                color, label, dashed, true);
        } else {
            preview_widgets_[widget_idx]->clear_roi_overlay();
        }
    }
    if (res_changed) {
        update_resolution_displays();
    }

    if (is_connected()) {
        const size_t expected_streams = is_dual_mode() ? 2u : 1u;
        const double now = uv::dac::ManualDacSession::default_monotonic_seconds();
        bool stale = (samples_.size() < expected_streams && (now - opened_at_sec_) > 5.0);
        if (!stale && is_active() && !is_busy()) {
            for (const auto& [idx, s] : samples_) {
                if (now - s.captured_at_sec > 2.0) {
                    stale = true;
                    break;
                }
            }
        }
        if (stale) {
            connection_lost(QStringLiteral("超时未接收到有效视频画面。"));
            return;
        }
        if (fresh_samples()) {
            const int tgt_idx = target_preview_index();
            const auto& tgt_s = samples_.at(tgt_idx);
            const bool dual = is_dual_mode();
            const double tgt_m = uv::dac::active_brightness(tgt_s, dual);
            double ref_m = 0.0;
            QString ref_tag;
            QString ps_info;
            QString warn;
            if (dual) {
                const auto& ref_s = samples_.at(0);
                ref_m = uv::dac::active_brightness(ref_s, true);
                ref_tag = QStringLiteral("参考");
                if (ref_s.has_point_source_metrics) {
                    const auto ps_state = uv::dac::evaluate_point_source(ref_s);
                    if (ps_state == uv::dac::PointSourceState::AreaTooLarge) {
                        ps_info = QStringLiteral(" (亮区 %1%)").arg(ref_s.bright_area_ratio * 100.0, 0, 'f', 1);
                        warn = QStringLiteral("  [⚠ 画面过曝/亮区过大，请调弱光源]");
                    } else if (ps_state == uv::dac::PointSourceState::MultipleSpots) {
                        ps_info = QStringLiteral(" (主斑+散射 %1%)").arg(ref_s.bright_area_ratio * 100.0, 0, 'f', 1);
                    } else if (ps_state == uv::dac::PointSourceState::NoSpot) {
                        ps_info = QStringLiteral(" (低增益/无光斑)");
                    } else {
                        ps_info = QStringLiteral(" (1斑 %1%)").arg(ref_s.bright_area_ratio * 100.0, 0, 'f', 1);
                    }
                }
            } else {
                const uint16_t cur_x = (!is_busy() && is_active() && session_->current_x().has_value())
                    ? *session_->current_x()
                    : static_cast<uint16_t>(point_combo_->currentData().toInt());
                ref_m = target_curve_.evaluate(cur_x);
                ref_tag = QStringLiteral("目标曲线(x=%1)").arg(cur_x);
            }
            const double diff = tgt_m - ref_m;
            if (warn.isEmpty() && tgt_s.clipped_high_ratio > 0.05) {
                warn = QStringLiteral("  [⚠ 亮削顶 %1%]").arg(tgt_s.clipped_high_ratio * 100.0, 0, 'f', 1);
            }
            brightness_label_->setText(
                QStringLiteral("%1：%2 %3%4  |  目标 %5  |  差值 %6%7%8")
                    .arg(dual ? QStringLiteral("光斑ROI灰度") : QStringLiteral("平均灰度"))
                    .arg(ref_tag)
                    .arg(ref_m, 0, 'f', 2)
                    .arg(ps_info)
                    .arg(tgt_m, 0, 'f', 2)
                    .arg(diff >= 0.0 ? QStringLiteral("+") : QString())
                    .arg(diff, 0, 'f', 2)
                    .arg(warn));
        } else {
            brightness_label_->setText(QStringLiteral("平均灰度：等待稳定新画面…"));
        }
    }
    record_button_->setEnabled(can_record());
}

bool DacPanel::fresh_samples() const {
    const int needed = is_dual_mode() ? 2 : 1;
    if (static_cast<int>(samples_.size()) < needed) return false;
    const double now = uv::dac::ManualDacSession::default_monotonic_seconds();
    for (int i = 0; i < needed; ++i) {
        const auto it = samples_.find(i);
        if (it == samples_.end()) return false;
        const double age = now - it->second.captured_at_sec;
        if (age < 0.0 || age > 2.0) return false;
        if (!is_busy() && is_active() && it->second.captured_at_sec < session_->ready_at_seconds()) return false;
    }
    return true;
}

bool DacPanel::can_record() const {
    return is_active() && !is_busy() && !fault_ && fresh_samples() &&
           session_->current_y().has_value() &&
           target_spin_->value() == static_cast<int>(*session_->current_y());
}

bool DacPanel::can_auto_calibrate() const {
    return is_active() && !is_busy() && !fault_ && is_connected();
}

uv::dac::AutoCalibrationOptions DacPanel::current_auto_options() const {
    uv::dac::AutoCalibrationOptions opts;
    opts.sweep_point_count = static_cast<size_t>(sweep_density_combo_->currentData().toInt());
    opts.steady_frame_count = steady_frames_spin_->value();
    opts.brightness_tolerance = tolerance_spin_->value();
    opts.enable_closed_loop_refine = refine_check_->isChecked();
    opts.max_refine_iterations = 8;
    opts.sample_timeout_sec = std::max(4.0, static_cast<double>(settle_spin_->value()) / 1000.0 + 3.5);
    opts.use_point_source_roi = is_dual_mode();
    return opts;
}

void DacPanel::on_recover_modes() {
    if (is_busy() || is_active() || !target_conn_) return;
    if (is_dual_mode() && !reference_conn_) return;
    if (QMessageBox::question(
            this,
            QStringLiteral("恢复正常模式"),
            QStringLiteral("即将把已连接设备切换回正常映射模式（NORMAL），保留当前输入值，不修改设备曲线文件。是否确认继续？"),
            QMessageBox::Yes | QMessageBox::No,
            QMessageBox::No) != QMessageBox::Yes) {
        return;
    }
    auto tgt = target_conn_;
    auto ref = reference_conn_;
    run_job(JobKind::RecoverModes, [tgt, ref]() {
        std::vector<std::string> errs;
        std::vector<std::pair<const char*, std::shared_ptr<uv::dac::SetpointDevice>>> devs = {
            {"目标", tgt},
        };
        if (ref) devs.push_back({"参考", ref});
        for (const auto& [label, dev] : devs) {
            try {
                dev->write_mode(uv::dac::kDacModeNormal);
                if (dev->read_mode() != uv::dac::kDacModeNormal) {
                    throw std::runtime_error("模式回读校验不一致");
                }
            } catch (const std::exception& ex) {
                errs.push_back(std::string(label) + "设备模式恢复失败：" + ex.what());
            }
        }
        if (!errs.empty()) {
            std::string joined;
            for (size_t i = 0; i < errs.size(); ++i) {
                if (i > 0) joined += "；";
                joined += errs[i];
            }
            throw std::runtime_error(joined);
        }
    });
}

void DacPanel::on_begin_calibration() {
    if (is_busy() || is_active() || !is_connected() || fault_ || !target_conn_) return;
    if (is_dual_mode() && !reference_conn_) return;
    if (!fresh_samples()) {
        status_label_->setText(QStringLiteral("需先获取有效的实时画面，方可开始标定。"));
        return;
    }
    const QString mode_desc = is_dual_mode()
        ? QStringLiteral("双相机模式：仅将目标设备临时切换为恒等映射（CALIBRATION_LINEAR），参考设备保持 NORMAL。")
        : QStringLiteral("单机目标曲线模式：将目标设备临时切换为恒等映射（CALIBRATION_LINEAR），对齐到当前目标亮度曲线。");
    const auto reply = QMessageBox::question(
        this,
        QStringLiteral("标定前确认"),
        mode_desc + QStringLiteral("\n不会删除或覆盖设备内的曲线文件。\n"
                                   "请确认相机曝光与增益已固定、光源场景稳定且无其他程序占用控制权。\n"
                                   "标定完成或取消后将自动恢复原始输入与模式。是否确认开始？"),
        QMessageBox::Yes | QMessageBox::No,
        QMessageBox::No);
    if (reply != QMessageBox::Yes) return;

    const double settle = static_cast<double>(settle_spin_->value()) / 1000.0;
    const uint16_t x = static_cast<uint16_t>(point_combo_->currentData().toInt());
    const bool single_target = !is_dual_mode();
    sync_table_selection(point_combo_->currentIndex());
    // Do not mistake a failed preflight for a failed restore of a previous session.
    session_.reset();
    run_job(JobKind::Begin, [this, settle, x, single_target]() {
        auto new_session = std::make_unique<uv::dac::ManualDacSession>(
            target_conn_, reference_conn_, points_, /*confirmed=*/true, settle,
            uv::dac::ManualDacSession::default_monotonic_seconds, single_target);
        if (fault_flag_.load(std::memory_order_relaxed)) {
            new_session->stop();
            job_new_session_ = std::move(new_session);
            throw std::runtime_error("设备画面已断开，已取消开始标定操作。");
        }
        try {
            new_session->select(x);
        } catch (...) {
            job_new_session_ = std::move(new_session);
            throw;
        }
        job_new_session_ = std::move(new_session);
    });
}

void DacPanel::on_auto_calibrate() {
    if (!can_auto_calibrate()) return;
    const auto opts = current_auto_options();
    const auto curve_opt = is_dual_mode()
        ? std::nullopt
        : std::optional<uv::core::TargetBrightnessCurve>(target_curve_);

    auto* tgt_preview = previews_[static_cast<size_t>(target_preview_index())].get();
    auto* ref_preview = is_dual_mode() ? previews_[0].get() : nullptr;
    auto tgt_sampler = [tgt_preview]() { return tgt_preview->peek_latest_sample(); };
    uv::dac::SampleProviderFn ref_sampler;
    if (ref_preview) {
        ref_sampler = [ref_preview]() { return ref_preview->peek_latest_sample(); };
    }

    auto_progress_bar_->setRange(0, 100);
    auto_progress_bar_->setValue(0);
    auto_progress_bar_->setFormat(QStringLiteral("准备自动标定…"));
    auto_progress_bar_->setVisible(true);

    run_job(
        JobKind::AutoCalibrate,
        [this, opts, curve_opt, tgt_sampler = std::move(tgt_sampler), ref_sampler = std::move(ref_sampler)]() {
            uv::dac::DacAutoCalibrator cal(tgt_sampler, ref_sampler);
            auto progress_cb = [this](const uv::dac::AutoProgress& p) {
                const int pct = (p.total_steps > 0) ? (p.completed_steps * 100 / p.total_steps) : 0;
                const QString txt = QString::fromUtf8(p.detail.c_str());
                const auto cur_x = p.current_x;
                QMetaObject::invokeMethod(
                    this,
                    [this, pct, txt, cur_x]() {
                        auto_progress_bar_->setValue(pct);
                        auto_progress_bar_->setFormat(QStringLiteral("%1 (%p%)").arg(txt));
                        status_label_->setText(txt);
                        render_project();
                        if (cur_x.has_value()) {
                            sync_current_node_ui(*cur_x);
                        }
                    },
                    Qt::QueuedConnection);
            };
            uv::dac::LightAdjustCallbackFn light_adjust_cb;
            if (session_->is_dual_camera()) {
                light_adjust_cb = [this](const uv::dac::LightAdjustRequest& req) -> uv::dac::LightAdjustAction {
                    if (cancel_flag_.load(std::memory_order_relaxed)) {
                        return uv::dac::LightAdjustAction::Cancel;
                    }
                    uv::dac::LightAdjustAction action = uv::dac::LightAdjustAction::Cancel;
                    QMetaObject::invokeMethod(
                        this,
                        [this, req, &action]() { action = prompt_light_intensity_adjustment(req); },
                        Qt::BlockingQueuedConnection);
                    return action;
                };
            }
            job_auto_report_ = cal.run_auto_calibration(
                *session_, points_, opts, cancel_flag_, curve_opt, progress_cb, light_adjust_cb);
        },
        /*cancellable=*/true);
}

void DacPanel::on_cancel_auto_task() {
    if (is_busy() && job_cancellable_) {
        cancel_flag_.store(true, std::memory_order_relaxed);
        cancel_auto_button_->setEnabled(false);
        status_label_->setText(QStringLiteral("正在安全停止自动操作…"));
    }
}

void DacPanel::on_refine_current_node() {
    if (!can_auto_calibrate()) return;
    const uint16_t x = static_cast<uint16_t>(point_combo_->currentData().toInt());
    const uint16_t init_y = static_cast<uint16_t>(target_spin_->value());
    const auto opts = current_auto_options();

    auto* tgt_preview = previews_[static_cast<size_t>(target_preview_index())].get();
    auto* ref_preview = is_dual_mode() ? previews_[0].get() : nullptr;
    auto tgt_sampler = [tgt_preview]() { return tgt_preview->peek_latest_sample(); };
    uv::dac::SampleProviderFn ref_sampler;
    if (ref_preview) {
        ref_sampler = [ref_preview]() { return ref_preview->peek_latest_sample(); };
    }

    const bool dual = is_dual_mode();
    const double curve_l = dual ? 0.0 : target_curve_.evaluate(x);

    status_label_->setText(QStringLiteral("正在对设定值 x=%1 执行自动闭环逼近…").arg(x));
    run_job(
        JobKind::RefineNode,
        [this, x, init_y, opts, dual, curve_l,
         tgt_sampler = std::move(tgt_sampler), ref_sampler = std::move(ref_sampler)]() {
            uv::dac::DacAutoCalibrator cal(tgt_sampler, ref_sampler);
            session_->select(x);
            double desired_l = curve_l;
            if (dual) {
                const auto ref_s = uv::dac::collect_steady_sample(
                    ref_sampler, session_->ready_at_seconds(), opts, cancel_flag_);
                desired_l = uv::dac::active_brightness(ref_s.sample, true);
            }
            const auto res = cal.refine_single_node(
                *session_, x, desired_l, init_y, opts, cancel_flag_);
            const auto final_tgt = uv::dac::collect_steady_sample(
                tgt_sampler, session_->ready_at_seconds(), opts, cancel_flag_);
            if (dual) {
                const auto final_ref = uv::dac::collect_steady_sample(
                    ref_sampler, session_->ready_at_seconds(), opts, cancel_flag_);
                uv::dac::BrightnessSample ref_rec = final_ref.sample;
                ref_rec.mean = uv::dac::active_brightness(final_ref.sample, true);
                uv::dac::BrightnessSample tgt_rec = final_tgt.sample;
                tgt_rec.mean = uv::dac::active_brightness(final_tgt.sample, true);
                session_->record_with_meta(
                    ref_rec, tgt_rec,
                    uv::core::DacPointSource::AutoRefined, res.saturation);
            } else {
                session_->record_target_only(
                    desired_l, final_tgt.sample,
                    uv::core::DacPointSource::AutoRefined, res.saturation);
            }
            job_refine_result_ = res;
        },
        /*cancellable=*/true);
}

void DacPanel::on_choose_row(int row) {
    if (is_busy() || row < 0 || row >= point_combo_->count()) return;
    point_combo_->setCurrentIndex(row);
    sync_table_selection(row);
    if (is_active()) on_select_point();
}

void DacPanel::on_select_point() {
    if (!is_active() || is_busy() || fault_) return;
    const uint16_t x = static_cast<uint16_t>(point_combo_->currentData().toInt());
    sync_table_selection(point_combo_->currentIndex());
    run_job(JobKind::Select, [this, x]() { session_->select(x); });
}

void DacPanel::on_adjust_target() {
    if (!is_active() || is_busy() || fault_) return;
    const uint16_t y = static_cast<uint16_t>(target_spin_->value());
    run_job(JobKind::Adjust, [this, y]() { session_->adjust(y); });
}

void DacPanel::on_record_point() {
    if (!can_record()) return;
    if (is_dual_mode()) {
        auto ref_s = samples_.at(0);
        auto tgt_s = samples_.at(1);
        ref_s.mean = uv::dac::active_brightness(ref_s, true);
        tgt_s.mean = uv::dac::active_brightness(tgt_s, true);
        run_job(JobKind::Record, [this, ref_s, tgt_s]() { session_->record(ref_s, tgt_s); });
    } else {
        const auto tgt_s = samples_.at(0);
        const uint16_t cur_x = session_->current_x().value_or(0);
        const double desired_l = target_curve_.evaluate(cur_x);
        run_job(JobKind::Record, [this, desired_l, tgt_s]() {
            session_->record_target_only(desired_l, tgt_s, uv::core::DacPointSource::Manual);
        });
    }
}

void DacPanel::on_next_node() {
    if (!is_active() || is_busy() || fault_) return;
    const int cur = point_combo_->currentIndex();
    const double tol = tolerance_spin_->value();

    for (int step = 1; step <= static_cast<int>(uv::core::kDacNodeCount); ++step) {
        const int idx = (cur + step) % static_cast<int>(uv::core::kDacNodeCount);
        const uint16_t nx = uv::core::kDacNodeX[static_cast<size_t>(idx)];
        if (points_.find(nx) == points_.end()) {
            point_combo_->setCurrentIndex(idx);
            on_select_point();
            return;
        }
    }
    for (int step = 1; step <= static_cast<int>(uv::core::kDacNodeCount); ++step) {
        const int idx = (cur + step) % static_cast<int>(uv::core::kDacNodeCount);
        const uint16_t nx = uv::core::kDacNodeX[static_cast<size_t>(idx)];
        const auto& pt = points_.at(nx);
        if (pt.saturation == uv::core::DacSaturationFlag::None && std::abs(pt.error()) > tol) {
            point_combo_->setCurrentIndex(idx);
            on_select_point();
            return;
        }
    }
    const int next_idx = (cur + 1) % static_cast<int>(uv::core::kDacNodeCount);
    point_combo_->setCurrentIndex(next_idx);
    on_select_point();
}

void DacPanel::on_cancel_calibration() {
    if (is_busy() || !is_active()) return;
    run_job(JobKind::Stop, [this]() { job_restore_errors_ = session_->stop(); });
}

void DacPanel::on_finish_calibration() {
    if (!is_active() || is_busy()) return;
    try {
        (void)uv::core::interpolate_dac_lut(points_);
    } catch (const std::exception& ex) {
        QMessageBox::warning(this, QStringLiteral("尚未满足完成条件"), QString::fromUtf8(ex.what()));
        return;
    }
    on_cancel_calibration();
}

void DacPanel::on_clear_points() {
    if (is_active() || is_busy() || points_.empty()) return;
    if (QMessageBox::question(
            this, QStringLiteral("清空标定点"),
            QStringLiteral("确定要清空当前已记录的 %1 个标定点吗？").arg(points_.size()),
            QMessageBox::Yes | QMessageBox::No, QMessageBox::No) != QMessageBox::Yes) {
        return;
    }
    points_.clear();
    last_verification_.reset();
    if (!is_connected()) {
        const std::string want_serial = effective_target_serial();
        const std::string want_name = effective_target_name().toStdString();
        const std::string excl = effective_excluded_adb_serial();
        const bool matched_ok = !matched_adb_device_.has_value() ||
            uv::calibration::match_target_adb_device(
                {*matched_adb_device_}, want_serial, want_name, excl).has_value();
        const bool deployed_ok = !deployed_adb_device_.has_value() ||
            uv::calibration::match_target_adb_device(
                {*deployed_adb_device_}, want_serial, want_name, excl).has_value();
        if (!matched_ok || !deployed_ok) {
            reset_adb_deploy_state();
        }
    }
    render_project();
    status_label_->setText(QStringLiteral("已清空所有标定点。"));
    update_adb_target_display();
    update_controls();
}

void DacPanel::on_export_lut() {
    if (is_active() || is_busy()) return;
    try {
        const std::string tgt_id = target_identity_.empty() ? "target" : target_identity_;
        const std::string ref_id = reference_identity_.empty()
            ? (is_dual_mode() ? "reference" : ("curve:" + target_curve_.name))
            : reference_identity_;

        uv::core::DacExportMetadata meta;
        meta.reference_mode = ref_mode_;
        meta.steady_frames = steady_frames_spin_->value();
        if (!is_dual_mode()) meta.target_curve_name = target_curve_.name;
        if (last_verification_.has_value()) {
            meta.verified_max_abs_error = last_verification_->max_abs_error;
            meta.verified_rmse = last_verification_->rmse;
        }

        const auto zip_bytes = uv::core::export_dac_lut_zip(tgt_id, ref_id, points_, "", &meta);

        std::error_code ec;
        std::filesystem::create_directories(output_root_, ec);
        const QString def_path = QString::fromStdWString((output_root_ / "dac-lut.zip").wstring());
        const QString chosen = QFileDialog::getSaveFileName(
            this, QStringLiteral("导出 DAC 完整映射表 (ZIP)"), def_path, QStringLiteral("ZIP 压缩包 (*.zip)"));
        if (chosen.isEmpty()) return;

        std::filesystem::path out_path(chosen.toStdWString());
        if (out_path.extension() != ".zip" && out_path.extension() != ".ZIP") {
            out_path.replace_extension(".zip");
        }
        uv::calibration::atomic_write_bytes(out_path, zip_bytes, /*sync=*/true, /*overwrite=*/true);
        status_label_->setText(
            QStringLiteral("✓ 已导出 4096 点 LUT 压缩包：%1")
                .arg(QString::fromStdWString(out_path.wstring())));
        emit status_message(QStringLiteral("已导出 LUT：%1").arg(QString::fromStdWString(out_path.wstring())), 5000);
    } catch (const std::exception& ex) {
        QMessageBox::warning(this, QStringLiteral("无法导出 LUT"), QString::fromUtf8(ex.what()));
    }
}

void DacPanel::on_plot_mode_changed() {
    render_curve_plot();
}

QString DacPanel::effective_target_name() const {
    if (is_connected() || !points_.empty()) {
        if (!target_name_.isEmpty()) return target_name_;
        return selected_target_name_;
    }
    if (!selected_target_name_.isEmpty()) return selected_target_name_;
    return target_name_;
}

std::string DacPanel::effective_target_serial() const {
    if (is_connected() || !points_.empty()) {
        if (!target_serial_.empty()) return target_serial_;
        return selected_target_serial_;
    }
    if (!selected_target_serial_.empty()) return selected_target_serial_;
    return target_serial_;
}

std::string DacPanel::effective_excluded_adb_serial() const {
    if (is_dual_mode() && (is_connected() || !points_.empty())) {
        return reference_serial_;
    }
    return {};
}

void DacPanel::reset_adb_deploy_state() {
    matched_adb_device_.reset();
    adb_scanned_ = false;
    last_adb_online_count_ = 0;
    deployed_adb_device_.reset();
    deploy_receipt_.reset();
    reload_stage_ = ReloadStage::None;
    if (copy_recovery_button_) {
        copy_recovery_button_->setVisible(false);
    }
}

void DacPanel::update_adb_target_display() {
    if (!adb_target_label_) return;
    const QString name = effective_target_name();
    const std::string serial = effective_target_serial();
    const QString serial_q = QString::fromStdString(serial);

    if (name.isEmpty() && serial.empty()) {
        adb_target_label_->setText(QStringLiteral("未选择目标相机"));
        adb_target_label_->setToolTip(QStringLiteral("请先在顶部选择目标 USB 相机"));
        return;
    }

    const QString primary = !name.isEmpty() ? name : serial_q;
    if (matched_adb_device_.has_value()) {
        const QString adb_sn = QString::fromStdString(matched_adb_device_->serial);
        adb_target_label_->setText(
            !name.isEmpty()
                ? QStringLiteral("✓ %1 (%2)").arg(name, adb_sn)
                : QStringLiteral("✓ %1").arg(adb_sn));
        QString tip = QStringLiteral("目标相机：%1\nADB 序列号：%2")
            .arg(primary, adb_sn);
        if (!matched_adb_device_->details.empty()) {
            tip += QStringLiteral("\n连接信息：%1")
                .arg(QString::fromStdString(matched_adb_device_->details));
        }
        adb_target_label_->setToolTip(tip);
        return;
    }

    if (adb_scanned_) {
        adb_target_label_->setText(QStringLiteral("⚠ %1（ADB 未在线）").arg(primary));
        QString tip = QStringLiteral("目标相机：%1\n").arg(primary);
        if (!serial.empty()) {
            tip += QStringLiteral("预期 ADB 序列号：%1\n").arg(serial_q);
        } else {
            tip += QStringLiteral("未能读取目标相机的 USB 序列号，仅尝试按名称后缀唯一匹配。\n");
        }
        tip += QStringLiteral("当前在线 ADB 设备数：%1，请确认目标相机已连接并授权 ADB 后点击「刷新」。")
            .arg(last_adb_online_count_);
        adb_target_label_->setToolTip(tip);
        return;
    }

    adb_target_label_->setText(QStringLiteral("%1（待检测 ADB）").arg(primary));
    QString tip = QStringLiteral("目标相机：%1").arg(primary);
    if (!serial.empty()) {
        tip += QStringLiteral("\nUSB 序列号：%1").arg(serial_q);
    }
    tip += QStringLiteral("\n点击右侧「刷新」或完成标定后将自动检测对应 ADB 设备。");
    adb_target_label_->setToolTip(tip);
}

void DacPanel::set_selected_target(const QCameraDevice& target_camera,
                                   const std::string& native_serial) {
    selected_target_camera_ = target_camera;
    selected_target_name_ = target_camera.isNull() ? QString() : target_camera.description();
    selected_target_serial_.clear();
    if (!target_camera.isNull()) {
        if (const auto ep = match_endpoint(target_camera);
            ep.has_value() && !ep->serial_number.empty()) {
            selected_target_serial_ = ep->serial_number;
        } else {
            selected_target_serial_ = native_serial;
        }
    }

    if (!is_connected() && !is_active() && !is_busy() && points_.empty()) {
        const std::string want_serial = effective_target_serial();
        const std::string want_name = effective_target_name().toStdString();
        const std::string excl = effective_excluded_adb_serial();

        if (matched_adb_device_.has_value() &&
            !uv::calibration::match_target_adb_device(
                {*matched_adb_device_}, want_serial, want_name, excl).has_value()) {
            matched_adb_device_.reset();
            adb_scanned_ = false;
            last_adb_online_count_ = 0;
        }
        if (deployed_adb_device_.has_value() &&
            !uv::calibration::match_target_adb_device(
                {*deployed_adb_device_}, want_serial, want_name, excl).has_value()) {
            deployed_adb_device_.reset();
            deploy_receipt_.reset();
            reload_stage_ = ReloadStage::None;
            if (copy_recovery_button_) {
                copy_recovery_button_->setVisible(false);
            }
        }
        update_adb_target_display();
        update_controls();
    }
}

std::optional<uv::calibration::AdbDevice> DacPanel::selected_adb_device() const {
    return matched_adb_device_;
}

void DacPanel::on_refresh_adb_devices() {
    refresh_adb_devices(/*silent=*/false);
}

void DacPanel::refresh_adb_devices(bool silent) {
    if (is_busy()) return;
    const QString want_name = effective_target_name();
    const std::string want_serial = effective_target_serial();
    if (want_name.isEmpty() && want_serial.empty()) {
        matched_adb_device_.reset();
        adb_scanned_ = false;
        last_adb_online_count_ = 0;
        update_adb_target_display();
        if (!silent) {
            status_label_->setText(QStringLiteral("请先在顶部选择目标 USB 相机。"));
        }
        update_controls();
        return;
    }
    adb_refresh_silent_ = silent;
    matched_adb_device_.reset();
    if (!silent) {
        status_label_->setText(
            QStringLiteral("正在检测目标相机 %1 对应的在线 ADB 设备……")
                .arg(!want_name.isEmpty() ? want_name : QString::fromStdString(want_serial)));
    }
    run_job(JobKind::AdbDevices, [this]() { job_adb_devices_ = adb_.devices(); });
}

void DacPanel::on_deploy_adb() {
    if (is_busy() || is_active()) return;
    const auto dev = selected_adb_device();
    if (!dev.has_value()) {
        QMessageBox::warning(this, QStringLiteral("未匹配到目标 ADB 设备"),
                             QStringLiteral("请先点击「刷新」检测并确认当前目标相机对应的 ADB 设备已在线。"));
        return;
    }
    std::array<uint16_t, uv::core::kDacLutSize> lut{};
    try {
        lut = uv::core::interpolate_dac_lut(points_);
    } catch (const std::exception& ex) {
        QMessageBox::warning(this, QStringLiteral("标定点尚未完整或存在下降冲突"), QString::fromUtf8(ex.what()));
        return;
    }

    const QString tgt_name = effective_target_name();
    const QString adb_sn = QString::fromStdString(dev->serial);
    const QString tgt_desc = !tgt_name.isEmpty()
        ? QStringLiteral("%1（%2）").arg(tgt_name, adb_sn)
        : adb_sn;

    if (QMessageBox::question(
            this,
            QStringLiteral("确认推送 DAC 曲线"),
            QStringLiteral("即将把 4096 点 LUT（8192 字节）推送到目标相机 %1 的 %2，自动备份旧文件并做双次 SHA-256 校验。是否继续？")
                .arg(tgt_desc)
                .arg(QString::fromLatin1(uv::calibration::kBoardDacCurveTarget)),
            QMessageBox::Yes | QMessageBox::No,
            QMessageBox::No) != QMessageBox::Yes) {
        return;
    }

    deploy_receipt_.reset();
    deployed_adb_device_ = *dev;
    reload_stage_ = ReloadStage::None;
    copy_recovery_button_->setVisible(false);
    status_label_->setText(
        QStringLiteral("正在推送 dac_curve.bin 至目标相机 %1（备份旧表 + SHA-256 校验）……")
            .arg(tgt_desc));
    run_job(JobKind::AdbDeploy, [this, lut, dev = *dev]() {
        job_deploy_receipt_ = adb_.deploy_dac_lut(lut, dev);
    });
}

void DacPanel::on_reload_camera() {
    if (is_busy() || is_active() || reload_stage_ != ReloadStage::Ready ||
        !deploy_receipt_.has_value() || !deployed_adb_device_.has_value()) {
        return;
    }
    if (is_connected()) {
        if (QMessageBox::question(
                this,
                QStringLiteral("重载相机服务"),
                QStringLiteral("重载视频服务将短暂中断 USB 视频流，程序将先关闭当前预览，重载完成后请重新点击顶部「打开画面」再执行一致性回测。是否继续？"),
                QMessageBox::Yes | QMessageBox::No,
                QMessageBox::Yes) != QMessageBox::Yes) {
            return;
        }
        close_streams();
    }
    reload_stage_ = ReloadStage::Restarting;
    const auto dev = *deployed_adb_device_;
    const auto rec = *deploy_receipt_;
    status_label_->setText(
        QStringLiteral("正在重启设备 %1 的相机视频服务以加载新 DAC 曲线……")
            .arg(QString::fromStdString(dev.serial)));
    run_job(JobKind::AdbReload, [this, dev, rec]() { adb_.reload_camera(dev, rec); });
}

void DacPanel::on_copy_recovery_command() {
    if (!deploy_receipt_.has_value()) return;
    if (auto* cb = QApplication::clipboard()) {
        cb->setText(QString::fromUtf8(deploy_receipt_->recovery_command().c_str()));
    }
    copy_recovery_button_->setText(QStringLiteral("已复制 ✓"));
    QTimer::singleShot(2000, this, [this]() {
        copy_recovery_button_->setText(QStringLiteral("复制回滚"));
    });
}

void DacPanel::on_run_verification() {
    if (is_busy() || is_active() || !is_connected() || fault_ || !target_conn_) return;
    if (is_dual_mode() && !reference_conn_) return;

    const auto opts = current_auto_options();
    const double settle = static_cast<double>(settle_spin_->value()) / 1000.0;
    const double pass_tol = std::max(1.5, tolerance_spin_->value() * 2.0);
    const auto codes = uv::dac::DacAutoCalibrator::default_verification_codes();
    const auto curve_opt = is_dual_mode()
        ? std::nullopt
        : std::optional<uv::core::TargetBrightnessCurve>(target_curve_);

    auto* tgt_preview = previews_[static_cast<size_t>(target_preview_index())].get();
    auto* ref_preview = is_dual_mode() ? previews_[0].get() : nullptr;
    auto tgt_sampler = [tgt_preview]() { return tgt_preview->peek_latest_sample(); };
    uv::dac::SampleProviderFn ref_sampler;
    if (ref_preview) {
        ref_sampler = [ref_preview]() { return ref_preview->peek_latest_sample(); };
    }

    auto_progress_bar_->setRange(0, 100);
    auto_progress_bar_->setValue(0);
    auto_progress_bar_->setFormat(QStringLiteral("正在执行 NORMAL 模式一致性回测…"));
    auto_progress_bar_->setVisible(true);

    auto tgt = target_conn_;
    auto ref = reference_conn_;
    run_job(
        JobKind::VerifyNormal,
        [this, tgt, ref, curve_opt, codes, settle, pass_tol, opts,
         tgt_sampler = std::move(tgt_sampler), ref_sampler = std::move(ref_sampler)]() {
            uv::dac::DacAutoCalibrator cal(tgt_sampler, ref_sampler);
            auto progress_cb = [this](const uv::dac::AutoProgress& p) {
                const int pct = (p.total_steps > 0) ? (p.completed_steps * 100 / p.total_steps) : 0;
                const QString txt = QString::fromUtf8(p.detail.c_str());
                QMetaObject::invokeMethod(
                    this,
                    [this, pct, txt]() {
                        auto_progress_bar_->setValue(pct);
                        auto_progress_bar_->setFormat(QStringLiteral("%1 (%p%)").arg(txt));
                        status_label_->setText(txt);
                    },
                    Qt::QueuedConnection);
            };
            job_verify_report_ = cal.run_normal_mode_verification(
                tgt, ref, curve_opt, codes, settle, pass_tol, opts, cancel_flag_, progress_cb);
        },
        /*cancellable=*/true);
}

void DacPanel::show_verification_dialog(const uv::dac::VerificationReport& report) {
    QDialog dlg(this);
    dlg.setWindowTitle(QStringLiteral("NORMAL 模式亮度一致性回测报告"));
    dlg.resize(560, 420);
    auto* lay = new QVBoxLayout(&dlg);

    auto* summary = new QLabel(&dlg);
    summary->setWordWrap(true);
    summary->setText(
        QStringLiteral("%1  ·  最大绝对误差：%2 灰度  ·  平均误差：%3 灰度  ·  RMSE：%4 灰度  ·  合格阈值：±%5")
            .arg(report.all_passed ? QStringLiteral("✓ 全部回测点通过") : QStringLiteral("⚠ 存在超差节点"))
            .arg(report.max_abs_error, 0, 'f', 3)
            .arg(report.mean_abs_error, 0, 'f', 3)
            .arg(report.rmse, 0, 'f', 3)
            .arg(report.tolerance, 0, 'f', 2));
    set_label_role(summary, report.all_passed ? "statusSuccess" : "statusWarning");
    lay->addWidget(summary);

    auto* tbl = new QTableWidget(static_cast<int>(report.nodes.size()), 5, &dlg);
    tbl->setHorizontalHeaderLabels({
        QStringLiteral("设定值 x"),
        QStringLiteral("基准亮度"),
        QStringLiteral("目标实测亮度"),
        QStringLiteral("残差 ΔL"),
        QStringLiteral("判定"),
    });
    tbl->horizontalHeader()->setSectionResizeMode(QHeaderView::Stretch);
    tbl->verticalHeader()->hide();
    tbl->setEditTriggers(QAbstractItemView::NoEditTriggers);

    for (int r = 0; r < static_cast<int>(report.nodes.size()); ++r) {
        const auto& n = report.nodes[static_cast<size_t>(r)];
        const QString cells[5] = {
            QString::number(n.x),
            QString::number(n.reference_mean, 'f', 3),
            QString::number(n.target_mean, 'f', 3),
            QStringLiteral("%1%2").arg(n.error >= 0.0 ? "+" : "").arg(n.error, 0, 'f', 3),
            n.passed ? QStringLiteral("✓ 通过") : QStringLiteral("✗ 超差"),
        };
        for (int c = 0; c < 5; ++c) {
            auto* item = new QTableWidgetItem(cells[c]);
            item->setTextAlignment(Qt::AlignCenter);
            if (!n.passed) {
                item->setBackground(QColor(254, 226, 226));
                item->setForeground(QColor(153, 27, 27));
            }
            tbl->setItem(r, c, item);
        }
    }
    lay->addWidget(tbl, 1);

    if (!report.restore_errors.empty()) {
        QStringList errs;
        for (const auto& e : report.restore_errors) errs.push_back(QString::fromUtf8(e.c_str()));
        auto* warn = new QLabel(QStringLiteral("恢复提示：") + errs.join(QStringLiteral("；")), &dlg);
        warn->setWordWrap(true);
        set_label_role(warn, "statusWarning");
        lay->addWidget(warn);
    }

    auto* btns = new QDialogButtonBox(QDialogButtonBox::Ok, &dlg);
    connect(btns, &QDialogButtonBox::accepted, &dlg, &QDialog::accept);
    lay->addWidget(btns);
    dlg.exec();
}

uv::dac::LightAdjustAction DacPanel::prompt_light_intensity_adjustment(
    const uv::dac::LightAdjustRequest& req) {
    QString reason;
    switch (req.state) {
        case uv::dac::PointSourceState::AreaTooLarge:
            reason = QStringLiteral("高亮区域面积占比过大（当前 %1%，最大光斑占比 %2%），光斑已扩散或过曝")
                         .arg(req.sample.bright_area_ratio * 100.0, 0, 'f', 1)
                         .arg(req.sample.largest_spot_ratio * 100.0, 0, 'f', 1);
            break;
        case uv::dac::PointSourceState::MultipleSpots:
            reason = QStringLiteral("检测到多个离散亮斑（当前 %1 个），可能存在背景杂散光或噪点")
                         .arg(req.sample.spot_count);
            break;
        case uv::dac::PointSourceState::NoSpot:
            reason = QStringLiteral("调整后未检测到点光源，可能光源调得过暗，请适当调强一点使画面恢复单个清晰点光源后再点击「已调整，继续」");
            break;
        case uv::dac::PointSourceState::Valid:
            return uv::dac::LightAdjustAction::Retry;
    }

    status_label_->setText(
        QStringLiteral("⚠ 档位 x=%1（%2/17）暂停：%3，请调整光源强度后继续。")
            .arg(req.x)
            .arg(req.node_index + 1)
            .arg(reason));

    QMessageBox box(this);
    box.setIcon(QMessageBox::Warning);
    box.setWindowTitle(QStringLiteral("请调整目标光源强度"));
    box.setText(QStringLiteral("当前档位 x=%1（第 %2 / 17 档）的参考画面不是单一有效点光源：")
                    .arg(req.x)
                    .arg(req.node_index + 1));
    box.setInformativeText(
        reason + QStringLiteral("\n\n请观察左侧实时画面，适当调弱（过暗时调强）紫外光源强度或加装衰减片，"
                                "使参考画面恢复为清晰的单个点光源后，点击「已调整，继续」。\n"
                                "已标定的低档位数据会保留。"));

    auto* retry_btn = box.addButton(QStringLiteral("已调整，继续"), QMessageBox::AcceptRole);
    auto* ignore_btn = box.addButton(QStringLiteral("忽略直接对齐"), QMessageBox::DestructiveRole);
    box.addButton(QStringLiteral("停止标定"), QMessageBox::RejectRole);
    box.setDefaultButton(retry_btn);
    box.exec();

    if (box.clickedButton() == retry_btn) {
        return uv::dac::LightAdjustAction::Retry;
    }
    if (box.clickedButton() == ignore_btn) {
        return uv::dac::LightAdjustAction::ProceedAnyway;
    }
    return uv::dac::LightAdjustAction::Cancel;
}

void DacPanel::run_job(JobKind kind, std::function<void()> action, bool cancellable) {
    if (job_) return;
    job_kind_ = kind;
    job_cancellable_ = cancellable;
    cancel_flag_.store(false, std::memory_order_relaxed);
    job_error_.clear();
    job_new_session_.reset();
    job_scan_result_.clear();
    job_restore_errors_.clear();
    job_auto_report_.reset();
    job_refine_result_.reset();
    job_adb_devices_.clear();
    job_deploy_receipt_.reset();
    job_verify_report_.reset();

    job_ = QThread::create([this, action = std::move(action)]() {
        try {
            action();
        } catch (const std::exception& ex) {
            job_error_ = QString::fromUtf8(ex.what());
        }
    });
    connect(job_, &QThread::finished, this, &DacPanel::on_job_finished);
    update_controls();
    job_->start();
}

void DacPanel::on_job_finished() {
    const JobKind kind = job_kind_;
    job_kind_ = JobKind::None;
    job_cancellable_ = false;
    if (job_) {
        job_->deleteLater();
        job_ = nullptr;
    }
    auto_progress_bar_->setVisible(false);

    if (kind == JobKind::Begin) {
        if (job_new_session_) {
            session_ = std::move(job_new_session_);
        }
        if (is_active() && !fault_) {
            set_target_range(session_->target_max());
        } else if (fault_ || !is_connected()) {
            set_target_range(std::nullopt);
        }
    }
    if (!job_error_.isEmpty()) {
        const QString err_text = job_error_;
        if (kind == JobKind::AdbDevices) {
            const bool silent = adb_refresh_silent_;
            adb_refresh_silent_ = false;
            adb_scanned_ = true;
            matched_adb_device_.reset();
            last_adb_online_count_ = 0;
            update_adb_target_display();
            if (!silent) {
                status_label_->setText(err_text);
                QMessageBox::warning(this, QStringLiteral("ADB 操作提示"), err_text);
            }
        } else {
            status_label_->setText(err_text);
            if (kind == JobKind::Scan && pending_open_.has_value()) {
                pending_open_.reset();
                QMessageBox::warning(this, QStringLiteral("打开 DAC 标定设备失败"), err_text);
            } else if (kind == JobKind::AdbDeploy ||
                kind == JobKind::AdbCheckReload || kind == JobKind::AdbReload) {
                if (kind == JobKind::AdbCheckReload) {
                    reload_stage_ = ReloadStage::Unavailable;
                    status_label_->setText(
                        QStringLiteral("已上传并通过 SHA-256 校验；当前设备不支持一键重载（可断电重连生效）：") + err_text);
                } else {
                    if (kind == JobKind::AdbReload) reload_stage_ = ReloadStage::Done;
                    QMessageBox::warning(this, QStringLiteral("ADB 操作提示"), err_text);
                }
            } else if (kind == JobKind::VerifyNormal) {
                QMessageBox::warning(this, QStringLiteral("一致性回测失败"), err_text);
            } else if (session_ && !session_->is_active() &&
                       (kind == JobKind::Begin || kind == JobKind::Select || kind == JobKind::Adjust ||
                        kind == JobKind::Record || kind == JobKind::AutoCalibrate || kind == JobKind::RefineNode)) {
                fault_ = true;
                fault_flag_.store(true, std::memory_order_relaxed);
                show_restore_result(session_->restore_errors());
                const QString combined = err_text + QStringLiteral("；") + status_label_->text();
                status_label_->setText(combined);
                QMessageBox::warning(this, QStringLiteral("标定控制异常并已退出"), combined);
                close_streams();
            } else if (kind == JobKind::AutoCalibrate || kind == JobKind::RefineNode) {
                render_project();
                if (is_active() && session_->current_x().has_value()) {
                    sync_current_node_ui(*session_->current_x());
                }
                if (is_active() && session_->current_y().has_value()) {
                    target_spin_->setValue(static_cast<int>(*session_->current_y()));
                }
            }
        }
    } else {
        switch (kind) {
            case JobKind::Scan:
                catalog_ = std::move(job_scan_result_);
                if (!selected_target_camera_.isNull()) {
                    if (const auto ep = match_endpoint(selected_target_camera_);
                        ep.has_value() && !ep->serial_number.empty()) {
                        selected_target_serial_ = ep->serial_number;
                        update_adb_target_display();
                    }
                }
                if (pending_open_.has_value()) {
                    auto req = std::move(*pending_open_);
                    pending_open_.reset();
                    try {
                        open_target_from_catalog(req.target_camera, req.target_resolution);
                    } catch (const std::exception& ex) {
                        const QString err_msg = QString::fromUtf8(ex.what());
                        status_label_->setText(err_msg);
                        QMessageBox::warning(this, QStringLiteral("打开 DAC 标定设备失败"), err_msg);
                    }
                } else {
                    status_label_->setText(
                        QStringLiteral("已检测到 %1 个 DAC 控制接口（设备固件需支持 dac-mode-v1 协议）。")
                            .arg(catalog_.size()));
                }
                break;
            case JobKind::Begin:
            case JobKind::Select:
            case JobKind::Adjust:
                if (is_active() && session_->current_x().has_value()) {
                    sync_current_node_ui(*session_->current_x());
                }
                if (is_active() && session_->current_y().has_value()) {
                    target_spin_->setValue(static_cast<int>(*session_->current_y()));
                    status_label_->setText(
                        is_dual_mode()
                            ? QStringLiteral("模式校验通过（目标：恒等映射 / 参考：正常模式）。可点击「一键自动标定」或微调后记录。")
                            : QStringLiteral("模式校验通过（目标：恒等映射）。可点击「一键自动标定」或单点逼近对齐目标曲线。"));
                }
                break;
            case JobKind::Record:
                status_label_->setText(
                    QStringLiteral("已记录 %1 / 17 个标定点；点击「下一点→」可优先跳转到未标定或超差节点。")
                        .arg(points_.size()));
                render_project();
                break;
            case JobKind::AutoCalibrate:
                render_project();
                if (is_active() && session_->current_x().has_value()) {
                    sync_current_node_ui(*session_->current_x());
                }
                if (is_active() && session_->current_y().has_value()) {
                    target_spin_->setValue(static_cast<int>(*session_->current_y()));
                }
                if (job_auto_report_.has_value()) {
                    const auto& rep = *job_auto_report_;
                    status_label_->setText(
                        QStringLiteral("✓ 自动标定完成（17/17）：最大残差 %1 灰度，RMSE %2 灰度；复核后可点「完成恢复」。")
                            .arg(rep.max_abs_error, 0, 'f', 2)
                            .arg(rep.rmse, 0, 'f', 2));
                    if (!rep.warnings.empty()) {
                        QStringList ws;
                        for (const auto& w : rep.warnings) ws.push_back(QString::fromUtf8(w.c_str()));
                        QMessageBox::information(this, QStringLiteral("自动标定提示"), ws.join('\n'));
                    }
                }
                break;
            case JobKind::RefineNode:
                render_project();
                if (is_active() && session_->current_x().has_value()) {
                    sync_current_node_ui(*session_->current_x());
                }
                if (job_refine_result_.has_value()) {
                    const auto& r = *job_refine_result_;
                    target_spin_->setValue(static_cast<int>(r.best_y));
                    status_label_->setText(
                        QStringLiteral("✓ 单点逼近完成（x=%1 → y=%2，迭代 %3 次，残差 %4%5 灰度）。")
                            .arg(r.x)
                            .arg(r.best_y)
                            .arg(r.iterations)
                            .arg(r.measured_brightness >= r.desired_brightness ? "+" : "")
                            .arg(r.measured_brightness - r.desired_brightness, 0, 'f', 3));
                }
                break;
            case JobKind::Stop:
                show_restore_result(job_restore_errors_);
                if (fault_) close_streams();
                if (!fault_ && job_restore_errors_.empty() &&
                    points_.size() == uv::core::kDacNodeCount &&
                    !matched_adb_device_.has_value()) {
                    refresh_adb_devices(/*silent=*/true);
                    return;
                }
                break;
            case JobKind::RecoverModes:
                status_label_->setText(
                    QStringLiteral("已恢复正常映射模式并完成回读确认；当前输入保持不变，未修改曲线文件。"));
                break;
            case JobKind::AdbDevices: {
                const bool silent = adb_refresh_silent_;
                adb_refresh_silent_ = false;
                adb_scanned_ = true;
                last_adb_online_count_ = job_adb_devices_.size();
                const QString want_name = effective_target_name();
                const std::string want_serial = effective_target_serial();
                matched_adb_device_ = uv::calibration::match_target_adb_device(
                    job_adb_devices_, want_serial, want_name.toStdString(), effective_excluded_adb_serial());
                update_adb_target_display();
                if (!silent) {
                    const QString display_name = !want_name.isEmpty()
                        ? want_name
                        : QString::fromStdString(want_serial);
                    if (matched_adb_device_.has_value()) {
                        status_label_->setText(
                            QStringLiteral("已匹配目标相机 %1 的 ADB 设备：%2。")
                                .arg(display_name)
                                .arg(QString::fromStdString(matched_adb_device_->serial)));
                    } else if (!want_serial.empty()) {
                        status_label_->setText(
                            QStringLiteral("未检测到目标相机 %1（序列号 %2）对应的在线 ADB 设备（当前共 %3 台在线）。")
                                .arg(display_name)
                                .arg(QString::fromStdString(want_serial))
                                .arg(last_adb_online_count_));
                    } else if (!display_name.isEmpty()) {
                        status_label_->setText(
                            QStringLiteral("未匹配到目标相机 %1 对应的在线 ADB 设备（当前共 %2 台在线），请确认设备已连接并授权 ADB。")
                                .arg(display_name)
                                .arg(last_adb_online_count_));
                    } else {
                        status_label_->setText(QStringLiteral("请先在顶部选择目标 USB 相机。"));
                    }
                }
                break;
            }
            case JobKind::AdbDeploy:
                if (job_deploy_receipt_.has_value()) {
                    deploy_receipt_ = *job_deploy_receipt_;
                    copy_recovery_button_->setVisible(true);
                    status_label_->setText(
                        QStringLiteral("✓ 已推送至 %1 并通过 SHA-256 校验（%2…），正在检查在线重载能力…")
                            .arg(QString::fromStdString(deploy_receipt_->target))
                            .arg(QString::fromStdString(deploy_receipt_->sha256.substr(0, 12))));
                    if (deployed_adb_device_.has_value()) {
                        reload_stage_ = ReloadStage::Checking;
                        const auto dev = *deployed_adb_device_;
                        const auto rec = *deploy_receipt_;
                        run_job(JobKind::AdbCheckReload, [this, dev, rec]() { adb_.check_reload(dev, rec); });
                        return;
                    }
                }
                break;
            case JobKind::AdbCheckReload:
                reload_stage_ = ReloadStage::Ready;
                status_label_->setText(
                    QStringLiteral("✓ 已校验并支持一键重载，点击「重载服务」使新 dac_curve.bin 立即生效。"));
                break;
            case JobKind::AdbReload:
                reload_stage_ = ReloadStage::Done;
                catalog_.clear();
                matched_adb_device_.reset();
                adb_scanned_ = false;
                update_adb_target_display();
                status_label_->setText(
                    QStringLiteral("✓ 相机视频服务已重启并加载新 dac_curve.bin！请重新打开画面后点击「一致性回测」核验。"));
                break;
            case JobKind::VerifyNormal:
                if (job_verify_report_.has_value()) {
                    last_verification_ = *job_verify_report_;
                    status_label_->setText(
                        QStringLiteral("%1：最大误差 %2 灰度，RMSE %3 灰度。")
                            .arg(last_verification_->all_passed ? QStringLiteral("✓ 一致性回测通过") : QStringLiteral("⚠ 一致性回测存在超差"))
                            .arg(last_verification_->max_abs_error, 0, 'f', 3)
                            .arg(last_verification_->rmse, 0, 'f', 3));
                    show_verification_dialog(*last_verification_);
                }
                break;
            case JobKind::None:
                break;
        }
    }
    if (fault_ && is_active()) {
        on_cancel_calibration();
        return;
    }
    update_controls();
}

void DacPanel::show_restore_result(const std::vector<std::string>& errors) {
    if (!errors.empty()) {
        fault_ = true;
        fault_flag_.store(true, std::memory_order_relaxed);
        status_label_->setText(
            QStringLiteral("原始输入或映射模式恢复失败，设备当前状态未知；请检查连接并执行「恢复正常模式」。"));
        QStringList lines;
        for (const auto& e : errors) lines.push_back(QString::fromUtf8(e.c_str()));
        QMessageBox::warning(this, QStringLiteral("恢复设备状态失败"), lines.join('\n'));
    } else {
        status_label_->setText(
            QStringLiteral("标定已结束，设备原始输入与 NORMAL 模式均已回读确认；可导出 ZIP 或推送 dac_curve.bin 后回测。"));
    }
}

void DacPanel::update_resolution_displays() {
    for (int i = 0; i < 2; ++i) {
        const int preview_idx = is_dual_mode() ? i : (i == 1 ? 0 : -1);
        if (!is_connected() || preview_idx < 0 || preview_idx >= static_cast<int>(previews_.size())) {
            preview_res_labels_[i]->setText(QStringLiteral("未连接"));
            set_label_role(preview_res_labels_[i], "muted");
            continue;
        }
        const auto& p = previews_[static_cast<size_t>(preview_idx)];
        const QSize actual = actual_resolutions_.count(preview_idx) ? actual_resolutions_[preview_idx] : p->actual_resolution();
        const QSize req = p->requested_resolution();
        if (actual.isValid() && !actual.isEmpty()) {
            if (req.isValid() && !req.isEmpty() && (!p->resolution_matched() || actual != req)) {
                preview_res_labels_[i]->setText(
                    QStringLiteral("%1×%2 (未采用 %3×%4)")
                        .arg(actual.width()).arg(actual.height()).arg(req.width()).arg(req.height()));
                set_label_role(preview_res_labels_[i], "statusWarning");
            } else {
                preview_res_labels_[i]->setText(
                    QStringLiteral("%1×%2").arg(actual.width()).arg(actual.height()));
                set_label_role(preview_res_labels_[i], "statusSuccess");
            }
        } else {
            preview_res_labels_[i]->setText(QStringLiteral("等待首帧…"));
            set_label_role(preview_res_labels_[i], "muted");
        }
    }
}

void DacPanel::render_project() {
    const double tol = tolerance_spin_ ? tolerance_spin_->value() : 0.5;
    for (int r = 0; r < static_cast<int>(uv::core::kDacNodeCount); ++r) {
        const uint16_t x = uv::core::kDacNodeX[static_cast<size_t>(r)];
        const auto it = points_.find(x);
        QString vals[5] = {
            QStringLiteral("—"), QStringLiteral("—"), QStringLiteral("—"),
            QStringLiteral("—"), QStringLiteral("未标定"),
        };
        QColor bg;
        QColor fg;
        if (it != points_.end()) {
            const auto& pt = it->second;
            const double err = pt.error();
            vals[0] = QString::number(pt.y);
            vals[1] = QString::number(pt.reference_mean, 'f', 2);
            vals[2] = QString::number(pt.target_mean, 'f', 2);
            vals[3] = QStringLiteral("%1%2").arg(err >= 0.0 ? "+" : "").arg(err, 0, 'f', 2);
            vals[4] = point_status_text(pt);

            if (pt.saturation != uv::core::DacSaturationFlag::None) {
                bg = QColor(255, 237, 213);
                fg = QColor(154, 52, 18);
            } else if (std::abs(err) > std::max(1.5, tol * 2.0)) {
                bg = QColor(254, 249, 195);
                fg = QColor(133, 77, 14);
            }
        }
        for (int c = 0; c < 5; ++c) {
            auto* item = new QTableWidgetItem(vals[c]);
            item->setTextAlignment(Qt::AlignCenter);
            if (bg.isValid()) {
                item->setBackground(bg);
                item->setForeground(fg);
            }
            table_->setItem(r, c + 1, item);
        }
    }
    render_curve_plot();
}

void DacPanel::render_curve_plot() {
    if (!plot_) return;
    const int mode = plot_mode_combo_ ? plot_mode_combo_->currentData().toInt() : 0;

    if (mode == 0) {
        plot_->xAxis->setLabel(QStringLiteral("设定值 x"));
        plot_->yAxis->setLabel(QStringLiteral("输出码 y"));
        plot_->xAxis->setRange(0, 4095);
        plot_->yAxis->setRange(0, 4095);

        QVector<double> id_x{0.0, 4095.0};
        QVector<double> id_y{0.0, 4095.0};
        plot_->graph(0)->setData(id_x, id_y);
        QPen ref_pen(QColor(148, 163, 184));
        ref_pen.setStyle(Qt::DashLine);
        ref_pen.setWidthF(1.2);
        plot_->graph(0)->setPen(ref_pen);
        plot_->graph(0)->setScatterStyle(QCPScatterStyle::ssNone);

        QVector<double> px, py;
        px.reserve(static_cast<int>(points_.size()));
        py.reserve(static_cast<int>(points_.size()));
        for (const auto& [x, pt] : points_) {
            px.push_back(static_cast<double>(x));
            py.push_back(static_cast<double>(pt.y));
        }

        QPen curve_pen(QColor(37, 99, 235));
        curve_pen.setWidthF(2.0);
        plot_->graph(1)->setData(px, py);
        plot_->graph(1)->setPen(curve_pen);
        plot_->graph(1)->setScatterStyle(QCPScatterStyle::ssNone);

        plot_->graph(2)->setData(px, py);
        plot_->graph(2)->setLineStyle(QCPGraph::lsNone);
        plot_->graph(2)->setScatterStyle(QCPScatterStyle(QCPScatterStyle::ssDisc, QColor(29, 78, 216), 5.5));
    } else {
        plot_->xAxis->setLabel(QStringLiteral("设定值 x"));
        plot_->yAxis->setLabel(QStringLiteral("画面亮度 (0..255)"));
        plot_->xAxis->setRange(0, 4095);
        plot_->yAxis->setRange(0, 260);

        QVector<double> rx, rl, tx, tl;
        if (!points_.empty()) {
            for (const auto& [x, pt] : points_) {
                rx.push_back(static_cast<double>(x));
                rl.push_back(pt.reference_mean);
                tx.push_back(static_cast<double>(x));
                tl.push_back(pt.target_mean);
            }
        } else if (!is_dual_mode()) {
            const auto ns = target_curve_.evaluate_nodes();
            for (size_t i = 0; i < uv::core::kDacNodeCount; ++i) {
                rx.push_back(static_cast<double>(uv::core::kDacNodeX[i]));
                rl.push_back(ns[i]);
            }
        }

        QPen ref_pen(QColor(16, 185, 129));
        ref_pen.setStyle(Qt::DashLine);
        ref_pen.setWidthF(2.0);
        plot_->graph(0)->setData(rx, rl);
        plot_->graph(0)->setPen(ref_pen);
        plot_->graph(0)->setScatterStyle(QCPScatterStyle(QCPScatterStyle::ssCircle, QColor(5, 150, 105), 4.5));

        QPen tgt_pen(QColor(37, 99, 235));
        tgt_pen.setWidthF(2.0);
        plot_->graph(1)->setData(tx, tl);
        plot_->graph(1)->setPen(tgt_pen);
        plot_->graph(1)->setScatterStyle(QCPScatterStyle(QCPScatterStyle::ssDisc, QColor(29, 78, 216), 5.0));

        plot_->graph(2)->setData({}, {});
    }
    plot_->replot();
}

void DacPanel::sync_table_selection(int row) {
    if (!table_ || row < 0 || row >= table_->rowCount()) return;
    table_->setCurrentCell(row, 0, QItemSelectionModel::ClearAndSelect | QItemSelectionModel::Rows);
    if (auto* item = table_->item(row, 0)) {
        table_->scrollToItem(item, QAbstractItemView::EnsureVisible);
    }
}

void DacPanel::sync_current_node_ui(uint16_t x) {
    if (!point_combo_) return;
    const int idx = point_combo_->findData(static_cast<int>(x));
    if (idx < 0) return;
    if (point_combo_->currentIndex() != idx) {
        point_combo_->setCurrentIndex(idx);
    }
    sync_table_selection(idx);
}

void DacPanel::update_controls() {
    const bool busy = is_busy();
    const bool connected = is_connected();
    const bool active = is_active();
    const bool full_17 = (points_.size() == uv::core::kDacNodeCount);

    ref_mode_combo_->setEnabled(!connected && !active && !busy);
    reference_combo_->setEnabled(!connected && !active && !busy && is_dual_mode());
    reference_res_combo_->setEnabled(!connected && !active && !busy && is_dual_mode() &&
                                     !reference_combo_->currentData().toByteArray().isEmpty() &&
                                     reference_res_combo_->currentData().toSize().isValid());
    config_curve_button_->setEnabled(!active && !busy && !is_dual_mode());
    load_curve_button_->setEnabled(!active && !busy && !is_dual_mode());
    save_curve_button_->setEnabled(!busy && (!is_dual_mode() || full_17));

    begin_button_->setEnabled(connected && !active && !busy && !fault_);
    auto_calib_button_->setEnabled(can_auto_calibrate());
    auto_calib_button_->setToolTip(
        is_dual_mode()
            ? QStringLiteral("双机逐档自动标定：检测参考点光源（异常暂停提示调光）→ 256 码档位包络 + 区间逼近对齐 17 点")
            : QStringLiteral("自动扫点 → 保序单调反演 → 闭环精修 17 点"));
    cancel_auto_button_->setVisible(busy && job_cancellable_);
    cancel_auto_button_->setEnabled(busy && job_cancellable_ && !cancel_flag_.load(std::memory_order_relaxed));
    cancel_button_->setEnabled(active && !busy);
    recover_mode_button_->setEnabled(!active && !busy && target_conn_ != nullptr &&
                                     (!is_dual_mode() || reference_conn_ != nullptr));

    sweep_density_combo_->setEnabled(!busy && !is_dual_mode());
    steady_frames_spin_->setEnabled(!busy);
    tolerance_spin_->setEnabled(!busy);
    refine_check_->setEnabled(!busy && !is_dual_mode());

    point_combo_->setEnabled(active && !busy && !fault_);
    target_spin_->setEnabled(active && !busy && !fault_);
    target_slider_->setEnabled(active && !busy && !fault_);
    apply_button_->setEnabled(active && !busy && !fault_);
    refine_node_button_->setEnabled(can_auto_calibrate());
    settle_spin_->setEnabled(!busy);
    record_button_->setEnabled(can_record());
    next_node_button_->setEnabled(active && !busy && !fault_);
    finish_button_->setEnabled(active && !busy);

    table_->setEnabled(!busy);
    clear_button_->setEnabled(!active && !busy && !points_.empty());
    export_button_->setEnabled(!active && !busy && !points_.empty());
    verify_button_->setEnabled(!active && !busy && connected && !fault_ && target_conn_ != nullptr &&
                               (!is_dual_mode() || reference_conn_ != nullptr));

    const bool has_target = !effective_target_name().isEmpty() || !effective_target_serial().empty();
    adb_refresh_button_->setEnabled(!busy && has_target);
    adb_deploy_button_->setEnabled(!busy && !active && full_17 && selected_adb_device().has_value());
    adb_reload_button_->setEnabled(!busy && !active && reload_stage_ == ReloadStage::Ready);

    emit state_changed();
}

}  // namespace uv::ui
