#include "ui/dac_panel.h"

#include "calibration/adb_deploy.h"
#include "calibration/frame_capture.h"
#include "ui/rhi_video_widget.h"
#include "ui/theme.h"

#include <qcustomplot.h>

#include <QAbstractItemView>
#include <QCameraFormat>
#include <QComboBox>
#include <QDir>
#include <QFileDialog>
#include <QFrame>
#include <QGroupBox>
#include <QHBoxLayout>
#include <QHeaderView>
#include <QLabel>
#include <QMessageBox>
#include <QPushButton>
#include <QSlider>
#include <QSpinBox>
#include <QTableWidget>
#include <QTableWidgetItem>
#include <QVBoxLayout>

#include <algorithm>
#include <cmath>
#include <set>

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
        return a.width() * a.height() > b.width() * b.height();
    });
    QList<QSize> qlist;
    for (const auto& s : out) qlist.push_back(s);
    return qlist;
}

}  // namespace

DacPanel::DacPanel(const std::filesystem::path& output_root, QWidget* parent)
    : QWidget(parent), output_root_(output_root) {
    auto* root = new QVBoxLayout(this);
    root->setContentsMargins(10, 8, 10, 8);
    root->setSpacing(8);

    // Top configuration & export card
    auto* top_group = new QGroupBox(QStringLiteral("双相机配置与结果导出"), this);
    auto* top_layout = new QVBoxLayout(top_group);
    top_layout->setSpacing(6);

    auto* src_row = new QHBoxLayout();
    src_row->setSpacing(6);
    src_row->addWidget(new QLabel(QStringLiteral("参考设备："), top_group));
    reference_combo_ = new QComboBox(top_group);
    reference_combo_->setMinimumWidth(220);
    connect(reference_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &DacPanel::on_reference_camera_changed);

    scan_button_ = new QPushButton(QStringLiteral("检测 DAC 控制接口"), top_group);
    set_button_role(scan_button_, "primary");
    scan_button_->setToolTip(QStringLiteral("以只读方式检测支持 dac-mode-v1 协议的 USB 控制接口，不会更改设备参数"));
    connect(scan_button_, &QPushButton::clicked, this, &DacPanel::on_scan_devices);

    src_row->addWidget(reference_combo_, 1);
    src_row->addWidget(scan_button_);
    top_layout->addLayout(src_row);

    auto* res_row = new QHBoxLayout();
    res_row->setSpacing(6);
    res_row->addWidget(new QLabel(QStringLiteral("参考预览分辨率："), top_group));
    reference_res_combo_ = new QComboBox(top_group);
    reference_res_combo_->addItem(QStringLiteral("设备默认"), QSize());
    reference_res_combo_->setMinimumWidth(130);
    connect(reference_res_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &DacPanel::on_reference_resolution_changed);
    reference_res_status_ = new QLabel(QStringLiteral("请先选择参考设备；打开设备前可预设预览分辨率。"), top_group);
    set_label_role(reference_res_status_, "muted");
    reference_res_status_->setWordWrap(true);
    res_row->addWidget(reference_res_combo_);
    res_row->addWidget(reference_res_status_, 1);
    top_layout->addLayout(res_row);

    auto* export_row = new QHBoxLayout();
    export_row->setSpacing(6);
    export_row->addWidget(new QLabel(QStringLiteral("标定结果："), top_group));
    clear_button_ = new QPushButton(QStringLiteral("清空标定点"), top_group);
    connect(clear_button_, &QPushButton::clicked, this, &DacPanel::on_clear_points);
    export_button_ = new QPushButton(QStringLiteral("导出 LUT (ZIP)"), top_group);
    set_button_role(export_button_, "primary");
    export_button_->setToolTip(QStringLiteral("当 17 点齐全且单调不减时，导出包含 curve.bin / curve.csv / curve.json 的 ZIP 包"));
    connect(export_button_, &QPushButton::clicked, this, &DacPanel::on_export_lut);

    output_dir_label_ = new QLabel(top_group);
    set_label_role(output_dir_label_, "muted");
    output_dir_label_->setText(QStringLiteral("导出目录：%1").arg(QString::fromStdWString(output_root_.wstring())));

    export_row->addWidget(clear_button_);
    export_row->addWidget(export_button_);
    export_row->addSpacing(6);
    export_row->addWidget(output_dir_label_, 1);
    top_layout->addLayout(export_row);
    root->addWidget(top_group);

    // Body: Left dual QRhi previews | Right calibration controls + table + QCustomPlot
    auto* body = new QHBoxLayout();
    body->setSpacing(10);

    auto* images_card = new QFrame(this);
    set_widget_property(images_card, "role", "panelCard");
    auto* images_layout = new QVBoxLayout(images_card);
    images_layout->setContentsMargins(10, 8, 10, 8);
    images_layout->setSpacing(6);

    const char* titles[2] = {
        "参考设备实时画面（亮度基准）",
        "目标设备实时画面（待标定）",
    };
    for (int i = 0; i < 2; ++i) {
        auto* hdr = new QHBoxLayout();
        auto* title_lbl = new QLabel(QString::fromUtf8(titles[i]), images_card);
        set_label_role(title_lbl, "sectionTitle");
        auto* res_lbl = new QLabel(QStringLiteral("分辨率：未连接"), images_card);
        set_label_role(res_lbl, "muted");
        res_lbl->setAlignment(Qt::AlignRight | Qt::AlignVCenter);
        hdr->addWidget(title_lbl);
        hdr->addWidget(res_lbl, 1);
        images_layout->addLayout(hdr);

        auto* rhi = new RhiVideoWidget(images_card);
        rhi->setMinimumSize(260, 140);
        images_layout->addWidget(rhi, 1);
        preview_widgets_[i] = rhi;
        preview_res_labels_[i] = res_lbl;
    }

    brightness_label_ = new QLabel(QStringLiteral("整幅平均灰度：参考 —  |  目标 —  |  差值 —"), images_card);
    set_label_role(brightness_label_, "metricValue");
    images_layout->addWidget(brightness_label_);
    body->addWidget(images_card, 3);

    // Right column
    auto* right_col = new QVBoxLayout();
    right_col->setSpacing(8);

    auto* ctrl_group = new QGroupBox(QStringLiteral("人工亮度标定控制"), this);
    auto* ctrl_layout = new QVBoxLayout(ctrl_group);
    ctrl_layout->setSpacing(6);

    auto* start_row = new QHBoxLayout();
    start_row->setSpacing(6);
    begin_button_ = new QPushButton(QStringLiteral("开始标定"), ctrl_group);
    set_button_role(begin_button_, "success");
    connect(begin_button_, &QPushButton::clicked, this, &DacPanel::on_begin_calibration);
    cancel_button_ = new QPushButton(QStringLiteral("取消并恢复"), ctrl_group);
    set_button_role(cancel_button_, "danger");
    connect(cancel_button_, &QPushButton::clicked, this, &DacPanel::on_cancel_calibration);
    recover_mode_button_ = new QPushButton(QStringLiteral("恢复正常模式"), ctrl_group);
    connect(recover_mode_button_, &QPushButton::clicked, this, &DacPanel::on_recover_modes);
    start_row->addWidget(begin_button_, 1);
    start_row->addWidget(cancel_button_, 1);
    start_row->addWidget(recover_mode_button_, 1);
    ctrl_layout->addLayout(start_row);

    auto* adjust_row = new QHBoxLayout();
    adjust_row->setSpacing(6);
    point_combo_ = new QComboBox(ctrl_group);
    for (uint16_t x : uv::core::kDacNodeX) {
        point_combo_->addItem(QString::number(x), static_cast<int>(x));
    }
    point_combo_->setMinimumWidth(84);
    connect(point_combo_, QOverload<int>::of(&QComboBox::activated), this, &DacPanel::on_select_point);

    target_spin_ = new QSpinBox(ctrl_group);
    target_spin_->setRange(0, 4095);
    target_spin_->setMinimumWidth(92);

    apply_button_ = new QPushButton(QStringLiteral("应用输出码"), ctrl_group);
    set_button_role(apply_button_, "primary");
    apply_button_->setMinimumWidth(104);
    connect(apply_button_, &QPushButton::clicked, this, &DacPanel::on_adjust_target);

    adjust_row->addWidget(new QLabel(QStringLiteral("设定值 x："), ctrl_group));
    adjust_row->addWidget(point_combo_, 1);
    adjust_row->addWidget(new QLabel(QStringLiteral("输出码 y："), ctrl_group));
    adjust_row->addWidget(target_spin_, 1);
    adjust_row->addWidget(apply_button_);
    ctrl_layout->addLayout(adjust_row);

    target_slider_ = new QSlider(Qt::Horizontal, ctrl_group);
    target_slider_->setRange(0, 4095);
    connect(target_slider_, &QSlider::valueChanged, target_spin_, &QSpinBox::setValue);
    connect(target_spin_, QOverload<int>::of(&QSpinBox::valueChanged), target_slider_, &QSlider::setValue);
    connect(target_spin_, QOverload<int>::of(&QSpinBox::valueChanged), this, [this](int) { update_controls(); });
    ctrl_layout->addWidget(target_slider_);

    auto* measure_row = new QHBoxLayout();
    measure_row->setSpacing(6);
    settle_spin_ = new QSpinBox(ctrl_group);
    settle_spin_->setRange(0, 30000);
    settle_spin_->setValue(500);
    settle_spin_->setSuffix(QStringLiteral(" ms"));
    settle_spin_->setMinimumWidth(96);

    record_button_ = new QPushButton(QStringLiteral("记录 / 更新标定点"), ctrl_group);
    connect(record_button_, &QPushButton::clicked, this, &DacPanel::on_record_point);

    finish_button_ = new QPushButton(QStringLiteral("完成并恢复"), ctrl_group);
    set_button_role(finish_button_, "success");
    connect(finish_button_, &QPushButton::clicked, this, &DacPanel::on_finish_calibration);

    measure_row->addWidget(new QLabel(QStringLiteral("稳定等待："), ctrl_group));
    measure_row->addWidget(settle_spin_, 1);
    measure_row->addWidget(record_button_);
    measure_row->addWidget(finish_button_);
    ctrl_layout->addLayout(measure_row);
    right_col->addWidget(ctrl_group);

    // Table + QCustomPlot card
    auto* data_card = new QFrame(this);
    set_widget_property(data_card, "role", "panelCard");
    auto* data_layout = new QVBoxLayout(data_card);
    data_layout->setContentsMargins(10, 8, 10, 8);
    data_layout->setSpacing(6);

    table_ = new QTableWidget(static_cast<int>(uv::core::kDacNodeCount), 4, data_card);
    table_->setHorizontalHeaderLabels({
        QStringLiteral("设定值 x"),
        QStringLiteral("输出码 y"),
        QStringLiteral("参考亮度"),
        QStringLiteral("目标亮度"),
    });
    table_->setAlternatingRowColors(true);
    table_->setEditTriggers(QAbstractItemView::NoEditTriggers);
    table_->setSelectionBehavior(QAbstractItemView::SelectRows);
    table_->horizontalHeader()->setSectionResizeMode(QHeaderView::Stretch);
    table_->verticalHeader()->hide();
    table_->verticalHeader()->setDefaultSectionSize(22);
    for (int r = 0; r < static_cast<int>(uv::core::kDacNodeCount); ++r) {
        auto* item = new QTableWidgetItem(QString::number(uv::core::kDacNodeX[static_cast<size_t>(r)]));
        item->setTextAlignment(Qt::AlignCenter);
        table_->setItem(r, 0, item);
    }
    table_->setMinimumHeight(130);
    connect(table_, &QTableWidget::cellClicked, this, [this](int r, int) { on_choose_row(r); });
    data_layout->addWidget(table_, 3);

    auto* plot_title = new QLabel(
        QStringLiteral("传递曲线预览（根据已记录标定点插值绘制；虚线为 y = x 恒等映射参考）"), data_card);
    set_label_role(plot_title, "muted");
    data_layout->addWidget(plot_title);

    plot_ = new QCustomPlot(data_card);
    plot_->setBackground(Qt::white);
    plot_->setMinimumHeight(140);
    plot_->xAxis->setLabel(QStringLiteral("设定值 x"));
    plot_->yAxis->setLabel(QStringLiteral("输出码 y"));
    plot_->xAxis->setRange(0, 4095);
    plot_->yAxis->setRange(0, 4095);
    plot_->addGraph();  // 0: y = x reference dashed
    plot_->addGraph();  // 1: interpolated curve
    plot_->addGraph();  // 2: recorded manual scatter points
    data_layout->addWidget(plot_, 2);

    right_col->addWidget(data_card, 1);
    body->addLayout(right_col, 4);
    root->addLayout(body, 1);

    status_label_ = new QLabel(
        QStringLiteral("人工亮度标定仅支持双 USB 设备：请先点击“检测 DAC 控制接口”，随后在顶部与本页分别选定目标设备与参考设备，并点击顶部“打开画面”。"),
        this);
    set_label_role(status_label_, "infoBanner");
    status_label_->setWordWrap(true);
    root->addWidget(status_label_);

    poll_timer_.setInterval(50);
    connect(&poll_timer_, &QTimer::timeout, this, &DacPanel::on_poll_previews);

    render_project();
    update_controls();
}

