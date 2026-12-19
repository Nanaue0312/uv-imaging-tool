#include "ui/calibration_deploy.h"

#include "calibration/frame_capture.h"
#include "core/npz_io.h"
#include "ui/flatfield_replay_dialog.h"
#include "ui/theme.h"

#include <QApplication>
#include <QClipboard>
#include <QComboBox>
#include <QDir>
#include <QFileDialog>
#include <QFrame>
#include <QHBoxLayout>
#include <QLabel>
#include <QLineEdit>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QProgressBar>
#include <QPushButton>
#include <QTimer>
#include <QVBoxLayout>

#include <fstream>

namespace uv::ui {

namespace {

std::vector<uint8_t> read_binary_file(const std::filesystem::path& path) {
    std::ifstream ifs(path, std::ios::binary | std::ios::ate);
    if (!ifs) {
        throw std::runtime_error("无法读取文件：" + path.string());
    }
    const std::streamsize sz = ifs.tellg();
    std::vector<uint8_t> out(static_cast<size_t>(std::max<std::streamsize>(0, sz)));
    ifs.seekg(0, std::ios::beg);
    if (sz > 0) ifs.read(reinterpret_cast<char*>(out.data()), sz);
    return out;
}

}  // namespace

CalibrationDeployWidget::CalibrationDeployWidget(const std::filesystem::path& output_root,
                                                 QWidget* parent)
    : QWidget(parent), output_root_(output_root) {
    root_layout_ = new QVBoxLayout(this);
    root_layout_->setContentsMargins(0, 4, 0, 0);
    root_layout_->setSpacing(8);

    // Card 1: Calibration File Source
    auto* file_card = new QFrame(this);
    set_widget_property(file_card, "role", "panelCard");
    auto* file_layout = new QVBoxLayout(file_card);
    file_layout->setContentsMargins(10, 8, 10, 8);
    file_layout->setSpacing(6);

    auto* file_title = new QLabel(QStringLiteral("1. 校正文件来源（.npz / .bin）"), file_card);
    set_label_role(file_title, "sectionTitle");
    file_layout->addWidget(file_title);

    auto* file_row = new QHBoxLayout();
    file_row->setSpacing(6);
    open_file_button_ = new QPushButton(QStringLiteral("打开 NPZ / BIN 文件…"), file_card);
    set_button_role(open_file_button_, "primary");
    connect(open_file_button_, &QPushButton::clicked, this, &CalibrationDeployWidget::on_browse_file);

    save_npz_copy_button_ = new QPushButton(QStringLiteral("另存为 NPZ…"), file_card);
    connect(save_npz_copy_button_, &QPushButton::clicked, this, &CalibrationDeployWidget::on_save_npz_copy);

    preview_npz_button_ = new QPushButton(QStringLiteral("PC 效果预览…"), file_card);
    connect(preview_npz_button_, &QPushButton::clicked, this, &CalibrationDeployWidget::on_preview_npz);

    file_label_ = new QLabel(QStringLiteral("尚未加载文件（可在此打开 .npz / .bin，或在「数据集分析」生成后直接传过来）"), file_card);
    set_label_role(file_label_, "pathBadge");
    file_label_->setTextInteractionFlags(Qt::TextSelectableByMouse);

    file_row->addWidget(open_file_button_);
    file_row->addWidget(save_npz_copy_button_);
    file_row->addWidget(preview_npz_button_);
    file_row->addWidget(file_label_, 1);
    file_layout->addLayout(file_row);

    summary_label_ = new QLabel(
        QStringLiteral("支持将任意 1920×1080 校正包 (.npz) 自动转换为板端区域表上传，也可直接加载已有 .bin 文件。"),
        file_card);
    summary_label_->setWordWrap(true);
    summary_label_->setTextInteractionFlags(Qt::TextSelectableByMouse);
    set_label_role(summary_label_, "muted");
    file_layout->addWidget(summary_label_);
    root_layout_->addWidget(file_card);

    // Card 2: Online ADB Deploy
    auto* deploy_card = new QFrame(this);
    set_widget_property(deploy_card, "role", "panelCard");
    auto* deploy_layout = new QVBoxLayout(deploy_card);
    deploy_layout->setContentsMargins(10, 8, 10, 8);
    deploy_layout->setSpacing(8);

    auto* deploy_header = new QHBoxLayout();
    deploy_header->setSpacing(8);
    auto* deploy_title = new QLabel(QStringLiteral("2. 在线部署到设备（ADB）"), deploy_card);
    set_label_role(deploy_title, "sectionTitle");
    auto* deploy_sub = new QLabel(
        QStringLiteral("目标路径：%1（支持自动转换上传或删除已有表，操作前均自动备份旧表）")
            .arg(QString::fromLatin1(uv::calibration::kBoardRegionTarget)),
        deploy_card);
    set_label_role(deploy_sub, "muted");
    deploy_header->addWidget(deploy_title);
    deploy_header->addWidget(deploy_sub, 1);
    deploy_layout->addLayout(deploy_header);

    auto* device_row = new QHBoxLayout();
    device_row->setSpacing(6);
    device_row->addWidget(new QLabel(QStringLiteral("目标 ADB 设备："), deploy_card));
    device_combo_ = new QComboBox(deploy_card);
    device_combo_->setPlaceholderText(QStringLiteral("点击右侧「刷新设备」扫描在线 ADB 设备"));
    connect(device_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &CalibrationDeployWidget::on_device_changed);
    refresh_button_ = new QPushButton(QStringLiteral("刷新设备"), deploy_card);
    connect(refresh_button_, &QPushButton::clicked, this, &CalibrationDeployWidget::on_refresh_devices);

    device_row->addWidget(device_combo_, 1);
    device_row->addWidget(refresh_button_);
    device_row->addSpacing(8);
    device_row->addWidget(new QLabel(QStringLiteral("板端 Y 域："), deploy_card));
    domain_combo_ = new QComboBox(deploy_card);
    domain_combo_->addItem(QStringLiteral("Full Range (0..255，decoded-full)"), QStringLiteral("decoded-full"));
    domain_combo_->addItem(QStringLiteral("Limited Range (16..235，y-limited)"), QStringLiteral("y-limited"));
    connect(domain_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &CalibrationDeployWidget::update_controls);
    device_row->addWidget(domain_combo_);
    deploy_layout->addLayout(device_row);

    blocker_banner_ = new QLabel(deploy_card);
    blocker_banner_->setWordWrap(true);
    set_label_role(blocker_banner_, "warningBanner");
    blocker_banner_->setVisible(false);
    deploy_layout->addWidget(blocker_banner_);

    auto* steps_row = new QHBoxLayout();
    steps_row->setSpacing(8);

    // Step 1 card: Upload
    step_upload_card_ = new QFrame(deploy_card);
    set_widget_property(step_upload_card_, "role", "actionStepCard");
    auto* upload_col = new QVBoxLayout(step_upload_card_);
    upload_col->setContentsMargins(10, 8, 10, 8);
    upload_col->setSpacing(4);
    auto* upload_title = new QLabel(QStringLiteral("① 上传或删除板端区域表"), step_upload_card_);
    set_label_role(upload_title, "sectionTitle");
    upload_hint_label_ = new QLabel(QStringLiteral("自动转换 NPZ、备份旧表、推送并做 SHA-256 回读校验。"), step_upload_card_);
    upload_hint_label_->setWordWrap(true);
    set_label_role(upload_hint_label_, "muted");
    auto* upload_btn_row = new QHBoxLayout();
    upload_btn_row->setSpacing(6);
    upload_button_ = new QPushButton(QStringLiteral("转换并上传到设备"), step_upload_card_);
    set_button_role(upload_button_, "success");
    connect(upload_button_, &QPushButton::clicked, this, &CalibrationDeployWidget::on_upload_to_device);
    delete_bin_button_ = new QPushButton(QStringLiteral("删除已有 .bin"), step_upload_card_);
    set_button_role(delete_bin_button_, "danger");
    delete_bin_button_->setToolTip(
        QStringLiteral("删除所选设备上的 %1（自动创建 .bak 备份，需重载相机服务或重启后生效）")
            .arg(QString::fromLatin1(uv::calibration::kBoardRegionTarget)));
    connect(delete_bin_button_, &QPushButton::clicked, this, &CalibrationDeployWidget::on_delete_device_bin);
    upload_btn_row->addWidget(upload_button_, 1);
    upload_btn_row->addWidget(delete_bin_button_);
    upload_col->addWidget(upload_title);
    upload_col->addWidget(upload_hint_label_, 1);
    upload_col->addLayout(upload_btn_row);
    steps_row->addWidget(step_upload_card_, 1);

    auto* arrow = new QLabel(QStringLiteral("→"), deploy_card);
    arrow->setAlignment(Qt::AlignCenter);
    set_label_role(arrow, "muted");
    steps_row->addWidget(arrow);

    // Step 2 card: Reload
    step_reload_card_ = new QFrame(deploy_card);
    set_widget_property(step_reload_card_, "role", "actionStepCard");
    auto* reload_col = new QVBoxLayout(step_reload_card_);
    reload_col->setContentsMargins(10, 8, 10, 8);
    reload_col->setSpacing(4);
    auto* reload_title = new QLabel(QStringLiteral("② 重启相机服务生效"), step_reload_card_);
    set_label_role(reload_title, "sectionTitle");
    reload_hint_label_ = new QLabel(QStringLiteral("上传或删除完成后可在此一键重启视频服务使变更生效。"), step_reload_card_);
    reload_hint_label_->setWordWrap(true);
    set_label_role(reload_hint_label_, "muted");
    auto* reload_btn_row = new QHBoxLayout();
    reload_btn_row->setSpacing(6);
    reload_button_ = new QPushButton(QStringLiteral("重载相机服务"), step_reload_card_);
    set_button_role(reload_button_, "primary");
    connect(reload_button_, &QPushButton::clicked, this, &CalibrationDeployWidget::on_reload_camera_service);
    verify_preview_button_ = new QPushButton(QStringLiteral("返回实时画面核验 →"), step_reload_card_);
    set_button_role(verify_preview_button_, "success");
    connect(verify_preview_button_, &QPushButton::clicked, this, &CalibrationDeployWidget::return_to_preview_requested);
    verify_preview_button_->hide();
    reload_btn_row->addWidget(reload_button_, 1);
    reload_btn_row->addWidget(verify_preview_button_, 1);
    reload_col->addWidget(reload_title);
    reload_col->addWidget(reload_hint_label_, 1);
    reload_col->addLayout(reload_btn_row);
    steps_row->addWidget(step_reload_card_, 1);

    deploy_layout->addLayout(steps_row);

    deploy_progress_ = new QProgressBar(deploy_card);
    deploy_progress_->setRange(0, 0);
    deploy_progress_->setVisible(false);
    deploy_layout->addWidget(deploy_progress_);

    receipt_card_ = new QFrame(deploy_card);
    set_widget_property(receipt_card_, "role", "infoCard");
    auto* receipt_row = new QHBoxLayout(receipt_card_);
    receipt_row->setContentsMargins(10, 6, 10, 6);
    receipt_row->setSpacing(8);
    receipt_summary_label_ = new QLabel(receipt_card_);
    receipt_summary_label_->setWordWrap(true);
    receipt_summary_label_->setTextInteractionFlags(Qt::TextSelectableByMouse);
    set_label_role(receipt_summary_label_, "statusSuccess");
    copy_recovery_button_ = new QPushButton(QStringLiteral("复制回滚命令"), receipt_card_);
    set_button_role(copy_recovery_button_, "subtle");
    connect(copy_recovery_button_, &QPushButton::clicked, this, &CalibrationDeployWidget::on_copy_recovery_command);
    receipt_row->addWidget(receipt_summary_label_, 1);
    receipt_row->addWidget(copy_recovery_button_);
    receipt_card_->setVisible(false);
    deploy_layout->addWidget(receipt_card_);
    root_layout_->addWidget(deploy_card);

    // Card 3: Offline .bin export
    auto* offline_card = new QFrame(this);
    set_widget_property(offline_card, "role", "panelCard");
    auto* offline_layout = new QVBoxLayout(offline_card);
    offline_layout->setContentsMargins(10, 8, 10, 8);
    offline_layout->setSpacing(6);

    auto* offline_header = new QHBoxLayout();
    offline_header->setSpacing(8);
    auto* offline_title = new QLabel(QStringLiteral("离线导出 .bin 文件（可选）"), offline_card);
    set_label_role(offline_title, "sectionTitle");
    auto* offline_sub = new QLabel(
        QStringLiteral("支持直接从已连接设备导出已有 .bin 到本地，或将已加载 NPZ 离线转换为 .bin 保存"),
        offline_card);
    set_label_role(offline_sub, "muted");
    offline_header->addWidget(offline_title);
    offline_header->addWidget(offline_sub, 1);
    offline_layout->addLayout(offline_header);

    auto* offline_row = new QHBoxLayout();
    offline_row->setSpacing(6);
    offline_row->addWidget(new QLabel(QStringLiteral("目标序列号："), offline_card));
    target_serial_edit_ = new QLineEdit(offline_card);
    target_serial_edit_->setPlaceholderText(QStringLiteral("选设备自动填入，或手动填写用于离线导出 .bin"));
    connect(target_serial_edit_, &QLineEdit::textChanged, this, &CalibrationDeployWidget::update_controls);
    pull_device_bin_button_ = new QPushButton(QStringLiteral("从设备导出 .bin…"), offline_card);
    pull_device_bin_button_->setToolTip(
        QStringLiteral("从所选 ADB 设备拉取 %1 并保存到本地（只要连接设备即可使用）")
            .arg(QString::fromLatin1(uv::calibration::kBoardRegionTarget)));
    connect(pull_device_bin_button_, &QPushButton::clicked, this, &CalibrationDeployWidget::on_pull_device_bin);
    export_bin_button_ = new QPushButton(QStringLiteral("转换为 .bin 并保存…"), offline_card);
    connect(export_bin_button_, &QPushButton::clicked, this, &CalibrationDeployWidget::on_export_bin);
    offline_row->addWidget(target_serial_edit_, 1);
    offline_row->addWidget(pull_device_bin_button_);
    offline_row->addWidget(export_bin_button_);
    offline_layout->addLayout(offline_row);
    root_layout_->addWidget(offline_card);

    // Card 4: Collapsible Log
    log_card_ = new QFrame(this);
    set_widget_property(log_card_, "role", "panelCard");
    auto* log_layout = new QVBoxLayout(log_card_);
    log_layout->setContentsMargins(10, 8, 10, 8);
    log_layout->setSpacing(6);

    auto* log_header = new QHBoxLayout();
    log_header->setSpacing(6);
    auto* log_title = new QLabel(QStringLiteral("详细执行日志"), log_card_);
    set_label_role(log_title, "sectionTitle");
    latest_log_label_ = new QLabel(QStringLiteral("尚无执行记录"), log_card_);
    set_label_role(latest_log_label_, "muted");
    clear_log_button_ = new QPushButton(QStringLiteral("清空"), log_card_);
    set_button_role(clear_log_button_, "subtle");
    clear_log_button_->setVisible(false);
    connect(clear_log_button_, &QPushButton::clicked, this, &CalibrationDeployWidget::on_clear_log);
    toggle_log_button_ = new QPushButton(QStringLiteral("展开日志"), log_card_);
    set_button_role(toggle_log_button_, "subtle");
    connect(toggle_log_button_, &QPushButton::clicked, this, &CalibrationDeployWidget::on_toggle_log_expanded);

    log_header->addWidget(log_title);
    log_header->addWidget(latest_log_label_, 1);
    log_header->addWidget(clear_log_button_);
    log_header->addWidget(toggle_log_button_);
    log_layout->addLayout(log_header);

    log_output_ = new QPlainTextEdit(log_card_);
    log_output_->setReadOnly(true);
    log_output_->setMinimumHeight(110);
    log_output_->setPlaceholderText(QStringLiteral("转换结果、ADB 上传校验与回滚恢复命令将显示在这里……"));
    log_output_->setVisible(false);
    log_layout->addWidget(log_output_, 1);
    root_layout_->addWidget(log_card_);

    bottom_spacer_ = new QWidget(this);
    root_layout_->addWidget(bottom_spacer_, 1);

    update_controls();
}

CalibrationDeployWidget::~CalibrationDeployWidget() {
    if (task_) {
        task_->wait();
        delete task_;
        task_ = nullptr;
    }
}

void CalibrationDeployWidget::set_output_root(const std::filesystem::path& root) {
    output_root_ = root;
}

void CalibrationDeployWidget::set_preview_pause_resume_hooks(std::function<bool()> pause_hook,
                                                             std::function<void()> resume_hook) {
    pause_preview_hook_ = std::move(pause_hook);
    resume_preview_hook_ = std::move(resume_hook);
}

void CalibrationDeployWidget::ensure_devices_loaded() {
    if (!devices_loaded_once_ && !task_) {
        devices_loaded_once_ = true;
        on_refresh_devices();
    }
}

void CalibrationDeployWidget::load_asset_object(const uv::core::FlatfieldAssetData& asset,
                                                const QString& label) {
    const auto summary = uv::calibration::summarize_asset(asset);
    const auto missing = summary.board_compatible ? uv::core::find_missing_board_donor(asset) : std::nullopt;
    asset_ = asset;
    asset_summary_ = summary;
    missing_donor_ = missing;
    bin_bytes_.clear();
    bin_info_.reset();
    source_label_ = label;
    reset_receipt();

    file_label_->setText(label);
    file_label_->setToolTip(label);
    const QString origin = asset.source_identity.empty()
        ? QStringLiteral("未绑定特定设备")
        : QString::fromStdString(asset.source_identity);
    const QString base = QStringLiteral("NPZ 校正包 · 分辨率 %1×%2 · 区域 %3 个 · 像素 %4 个（仿射 %5 / 插值 %6） · 拟合域 %7 · 来源 %8")
                             .arg(summary.width)
                             .arg(summary.height)
                             .arg(summary.region_count)
                             .arg(summary.pixel_count)
                             .arg(summary.affine_count)
                             .arg(summary.interpolate_count)
                             .arg(QString::fromStdString(summary.domain))
                             .arg(origin);
    if (!summary.board_compatible) {
        set_label_role(summary_label_, "statusWarning");
        summary_label_->setText(base + QStringLiteral(" · 不可转板端 .bin：") +
                                QString::fromUtf8(summary.board_blocker.value_or("").c_str()));
    } else if (missing.has_value()) {
        set_label_role(summary_label_, "statusWarning");
        summary_label_->setText(
            base + QStringLiteral(" · 不可转板端 .bin：插值像素 (%1, %2) 周围 16 像素内没有板端可用背景样本。")
                       .arg(missing->first)
                       .arg(missing->second));
    } else {
        set_label_role(summary_label_, "statusSuccess");
        summary_label_->setText(base + QStringLiteral(" · 可直接转换为板端 .bin 或上传。"));
    }
    domain_combo_->setCurrentIndex(0);
    append_log(QStringLiteral("已加载校正包：%1（%2 像素）").arg(label).arg(summary.pixel_count));
    update_controls();
}

void CalibrationDeployWidget::load_file(const std::filesystem::path& path) {
    if (std::filesystem::is_symlink(path) || !std::filesystem::is_regular_file(path)) {
        throw std::invalid_argument("请选择有效的本地 .npz 或 .bin 文件。");
    }
    const QString ext = QString::fromStdWString(path.extension().wstring()).toLower();
    if (ext == ".npz") {
        const auto loaded = uv::core::load_flatfield_npz(path);
        load_asset_object(loaded, QString::fromStdWString(path.wstring()));
        return;
    }
    if (ext == ".bin") {
        auto blob = read_binary_file(path);
        const auto info = uv::core::parse_region_table(blob);
        asset_.reset();
        asset_summary_.reset();
        missing_donor_.reset();
        bin_bytes_ = std::move(blob);
        bin_info_ = info;
        source_label_ = QString::fromStdWString(path.wstring());
        reset_receipt();

        file_label_->setText(source_label_);
        file_label_->setToolTip(source_label_);
        const int idx = domain_combo_->findData(QString::fromStdString(info.board_y_domain));
        if (idx >= 0) domain_combo_->setCurrentIndex(idx);
        target_serial_edit_->setText(QString::fromStdString(info.serial));

        set_label_role(summary_label_, "statusSuccess");
        summary_label_->setText(
            QStringLiteral("UVCRGN1 区域表 (.bin) · %1×%2 · 条目 %3（仿射 %4 / 插值 %5） · Y 域 %6 · 绑定序列号 %7 · CRC32 0x%8")
                .arg(info.width)
                .arg(info.height)
                .arg(info.entry_count)
                .arg(info.affine_count)
                .arg(info.interpolate_count)
                .arg(QString::fromStdString(info.board_y_domain))
                .arg(QString::fromStdString(info.serial))
                .arg(QString::number(info.crc32, 16).rightJustified(8, QLatin1Char('0'))));
        append_log(QStringLiteral("已加载并校验 .bin 文件：%1（序列号 %2，%3 条）")
                       .arg(source_label_)
                       .arg(QString::fromStdString(info.serial))
                       .arg(info.entry_count));
        update_controls();
        return;
    }
    throw std::invalid_argument("不支持的文件格式（仅支持 .npz 和 .bin）。");
}

void CalibrationDeployWidget::on_browse_file() {
    if (task_) return;
    const QString start = std::filesystem::exists(output_root_)
        ? QString::fromStdWString(output_root_.wstring())
        : QDir::currentPath();
    const QString name = QFileDialog::getOpenFileName(
        this, QStringLiteral("选择校正包 (.npz) 或区域表 (.bin)"), start,
        QStringLiteral("校正文件 (*.npz *.bin);;NPZ 校正包 (*.npz);;区域表 (*.bin)"));
    if (name.isEmpty()) return;
    try {
        load_file(std::filesystem::path(name.toStdWString()));
    } catch (const std::exception& ex) {
        QMessageBox::warning(this, QStringLiteral("文件无效"), QString::fromUtf8(ex.what()));
        append_log(QStringLiteral("打开文件失败：") + QString::fromUtf8(ex.what()));
    }
}

void CalibrationDeployWidget::on_save_npz_copy() {
    if (task_ || !asset_.has_value()) return;
    std::error_code ec;
    std::filesystem::create_directories(output_root_, ec);
    const QString def_path = QString::fromStdWString((output_root_ / "flatfield.npz").wstring());
    const QString name = QFileDialog::getSaveFileName(
        this, QStringLiteral("另存为校正包 NPZ"), def_path, QStringLiteral("校正包 (*.npz)"));
    if (name.isEmpty()) return;
    std::filesystem::path p(name.toStdWString());
    if (p.extension() != ".npz" && p.extension() != ".NPZ") p.replace_extension(".npz");
    try {
        uv::core::save_flatfield_npz(p, *asset_);
        append_log(QStringLiteral("已另存为 NPZ：") + QString::fromStdWString(p.wstring()));
    } catch (const std::exception& ex) {
        QMessageBox::warning(this, QStringLiteral("保存 NPZ 失败"), QString::fromUtf8(ex.what()));
        append_log(QStringLiteral("保存 NPZ 失败：") + QString::fromUtf8(ex.what()));
    }
}

void CalibrationDeployWidget::on_preview_npz() {
    if (asset_.has_value()) {
        FlatfieldReplayDialog dlg(this, asset_, std::nullopt, output_root_);
        dlg.exec();
        return;
    }
    if (!bin_bytes_.empty() && bin_info_.has_value()) {
        try {
            const auto decoded = uv::core::decode_region_table_to_asset(bin_bytes_);
            FlatfieldReplayDialog dlg(this, decoded, std::nullopt, output_root_);
            dlg.exec();
        } catch (const std::exception& ex) {
            QMessageBox::warning(this, QStringLiteral("预览 .bin 失败"), QString::fromUtf8(ex.what()));
            append_log(QStringLiteral("预览 .bin 失败：") + QString::fromUtf8(ex.what()));
        }
    }
}

void CalibrationDeployWidget::on_refresh_devices() {
    if (task_) return;
    devices_loaded_once_ = true;
    device_combo_->clear();
    online_devices_.clear();
    start_task(
        TaskKind::Devices,
        [this]() { task_devices_result_ = adb_.devices(); },
        QStringLiteral("正在扫描在线 ADB 设备……"));
}

void CalibrationDeployWidget::on_device_changed() {
    const auto dev = selected_device();
    if (dev.has_value() && !bin_info_.has_value()) {
        target_serial_edit_->setText(QString::fromStdString(dev->serial));
    }
    update_controls();
}

std::optional<uv::calibration::AdbDevice> CalibrationDeployWidget::selected_device() const {
    const int idx = device_combo_->currentIndex();
    if (idx < 0 || idx >= static_cast<int>(online_devices_.size())) return std::nullopt;
    return online_devices_[static_cast<size_t>(idx)];
}

void CalibrationDeployWidget::on_upload_to_device() {
    if (task_) return;
    const auto dev = selected_device();
    if (!dev.has_value()) return;
    reset_receipt();

    if (asset_.has_value()) {
        const auto asset_copy = *asset_;
        const std::string domain = domain_combo_->currentData().toString().toStdString();
        published_device_ = *dev;
        start_task(
            TaskKind::Deploy,
            [this, asset_copy, dev = *dev, domain]() {
                task_receipt_result_ = adb_.deploy_npz(asset_copy, dev, domain);
            },
            QStringLiteral("正在转换并上传校正表到设备 %1（备份旧表 + SHA-256 回读校验）……")
                .arg(QString::fromStdString(dev->serial)));
    } else if (!bin_bytes_.empty()) {
        const auto blob_copy = bin_bytes_;
        published_device_ = *dev;
        start_task(
            TaskKind::Deploy,
            [this, blob_copy, dev = *dev]() {
                task_receipt_result_ = adb_.deploy_region_binary(blob_copy, dev);
            },
            QStringLiteral("正在校验并上传 .bin 到设备 %1（备份旧表 + SHA-256 回读校验）……")
                .arg(QString::fromStdString(dev->serial)));
    }
}

void CalibrationDeployWidget::on_delete_device_bin() {
    if (task_) return;
    const auto dev = selected_device();
    if (!dev.has_value()) return;

    const auto reply = QMessageBox::question(
        this,
        QStringLiteral("确认删除设备端 .bin 文件"),
        QStringLiteral("确定要删除设备 %1 上的已有区域表吗？\n\n目标路径：%2\n\n"
                       "删除前会自动创建 .bak 备份；删除后需重载相机服务或重启设备才会生效。")
            .arg(QString::fromStdString(dev->serial))
            .arg(QString::fromLatin1(uv::calibration::kBoardRegionTarget)),
        QMessageBox::Yes | QMessageBox::No,
        QMessageBox::No);
    if (reply != QMessageBox::Yes) return;

    reset_receipt();
    published_device_ = *dev;
    start_task(
        TaskKind::DeleteBin,
        [this, dev = *dev]() { task_receipt_result_ = adb_.remove_region_binary(dev); },
        QStringLiteral("正在删除设备 %1 上的已有 .bin 文件（备份旧表并校验移除）……")
            .arg(QString::fromStdString(dev->serial)));
}

void CalibrationDeployWidget::on_reload_camera_service() {
    if (task_ || reload_stage_ != ReloadStage::Ready || !receipt_.has_value() || !published_device_.has_value()) {
        return;
    }
    preview_paused_for_reload_ = false;
    if (pause_preview_hook_) {
        preview_paused_for_reload_ = pause_preview_hook_();
    }
    reload_stage_ = ReloadStage::Restarting;
    const auto dev = *published_device_;
    const auto rec = *receipt_;
    const QString status_msg = rec.removed
        ? QStringLiteral("正在重启设备 %1 的视频应用以使删除生效（恢复未校正画面）……")
              .arg(QString::fromStdString(dev.serial))
        : QStringLiteral("正在重启设备 %1 的视频应用以加载新校正表……")
              .arg(QString::fromStdString(dev.serial));
    start_task(
        TaskKind::Reload,
        [this, dev, rec]() { adb_.reload_camera(dev, rec); },
        status_msg);
}

void CalibrationDeployWidget::on_pull_device_bin() {
    if (task_) return;
    const auto dev = selected_device();
    if (!dev.has_value()) return;
    std::error_code ec;
    std::filesystem::create_directories(output_root_, ec);
    const QString def_path = QString::fromStdWString((output_root_ / "regions_1920x1080.bin").wstring());
    const QString name = QFileDialog::getSaveFileName(
        this, QStringLiteral("保存从设备导出的区域表 (.bin)"), def_path, QStringLiteral("区域表 (*.bin)"));
    if (name.isEmpty()) return;
    std::filesystem::path p(name.toStdWString());
    if (p.extension() != ".bin" && p.extension() != ".BIN") p.replace_extension(".bin");

    task_pull_dest_ = p;
    task_pulled_bytes_.clear();
    start_task(
        TaskKind::PullBin,
        [this, dev = *dev, dest = p]() {
            auto bytes = adb_.pull_region_binary(dev);
            uv::calibration::atomic_write_bytes(dest, bytes, /*sync=*/true, /*overwrite=*/true);
            task_pulled_bytes_ = std::move(bytes);
        },
        QStringLiteral("正在从设备 %1 导出已有 .bin 文件……").arg(QString::fromStdString(dev->serial)));
}

void CalibrationDeployWidget::on_export_bin() {
    if (task_ || !asset_.has_value()) return;
    const QString serial = target_serial_edit_->text().trimmed();
    if (serial.isEmpty()) {
        QMessageBox::warning(this, QStringLiteral("缺少目标序列号"),
                             QStringLiteral("请先连接并选择 ADB 设备，或在「目标序列号」输入框填写目标设备的序列号。"));
        return;
    }
    std::error_code ec;
    std::filesystem::create_directories(output_root_, ec);
    const QString def_path = QString::fromStdWString((output_root_ / "regions_1920x1080.bin").wstring());
    const QString name = QFileDialog::getSaveFileName(
        this, QStringLiteral("保存板端区域表 (.bin)"), def_path, QStringLiteral("区域表 (*.bin)"));
    if (name.isEmpty()) return;
    std::filesystem::path p(name.toStdWString());
    if (p.extension() != ".bin" && p.extension() != ".BIN") p.replace_extension(".bin");

    const std::string domain = domain_combo_->currentData().toString().toStdString();
    try {
        const auto blob = uv::core::compile_region_table(
            *asset_, serial.toStdString(), domain, /*native_geometry_confirmed=*/true, /*strict_source=*/false);
        const auto info = uv::core::parse_region_table(blob);
        uv::calibration::atomic_write_bytes(p, blob, /*sync=*/true, /*overwrite=*/true);
        const std::string digest = uv::calibration::sha256_hex(blob);
        append_log(QStringLiteral("已转换并保存 .bin：%1\n  条目 %2（仿射 %3 / 插值 %4） · Y 域 %5 · 绑定序列号 %6 · SHA-256 %7…")
                       .arg(QString::fromStdWString(p.wstring()))
                       .arg(info.entry_count)
                       .arg(info.affine_count)
                       .arg(info.interpolate_count)
                       .arg(QString::fromStdString(info.board_y_domain))
                       .arg(QString::fromStdString(info.serial))
                       .arg(QString::fromStdString(digest.substr(0, 16))));
    } catch (const std::exception& ex) {
        QMessageBox::warning(this, QStringLiteral("转换 .bin 失败"), QString::fromUtf8(ex.what()));
        append_log(QStringLiteral("转换 .bin 失败：") + QString::fromUtf8(ex.what()));
    }
}

void CalibrationDeployWidget::on_copy_recovery_command() {
    if (!receipt_.has_value()) return;
    if (auto* cb = QApplication::clipboard()) {
        cb->setText(QString::fromUtf8(receipt_->recovery_command().c_str()));
    }
    copy_recovery_button_->setText(QStringLiteral("已复制 ✓"));
    QTimer::singleShot(2000, this, [this]() {
        copy_recovery_button_->setText(QStringLiteral("复制回滚命令"));
    });
}

void CalibrationDeployWidget::set_log_expanded(bool expanded) {
    log_expanded_ = expanded;
    log_output_->setVisible(expanded);
    clear_log_button_->setVisible(expanded);
    toggle_log_button_->setText(expanded ? QStringLiteral("收起日志") : QStringLiteral("展开日志"));
    bottom_spacer_->setVisible(!expanded);
    root_layout_->setStretchFactor(log_card_, expanded ? 1 : 0);
}

void CalibrationDeployWidget::on_toggle_log_expanded() {
    set_log_expanded(!log_expanded_);
}

void CalibrationDeployWidget::on_clear_log() {
    log_output_->clear();
    latest_log_label_->setText(QStringLiteral("已清空日志"));
}

void CalibrationDeployWidget::reset_receipt() {
    receipt_.reset();
    published_device_.reset();
    reload_stage_ = ReloadStage::None;
    receipt_card_->setVisible(false);
    verify_preview_button_->hide();
}

void CalibrationDeployWidget::append_log(const QString& message) {
    log_output_->appendPlainText(message);
    for (const QString& line : message.split('\n')) {
        if (!line.trimmed().isEmpty()) {
            latest_log_label_->setText(line.trimmed());
            break;
        }
    }
}

void CalibrationDeployWidget::start_task(TaskKind kind, std::function<void()> action, const QString& status_msg) {
    task_kind_ = kind;
    task_error_.clear();
    task_devices_result_.clear();
    task_receipt_result_.reset();
    task_pulled_bytes_.clear();
    append_log(status_msg);
    deploy_progress_->setFormat(status_msg);

    task_ = QThread::create([this, action = std::move(action)]() {
        try {
            action();
        } catch (const std::exception& ex) {
            task_error_ = QString::fromUtf8(ex.what());
        }
    });
    connect(task_, &QThread::finished, this, &CalibrationDeployWidget::on_task_finished);
    emit busy_changed(true);
    update_controls();
    task_->start();
}

void CalibrationDeployWidget::on_task_finished() {
    const TaskKind kind = task_kind_;
    task_kind_ = TaskKind::None;
    if (task_) {
        task_->deleteLater();
        task_ = nullptr;
    }

    if (kind == TaskKind::Devices) {
        if (!task_error_.isEmpty()) {
            append_log(QStringLiteral("扫描设备失败：") + task_error_);
            set_log_expanded(true);
        } else {
            online_devices_ = std::move(task_devices_result_);
            device_combo_->blockSignals(true);
            device_combo_->clear();
            for (const auto& d : online_devices_) {
                const QString label = d.details.empty()
                    ? QString::fromStdString(d.serial)
                    : QStringLiteral("%1  (%2)")
                          .arg(QString::fromStdString(d.serial))
                          .arg(QString::fromStdString(d.details));
                device_combo_->addItem(label);
            }
            device_combo_->blockSignals(false);
            if (!online_devices_.empty()) {
                device_combo_->setCurrentIndex(0);
                on_device_changed();
                append_log(QStringLiteral("发现 %1 台在线设备，已自动选中 %2。")
                               .arg(online_devices_.size())
                               .arg(QString::fromStdString(online_devices_[0].serial)));
            } else {
                append_log(QStringLiteral("未发现已授权的在线 ADB 设备，请检查 USB 连接或驱动；仍可手动填写序列号离线导出 .bin。"));
            }
        }
    } else if (kind == TaskKind::Deploy) {
        if (!task_error_.isEmpty()) {
            published_device_.reset();
            append_log(QStringLiteral("上传失败：\n") + task_error_);
            set_log_expanded(true);
            QMessageBox::warning(this, QStringLiteral("上传失败"), task_error_);
        } else if (task_receipt_result_.has_value()) {
            receipt_ = *task_receipt_result_;
            const QString backup_text = receipt_->backup.has_value()
                ? QString::fromStdString(*receipt_->backup)
                : QStringLiteral("无旧表");
            receipt_summary_label_->setText(
                QStringLiteral("✓ 上传并 SHA-256 回读校验通过 · 设备 %1 · SHA-256 %2… · 备份：%3")
                    .arg(QString::fromStdString(receipt_->serial))
                    .arg(QString::fromStdString(receipt_->sha256.substr(0, 16)))
                    .arg(backup_text));
            receipt_card_->setVisible(true);
            append_log(QStringLiteral("上传并回读校验成功！\n  设备：%1\n  目标：%2\n  SHA-256：%3\n%4")
                           .arg(QString::fromStdString(receipt_->serial))
                           .arg(QString::fromStdString(receipt_->target))
                           .arg(QString::fromStdString(receipt_->sha256))
                           .arg(QString::fromUtf8(receipt_->recovery_command().c_str())));

            if (published_device_.has_value()) {
                reload_stage_ = ReloadStage::Checking;
                const auto dev = *published_device_;
                const auto rec = *receipt_;
                start_task(
                    TaskKind::CheckReload,
                    [this, dev, rec]() { adb_.check_reload(dev, rec); },
                    QStringLiteral("正在只读核对设备是否支持在线重载视频服务……"));
                return;
            }
        }
    } else if (kind == TaskKind::DeleteBin) {
        if (!task_error_.isEmpty()) {
            published_device_.reset();
            append_log(QStringLiteral("删除失败：\n") + task_error_);
            set_log_expanded(true);
            QMessageBox::warning(this, QStringLiteral("删除失败"), task_error_);
        } else if (task_receipt_result_.has_value()) {
            if (!task_receipt_result_->backup.has_value()) {
                const QString dev_serial = published_device_.has_value()
                    ? QString::fromStdString(published_device_->serial)
                    : QString::fromStdString(task_receipt_result_->serial);
                published_device_.reset();
                const QString msg = QStringLiteral("设备 %1 上当前不存在 %2，无需删除。")
                                        .arg(dev_serial)
                                        .arg(QString::fromLatin1(uv::calibration::kBoardRegionTarget));
                append_log(msg);
                QMessageBox::information(this, QStringLiteral("无需删除"), msg);
            } else {
                receipt_ = *task_receipt_result_;
                receipt_summary_label_->setText(
                    QStringLiteral("✓ 已删除设备 %1 上的区域表 .bin · 备份：%2")
                        .arg(QString::fromStdString(receipt_->serial))
                        .arg(QString::fromStdString(*receipt_->backup)));
                receipt_card_->setVisible(true);
                append_log(QStringLiteral("已删除设备端区域表 .bin！\n  设备：%1\n  目标：%2\n%3")
                               .arg(QString::fromStdString(receipt_->serial))
                               .arg(QString::fromStdString(receipt_->target))
                               .arg(QString::fromUtf8(receipt_->recovery_command().c_str())));

                if (published_device_.has_value()) {
                    reload_stage_ = ReloadStage::Checking;
                    const auto dev = *published_device_;
                    const auto rec = *receipt_;
                    start_task(
                        TaskKind::CheckReload,
                        [this, dev, rec]() { adb_.check_reload(dev, rec); },
                        QStringLiteral("正在只读核对设备是否支持在线重载视频服务……"));
                    return;
                }
            }
        }
    } else if (kind == TaskKind::PullBin) {
        if (!task_error_.isEmpty()) {
            append_log(QStringLiteral("从设备导出 .bin 失败：\n") + task_error_);
            set_log_expanded(true);
            QMessageBox::warning(this, QStringLiteral("导出失败"), task_error_);
        } else {
            const std::string digest = uv::calibration::sha256_hex(task_pulled_bytes_);
            const QString dest_str = QString::fromStdWString(task_pull_dest_.wstring());
            try {
                const auto info = uv::core::parse_region_table(task_pulled_bytes_);
                append_log(QStringLiteral("已从设备导出 .bin：%1\n  条目 %2（仿射 %3 / 插值 %4） · Y 域 %5 · 绑定序列号 %6 · SHA-256 %7…")
                               .arg(dest_str)
                               .arg(info.entry_count)
                               .arg(info.affine_count)
                               .arg(info.interpolate_count)
                               .arg(QString::fromStdString(info.board_y_domain))
                               .arg(QString::fromStdString(info.serial))
                               .arg(QString::fromStdString(digest.substr(0, 16))));
            } catch (const std::exception& ex) {
                append_log(QStringLiteral("已从设备导出 .bin：%1（%2 字节，SHA-256 %3…；头部校验提示：%4）")
                               .arg(dest_str)
                               .arg(task_pulled_bytes_.size())
                               .arg(QString::fromStdString(digest.substr(0, 16)))
                               .arg(QString::fromUtf8(ex.what())));
            }
        }
        task_pulled_bytes_.clear();
    } else if (kind == TaskKind::CheckReload) {
        if (!task_error_.isEmpty()) {
            reload_stage_ = ReloadStage::Unavailable;
            const QString effect = (receipt_.has_value() && receipt_->removed)
                ? QStringLiteral("使删除生效")
                : QStringLiteral("使新表生效");
            append_log(QStringLiteral("设备不支持一键重载或条件未满足：") + task_error_ +
                       QStringLiteral("（可手动断电重连%1）").arg(effect));
        } else {
            reload_stage_ = ReloadStage::Ready;
            append_log(QStringLiteral("设备支持在线重载视频服务，可点击「重载相机服务」立即生效（会短暂中断视频流）。"));
        }
    } else if (kind == TaskKind::Reload) {
        reload_stage_ = ReloadStage::Done;
        if (!task_error_.isEmpty()) {
            append_log(QStringLiteral("重载未确认：") + task_error_ +
                       QStringLiteral("（未回滚文件，请核实后手动重连预览）"));
            set_log_expanded(true);
        } else {
            append_log(QStringLiteral("视频服务已重新启动。"));
            if (preview_paused_for_reload_ && resume_preview_hook_) {
                resume_preview_hook_();
            }
        }
        preview_paused_for_reload_ = false;
    }

    emit busy_changed(task_ != nullptr);
    update_controls();
}

void CalibrationDeployWidget::update_controls() {
    const bool idle = (task_ == nullptr);
    const bool is_npz = asset_.has_value();
    const bool is_bin = !bin_bytes_.empty() && bin_info_.has_value();
    const bool board_ok = asset_summary_.has_value() && asset_summary_->board_compatible && !missing_donor_.has_value();
    const auto dev = selected_device();
    const bool has_device = dev.has_value();

    deploy_progress_->setVisible(!idle);
    open_file_button_->setEnabled(idle);
    save_npz_copy_button_->setEnabled(idle && is_npz);
    preview_npz_button_->setEnabled(idle && (is_npz || is_bin));
    refresh_button_->setEnabled(idle);
    device_combo_->setEnabled(idle && device_combo_->count() > 0);
    domain_combo_->setEnabled(idle && is_npz);
    target_serial_edit_->setEnabled(idle && !is_bin);
    target_serial_edit_->setReadOnly(is_bin);

    pull_device_bin_button_->setEnabled(idle && has_device);
    export_bin_button_->setEnabled(idle && is_npz && board_ok && !target_serial_edit_->text().trimmed().isEmpty());

    const bool can_upload_npz = is_npz && board_ok && has_device;
    const bool can_upload_bin = is_bin && has_device && bin_info_->serial == dev->serial;
    const bool can_upload = can_upload_npz || can_upload_bin;
    upload_button_->setEnabled(idle && can_upload);
    upload_button_->setText(is_bin ? QStringLiteral("上传 .bin 到设备") : QStringLiteral("转换并上传到设备"));
    delete_bin_button_->setEnabled(idle && has_device);

    // Blocker banner
    QString msg;
    const char* role = "warningBanner";
    if (is_npz && !board_ok) {
        if (missing_donor_.has_value()) {
            msg = QStringLiteral("不可转板端：插值像素 (%1, %2) 周围 16 像素内缺少可用背景样本，请在「多数据集分析与复核」中调整。")
                      .arg(missing_donor_->first)
                      .arg(missing_donor_->second);
        } else if (asset_summary_.has_value() && asset_summary_->board_blocker.has_value()) {
            msg = QStringLiteral("不可转板端：") + QString::fromUtf8(asset_summary_->board_blocker->c_str());
        }
        role = "errorBanner";
    } else if (is_bin && has_device && bin_info_->serial != dev->serial) {
        msg = QStringLiteral("无法上传：当前 .bin 绑定序列号为 %1，与所选设备 %2 不一致。")
                  .arg(QString::fromStdString(bin_info_->serial))
                  .arg(QString::fromStdString(dev->serial));
        role = "errorBanner";
    } else if ((is_npz || is_bin) && !has_device && devices_loaded_once_ && idle) {
        msg = QStringLiteral("未检测到在线 ADB 设备：请检查 USB 线或驱动后点击「刷新设备」；仍可填写序列号离线导出 .bin。");
    }
    if (!msg.isEmpty()) {
        set_label_role(blocker_banner_, role);
        blocker_banner_->setText(msg);
        blocker_banner_->setVisible(true);
    } else {
        blocker_banner_->setVisible(false);
    }

    // Pipeline cards
    const bool receipt_removed = receipt_.has_value() && receipt_->removed;
    if (receipt_.has_value()) {
        set_widget_property(step_upload_card_, "stepState", "done");
        upload_hint_label_->setText(receipt_removed
            ? QStringLiteral("已删除设备 %1 上的区域表 .bin，请重载相机服务使变更生效。")
                  .arg(QString::fromStdString(receipt_->serial))
            : QStringLiteral("已上传至设备 %1 并通过 SHA-256 校验。")
                  .arg(QString::fromStdString(receipt_->serial)));
    } else if (can_upload) {
        set_widget_property(step_upload_card_, "stepState", "ready");
        upload_hint_label_->setText(is_npz
            ? QStringLiteral("点击后将自动转换为 .bin 并推送，自动备份旧表与回读校验。")
            : QStringLiteral("点击后将校验序列号并推送 .bin，自动备份旧表与回读校验。"));
    } else if (has_device) {
        set_widget_property(step_upload_card_, "stepState", "");
        upload_hint_label_->setText(
            QStringLiteral("加载兼容校正文件后可上传；也可直接删除或导出设备当前 .bin。"));
    } else {
        set_widget_property(step_upload_card_, "stepState", "");
        upload_hint_label_->setText((is_npz || is_bin)
            ? QStringLiteral("需先加载兼容校正文件并选中在线 ADB 设备。")
            : QStringLiteral("自动转换 NPZ、备份旧表、推送并做 SHA-256 回读校验。"));
    }

    verify_preview_button_->setVisible(reload_stage_ == ReloadStage::Done);
    switch (reload_stage_) {
        case ReloadStage::Checking:
            set_widget_property(step_reload_card_, "stepState", "");
            reload_hint_label_->setText(QStringLiteral("正在核对设备是否支持在线重载视频服务…"));
            break;
        case ReloadStage::Ready:
            set_widget_property(step_reload_card_, "stepState", "ready");
            reload_hint_label_->setText(QStringLiteral("设备已就绪，点击「重载相机服务」立即生效（会短暂中断视频流）。"));
            break;
        case ReloadStage::Restarting:
            set_widget_property(step_reload_card_, "stepState", "ready");
            reload_hint_label_->setText(QStringLiteral("正在重启设备视频服务，请稍候…"));
            break;
        case ReloadStage::Done:
            set_widget_property(step_reload_card_, "stepState", "done");
            reload_hint_label_->setText(receipt_removed
                ? QStringLiteral("视频服务已重启，可点击「返回实时画面核验」查看未校正画面。")
                : QStringLiteral("视频服务已重启，可点击「返回实时画面核验」查看校正效果。"));
            break;
        case ReloadStage::Unavailable:
            set_widget_property(step_reload_card_, "stepState", "");
            reload_hint_label_->setText(receipt_removed
                ? QStringLiteral("当前固件不支持在线重载，请手动断电重连使删除生效。")
                : QStringLiteral("当前固件不支持在线重载，请手动断电重连使新表生效。"));
            break;
        case ReloadStage::None:
            set_widget_property(step_reload_card_, "stepState", "");
            reload_hint_label_->setText(QStringLiteral("上传或删除完成后可在此一键重启视频服务使变更生效。"));
            break;
    }
    reload_button_->setEnabled(idle && reload_stage_ == ReloadStage::Ready);

    emit state_changed();
}

std::pair<QString, bool> CalibrationDeployWidget::status_badge_text() const {
    if (task_) return {QStringLiteral("执行中…"), false};
    if (reload_stage_ == ReloadStage::Done) return {QStringLiteral("已生效"), true};
    if (receipt_.has_value()) {
        return {receipt_->removed ? QStringLiteral("已删除待重载") : QStringLiteral("已上传待重载"), true};
    }
    if (asset_.has_value()) return {QStringLiteral("NPZ 就绪"), false};
    if (!bin_bytes_.empty() && bin_info_.has_value()) return {QStringLiteral("BIN 就绪"), false};
    return {QStringLiteral("待加载"), false};
}

}  // namespace uv::ui
