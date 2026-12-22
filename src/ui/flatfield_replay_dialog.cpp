#include "ui/flatfield_replay_dialog.h"

#include "calibration/frame_capture.h"
#include "core/npz_io.h"
#include "media/ffmpeg_decoder.h"
#include "ui/rhi_defect_canvas.h"
#include "ui/theme.h"

#include <QCheckBox>
#include <QDir>
#include <QFileDialog>
#include <QHBoxLayout>
#include <QLabel>
#include <QPushButton>
#include <QSlider>
#include <QVBoxLayout>

#include <algorithm>
#include <cstdio>
#include <fstream>
#include <limits>

namespace uv::ui {

namespace {

bool is_video_file(const std::filesystem::path& path) {
    const QString ext = QString::fromStdWString(path.extension().wstring()).toLower();
    return ext == ".mp4" || ext == ".mkv" || ext == ".avi" || ext == ".mov";
}

}  // namespace

FlatfieldReplayDialog::FlatfieldReplayDialog(
    QWidget* parent,
    const std::optional<uv::core::FlatfieldAssetData>& asset,
    const std::optional<uv::calibration::ImageRgb8>& initial_rgb,
    const std::filesystem::path& default_dir)
    : QDialog(parent), last_media_dir_(default_dir) {
    setWindowTitle(QStringLiteral("PC 区域校正包预览与批处理（不改原图，不部署）"));
    resize(900, 620);

    auto* root = new QVBoxLayout(this);
    root->setContentsMargins(10, 10, 10, 10);
    root->setSpacing(8);

    auto* top_row = new QHBoxLayout();
    top_row->setSpacing(6);
    open_btn_ = new QPushButton(QStringLiteral("打开外部 .npz / .bin…"), this);
    connect(open_btn_, &QPushButton::clicked, this, &FlatfieldReplayDialog::on_open_asset);
    asset_label_ = new QLabel(QStringLiteral("尚未选择区域校正包"), this);
    set_label_role(asset_label_, "pathBadge");
    top_row->addWidget(open_btn_);
    top_row->addWidget(asset_label_, 1);
    root->addLayout(top_row);

    canvas_ = new RhiDefectCanvas(this);
    root->addWidget(canvas_, 1);

    video_bar_ = new QWidget(this);
    auto* video_row = new QHBoxLayout(video_bar_);
    video_row->setContentsMargins(0, 0, 0, 0);
    video_row->setSpacing(6);
    prev_frame_btn_ = new QPushButton(QStringLiteral("◀ 上一帧"), video_bar_);
    set_button_role(prev_frame_btn_, "subtle");
    connect(prev_frame_btn_, &QPushButton::clicked, this, &FlatfieldReplayDialog::on_prev_video_frame);

    frame_slider_ = new QSlider(Qt::Horizontal, video_bar_);
    frame_slider_->setRange(1, 1);
    frame_slider_->setValue(1);
    connect(frame_slider_, &QSlider::valueChanged, this, &FlatfieldReplayDialog::on_video_slider_changed);
    connect(frame_slider_, &QSlider::sliderReleased, this, &FlatfieldReplayDialog::on_video_slider_released);

    frame_info_label_ = new QLabel(QStringLiteral("第 1 / 1 帧"), video_bar_);
    set_label_role(frame_info_label_, "muted");
    frame_info_label_->setAlignment(Qt::AlignCenter);
    frame_info_label_->setMinimumWidth(96);

    next_frame_btn_ = new QPushButton(QStringLiteral("下一帧 ▶"), video_bar_);
    set_button_role(next_frame_btn_, "subtle");
    connect(next_frame_btn_, &QPushButton::clicked, this, &FlatfieldReplayDialog::on_next_video_frame);

    video_row->addWidget(prev_frame_btn_);
    video_row->addWidget(frame_slider_, 1);
    video_row->addWidget(frame_info_label_);
    video_row->addWidget(next_frame_btn_);
    video_bar_->setVisible(false);
    root->addWidget(video_bar_);

    status_label_ = new QLabel(
        QStringLiteral("仅在选中的异常区域补偿亮度或插值；滚轮缩放，拖拽平移，取消勾选「显示校正后」可对照原图。"),
        this);
    status_label_->setWordWrap(true);
    set_label_role(status_label_, "muted");
    root->addWidget(status_label_);

    auto* actions = new QHBoxLayout();
    actions->setSpacing(6);
    preview_btn_ = new QPushButton(QStringLiteral("打开图像 / 视频预览…"), this);
    connect(preview_btn_, &QPushButton::clicked, this, &FlatfieldReplayDialog::on_preview_image);

    toggle_check_ = new QCheckBox(QStringLiteral("显示校正后（取消勾选对照原图）"), this);
    toggle_check_->setChecked(true);
    connect(toggle_check_, &QCheckBox::toggled, this, &FlatfieldReplayDialog::on_toggle_corrected);

    auto_contrast_check_ = new QCheckBox(QStringLiteral("显示增强"), this);
    auto_contrast_check_->setChecked(false);
    auto_contrast_check_->setToolTip(QStringLiteral("仅对预览画面按原图 p0.5~p99.5 做对比度拉伸，方便对照暗画面前后效果，不影响导出"));
    connect(auto_contrast_check_, &QCheckBox::toggled, this, [this](bool checked) {
        user_toggled_contrast_ = true;
        if (canvas_) canvas_->set_auto_contrast(checked);
    });

    batch_btn_ = new QPushButton(QStringLiteral("批量输出到新目录…"), this);
    connect(batch_btn_, &QPushButton::clicked, this, &FlatfieldReplayDialog::on_batch_export);

    close_btn_ = new QPushButton(QStringLiteral("关闭 / 取消任务"), this);
    connect(close_btn_, &QPushButton::clicked, this, &FlatfieldReplayDialog::reject);

    actions->addWidget(preview_btn_);
    actions->addWidget(toggle_check_);
    actions->addSpacing(14);
    actions->addWidget(auto_contrast_check_);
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
    clear_video_state();
    canvas_->clear_view();

    if (initial_rgb.has_value() && !initial_rgb->empty() &&
        initial_rgb->width == asset.width && initial_rgb->height == asset.height) {
        original_rgb_ = *initial_rgb;
        corrected_rgb_ = uv::calibration::apply_asset_rgb(original_rgb_, *asset_, asset_->domain);
        has_frames_ = true;
        canvas_->update_auto_contrast_reference(original_rgb_);
        sync_auto_contrast_for_new_frame();
        render_current();
        canvas_->fit_image();
        status_label_->setText(QStringLiteral("已加载参考画面效果预览 · 滚轮缩放；取消勾选「显示校正后」可对照原图。"));
    }
    update_controls();
}

void FlatfieldReplayDialog::on_open_asset() {
    const QString start_dir = (!last_media_dir_.empty() && std::filesystem::exists(last_media_dir_))
        ? QString::fromStdWString(last_media_dir_.wstring())
        : QString();
    const QString path = QFileDialog::getOpenFileName(
        this, QStringLiteral("选择校正包 (.npz) 或区域表 (.bin)"), start_dir,
        QStringLiteral("校正文件 (*.npz *.bin);;区域校正包 (*.npz);;板端区域表 (*.bin)"));
    if (path.isEmpty()) return;
    try {
        const std::filesystem::path p(path.toStdWString());
        const QString ext = QString::fromStdWString(p.extension().wstring()).toLower();
        uv::core::FlatfieldAssetData loaded;
        if (ext == ".bin") {
            if (std::filesystem::is_symlink(p) || !std::filesystem::is_regular_file(p)) {
                throw std::invalid_argument("请选择有效的本地 .bin 文件。");
            }
            std::ifstream ifs(p, std::ios::binary | std::ios::ate);
            if (!ifs) {
                throw std::runtime_error("无法读取文件：" + p.string());
            }
            const std::streamsize sz = ifs.tellg();
            std::vector<uint8_t> blob(static_cast<size_t>(std::max<std::streamsize>(0, sz)));
            ifs.seekg(0, std::ios::beg);
            if (sz > 0) {
                ifs.read(reinterpret_cast<char*>(blob.data()), sz);
            }
            loaded = uv::core::decode_region_table_to_asset(blob);
        } else {
            loaded = uv::core::load_flatfield_npz(p);
        }
        set_asset(loaded, std::nullopt);
    } catch (const std::exception& ex) {
        status_label_->setText(QString::fromUtf8(ex.what()));
    }
}

void FlatfieldReplayDialog::on_preview_image() {
    if (!asset_.has_value()) return;
    const QString start_dir = (!last_media_dir_.empty() && std::filesystem::exists(last_media_dir_))
        ? QString::fromStdWString(last_media_dir_.wstring())
        : QString();
    const QString path = QFileDialog::getOpenFileName(
        this, QStringLiteral("选择对比图像或视频"), start_dir,
        QStringLiteral("图像与视频 (*.bmp *.png *.jpg *.jpeg *.tif *.tiff *.mp4 *.mkv *.avi *.mov);;"
                       "视频文件 (*.mp4 *.mkv *.avi *.mov);;"
                       "图像文件 (*.bmp *.png *.jpg *.jpeg *.tif *.tiff)"));
    if (path.isEmpty()) return;
    try {
        const std::filesystem::path p(path.toStdWString());
        if (p.has_parent_path()) {
            last_media_dir_ = p.parent_path();
        }
        if (is_video_file(p)) {
            load_video_file(p);
            return;
        }
        clear_video_state();
        original_rgb_ = uv::calibration::load_image_rgb(p);
        corrected_rgb_ = uv::calibration::apply_asset_rgb(original_rgb_, *asset_, asset_->domain);
        has_frames_ = true;
        canvas_->update_auto_contrast_reference(original_rgb_);
        sync_auto_contrast_for_new_frame();
        render_current();
        canvas_->fit_image();
        status_label_->setText(path + QStringLiteral(" · 滚轮缩放；切换原图/校正图时保持视野。"));
        update_controls();
    } catch (const std::exception& ex) {
        status_label_->setText(QString::fromUtf8(ex.what()));
    }
}

void FlatfieldReplayDialog::clear_video_state() {
    video_path_.reset();
    video_total_frames_ = 0;
    video_current_frame_ = 1;
    if (frame_slider_) {
        frame_slider_->blockSignals(true);
        frame_slider_->setRange(1, 1);
        frame_slider_->setValue(1);
        frame_slider_->blockSignals(false);
    }
    if (frame_info_label_) {
        frame_info_label_->setText(QStringLiteral("第 1 / 1 帧"));
    }
    if (video_bar_) {
        video_bar_->setVisible(false);
    }
}

void FlatfieldReplayDialog::load_video_file(const std::filesystem::path& path) {
    if (!asset_.has_value()) return;
    uv::media::FfmpegDecoder dec;
    std::string err;
    if (!dec.open_file(path, /*prefer_hwaccel=*/false, &err)) {
        throw std::runtime_error(err.empty() ? "无法打开视频文件。" : err);
    }
    if (dec.width() != asset_->width || dec.height() != asset_->height) {
        const int vw = dec.width();
        const int vh = dec.height();
        dec.close();
        throw std::invalid_argument(
            QStringLiteral("视频分辨率 %1×%2 与校正包尺寸 %3×%4 不匹配。")
                .arg(vw)
                .arg(vh)
                .arg(asset_->width)
                .arg(asset_->height)
                .toUtf8()
                .toStdString());
    }
    const int64_t est = dec.estimated_total_frames();
    const int total = (est > 0)
        ? static_cast<int>(std::min<int64_t>(est, std::numeric_limits<int>::max()))
        : 1;

    uv::media::DecodedFrame decoded;
    bool eof = false;
    const bool ok = dec.read_frame(decoded, /*grayscale_only=*/false, &eof, &err);
    dec.close();
    if (!ok || decoded.data.empty() || decoded.channels != 3) {
        throw std::runtime_error(err.empty() ? "未能从视频中解码出有效帧。" : err);
    }

    uv::calibration::ImageRgb8 rgb;
    rgb.width = decoded.width;
    rgb.height = decoded.height;
    rgb.data = std::move(decoded.data);
    corrected_rgb_ = uv::calibration::apply_asset_rgb(rgb, *asset_, asset_->domain);
    original_rgb_ = std::move(rgb);
    has_frames_ = true;
    canvas_->update_auto_contrast_reference(original_rgb_);
    sync_auto_contrast_for_new_frame();

    video_path_ = path;
    video_total_frames_ = std::max(1, total);
    video_current_frame_ = 1;

    frame_slider_->blockSignals(true);
    frame_slider_->setRange(1, video_total_frames_);
    frame_slider_->setValue(1);
    frame_slider_->blockSignals(false);
    frame_info_label_->setText(QStringLiteral("第 1 / %1 帧").arg(video_total_frames_));
    video_bar_->setVisible(true);

    render_current();
    canvas_->fit_image();
    status_label_->setText(
        QStringLiteral("%1 · 第 1 / %2 帧 (%3 s) · 滚轮缩放；切换帧或原图/校正图时保持视野。")
            .arg(QString::fromStdWString(path.filename().wstring()))
            .arg(video_total_frames_)
            .arg(decoded.pts_seconds, 0, 'f', 2));
    update_controls();
}

void FlatfieldReplayDialog::load_video_frame(int frame_index_1based, bool fit_view) {
    if (!asset_.has_value() || !video_path_.has_value() || batch_thread_) return;
    const int target = std::clamp(frame_index_1based, 1, std::max(1, video_total_frames_));

    auto decoded = uv::media::FfmpegDecoder::extract_frame_rgb(*video_path_, target);
    if (!decoded.has_value() || decoded->data.empty() || decoded->channels != 3) {
        status_label_->setText(QStringLiteral("未能提取视频第 %1 帧。").arg(target));
        frame_slider_->blockSignals(true);
        frame_slider_->setValue(video_current_frame_);
        frame_slider_->blockSignals(false);
        frame_info_label_->setText(
            QStringLiteral("第 %1 / %2 帧").arg(video_current_frame_).arg(video_total_frames_));
        update_controls();
        return;
    }

    try {
        uv::calibration::ImageRgb8 rgb;
        rgb.width = decoded->width;
        rgb.height = decoded->height;
        rgb.data = std::move(decoded->data);
        auto corrected = uv::calibration::apply_asset_rgb(rgb, *asset_, asset_->domain);
        original_rgb_ = std::move(rgb);
        corrected_rgb_ = std::move(corrected);
        has_frames_ = true;
        canvas_->update_auto_contrast_reference(original_rgb_);
        video_current_frame_ = target;

        frame_slider_->blockSignals(true);
        frame_slider_->setValue(video_current_frame_);
        frame_slider_->blockSignals(false);
        frame_info_label_->setText(
            QStringLiteral("第 %1 / %2 帧").arg(video_current_frame_).arg(video_total_frames_));
        render_current();
        if (fit_view) {
            canvas_->fit_image();
        }
        status_label_->setText(
            QStringLiteral("%1 · 第 %2 / %3 帧 (%4 s) · 滚轮缩放；切换帧或原图/校正图时保持视野。")
                .arg(QString::fromStdWString(video_path_->filename().wstring()))
                .arg(video_current_frame_)
                .arg(video_total_frames_)
                .arg(decoded->pts_seconds, 0, 'f', 2));
    } catch (const std::exception& ex) {
        status_label_->setText(QString::fromUtf8(ex.what()));
    }
    update_controls();
}

void FlatfieldReplayDialog::on_prev_video_frame() {
    if (video_path_.has_value() && video_current_frame_ > 1) {
        load_video_frame(video_current_frame_ - 1, /*fit_view=*/false);
    }
}

void FlatfieldReplayDialog::on_next_video_frame() {
    if (video_path_.has_value() && video_current_frame_ < video_total_frames_) {
        load_video_frame(video_current_frame_ + 1, /*fit_view=*/false);
    }
}

void FlatfieldReplayDialog::on_video_slider_changed(int value) {
    if (!video_path_.has_value()) return;
    frame_info_label_->setText(QStringLiteral("第 %1 / %2 帧").arg(value).arg(video_total_frames_));
    if (!frame_slider_->isSliderDown() && value != video_current_frame_) {
        load_video_frame(value, /*fit_view=*/false);
    }
}

void FlatfieldReplayDialog::on_video_slider_released() {
    if (!video_path_.has_value()) return;
    const int target = frame_slider_->value();
    if (target != video_current_frame_) {
        load_video_frame(target, /*fit_view=*/false);
    }
}

void FlatfieldReplayDialog::on_toggle_corrected(bool) {
    render_current();
}

void FlatfieldReplayDialog::sync_auto_contrast_for_new_frame() {
    if (!user_toggled_contrast_ && auto_contrast_check_ && canvas_) {
        const bool enable_enhance = canvas_->is_reference_dark();
        auto_contrast_check_->blockSignals(true);
        auto_contrast_check_->setChecked(enable_enhance);
        auto_contrast_check_->blockSignals(false);
        canvas_->set_auto_contrast(enable_enhance);
    }
}

void FlatfieldReplayDialog::render_current() {
    if (!has_frames_) return;
    canvas_->set_image(toggle_check_->isChecked() ? corrected_rgb_ : original_rgb_,
                       /*reset_view=*/false,
                       /*update_stretch_ref=*/false);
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
    const bool has_video = video_path_.has_value();
    open_btn_->setEnabled(idle);
    preview_btn_->setEnabled(ready);
    batch_btn_->setEnabled(ready);
    toggle_check_->setEnabled(has_frames_ && idle);
    auto_contrast_check_->setEnabled(has_frames_ && idle);
    prev_frame_btn_->setEnabled(idle && has_video && video_current_frame_ > 1);
    next_frame_btn_->setEnabled(idle && has_video && video_current_frame_ < video_total_frames_);
    frame_slider_->setEnabled(idle && has_video && video_total_frames_ > 1);
}

}  // namespace uv::ui