DacPanel::~DacPanel() {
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
    output_dir_label_->setText(QStringLiteral("导出目录：%1").arg(QString::fromStdWString(output_root_.wstring())));
}

void DacPanel::set_cameras(const QList<QCameraDevice>& cameras) {
    check_hotplug_disconnect(cameras);
    cameras_ = cameras;
    if (is_connected() || is_active() || is_busy()) {
        return;
    }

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
    const QSize saved = ref_res_selections_.count(key) ? ref_res_selections_[key] : QSize();

    reference_res_combo_->blockSignals(true);
    reference_res_combo_->clear();
    reference_res_combo_->addItem(QStringLiteral("设备默认"), QSize());
    for (const auto& cam : cameras_) {
        if (cam.id() == id) {
            for (const auto& sz : unique_resolutions(cam)) {
                reference_res_combo_->addItem(QStringLiteral("%1 × %2").arg(sz.width()).arg(sz.height()), sz);
            }
            break;
        }
    }
    int restore = 0;
    for (int i = 0; i < reference_res_combo_->count(); ++i) {
        if (reference_res_combo_->itemData(i).toSize() == saved) {
            restore = i;
            break;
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

void DacPanel::on_scan_devices() {
    if (is_active() || is_connected() || is_busy()) return;
    catalog_.clear();
    status_label_->setText(QStringLiteral("正在以只读方式检测 DAC 控制接口……"));
    run_job(JobKind::Scan, [this]() { job_scan_result_ = uv::dac::discover_dac_devices(); });
}

void DacPanel::open_target(const QCameraDevice& target_camera, const QSize& target_resolution) {
    if (is_connected() || is_busy() || is_active()) return;
    const QByteArray ref_id = reference_combo_->currentData().toByteArray();
    if (ref_id.isEmpty() || target_camera.isNull()) {
        throw std::invalid_argument("请先在顶部选择目标 USB 设备，并在本页选择参考设备。");
    }
    if (target_camera.id() == ref_id) {
        throw std::invalid_argument("目标设备与参考设备不可为同一台相机。");
    }

    QCameraDevice ref_camera;
    for (const auto& c : cameras_) {
        if (c.id() == ref_id) {
            ref_camera = c;
            break;
        }
    }
    if (ref_camera.isNull()) {
        throw std::invalid_argument("所选参考设备当前不可用，请刷新设备列表。");
    }

    const auto target_ep = match_endpoint(target_camera);
    const auto ref_ep = match_endpoint(ref_camera);
    if (!target_ep.has_value() || !ref_ep.has_value()) {
        throw std::invalid_argument("所选设备未匹配到支持 dac-mode-v1 的 DAC 控制接口；请先点击「检测 DAC 控制接口」。");
    }
    if (target_ep->device_id == ref_ep->device_id || target_ep->identity == ref_ep->identity ||
        (!target_ep->serial_number.empty() && target_ep->serial_number == ref_ep->serial_number)) {
        throw std::invalid_argument("所选两路设备身份重复或关联至同一 USB 物理设备，无法安全开展标定。");
    }

    const QSize ref_res = reference_res_combo_->currentData().toSize();
    target_conn_ = uv::dac::open_platform_dac_device(*target_ep);
    reference_conn_ = uv::dac::open_platform_dac_device(*ref_ep);
    target_identity_ = target_ep->identity;
    reference_identity_ = ref_ep->identity;
    fault_ = false;
    samples_.clear();
    actual_resolutions_.clear();
    opened_at_sec_ = uv::dac::ManualDacSession::default_monotonic_seconds();

    try {
        auto ref_preview = std::make_unique<uv::dac::DacCameraPreview>(ref_camera, ref_res, this);
        auto tgt_preview = std::make_unique<uv::dac::DacCameraPreview>(target_camera, target_resolution, this);
        connect(ref_preview.get(), &uv::dac::DacCameraPreview::failed, this, &DacPanel::connection_lost);
        connect(tgt_preview.get(), &uv::dac::DacCameraPreview::failed, this, &DacPanel::connection_lost);
        previews_.push_back(std::move(ref_preview));
        previews_.push_back(std::move(tgt_preview));
        for (auto& p : previews_) p->start();
    } catch (...) {
        close_streams();
        target_conn_.reset();
        reference_conn_.reset();
        throw;
    }

    poll_timer_.start();
    status_label_->setText(
        QStringLiteral("正在建立双路画面预览；开始标定时将查询设备模式并仅将目标设备临时切换为恒等映射，不会修改曲线文件。"));
    update_resolution_displays();
    update_controls();
}

bool DacPanel::close_connection() {
    if (is_active() || is_busy()) return false;
    close_streams();
    target_conn_.reset();
    reference_conn_.reset();
    catalog_.clear();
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
                QStringLiteral("当前正在进行人工亮度标定，是否立即取消并恢复两台设备的原始输入与映射模式？（待恢复完成后请再次关闭窗口）"),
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
    for (auto& p : previews_) {
        if (p) p->close();
    }
    previews_.clear();
    samples_.clear();
    actual_resolutions_.clear();
    for (int i = 0; i < 2; ++i) {
        if (preview_widgets_[i]) preview_widgets_[i]->clear_frame();
    }
    brightness_label_->setText(QStringLiteral("整幅平均灰度：参考 —  |  目标 —  |  差值 —"));
    update_resolution_displays();
}

void DacPanel::connection_lost(const QString& text) {
    catalog_.clear();
    fault_ = true;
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
        preview_widgets_[i]->present_frame(pkt->pixels.data(), pkt->width, pkt->height,
                                           pkt->width * pkt->channels, fmt);
    }
    if (res_changed) update_resolution_displays();

        if (is_connected()) {
        const double now = uv::dac::ManualDacSession::default_monotonic_seconds();
        bool stale = (samples_.size() < 2 && (now - opened_at_sec_) > 5.0);
        if (!stale && is_active() && !is_busy()) {
            for (const auto& [idx, s] : samples_) {
                if (now - s.captured_at_sec > 2.0) {
                    stale = true;
                    break;
                }
            }
        }
        if (stale) {
            connection_lost(QStringLiteral("超时未接收到两路有效视频画面。"));
            return;
        }
        if (fresh_samples()) {
            const double ref_m = samples_.at(0).mean;
            const double tgt_m = samples_.at(1).mean;
            brightness_label_->setText(
                QStringLiteral("整幅平均灰度：参考 %1  |  目标 %2  |  差值 %3%4")
                    .arg(ref_m, 0, 'f', 3)
                    .arg(tgt_m, 0, 'f', 3)
                    .arg(tgt_m >= ref_m ? QStringLiteral("+") : QString())
                    .arg(tgt_m - ref_m, 0, 'f', 3));
        } else {
            brightness_label_->setText(QStringLiteral("整幅平均灰度：正在等待两路有效画面（画面过期时禁止记录）"));
        }
    }
    record_button_->setEnabled(can_record());
}

bool DacPanel::fresh_samples() const {
    if (samples_.size() < 2) return false;
    const double now = uv::dac::ManualDacSession::default_monotonic_seconds();
    for (int i = 0; i < 2; ++i) {
        const auto it = samples_.find(i);
        if (it == samples_.end()) return false;
        const double age = now - it->second.captured_at_sec;
        if (age < 0.0 || age > 2.0) return false;
        if (is_active() && it->second.captured_at_sec < session_->ready_at_seconds()) return false;
    }
    return true;
}

bool DacPanel::can_record() const {
    return is_active() && !is_busy() && !fault_ && fresh_samples() &&
           session_->current_y().has_value() &&
           target_spin_->value() == static_cast<int>(*session_->current_y());
}

void DacPanel::on_recover_modes() {
    if (is_busy() || is_active() || !target_conn_ || !reference_conn_) return;
    if (QMessageBox::question(
            this,
            QStringLiteral("恢复正常模式"),
            QStringLiteral("即将把两台设备切换回正常映射模式，保留当前输入值，不修改设备曲线文件。是否确认继续？"),
            QMessageBox::Yes | QMessageBox::No,
            QMessageBox::No) != QMessageBox::Yes) {
        return;
    }
    auto tgt = target_conn_;
    auto ref = reference_conn_;
    run_job(JobKind::RecoverModes, [tgt, ref]() {
        std::vector<std::string> errs;
        const std::pair<const char*, std::shared_ptr<uv::dac::SetpointDevice>> devs[2] = {
            {"目标", tgt},
            {"参考", ref},
        };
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
    if (is_busy() || is_active() || !is_connected() || fault_ || !target_conn_ || !reference_conn_) return;
    if (!fresh_samples()) {
        status_label_->setText(QStringLiteral("需先获取两路有效的实时画面，方可开始标定。"));
        return;
    }
    const auto reply = QMessageBox::question(
        this,
        QStringLiteral("标定前确认"),
        QStringLiteral("程序将查询两台设备的当前模式，并仅将目标设备临时切换为恒等映射（y = x），不会删除或覆盖设备内的曲线文件。\n"
                       "请确认两台相机的曝光与增益已固定、测试场景保持稳定，且无其他程序占用相机控制权。\n"
                       "标定完成或取消后将自动恢复原始输入与模式。本流程不会向相机上传 LUT。是否确认开始？"),
        QMessageBox::Yes | QMessageBox::No,
        QMessageBox::No);
    if (reply != QMessageBox::Yes) return;

    const double settle = static_cast<double>(settle_spin_->value()) / 1000.0;
    const uint16_t x = static_cast<uint16_t>(point_combo_->currentData().toInt());
    run_job(JobKind::Begin, [this, settle, x]() {
        session_ = std::make_unique<uv::dac::ManualDacSession>(
            target_conn_, reference_conn_, points_, /*confirmed=*/true, settle);
        if (fault_) {
            session_->stop();
            throw std::runtime_error("设备画面已断开，已取消开始标定操作。");
        }
        session_->select(x);
    });
}

void DacPanel::on_choose_row(int row) {
    if (is_busy() || row < 0 || row >= point_combo_->count()) return;
    point_combo_->setCurrentIndex(row);
    if (is_active()) on_select_point();
}

void DacPanel::on_select_point() {
    if (!is_active() || is_busy() || fault_) return;
    const uint16_t x = static_cast<uint16_t>(point_combo_->currentData().toInt());
    run_job(JobKind::Select, [this, x]() { session_->select(x); });
}

void DacPanel::on_adjust_target() {
    if (!is_active() || is_busy() || fault_) return;
    const uint16_t y = static_cast<uint16_t>(target_spin_->value());
    run_job(JobKind::Adjust, [this, y]() { session_->adjust(y); });
}

void DacPanel::on_record_point() {
    if (!can_record()) return;
    const auto ref_s = samples_.at(0);
    const auto tgt_s = samples_.at(1);
    run_job(JobKind::Record, [this, ref_s, tgt_s]() { session_->record(ref_s, tgt_s); });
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
    render_project();
    status_label_->setText(QStringLiteral("已清空所有标定点。"));
    update_controls();
}

void DacPanel::on_export_lut() {
    if (is_active() || is_busy()) return;
    try {
        const std::string tgt_id = target_identity_.empty() ? "target" : target_identity_;
        const std::string ref_id = reference_identity_.empty() ? "reference" : reference_identity_;
        const auto zip_bytes = uv::core::export_dac_lut_zip(tgt_id, ref_id, points_);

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
            QStringLiteral("✓ 已导出 4096 点 LUT 压缩包（含 curve.bin / curve.csv / curve.json）：%1")
                .arg(QString::fromStdWString(out_path.wstring())));
        emit status_message(QStringLiteral("已导出 LUT：%1").arg(QString::fromStdWString(out_path.wstring())), 5000);
    } catch (const std::exception& ex) {
        QMessageBox::warning(this, QStringLiteral("无法导出 LUT"), QString::fromUtf8(ex.what()));
    }
}

void DacPanel::run_job(JobKind kind, std::function<void()> action) {
    if (job_) return;
    job_kind_ = kind;
    job_error_.clear();
    job_scan_result_.clear();
    job_restore_errors_.clear();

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
    if (job_) {
        job_->deleteLater();
        job_ = nullptr;
    }

    if (!job_error_.isEmpty()) {
        const QString err_text = job_error_;
        status_label_->setText(err_text);
        if (session_ && !session_->is_active() &&
            (kind == JobKind::Begin || kind == JobKind::Select || kind == JobKind::Adjust || kind == JobKind::Record)) {
            fault_ = true;
            show_restore_result(session_->restore_errors());
            const QString combined = err_text + QStringLiteral("；") + status_label_->text();
            status_label_->setText(combined);
            QMessageBox::warning(this, QStringLiteral("标定控制异常并已退出"), combined);
            close_streams();
        }
    } else {
        switch (kind) {
            case JobKind::Scan:
                catalog_ = std::move(job_scan_result_);
                status_label_->setText(
                    QStringLiteral("已检测到 %1 个 DAC 控制接口（设备固件需支持 dac-mode-v1 协议，旧版本固件请先升级）。")
                        .arg(catalog_.size()));
                break;
            case JobKind::Begin:
            case JobKind::Select:
            case JobKind::Adjust:
                if (is_active() && session_->current_y().has_value()) {
                    target_spin_->setValue(static_cast<int>(*session_->current_y()));
                    status_label_->setText(
                        QStringLiteral("模式校验通过（目标设备：恒等映射 / 参考设备：正常模式）。请调节目标设备输出码，待稳定并获取新画面后记录标定点。"));
                }
                break;
            case JobKind::Record:
                status_label_->setText(
                    QStringLiteral("已记录 %1 / 17 个标定点；可随时切回任意设定值节点重新标定，若存在下降点须人工修正。")
                        .arg(points_.size()));
                render_project();
                break;
            case JobKind::Stop:
                show_restore_result(job_restore_errors_);
                if (fault_) close_streams();
                break;
            case JobKind::RecoverModes:
                status_label_->setText(
                    QStringLiteral("两台设备已恢复正常映射模式并完成回读确认；当前输入保持不变，未修改曲线文件。"));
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
        status_label_->setText(
            QStringLiteral("原始输入或映射模式恢复失败，设备当前状态未知；请检查设备连接并手动执行“恢复正常模式”。"));
        QStringList lines;
        for (const auto& e : errors) lines.push_back(QString::fromUtf8(e.c_str()));
        QMessageBox::warning(this, QStringLiteral("恢复设备状态失败"), lines.join('\n'));
    } else {
        status_label_->setText(
            QStringLiteral("标定已结束，两台设备的原始输入与映射模式均已完成回读确认；请及时导出完整映射表（LUT）。"));
    }
}

void DacPanel::update_resolution_displays() {
    for (int i = 0; i < 2; ++i) {
        if (!is_connected() || i >= static_cast<int>(previews_.size())) {
            preview_res_labels_[i]->setText(QStringLiteral("分辨率：未连接"));
            set_label_role(preview_res_labels_[i], "muted");
            continue;
        }
        const auto& p = previews_[static_cast<size_t>(i)];
        const QSize actual = actual_resolutions_.count(i) ? actual_resolutions_[i] : p->actual_resolution();
        const QSize req = p->requested_resolution();
        if (actual.isValid() && !actual.isEmpty()) {
            if (req.isValid() && !req.isEmpty() && (!p->resolution_matched() || actual != req)) {
                preview_res_labels_[i]->setText(
                    QStringLiteral("实际：%1×%2（未采用 %3×%4）")
                        .arg(actual.width()).arg(actual.height()).arg(req.width()).arg(req.height()));
                set_label_role(preview_res_labels_[i], "statusWarning");
            } else {
                preview_res_labels_[i]->setText(
                    QStringLiteral("实际：%1×%2").arg(actual.width()).arg(actual.height()));
                set_label_role(preview_res_labels_[i], "statusSuccess");
            }
        } else {
            preview_res_labels_[i]->setText(QStringLiteral("等待首帧画面…"));
            set_label_role(preview_res_labels_[i], "muted");
        }
    }

    if (is_connected()) {
        reference_res_status_->setText(QStringLiteral("双路预览运行中；关闭设备后可更改参考预览分辨率。"));
        set_label_role(reference_res_status_, "statusSuccess");
    } else if (reference_combo_->currentData().toByteArray().isEmpty()) {
        reference_res_status_->setText(QStringLiteral("请先选择参考设备；打开设备前可预设预览分辨率。"));
        set_label_role(reference_res_status_, "muted");
    } else {
        reference_res_status_->setText(QStringLiteral("请在打开设备前选择参考设备预览分辨率（默认自动选取适用格式）。"));
        set_label_role(reference_res_status_, "muted");
    }
}

void DacPanel::render_project() {
    for (int r = 0; r < static_cast<int>(uv::core::kDacNodeCount); ++r) {
        const uint16_t x = uv::core::kDacNodeX[static_cast<size_t>(r)];
        const auto it = points_.find(x);
        const QString vals[3] = {
            it != points_.end() ? QString::number(it->second.y) : QStringLiteral("—"),
            it != points_.end() ? QString::number(it->second.reference_mean, 'f', 3) : QStringLiteral("—"),
            it != points_.end() ? QString::number(it->second.target_mean, 'f', 3) : QStringLiteral("—"),
        };
        for (int c = 0; c < 3; ++c) {
            auto* item = new QTableWidgetItem(vals[c]);
            item->setTextAlignment(Qt::AlignCenter);
            table_->setItem(r, c + 1, item);
        }
    }
    render_curve_plot();
}

void DacPanel::render_curve_plot() {
    if (!plot_) return;
    // Graph 0: dashed y = x identity reference
    QVector<double> id_x{0.0, 4095.0};
    QVector<double> id_y{0.0, 4095.0};
    plot_->graph(0)->setData(id_x, id_y);
    QPen ref_pen(QColor(148, 163, 184));
    ref_pen.setStyle(Qt::DashLine);
    ref_pen.setWidthF(1.2);
    plot_->graph(0)->setPen(ref_pen);

    // Graph 1 & 2: recorded manual points + piecewise curve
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

    plot_->graph(2)->setData(px, py);
    plot_->graph(2)->setLineStyle(QCPGraph::lsNone);
    plot_->graph(2)->setScatterStyle(QCPScatterStyle(QCPScatterStyle::ssDisc, QColor(29, 78, 216), 6.0));
    plot_->replot();
}

void DacPanel::update_controls() {
    const bool busy = is_busy();
    const bool connected = is_connected();
    const bool active = is_active();

    reference_combo_->setEnabled(!connected && !active && !busy);
    reference_res_combo_->setEnabled(!connected && !active && !busy &&
                                     !reference_combo_->currentData().toByteArray().isEmpty());
    scan_button_->setEnabled(!connected && !active && !busy);
    clear_button_->setEnabled(!active && !busy && !points_.empty());
    export_button_->setEnabled(!active && !busy && !points_.empty());
    table_->setEnabled(!busy);

    begin_button_->setEnabled(connected && !active && !busy && !fault_);
    cancel_button_->setEnabled(active && !busy);
    recover_mode_button_->setEnabled(!active && !busy && target_conn_ != nullptr && reference_conn_ != nullptr);

    point_combo_->setEnabled(active && !busy && !fault_);
    target_spin_->setEnabled(active && !busy && !fault_);
    target_slider_->setEnabled(active && !busy && !fault_);
    apply_button_->setEnabled(active && !busy && !fault_);
    settle_spin_->setEnabled(!active && !busy);
    record_button_->setEnabled(can_record());
    finish_button_->setEnabled(active && !busy);

    emit state_changed();
}

}  // namespace uv::ui
