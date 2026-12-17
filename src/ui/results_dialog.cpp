#include "ui/results_dialog.h"

#include "core/metrics.h"
#include "media/ffmpeg_decoder.h"
#include "media/recording_types.h"
#include "ui/theme.h"

#include <qcustomplot.h>

#include <QComboBox>
#include <QDesktopServices>
#include <QFileDialog>
#include <QFrame>
#include <QGridLayout>
#include <QHBoxLayout>
#include <QImage>
#include <QLabel>
#include <QMessageBox>
#include <QMouseEvent>
#include <QPainter>
#include <QPen>
#include <QPixmap>
#include <QPushButton>
#include <QUrl>
#include <QVBoxLayout>

#include <algorithm>
#include <cmath>
#include <iomanip>
#include <sstream>

namespace uv::ui {

namespace {

constexpr int kWindowOptions[] = {50, 100, 250, 500, 1000};
constexpr size_t kDecimationThreshold = 4000;

QString fmt_double(double v, int prec = 2) {
    return QString::number(v, 'f', prec);
}

QString fmt_percent(double rate) {
    return QString::number(rate * 100.0, 'f', 2) + QStringLiteral("%");
}

}  // namespace

ResultsDialog::ResultsDialog(std::vector<uv::core::FrameRecord> records,
                             std::filesystem::path output_directory,
                             std::optional<double> duration_seconds,
                             std::optional<double> source_fps,
                             QWidget* parent)
    : QDialog(parent),
      records_(std::move(records)),
      output_directory_(std::move(output_directory)),
      video_path_(uv::media::resolve_session_video_path(output_directory_)),
      duration_seconds_(duration_seconds),
      source_fps_(source_fps) {
    setWindowTitle(QStringLiteral("逐帧白色光斑统计折线图"));
    resize(1220, 780);
    setModal(true);
    apply_theme(this);
    build_ui();
    render_chart();
}

void ResultsDialog::build_ui() {
    auto* root = new QVBoxLayout(this);
    root->setContentsMargins(12, 12, 12, 12);
    root->setSpacing(8);

    const auto m = uv::core::calculate_metrics(records_, duration_seconds_, source_fps_, spike_threshold_);

    struct CardSpec {
        QString title;
        QString value;
        QString tooltip;
        bool highlight;
    };
    const std::vector<CardSpec> cards = {
        {QStringLiteral("总帧数"), QString::number(m.total_frames),
         QStringLiteral("本次统计覆盖的有效帧总数"), false},
        {QStringLiteral("有光斑帧占比"), fmt_percent(m.active_rate),
         QStringLiteral("光斑数 > 0 的帧数 (%1) / 总帧数").arg(m.active_frames), true},
        {QStringLiteral("光斑总数"), QString::number(m.total_spots),
         QStringLiteral("所有帧检测到的白色光斑总计数"), true},
        {QStringLiteral("每秒平均光斑"), fmt_double(m.spots_per_second, 2),
         QStringLiteral("按录制时长或源帧率换算的每秒光斑数"), false},
        {QStringLiteral("每分钟平均光斑"), fmt_double(m.spots_per_minute, 1),
         QStringLiteral("按 60 秒分组统计的每分钟光斑数"), false},
        {QStringLiteral("非零帧中位数"), fmt_double(m.nonzero_median, 1),
         QStringLiteral("仅在光斑数 > 0 的帧中计算的 P50 中位数"), false},
        {QStringLiteral("非零帧 P95"), fmt_double(m.nonzero_p95, 1),
         QStringLiteral("仅在光斑数 > 0 的帧中计算的 95 分位数"), false},
        {QStringLiteral("突增帧数 (≥%1)").arg(m.spike_threshold),
         QStringLiteral("%1 (%2)").arg(m.spike_frames).arg(fmt_percent(m.spike_rate)),
         QStringLiteral("单帧光斑数达到突增阈值的帧数与占比"), false},
    };

    auto* metrics_grid = new QGridLayout();
    metrics_grid->setSpacing(8);
    for (size_t i = 0; i < cards.size(); ++i) {
        auto* card = new QFrame(this);
        set_widget_property(card, "role", "metricCard");
        card->setToolTip(cards[i].tooltip);
        auto* cl = new QVBoxLayout(card);
        cl->setContentsMargins(10, 6, 10, 6);
        cl->setSpacing(2);

        auto* title_lbl = new QLabel(cards[i].title, card);
        set_label_role(title_lbl, "muted");
        auto* val_lbl = new QLabel(cards[i].value, card);
        set_label_role(val_lbl, cards[i].highlight ? "metricHighlight" : "metricValue");
        cl->addWidget(title_lbl);
        cl->addWidget(val_lbl);
        metrics_grid->addWidget(card, static_cast<int>(i / 4), static_cast<int>(i % 4));
    }
    root->addLayout(metrics_grid);

    // Chart toolbar
    auto* toolbar = new QHBoxLayout();
    toolbar->setSpacing(6);
    auto* reset_btn = new QPushButton(QStringLiteral("复位视图"), this);
    auto* export_btn = new QPushButton(QStringLiteral("导出 PNG"), this);
    auto* folder_btn = new QPushButton(QStringLiteral("打开目录"), this);
    connect(reset_btn, &QPushButton::clicked, this, &ResultsDialog::on_reset_zoom);
    connect(export_btn, &QPushButton::clicked, this, &ResultsDialog::on_export_png);
    connect(folder_btn, &QPushButton::clicked, this, &ResultsDialog::on_open_folder);

    toolbar->addWidget(reset_btn);
    toolbar->addWidget(export_btn);
    toolbar->addWidget(folder_btn);
    toolbar->addStretch(1);
    toolbar->addWidget(new QLabel(QStringLiteral("每屏显示："), this));

    window_size_combo_ = new QComboBox(this);
    for (int sz : kWindowOptions) {
        window_size_combo_->addItem(QStringLiteral("%1 帧").arg(sz), sz);
    }
    window_size_combo_->addItem(QStringLiteral("全部帧"), 0);
    window_size_combo_->setCurrentIndex(2);  // 250 frames default
    window_size_combo_->setMinimumWidth(104);
    connect(window_size_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &ResultsDialog::on_window_size_changed);
    toolbar->addWidget(window_size_combo_);
    root->addLayout(toolbar);

    // QCustomPlot canvas
    auto* chart_card = new QFrame(this);
    set_widget_property(chart_card, "role", "panelCard");
    auto* chart_layout = new QVBoxLayout(chart_card);
    chart_layout->setContentsMargins(6, 6, 6, 6);

    plot_ = new QCustomPlot(chart_card);
    plot_->setInteractions(QCP::iRangeDrag | QCP::iRangeZoom);
    plot_->xAxis->setLabel(QStringLiteral("帧序号"));
    plot_->yAxis->setLabel(QStringLiteral("光斑数"));
    plot_->xAxis->grid()->setPen(QPen(QColor(226, 232, 240), 1, Qt::DashLine));
    plot_->yAxis->grid()->setPen(QPen(QColor(226, 232, 240), 1, Qt::DashLine));
    plot_->setBackground(Qt::white);

    line_graph_ = plot_->addGraph();
    line_graph_->setPen(QPen(QColor(37, 99, 235), 1.5));  // #2563eb
    line_graph_->setBrush(QBrush(QColor(37, 99, 235, 22)));

    spike_line_ = new QCPItemLine(plot_);
    spike_line_->setPen(QPen(QColor(220, 38, 38, 170), 1.2, Qt::DashLine));
    spike_line_->start->setTypeX(QCPItemPosition::ptAxisRectRatio);
    spike_line_->start->setTypeY(QCPItemPosition::ptPlotCoords);
    spike_line_->end->setTypeX(QCPItemPosition::ptAxisRectRatio);
    spike_line_->end->setTypeY(QCPItemPosition::ptPlotCoords);
    spike_line_->start->setCoords(0.0, spike_threshold_);
    spike_line_->end->setCoords(1.0, spike_threshold_);

    hover_tracer_ = new QCPItemTracer(plot_);
    hover_tracer_->setGraph(line_graph_);
    hover_tracer_->setInterpolating(false);
    hover_tracer_->setStyle(QCPItemTracer::tsCircle);
    hover_tracer_->setPen(QPen(QColor(220, 38, 38), 2.0));
    hover_tracer_->setBrush(Qt::white);
    hover_tracer_->setSize(8.0);
    hover_tracer_->setVisible(false);

    connect(plot_, &QCustomPlot::mouseMove, this, &ResultsDialog::on_plot_mouse_move);
    connect(plot_, &QCustomPlot::mouseDoubleClick, this, &ResultsDialog::on_plot_double_click);

    chart_layout->addWidget(plot_, 1);
    root->addWidget(chart_card, 1);

    hover_label_ = new QLabel(
        QStringLiteral("将鼠标悬停于折线数据点，可查看帧序号、光斑数与经过时间；双击数据点可打开对应帧图像"),
        this);
    hover_label_->setAlignment(Qt::AlignCenter);
    hover_label_->setMinimumHeight(32);
    set_label_role(hover_label_, "infoBanner");
    root->addWidget(hover_label_);

    // Footer paging controls
    auto* footer = new QHBoxLayout();
    footer->setSpacing(6);
    prev_btn_ = new QPushButton(QStringLiteral("上一段"), this);
    next_btn_ = new QPushButton(QStringLiteral("下一段"), this);
    range_label_ = new QLabel(this);
    set_label_role(range_label_, "statusNeutral");
    window_jump_combo_ = new QComboBox(this);
    window_jump_combo_->setMinimumWidth(160);
    auto* close_btn = new QPushButton(QStringLiteral("关闭"), this);

    connect(prev_btn_, &QPushButton::clicked, this, &ResultsDialog::on_previous_window);
    connect(next_btn_, &QPushButton::clicked, this, &ResultsDialog::on_next_window);
    connect(window_jump_combo_, QOverload<int>::of(&QComboBox::currentIndexChanged),
            this, &ResultsDialog::on_window_jump_changed);
    connect(close_btn, &QPushButton::clicked, this, &QDialog::accept);

    footer->addWidget(prev_btn_);
    footer->addWidget(next_btn_);
    footer->addWidget(range_label_);
    footer->addStretch(1);
    footer->addWidget(new QLabel(QStringLiteral("跳转至："), this));
    footer->addWidget(window_jump_combo_);
    footer->addWidget(close_btn);
    root->addLayout(footer);
}

int ResultsDialog::window_size() const {
    const int val = window_size_combo_ ? window_size_combo_->currentData().toInt() : 250;
    if (val <= 0) {
        return std::max(1, static_cast<int>(records_.size()));
    }
    return val;
}

int ResultsDialog::window_count() const {
    if (records_.empty()) return 1;
    const int sz = std::max(1, window_size());
    return (static_cast<int>(records_.size()) + sz - 1) / sz;
}

void ResultsDialog::render_chart() {
    window_index_ = std::clamp(window_index_, 0, window_count() - 1);
    const size_t sz = static_cast<size_t>(std::max(1, window_size()));
    visible_start_ = static_cast<size_t>(window_index_) * sz;
    visible_end_ = std::min(records_.size(), visible_start_ + sz);

    QVector<double> xs;
    QVector<double> ys;
    const size_t n = visible_end_ > visible_start_ ? (visible_end_ - visible_start_) : 0;

    int max_y = spike_threshold_;
    if (n > 0) {
        if (n <= kDecimationThreshold) {
            xs.reserve(static_cast<int>(n));
            ys.reserve(static_cast<int>(n));
            for (size_t i = visible_start_; i < visible_end_; ++i) {
                xs.push_back(static_cast<double>(records_[i].frame_index));
                ys.push_back(static_cast<double>(records_[i].spot_count));
                max_y = std::max(max_y, records_[i].spot_count);
            }
        } else {
            // Min-Max bucket decimation preserves every spike peak at 100k+ points
            constexpr size_t kBuckets = 2000;
            const size_t bucket_size = (n + kBuckets - 1) / kBuckets;
            xs.reserve(static_cast<int>(kBuckets * 2));
            ys.reserve(static_cast<int>(kBuckets * 2));
            for (size_t b = visible_start_; b < visible_end_; b += bucket_size) {
                const size_t b_end = std::min(visible_end_, b + bucket_size);
                size_t min_i = b;
                size_t max_i = b;
                for (size_t i = b + 1; i < b_end; ++i) {
                    if (records_[i].spot_count < records_[min_i].spot_count) min_i = i;
                    if (records_[i].spot_count > records_[max_i].spot_count) max_i = i;
                }
                max_y = std::max(max_y, records_[max_i].spot_count);
                if (min_i == max_i) {
                    xs.push_back(static_cast<double>(records_[min_i].frame_index));
                    ys.push_back(static_cast<double>(records_[min_i].spot_count));
                } else if (min_i < max_i) {
                    xs.push_back(static_cast<double>(records_[min_i].frame_index));
                    ys.push_back(static_cast<double>(records_[min_i].spot_count));
                    xs.push_back(static_cast<double>(records_[max_i].frame_index));
                    ys.push_back(static_cast<double>(records_[max_i].spot_count));
                } else {
                    xs.push_back(static_cast<double>(records_[max_i].frame_index));
                    ys.push_back(static_cast<double>(records_[max_i].spot_count));
                    xs.push_back(static_cast<double>(records_[min_i].frame_index));
                    ys.push_back(static_cast<double>(records_[min_i].spot_count));
                }
            }
        }

        line_graph_->setData(xs, ys, true);
        if (n <= 500) {
            line_graph_->setScatterStyle(QCPScatterStyle(
                QCPScatterStyle::ssCircle, QPen(QColor(37, 99, 235), 1.0), Qt::white, 5.0));
        } else {
            line_graph_->setScatterStyle(QCPScatterStyle::ssNone);
        }

        const double x_min = static_cast<double>(records_[visible_start_].frame_index);
        const double x_max = static_cast<double>(records_[visible_end_ - 1].frame_index);
        plot_->xAxis->setRange(x_min, std::max(x_min + 1.0, x_max));
        plot_->yAxis->setRange(0.0, std::max(6.0, static_cast<double>(max_y) * 1.15));
    } else {
        line_graph_->data()->clear();
        plot_->xAxis->setRange(0, 10);
        plot_->yAxis->setRange(0, 10);
    }

    hover_tracer_->setVisible(false);
    plot_->replot(QCustomPlot::rpQueuedReplot);
    update_navigation();
}

void ResultsDialog::update_navigation() {
    const int wc = window_count();
    prev_btn_->setEnabled(window_index_ > 0);
    next_btn_->setEnabled(window_index_ + 1 < wc);

    if (visible_end_ > visible_start_) {
        range_label_->setText(QStringLiteral("显示第 %1 - %2 帧（共 %3 帧，第 %4/%5 段）")
                                  .arg(records_[visible_start_].frame_index)
                                  .arg(records_[visible_end_ - 1].frame_index)
                                  .arg(records_.size())
                                  .arg(window_index_ + 1)
                                  .arg(wc));
    } else {
        range_label_->setText(QStringLiteral("暂无有效帧"));
    }

    window_jump_combo_->blockSignals(true);
    window_jump_combo_->clear();
    const size_t sz = static_cast<size_t>(std::max(1, window_size()));
    for (int w = 0; w < wc; ++w) {
        const size_t s = static_cast<size_t>(w) * sz;
        const size_t e = std::min(records_.size(), s + sz);
        if (e > s) {
            window_jump_combo_->addItem(
                QStringLiteral("第 %1 段 (%2-%3)")
                    .arg(w + 1)
                    .arg(records_[s].frame_index)
                    .arg(records_[e - 1].frame_index),
                w);
        }
    }
    window_jump_combo_->setCurrentIndex(window_index_);
    window_jump_combo_->blockSignals(false);
}

const uv::core::FrameRecord* ResultsDialog::find_nearest_visible_record(double x_key) const {
    if (visible_end_ <= visible_start_) {
        return nullptr;
    }
    const int target = static_cast<int>(std::llround(x_key));
    auto begin_it = records_.begin() + static_cast<std::ptrdiff_t>(visible_start_);
    auto end_it = records_.begin() + static_cast<std::ptrdiff_t>(visible_end_);
    auto it = std::lower_bound(begin_it, end_it, target,
                               [](const uv::core::FrameRecord& r, int key) {
                                   return r.frame_index < key;
                               });
    if (it == end_it) {
        return &(*(end_it - 1));
    }
    if (it == begin_it) {
        return &(*begin_it);
    }
    auto prev = it - 1;
    if (std::abs(it->frame_index - target) < std::abs(prev->frame_index - target)) {
        return &(*it);
    }
    return &(*prev);
}

void ResultsDialog::on_plot_mouse_move(QMouseEvent* event) {
    if (!event || visible_end_ <= visible_start_) return;
    const double x_key = plot_->xAxis->pixelToCoord(event->position().x());
    const auto* rec = find_nearest_visible_record(x_key);
    if (!rec) return;

    hover_tracer_->setGraphKey(static_cast<double>(rec->frame_index));
    hover_tracer_->setVisible(true);
    plot_->replot(QCustomPlot::rpQueuedReplot);

    QString info = QStringLiteral("帧 #%1  |  光斑数：%2  |  经过时间：%3 s")
                       .arg(rec->frame_index)
                       .arg(rec->spot_count)
                       .arg(QString::number(rec->elapsed_seconds, 'f', 3));
    if (rec->device_frame_seq.has_value()) {
        info += QStringLiteral("  |  设备帧序：%1").arg(*rec->device_frame_seq);
    }
    if (!rec->image_path.empty()) {
        info += QStringLiteral("  |  双击查看已保存帧图");
    } else if (video_path_.has_value()) {
        info += QStringLiteral("  |  双击从录像提取该帧");
    }
    hover_label_->setText(info);
}

void ResultsDialog::on_plot_double_click(QMouseEvent* event) {
    if (!event || visible_end_ <= visible_start_) return;
    const double x_key = plot_->xAxis->pixelToCoord(event->position().x());
    const auto* rec = find_nearest_visible_record(x_key);
    if (rec) {
        open_frame_preview(*rec);
    }
}

void ResultsDialog::open_frame_preview(const uv::core::FrameRecord& record) {
    QImage image;
    QString source_note;

    if (!record.image_path.empty()) {
        const auto full_path = output_directory_ / record.image_path;
        if (std::filesystem::is_regular_file(full_path)) {
            image.load(QString::fromStdString(full_path.string()));
            source_note = QString::fromStdString(record.image_path);
        }
    }

    if (image.isNull() && video_path_.has_value()) {
        auto extracted = uv::media::FfmpegDecoder::extract_frame_rgb(*video_path_, record.frame_index);
        if (extracted.has_value() && !extracted->data.empty()) {
            QImage tmp(extracted->data.data(), extracted->width, extracted->height,
                       extracted->stride, QImage::Format_RGB888);
            image = tmp.copy();
            source_note = QStringLiteral("提取自 ") + QString::fromStdString(video_path_->filename().string());
        }
    }

    if (image.isNull()) {
        QMessageBox::information(
            this, QStringLiteral("无可用帧图"),
            QStringLiteral("帧 #%1 未保存独立图片且无法从录像文件提取。").arg(record.frame_index));
        return;
    }

    auto* preview = new QDialog(this);
    preview->setAttribute(Qt::WA_DeleteOnClose);
    preview->setWindowTitle(QStringLiteral("帧 #%1（光斑数：%2） - %3")
                                .arg(record.frame_index)
                                .arg(record.spot_count)
                                .arg(source_note));
    preview->resize(960, 620);
    auto* lay = new QVBoxLayout(preview);
    auto* lbl = new QLabel(preview);
    lbl->setAlignment(Qt::AlignCenter);
    lbl->setPixmap(QPixmap::fromImage(image).scaled(
        920, 560, Qt::KeepAspectRatio, Qt::SmoothTransformation));
    lay->addWidget(lbl, 1);
    preview->show();
}

void ResultsDialog::on_window_size_changed() {
    window_index_ = 0;
    render_chart();
}

void ResultsDialog::on_previous_window() {
    if (window_index_ > 0) {
        --window_index_;
        render_chart();
    }
}

void ResultsDialog::on_next_window() {
    if (window_index_ + 1 < window_count()) {
        ++window_index_;
        render_chart();
    }
}

void ResultsDialog::on_window_jump_changed(int index) {
    if (index >= 0 && index != window_index_) {
        window_index_ = index;
        render_chart();
    }
}

void ResultsDialog::on_reset_zoom() {
    render_chart();
}

void ResultsDialog::on_export_png() {
    const QString default_path = QString::fromStdString((output_directory_ / "spot_counts_chart.png").string());
    const QString path = QFileDialog::getSaveFileName(
        this, QStringLiteral("导出折线图"), default_path, QStringLiteral("PNG 图片 (*.png)"));
    if (path.isEmpty()) return;
    if (!plot_->savePng(path, 1600, 900, 1.0, 95)) {
        QMessageBox::warning(this, QStringLiteral("导出失败"), QStringLiteral("无法保存图片到：%1").arg(path));
    }
}

void ResultsDialog::on_open_folder() {
    QDesktopServices::openUrl(QUrl::fromLocalFile(QString::fromStdString(output_directory_.string())));
}

}  // namespace uv::ui
