#include "ui/flatfield_replay_dialog.h"

#include "calibration/frame_capture.h"
#include "core/npz_io.h"
#include "ui/rhi_defect_canvas.h"
#include "ui/theme.h"

#include <QCheckBox>
#include <QFileDialog>
#include <QHBoxLayout>
#include <QLabel>
#include <QPushButton>
#include <QVBoxLayout>

#include <cstdio>

namespace uv::ui {

FlatfieldReplayDialog::FlatfieldReplayDialog(
    QWidget* parent,
    const std::optional<uv::core::FlatfieldAssetData>& asset,
    const std::optional<uv::calibration::ImageRgb8>& initial_rgb)
    : QDialog(parent) {
    setWindowTitle(QStringLiteral("PC 区域校正包预览与批处理（不改原图，不部署）"));
    resize(900, 620);

    auto* root = new QVBoxLayout(this);
    root->setContentsMargins(10, 10, 10, 10);
    root->setSpacing(8);

    auto* top_row = new QHBoxLayout();
    top_row->setSpacing(6);
    open_btn_ = new QPushButton(QStringLiteral("打开外部 flatfield.npz…"), this);
    connect(open_btn_, &QPushButton::clicked, this, &FlatfieldReplayDialog::on_open_asset);
    asset_label_ = new QLabel(QStringLiteral("尚未选择区域校正包"), this);
    set_label_role(asset_label_, "pathBadge");
    top_row->addWidget(open_btn_);
    top_row->addWidget(asset_label_, 1);
    root->addLayout(top_row);

    canvas_ = new RhiDefectCanvas(this);
    root->addWidget(canvas_, 1);

    status_label_ = new QLabel(
        QStringLiteral("仅在选中的异常区域补偿亮度或插值；滚轮缩放，拖拽平移，取消勾选「显示校正后」可对照原图。"),
        this);
    status_label_->setWordWrap(true);
    set_label_role(status_label_, "muted");
    root->addWidget(status_label_);

    auto* actions = new QHBoxLayout();
    actions->setSpacing(6);
    preview_btn_ = new QPushButton(QStringLiteral("打开图像预览…"), this);
    connect(preview_btn_, &QPushButton::clicked, this, &FlatfieldReplayDialog::on_preview_image);

    toggle_check_ = new QCheckBox(QStringLiteral("显示校正后（取消勾选对照原图）"), this);
    toggle_check_->setChecked(true);
    connect(toggle_check_, &QCheckBox::toggled, this, &FlatfieldReplayDialog::on_toggle_corrected);

    batch_btn_ = new QPushButton(QStringLiteral("批量输出到新目录…"), this);
    connect(batch_btn_, &QPushButton::clicked, this, &FlatfieldReplayDialog::on_batch_export);

    close_btn_ = new QPushButton(QStringLiteral("关闭 / 取消任务"), this);
    connect(close_btn_, &QPushButton::clicked, this, &FlatfieldReplayDialog::reject);

    actions->addWidget(preview_btn_);
    actions->addWidget(toggle_check_);
    actions->addStretch(1);
    actions->addWidget(batch_btn_);
    actions->addWidget(close_btn_);
    root->addLayout(actions);

    if (asset.has_value()) {
        try {
            set_asset(*asset, initial_rgb);
        } catch (const std::exception& ex) {
            status_label_->setText(QString::fromUtf8(ex.what()));
        }
    }
    update_controls();
}

FlatfieldReplayDialog::~FlatfieldReplayDialog() {
    batch_cancel_.store(true);
    if (batch_thread_) {
        batch_thread_->wait();
        delete batch_thread_;
        batch_thread_ = nullptr;
    }
}

void FlatfieldReplayDialog::set_asset(
    const uv::core::FlatfieldAssetData& asset,
    const std::optional<uv::calibration::ImageRgb8>& initial_rgb) {
    asset.validate();
    if (asset.x.empty()) {
        throw std::invalid_argument("校正包中没有任何可应用的像素规则。");
    }
    asset_ = asset;
    const QString origin = asset.source_identity.empty()
        ? QStringLiteral("任意数据集")
        : QString::fromStdString(asset.source_identity);
    asset_label_->setText(QStringLiteral("%1 · %2×%3 · %4 · %5 像素")
                              .arg(origin)
                              .arg(asset.width)
                              .arg(asset.height)
                              .arg(QString::fromStdString(asset.domain))
                              .arg(asset.x.size()));
    has_frames_ = false;
    canvas_->clear_view();

    if (initial_rgb.has_value() && !initial_rgb->empty() &&
        initial_rgb->width == asset.width && initial_rgb->height == asset.height) {
        original_rgb_ = *initial_rgb;
        corrected_rgb_ = uv::calibration::apply_asset_rgb(original_rgb_, *asset_, asset_->domain);
        has_frames_ = true;
        render_current();
        canvas_->fit_image();
        status_label_->setText(QStringLiteral("已加载参考画面效果预览 · 滚轮缩放；取消勾选「显示校正后」可对照原图。"));
    }
    update_controls();
}

void FlatfieldReplayDialog::on_open_asset() {
    const QString path = QFileDialog::getOpenFileName(
        this, QStringLiteral("选择 PC 区域校正包"), QString(), QStringLiteral("区域校正包 (*.npz)"));
    if (path.isEmpty()) return;
    try {
        const auto loaded = uv::core::load_flatfield_npz(std::filesystem::path(path.toStdWString()));
        set_asset(loaded, std::nullopt);
    } catch (const std::exception& ex) {
        status_label_->setText(QString::fromUtf8(ex.what()));
    }
}

void FlatfieldReplayDialog::on_preview_image() {
    if (!asset_.has_value()) return;
    const QString path = QFileDialog::getOpenFileName(
        this, QStringLiteral("选择对比图像"), QString(),
        QStringLiteral("图像文件 (*.bmp *.png *.jpg *.jpeg *.tif *.tiff)"));
    if (path.isEmpty()) return;
    try {
        original_rgb_ = uv::calibration::load_image_rgb(std::filesystem::path(path.toStdWString()));
        corrected_rgb_ = uv::calibration::apply_asset_rgb(original_rgb_, *asset_, asset_->domain);
        has_frames_ = true;
        render_current();
        canvas_->fit_image();
        status_label_->setText(path + QStringLiteral(" · 滚轮缩放；切换原图/校正图时保持视野。"));
        update_controls();
    } catch (const std::exception& ex) {
        status_label_->setText(QString::fromUtf8(ex.what()));
    }
}

void FlatfieldReplayDialog::on_toggle_corrected(bool) {
    render_current();
}

void FlatfieldReplayDialog::render_current() {
    if (!has_frames_) return;
    canvas_->set_image(toggle_check_->isChecked() ? corrected_rgb_ : original_rgb_, /*reset_view=*/false);
}

void FlatfieldReplayDialog::on_batch_export() {
    if (!asset_.has_value() || batch_thread_) return;
    const QStringList files = QFileDialog::getOpenFileNames(
        this, QStringLiteral("选择图像文件（可多选）"), QString(),
        QStringLiteral("图像文件 (*.bmp *.png *.jpg *.jpeg *.tif *.tiff)"));
    if (files.isEmpty()) return;

    const QString base_dir = QFileDialog::getExistingDirectory(this, QStringLiteral("选择输出父目录（将新建子目录）"));
    if (base_dir.isEmpty()) return;

    std::vector<std::filesystem::path> inputs;
    inputs.reserve(static_cast<size_t>(files.size()));
    for (const QString& f : files) {
        inputs.emplace_back(f.toStdWString());
    }

    batch_dest_ = std::filesystem::path(base_dir.toStdWString()) /
                  ("flatfield-replay-" + uv::calibration::random_hex_12());
    const auto asset_copy = *asset_;
    batch_cancel_.store(false);
    batch_exported_count_ = 0;
    batch_error_.clear();

    status_label_->setText(QStringLiteral("正在批量应用校正并导出 PNG（共 %1 张）……").arg(inputs.size()));

    batch_thread_ = QThread::create([this, inputs = std::move(inputs), asset_copy]() {
        try {
            std::filesystem::create_directories(batch_dest_);
            int count = 0;
            for (size_t i = 0; i < inputs.size(); ++i) {
                if (batch_cancel_.load()) break;
                const auto rgb = uv::calibration::load_image_rgb(inputs[i]);
                const auto corrected = uv::calibration::apply_asset_rgb(rgb, asset_copy, asset_copy.domain);
                if (batch_cancel_.load()) break;
                char prefix[16]{};
                std::snprintf(prefix, sizeof(prefix), "%06zu-", i + 1);
                const std::string stem = inputs[i].stem().string();
                uv::calibration::save_image_png(batch_dest_ / (std::string(prefix) + stem + ".png"), corrected);
                ++count;
            }
            batch_exported_count_ = count;
        } catch (const std::exception& ex) {
            batch_error_ = QString::fromUtf8(ex.what());
        }
    });
    connect(batch_thread_, &QThread::finished, this, &FlatfieldReplayDialog::on_batch_finished);
    update_controls();
    batch_thread_->start();
}

void FlatfieldReplayDialog::on_batch_finished() {
    if (batch_thread_) {
        batch_thread_->deleteLater();
        batch_thread_ = nullptr;
    }
    if (!batch_error_.isEmpty()) {
        status_label_->setText(QStringLiteral("批量导出失败：") + batch_error_);
    } else if (batch_cancel_.load()) {
        status_label_->setText(QStringLiteral("批量导出已取消，已输出 %1 张至 %2")
                                   .arg(batch_exported_count_)
                                   .arg(QString::fromStdWString(batch_dest_.wstring())));
    } else {
        status_label_->setText(QStringLiteral("已完成批量导出 %1 张无损 PNG 至：%2")
                                   .arg(batch_exported_count_)
                                   .arg(QString::fromStdWString(batch_dest_.wstring())));
    }
    update_controls();
}

void FlatfieldReplayDialog::reject() {
    if (batch_thread_) {
        batch_cancel_.store(true);
        status_label_->setText(QStringLiteral("正在取消批量任务，请稍候……"));
        return;
    }
    QDialog::reject();
}

void FlatfieldReplayDialog::update_controls() {
    const bool idle = (batch_thread_ == nullptr);
    const bool ready = asset_.has_value() && idle;
    open_btn_->setEnabled(idle);
    preview_btn_->setEnabled(ready);
    batch_btn_->setEnabled(ready);
    toggle_check_->setEnabled(has_frames_ && idle);
}

}  // namespace uv::ui
