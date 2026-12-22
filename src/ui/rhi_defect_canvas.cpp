#include "ui/rhi_defect_canvas.h"

#include <QFile>
#include <QMouseEvent>
#include <QPainter>
#include <QPen>
#include <QResizeEvent>
#include <QWheelEvent>
#include <rhi/qshader.h>

#include <algorithm>
#include <cmath>
#include <cstring>
#include <unordered_set>

namespace uv::ui {

namespace {

constexpr float kQuadVertices[] = {
    -1.0f, -1.0f, 0.0f, 1.0f,
     1.0f, -1.0f, 1.0f, 1.0f,
    -1.0f,  1.0f, 0.0f, 0.0f,
     1.0f,  1.0f, 1.0f, 0.0f,
};

QShader load_qsb(const QString& path) {
    QFile f(path);
    if (!f.open(QIODevice::ReadOnly)) {
        qWarning("Failed to open shader: %s", qPrintable(path));
        return {};
    }
    return QShader::fromSerialized(f.readAll());
}

QColor color_for_kind(const std::string& kind) {
    if (kind == "bright") return QColor(239, 68, 68);   // #ef4444
    if (kind == "dark") return QColor(6, 182, 212);     // #06b6d4
    if (kind == "soft") return QColor(34, 197, 94);     // #22c55e
    if (kind == "manual") return QColor(217, 70, 239);  // #d946ef magenta
    return QColor(245, 158, 11);                        // #f59e0b review
}

}  // namespace

class DefectVectorOverlay : public QWidget {
public:
    explicit DefectVectorOverlay(RhiDefectCanvas* parent) : QWidget(parent), canvas_(parent) {
        setAttribute(Qt::WA_TransparentForMouseEvents, true);
        setAttribute(Qt::WA_NoSystemBackground, true);
        setAttribute(Qt::WA_TranslucentBackground, true);
    }

protected:
    void paintEvent(QPaintEvent*) override {
        if (!canvas_) return;
        QPainter painter(this);

        if (!canvas_->has_image_) {
            painter.setPen(QColor(148, 163, 184));
            painter.drawText(rect(), Qt::AlignCenter,
                             QStringLiteral("分析完成后将在此显示参考画面与候选异常叠加（滚轮缩放，拖拽平移）"));
            return;
        }

        if (!canvas_->has_result_ || canvas_->view_mode_ != DefectViewMode::Overlay) {
            return;
        }

        painter.setRenderHint(QPainter::Antialiasing, true);

        const auto& cands = canvas_->candidates_;
        for (int i = 0; i < static_cast<int>(cands.size()); ++i) {
            const auto& c = cands[static_cast<size_t>(i)];
            const QPointF pt = canvas_->image_to_widget(QPointF(c.x + 0.5, c.y + 0.5));
            if (pt.x() < -20 || pt.x() > width() + 20 || pt.y() < -20 || pt.y() > height() + 20) {
                continue;
            }
            const bool is_checked = !canvas_->has_checked_filter_ || canvas_->checked_indices_.contains(i);
            QPen pen = is_checked
                ? QPen(color_for_kind(c.kind), 1.5)
                : QPen(QColor(160, 160, 160, 120), 1.0, Qt::DashLine);
            painter.setPen(pen);
            constexpr qreal arm = 6.0;
            painter.drawLine(QPointF(pt.x() - arm, pt.y()), QPointF(pt.x() + arm, pt.y()));
            painter.drawLine(QPointF(pt.x(), pt.y() - arm), QPointF(pt.x(), pt.y() + arm));
        }

        if (canvas_->highlighted_index_ >= 0 &&
            canvas_->highlighted_index_ < static_cast<int>(cands.size())) {
            const auto& c = cands[static_cast<size_t>(canvas_->highlighted_index_)];
            const QPointF pt = canvas_->image_to_widget(QPointF(c.x + 0.5, c.y + 0.5));
            painter.setPen(QPen(QColor(250, 204, 21), 2.0));  // bright yellow ring
            painter.setBrush(Qt::NoBrush);
            painter.drawEllipse(pt, 10.0, 10.0);
        }

        // Draw live brush cursor preview when in manual paint/erase mode
        if (canvas_->hover_inside_ &&
            (canvas_->tool_mode_ == CanvasToolMode::ManualPaint ||
             canvas_->tool_mode_ == CanvasToolMode::ManualErase)) {
            const int r = canvas_->brush_radius_;
            const QPointF tl = canvas_->image_to_widget(
                QPointF(canvas_->hover_img_pos_.x() - r, canvas_->hover_img_pos_.y() - r));
            const QPointF br = canvas_->image_to_widget(
                QPointF(canvas_->hover_img_pos_.x() + r + 1, canvas_->hover_img_pos_.y() + r + 1));
            const QRectF brush_rect(tl, br);
            const QColor col = (canvas_->tool_mode_ == CanvasToolMode::ManualErase)
                ? QColor(248, 113, 113, 220)
                : QColor(217, 70, 239, 230);
            painter.setPen(QPen(col, 1.5));
            painter.setBrush(QColor(col.red(), col.green(), col.blue(), 45));
            if (r == 0) {
                painter.drawRect(brush_rect);
            } else {
                painter.drawEllipse(brush_rect);
            }
        }
    }

private:
    RhiDefectCanvas* canvas_ = nullptr;
};

RhiDefectCanvas::RhiDefectCanvas(QWidget* parent) : QRhiWidget(parent) {
    setMinimumSize(320, 220);
    setMouseTracking(true);
    setCursor(Qt::OpenHandCursor);
#ifdef _WIN32
    setApi(QRhiWidget::Api::Direct3D11);
#elif defined(__APPLE__)
    setApi(QRhiWidget::Api::Metal);
#endif
    overlay_ = new DefectVectorOverlay(this);
    overlay_->setGeometry(rect());
    overlay_->show();
}

RhiDefectCanvas::~RhiDefectCanvas() {
    releaseResources();
}

void RhiDefectCanvas::clear_view() {
    has_image_ = false;
    has_result_ = false;
    image_size_ = {};
    original_rgb_ = {};
    corrected_rgb_ = {};
    candidates_.clear();
    manual_pixels_.clear();
    asset_ = {};
    checked_indices_.clear();
    has_checked_filter_ = false;
    highlighted_index_ = -1;
    view_mode_ = DefectViewMode::Overlay;
    zoom_ = 1.0;
    fit_to_view_ = true;
    hover_inside_ = false;
    stretch_valid_ = false;
    stretch_lo_ = 0.0f;
    stretch_hi_ = 255.0f;
    reference_p99_ = 255;
    notify_view_changed();
}

void RhiDefectCanvas::upload_rgba_from_rgb(const uv::calibration::ImageRgb8& rgb) {
    if (rgb.empty()) return;
    const QSize sz(rgb.width, rgb.height);
    if (sz != image_size_) {
        image_size_ = sz;
        textures_recreate_ = true;
    }
    const size_t pixels = static_cast<size_t>(rgb.width) * static_cast<size_t>(rgb.height);
    base_rgba_.resize(static_cast<qsizetype>(pixels * 4u));
    auto* dst = reinterpret_cast<uint8_t*>(base_rgba_.data());
    const uint8_t* src = rgb.data.data();
    for (size_t i = 0; i < pixels; ++i) {
        dst[i * 4 + 0] = src[i * 3 + 0];
        dst[i * 4 + 1] = src[i * 3 + 1];
        dst[i * 4 + 2] = src[i * 3 + 2];
        dst[i * 4 + 3] = 255;
    }
    has_image_ = true;
    base_dirty_ = true;
}

void RhiDefectCanvas::rebuild_mask_texture() {
    if (!has_image_ || image_size_.isEmpty()) return;
    const size_t w = static_cast<size_t>(image_size_.width());
    const size_t h = static_cast<size_t>(image_size_.height());
    mask_rgba_.resize(static_cast<qsizetype>(w * h * 4u));
    std::memset(mask_rgba_.data(), 0, static_cast<size_t>(mask_rgba_.size()));

    if (has_result_ && !asset_.x.empty()) {
        std::unordered_set<int32_t> checked_rids;
        std::unordered_set<int32_t> unchecked_rids;
        for (int i = 0; i < static_cast<int>(candidates_.size()); ++i) {
            const auto& c = candidates_[static_cast<size_t>(i)];
            const int32_t rid = c.y * static_cast<int>(w) + c.x;
            const bool is_checked = !has_checked_filter_ || checked_indices_.contains(i);
            if (is_checked) checked_rids.insert(rid);
            else unchecked_rids.insert(rid);
        }

        auto* dst = reinterpret_cast<uint8_t*>(mask_rgba_.data());
        for (size_t i = 0; i < asset_.x.size(); ++i) {
            const int32_t px = asset_.x[i];
            const int32_t py = asset_.y[i];
            if (px < 0 || px >= static_cast<int32_t>(w) || py < 0 || py >= static_cast<int32_t>(h)) {
                continue;
            }
            const bool checked = !has_checked_filter_ || checked_rids.contains(asset_.region[i]);
            const bool is_interp = !asset_.interpolate.empty() && asset_.interpolate[i] != 0;
            const size_t off = (static_cast<size_t>(py) * w + static_cast<size_t>(px)) * 4u;
            if (checked) {
                if (is_interp) {
                    // Cyan-red highlight for interpolated pixels
                    dst[off + 0] = 6;
                    dst[off + 1] = 182;
                    dst[off + 2] = 212;
                    dst[off + 3] = 210;
                } else {
                    // Lime green highlight for affine soft-spot patches
                    dst[off + 0] = 34;
                    dst[off + 1] = 197;
                    dst[off + 2] = 94;
                    dst[off + 3] = 185;
                }
            } else {
                // Dim gray for unchecked regions
                dst[off + 0] = 160;
                dst[off + 1] = 160;
                dst[off + 2] = 160;
                dst[off + 3] = 80;
            }
        }
    }

    // Overlay user-marked manual defect pixels in vibrant magenta (#d946ef)
    if (has_result_ && !manual_pixels_.empty()) {
        auto* dst = reinterpret_cast<uint8_t*>(mask_rgba_.data());
        for (const auto& [px, py] : manual_pixels_) {
            if (px < 0 || px >= static_cast<int>(w) || py < 0 || py >= static_cast<int>(h)) {
                continue;
            }
            const size_t off = (static_cast<size_t>(py) * w + static_cast<size_t>(px)) * 4u;
            dst[off + 0] = 217;
            dst[off + 1] = 70;
            dst[off + 2] = 239;
            dst[off + 3] = 225;
        }
    }
    mask_dirty_ = true;
}

void RhiDefectCanvas::set_auto_contrast(bool enabled) {
    if (auto_contrast_ == enabled) return;
    auto_contrast_ = enabled;
    update();
}

void RhiDefectCanvas::update_auto_contrast_reference(const uv::calibration::ImageRgb8& rgb) {
    if (rgb.empty()) {
        stretch_valid_ = false;
        stretch_lo_ = 0.0f;
        stretch_hi_ = 255.0f;
        reference_p99_ = 255;
        return;
    }

    int hist[256]{};
    int64_t total = 0;
    const uint8_t* data = rgb.data.data();
    const int w = rgb.width;
    const int h = rgb.height;
    for (int y = 0; y < h; y += 2) {
        const size_t row_off = static_cast<size_t>(y) * static_cast<size_t>(w) * 3u;
        for (int x = 0; x < w; x += 2) {
            const size_t off = row_off + static_cast<size_t>(x) * 3u;
            const int luma = static_cast<int>(
                0.299 * data[off + 0] + 0.587 * data[off + 1] + 0.114 * data[off + 2] + 0.5);
            ++hist[std::clamp(luma, 0, 255)];
            ++total;
        }
    }
    if (total <= 0) {
        stretch_valid_ = false;
        return;
    }

    auto percentile = [&](double p) -> int {
        const int64_t target = static_cast<int64_t>(std::ceil(static_cast<double>(total) * p));
        int64_t acc = 0;
        for (int v = 0; v < 256; ++v) {
            acc += hist[v];
            if (acc >= target) return v;
        }
        return 255;
    };

    const int p005 = percentile(0.005);
    const int p990 = percentile(0.99);
    const int p995 = percentile(0.995);

    const float raw_span = std::max(1.0f, static_cast<float>(p995 - p005));
    float lo = std::max(0.0f, static_cast<float>(p005) - std::max(2.0f, 0.08f * raw_span));
    float hi = std::min(255.0f, static_cast<float>(p995) + std::max(4.0f, 0.30f * raw_span));
    constexpr float kMinStretchSpan = 48.0f;
    if (hi - lo < kMinStretchSpan) {
        hi = std::min(255.0f, lo + kMinStretchSpan);
        if (hi - lo < kMinStretchSpan) {
            lo = std::max(0.0f, hi - kMinStretchSpan);
        }
    }

    stretch_lo_ = lo;
    stretch_hi_ = hi;
    reference_p99_ = p990;
    stretch_valid_ = true;
    update();
}

void RhiDefectCanvas::set_image(const uv::calibration::ImageRgb8& rgb,
                                bool reset_view,
                                bool update_stretch_ref) {
    const QSize new_sz(rgb.width, rgb.height);
    const bool size_changed = (new_sz != image_size_);
    original_rgb_ = rgb;
    corrected_rgb_ = {};
    has_result_ = false;
    candidates_.clear();
    asset_ = {};
    highlighted_index_ = -1;
    view_mode_ = DefectViewMode::Original;
    if (update_stretch_ref && (reset_view || !stretch_valid_ || size_changed)) {
        update_auto_contrast_reference(original_rgb_);
    }
    upload_rgba_from_rgb(original_rgb_);
    rebuild_mask_texture();
    if (reset_view) {
        fit_to_view_ = true;
        apply_fit_transform();
    }
    notify_view_changed();
}

void RhiDefectCanvas::set_result(const uv::calibration::ImageRgb8& original_rgb,
                                 const uv::calibration::ScanResult& result) {
    original_rgb_ = original_rgb;
    corrected_rgb_ = {};
    candidates_ = result.candidates;
    manual_pixels_.clear();
    asset_ = result.asset;
    has_result_ = true;
    checked_indices_.clear();
    has_checked_filter_ = false;
    highlighted_index_ = -1;
    view_mode_ = DefectViewMode::Overlay;
    update_auto_contrast_reference(original_rgb_);
    upload_rgba_from_rgb(original_rgb_);
    rebuild_mask_texture();
    fit_to_view_ = true;
    apply_fit_transform();
    notify_view_changed();
}

void RhiDefectCanvas::set_manual_overlay(const std::vector<std::pair<int, int>>& manual_pixels,
                                         const std::vector<uv::calibration::Candidate>& all_candidates,
                                         const std::set<int>& checked_indices) {
    manual_pixels_ = manual_pixels;
    candidates_ = all_candidates;
    checked_indices_ = checked_indices;
    has_checked_filter_ = true;
    if (highlighted_index_ >= static_cast<int>(candidates_.size())) {
        highlighted_index_ = -1;
    }
    rebuild_mask_texture();
    update();
    if (overlay_) overlay_->update();
}

void RhiDefectCanvas::set_tool_mode(CanvasToolMode mode) {
    if (tool_mode_ == mode) return;
    tool_mode_ = mode;
    painting_ = false;
    dragging_ = false;
    update_cursor();
    if (overlay_) overlay_->update();
}

void RhiDefectCanvas::set_brush_radius(int radius) {
    brush_radius_ = std::clamp(radius, 0, 12);
    if (overlay_) overlay_->update();
}

void RhiDefectCanvas::update_cursor() {
    if (dragging_) {
        setCursor(Qt::ClosedHandCursor);
    } else if (tool_mode_ == CanvasToolMode::ManualPaint || tool_mode_ == CanvasToolMode::ManualErase) {
        setCursor(Qt::CrossCursor);
    } else {
        setCursor(Qt::OpenHandCursor);
    }
}

void RhiDefectCanvas::emit_brush_dab(const QPoint& widget_pos, bool erase) {
    if (!has_image_ || image_size_.isEmpty()) return;
    const QPointF img = widget_to_image(QPointF(widget_pos));
    const int cx = static_cast<int>(std::floor(img.x()));
    const int cy = static_cast<int>(std::floor(img.y()));
    const int w = image_size_.width();
    const int h = image_size_.height();
    const int r = brush_radius_;
    const int r2 = r * r;

    std::vector<std::pair<int, int>> pts;
    for (int dy = -r; dy <= r; ++dy) {
        for (int dx = -r; dx <= r; ++dx) {
            if (r > 0 && dx * dx + dy * dy > r2) continue;
            const int px = cx + dx;
            const int py = cy + dy;
            if (px >= 0 && px < w && py >= 0 && py < h) {
                pts.emplace_back(px, py);
            }
        }
    }
    if (!pts.empty()) {
        emit manual_stroke_applied(pts, erase);
    }
}

void RhiDefectCanvas::emit_brush_line(const QPoint& from_widget, const QPoint& to_widget, bool erase) {
    if (!has_image_ || image_size_.isEmpty()) return;
    const QPointF p0 = widget_to_image(QPointF(from_widget));
    const QPointF p1 = widget_to_image(QPointF(to_widget));
    const double dx = p1.x() - p0.x();
    const double dy = p1.y() - p0.y();
    const int steps = std::max(1, static_cast<int>(std::ceil(std::hypot(dx, dy))));
    const int w = image_size_.width();
    const int h = image_size_.height();
    const int r = brush_radius_;
    const int r2 = r * r;

    std::set<std::pair<int, int>> unique_pts;
    for (int s = 0; s <= steps; ++s) {
        const double t = static_cast<double>(s) / static_cast<double>(steps);
        const int cx = static_cast<int>(std::floor(p0.x() + dx * t));
        const int cy = static_cast<int>(std::floor(p0.y() + dy * t));
        for (int oy = -r; oy <= r; ++oy) {
            for (int ox = -r; ox <= r; ++ox) {
                if (r > 0 && ox * ox + oy * oy > r2) continue;
                const int px = cx + ox;
                const int py = cy + oy;
                if (px >= 0 && px < w && py >= 0 && py < h) {
                    unique_pts.insert({px, py});
                }
            }
        }
    }
    if (!unique_pts.empty()) {
        std::vector<std::pair<int, int>> pts(unique_pts.begin(), unique_pts.end());
        emit manual_stroke_applied(pts, erase);
    }
}

void RhiDefectCanvas::set_checked_indices(const std::set<int>& checked) {
    checked_indices_ = checked;
    has_checked_filter_ = true;
    rebuild_mask_texture();
    notify_view_changed();
}

void RhiDefectCanvas::set_view_mode(DefectViewMode mode,
                                    const uv::calibration::ImageRgb8* corrected_rgb) {
    view_mode_ = mode;
    if (corrected_rgb && !corrected_rgb->empty()) {
        corrected_rgb_ = *corrected_rgb;
    }
    if (mode == DefectViewMode::Corrected && !corrected_rgb_.empty()) {
        upload_rgba_from_rgb(corrected_rgb_);
    } else if (!original_rgb_.empty()) {
        upload_rgba_from_rgb(original_rgb_);
    }
    notify_view_changed();
}

void RhiDefectCanvas::highlight_candidate(int index) {
    if (index < 0 || index >= static_cast<int>(candidates_.size())) {
        highlighted_index_ = -1;
    } else {
        highlighted_index_ = index;
        // Only pan to bring the candidate into view when zoomed in beyond viewport bounds.
        if (!fit_to_view_ && has_image_ && !image_size_.isEmpty() && width() > 0 && height() > 0) {
            const auto& c = candidates_[static_cast<size_t>(index)];
            const QPointF wpt = image_to_widget(QPointF(c.x + 0.5, c.y + 0.5));
            const bool overflows_x = image_size_.width() * zoom_ > static_cast<double>(width()) + 1.0;
            const bool overflows_y = image_size_.height() * zoom_ > static_cast<double>(height()) + 1.0;
            bool need_pan = false;
            if (overflows_x && (wpt.x() < 20.0 || wpt.x() > static_cast<double>(width()) - 20.0)) {
                pan_center_.setX(c.x + 0.5);
                need_pan = true;
            }
            if (overflows_y && (wpt.y() < 20.0 || wpt.y() > static_cast<double>(height()) - 20.0)) {
                pan_center_.setY(c.y + 0.5);
                need_pan = true;
            }
            if (need_pan) {
                clamp_pan();
            }
        }
    }
    notify_view_changed();
}

void RhiDefectCanvas::focus_candidate(int index, double min_scale) {
    if (index < 0 || index >= static_cast<int>(candidates_.size())) return;
    highlighted_index_ = index;
    fit_to_view_ = false;
    const auto& c = candidates_[static_cast<size_t>(index)];
    zoom_ = std::clamp(std::max(zoom_, min_scale), 0.05, 64.0);
    pan_center_ = QPointF(c.x + 0.5, c.y + 0.5);
    clamp_pan();
    notify_view_changed();
}

void RhiDefectCanvas::fit_image() {
    fit_to_view_ = true;
    apply_fit_transform();
    notify_view_changed();
}

void RhiDefectCanvas::actual_size() {
    fit_to_view_ = false;
    zoom_ = 1.0;
    if (has_image_) {
        pan_center_ = QPointF(image_size_.width() * 0.5, image_size_.height() * 0.5);
    }
    clamp_pan();
    notify_view_changed();
}

void RhiDefectCanvas::zoom_by(double factor) {
    if (!has_image_) return;
    const double next = zoom_ * factor;
    if (next < 0.05 || next > 64.0) return;
    fit_to_view_ = false;
    zoom_ = next;
    clamp_pan();
    notify_view_changed();
}

void RhiDefectCanvas::apply_fit_transform() {
    if (!has_image_ || image_size_.isEmpty() || width() <= 0 || height() <= 0) {
        zoom_ = 1.0;
        pan_center_ = QPointF(0, 0);
        return;
    }
    const double sx = static_cast<double>(width()) / static_cast<double>(image_size_.width());
    const double sy = static_cast<double>(height()) / static_cast<double>(image_size_.height());
    zoom_ = std::max(0.05, std::min(sx, sy));
    pan_center_ = QPointF(image_size_.width() * 0.5, image_size_.height() * 0.5);
}

void RhiDefectCanvas::clamp_pan() {
    if (!has_image_ || image_size_.isEmpty()) return;
    pan_center_.setX(std::clamp(pan_center_.x(), 0.0, static_cast<double>(image_size_.width())));
    pan_center_.setY(std::clamp(pan_center_.y(), 0.0, static_cast<double>(image_size_.height())));
}

void RhiDefectCanvas::notify_view_changed() {
    update();
    if (overlay_) overlay_->update();
    emit zoom_changed(zoom_);
}

QPointF RhiDefectCanvas::image_to_widget(const QPointF& img_pt) const {
    const double cx = width() * 0.5;
    const double cy = height() * 0.5;
    return QPointF(
        (img_pt.x() - pan_center_.x()) * zoom_ + cx,
        (img_pt.y() - pan_center_.y()) * zoom_ + cy);
}

QPointF RhiDefectCanvas::widget_to_image(const QPointF& w_pt) const {
    const double cx = width() * 0.5;
    const double cy = height() * 0.5;
    return QPointF(
        (w_pt.x() - cx) / std::max(zoom_, 1e-6) + pan_center_.x(),
        (w_pt.y() - cy) / std::max(zoom_, 1e-6) + pan_center_.y());
}

void RhiDefectCanvas::compute_uv_transform(float out[4]) const {
    if (!has_image_ || image_size_.isEmpty() || width() <= 0 || height() <= 0) {
        out[0] = 1.0f; out[1] = 1.0f; out[2] = 0.0f; out[3] = 0.0f;
        return;
    }
    const double vw = static_cast<double>(width());
    const double vh = static_cast<double>(height());
    const double iw = static_cast<double>(image_size_.width());
    const double ih = static_cast<double>(image_size_.height());

    // For quad aUv in [0, 1]^2 where (0,0) is top-left of widget:
    // widget_x = aUv.x * vw -> img_x = (aUv.x * vw - vw/2) / zoom + pan_x
    // u = img_x / iw = aUv.x * (vw / (zoom * iw)) + (pan_x - vw / (2*zoom)) / iw
    const double sx = vw / (zoom_ * iw);
    const double sy = vh / (zoom_ * ih);
    const double ox = (pan_center_.x() - 0.5 * vw / zoom_) / iw;
    const double oy = (pan_center_.y() - 0.5 * vh / zoom_) / ih;
    out[0] = static_cast<float>(sx);
    out[1] = static_cast<float>(sy);
    out[2] = static_cast<float>(ox);
    out[3] = static_cast<float>(oy);
}

void RhiDefectCanvas::resizeEvent(QResizeEvent* event) {
    QRhiWidget::resizeEvent(event);
    if (overlay_) overlay_->setGeometry(rect());
    if (fit_to_view_ && has_image_) {
        apply_fit_transform();
        notify_view_changed();
    }
}

void RhiDefectCanvas::wheelEvent(QWheelEvent* event) {
    if (!has_image_) {
        event->ignore();
        return;
    }
    const double factor = (event->angleDelta().y() > 0) ? 1.25 : 0.8;
    const double next = zoom_ * factor;
    if (next >= 0.05 && next <= 64.0) {
        const QPointF cursor = event->position();
        const QPointF img_before = widget_to_image(cursor);
        fit_to_view_ = false;
        zoom_ = next;
        // Keep image point under mouse stationary
        const double cx = width() * 0.5;
        const double cy = height() * 0.5;
        pan_center_.setX(img_before.x() - (cursor.x() - cx) / zoom_);
        pan_center_.setY(img_before.y() - (cursor.y() - cy) / zoom_);
        clamp_pan();
        notify_view_changed();
    }
    event->accept();
}

void RhiDefectCanvas::mousePressEvent(QMouseEvent* event) {
    const QPoint pos = event->position().toPoint();
    const bool manual_mode = has_result_ &&
                             (tool_mode_ == CanvasToolMode::ManualPaint ||
                              tool_mode_ == CanvasToolMode::ManualErase);
    if (manual_mode && (event->button() == Qt::LeftButton || event->button() == Qt::RightButton)) {
        if (event->modifiers() & Qt::ShiftModifier) {
            dragging_ = true;
            press_pos_ = pos;
            last_drag_pos_ = pos;
            update_cursor();
            event->accept();
            return;
        }
        painting_ = true;
        paint_erase_ = (tool_mode_ == CanvasToolMode::ManualErase) || (event->button() == Qt::RightButton);
        last_paint_pos_ = pos;
        emit_brush_dab(pos, paint_erase_);
        event->accept();
        return;
    }

    if (event->button() == Qt::LeftButton || event->button() == Qt::MiddleButton ||
        (manual_mode && event->button() == Qt::MiddleButton)) {
        dragging_ = true;
        press_pos_ = pos;
        last_drag_pos_ = pos;
        update_cursor();
        event->accept();
        return;
    }
    QRhiWidget::mousePressEvent(event);
}

void RhiDefectCanvas::mouseMoveEvent(QMouseEvent* event) {
    const QPoint pos = event->position().toPoint();
    if (has_image_ && !image_size_.isEmpty()) {
        const QPointF img = widget_to_image(QPointF(pos));
        const int ix = static_cast<int>(std::floor(img.x()));
        const int iy = static_cast<int>(std::floor(img.y()));
        const bool inside = (ix >= 0 && ix < image_size_.width() && iy >= 0 && iy < image_size_.height());
        if (inside != hover_inside_ || (inside && (hover_img_pos_.x() != ix || hover_img_pos_.y() != iy))) {
            hover_inside_ = inside;
            hover_img_pos_ = QPoint(ix, iy);
            emit hover_pixel_changed(ix, iy, inside);
            if (tool_mode_ != CanvasToolMode::PanSelect && overlay_) {
                overlay_->update();
            }
        }
    }

    if (painting_ && has_image_) {
        emit_brush_line(last_paint_pos_, pos, paint_erase_);
        last_paint_pos_ = pos;
        event->accept();
        return;
    }

    if (dragging_ && has_image_) {
        const QPoint delta = pos - last_drag_pos_;
        last_drag_pos_ = pos;
        fit_to_view_ = false;
        pan_center_.setX(pan_center_.x() - static_cast<double>(delta.x()) / zoom_);
        pan_center_.setY(pan_center_.y() - static_cast<double>(delta.y()) / zoom_);
        clamp_pan();
        update();
        if (overlay_) overlay_->update();
        event->accept();
        return;
    }
    QRhiWidget::mouseMoveEvent(event);
}

void RhiDefectCanvas::mouseReleaseEvent(QMouseEvent* event) {
    if (painting_) {
        painting_ = false;
        event->accept();
        return;
    }

    if (dragging_) {
        dragging_ = false;
        update_cursor();
        const QPoint pos = event->position().toPoint();
        if (event->button() == Qt::LeftButton && (pos - press_pos_).manhattanLength() <= 4 &&
            tool_mode_ == CanvasToolMode::PanSelect &&
            has_result_ && !candidates_.empty() && view_mode_ == DefectViewMode::Overlay) {
            // Find nearest candidate within 14 screen pixels
            int best_idx = -1;
            double best_dist2 = 14.0 * 14.0;
            for (int i = 0; i < static_cast<int>(candidates_.size()); ++i) {
                const auto& c = candidates_[static_cast<size_t>(i)];
                const QPointF wpt = image_to_widget(QPointF(c.x + 0.5, c.y + 0.5));
                const double dx = wpt.x() - pos.x();
                const double dy = wpt.y() - pos.y();
                const double d2 = dx * dx + dy * dy;
                if (d2 <= best_dist2) {
                    best_dist2 = d2;
                    best_idx = i;
                }
            }
            if (best_idx >= 0) {
                emit candidate_clicked(best_idx);
            }
        }
        event->accept();
        return;
    }
    QRhiWidget::mouseReleaseEvent(event);
}

void RhiDefectCanvas::leaveEvent(QEvent* event) {
    if (hover_inside_) {
        hover_inside_ = false;
        emit hover_pixel_changed(-1, -1, false);
        if (overlay_) overlay_->update();
    }
    QRhiWidget::leaveEvent(event);
}

void RhiDefectCanvas::initialize(QRhiCommandBuffer* cb) {
    QRhi* cur_rhi = rhi();
    if (!cur_rhi) return;
    if (rhi_ != cur_rhi) {
        releaseResources();
        rhi_ = cur_rhi;
    }

    if (!vbuf_) {
        vbuf_.reset(rhi_->newBuffer(QRhiBuffer::Immutable, QRhiBuffer::VertexBuffer, sizeof(kQuadVertices)));
        vbuf_->create();
        QRhiResourceUpdateBatch* rub = rhi_->nextResourceUpdateBatch();
        rub->uploadStaticBuffer(vbuf_.get(), kQuadVertices);
        cb->resourceUpdate(rub);
    }

    if (!ubuf_) {
        ubuf_.reset(rhi_->newBuffer(QRhiBuffer::Dynamic, QRhiBuffer::UniformBuffer, sizeof(CanvasUniforms)));
        ubuf_->create();
    }

    if (!sampler_) {
        sampler_.reset(rhi_->newSampler(QRhiSampler::Nearest, QRhiSampler::Nearest,
                                        QRhiSampler::None,
                                        QRhiSampler::ClampToEdge, QRhiSampler::ClampToEdge));
        sampler_->create();
    }

    ensure_textures(rhi_);

    if (!pipeline_) {
        const QShader vs = load_qsb(QStringLiteral(":/shaders/video_preview.vert.qsb"));
        const QShader fs = load_qsb(QStringLiteral(":/shaders/defect_overlay.frag.qsb"));
        if (!vs.isValid() || !fs.isValid()) return;

        pipeline_.reset(rhi_->newGraphicsPipeline());
        pipeline_->setTopology(QRhiGraphicsPipeline::TriangleStrip);
        pipeline_->setShaderStages({
            {QRhiShaderStage::Vertex, vs},
            {QRhiShaderStage::Fragment, fs},
        });

        QRhiVertexInputLayout input_layout;
        input_layout.setBindings({{4 * sizeof(float)}});
        input_layout.setAttributes({
            {0, 0, QRhiVertexInputAttribute::Float2, 0},
            {0, 1, QRhiVertexInputAttribute::Float2, 2 * sizeof(float)},
        });
        pipeline_->setVertexInputLayout(input_layout);
        pipeline_->setShaderResourceBindings(srb_.get());
        pipeline_->setRenderPassDescriptor(renderTarget()->renderPassDescriptor());
        pipeline_->create();
    }
}

void RhiDefectCanvas::ensure_textures(QRhi* cur_rhi) {
    const QSize target_sz = image_size_.isValid() ? image_size_ : QSize(4, 4);
    if (!base_tex_ || !mask_tex_ || base_tex_->pixelSize() != target_sz || textures_recreate_) {
        base_tex_.reset(cur_rhi->newTexture(QRhiTexture::RGBA8, target_sz));
        base_tex_->create();
        mask_tex_.reset(cur_rhi->newTexture(QRhiTexture::RGBA8, target_sz));
        mask_tex_->create();
        textures_recreate_ = false;
        recreate_srb(cur_rhi);
    }
}

void RhiDefectCanvas::recreate_srb(QRhi* cur_rhi) {
    srb_.reset(cur_rhi->newShaderResourceBindings());
    srb_->setBindings({
        QRhiShaderResourceBinding::uniformBuffer(
            0, QRhiShaderResourceBinding::VertexStage | QRhiShaderResourceBinding::FragmentStage, ubuf_.get()),
        QRhiShaderResourceBinding::sampledTexture(
            1, QRhiShaderResourceBinding::FragmentStage, base_tex_.get(), sampler_.get()),
        QRhiShaderResourceBinding::sampledTexture(
            2, QRhiShaderResourceBinding::FragmentStage, mask_tex_.get(), sampler_.get()),
    });
    srb_->create();
    if (pipeline_) {
        pipeline_->setShaderResourceBindings(srb_.get());
    }
}

void RhiDefectCanvas::render(QRhiCommandBuffer* cb) {
    if (!rhi_ || !pipeline_) return;

    ensure_textures(rhi_);

    QRhiResourceUpdateBatch* rub = rhi_->nextResourceUpdateBatch();

    if (base_dirty_ && has_image_ && !base_rgba_.isEmpty()) {
        QRhiTextureSubresourceUploadDescription desc(base_rgba_.constData(), base_rgba_.size());
        desc.setDataStride(static_cast<quint32>(image_size_.width() * 4));
        rub->uploadTexture(base_tex_.get(), QRhiTextureUploadDescription({{0, 0, desc}}));
        base_dirty_ = false;
    }

    if (mask_dirty_ && has_image_ && !mask_rgba_.isEmpty()) {
        QRhiTextureSubresourceUploadDescription desc(mask_rgba_.constData(), mask_rgba_.size());
        desc.setDataStride(static_cast<quint32>(image_size_.width() * 4));
        rub->uploadTexture(mask_tex_.get(), QRhiTextureUploadDescription({{0, 0, desc}}));
        mask_dirty_ = false;
    }

    CanvasUniforms u{};
    compute_uv_transform(u.uv_scale_offset);
    u.params[0] = has_image_ ? 1.0f : 0.0f;
    u.params[1] = (has_result_ && view_mode_ == DefectViewMode::Overlay) ? 1.0f : 0.0f;
    u.params[2] = 0.55f;  // subtle semi-transparent region fill
    u.params[3] = (auto_contrast_ && stretch_valid_) ? 1.0f : 0.0f;
    const float lo_norm = stretch_lo_ / 255.0f;
    const float range_norm = std::max((stretch_hi_ - stretch_lo_) / 255.0f, 1.0f / 255.0f);
    u.stretch[0] = lo_norm;
    u.stretch[1] = 1.0f / range_norm;
    u.stretch[2] = 1.0f;
    u.stretch[3] = 0.0f;
    rub->updateDynamicBuffer(ubuf_.get(), 0, sizeof(u), &u);

    const QSize out_sz = renderTarget()->pixelSize();
    cb->beginPass(renderTarget(), QColor(32, 32, 32, 255), {1.0f, 0}, rub);
    cb->setGraphicsPipeline(pipeline_.get());
    cb->setViewport(QRhiViewport(0, 0, static_cast<float>(out_sz.width()), static_cast<float>(out_sz.height())));
    cb->setShaderResources(srb_.get());
    const QRhiCommandBuffer::VertexInput vinput(vbuf_.get(), 0);
    cb->setVertexInput(0, 1, &vinput);
    cb->draw(4);
    cb->endPass();
}

void RhiDefectCanvas::releaseResources() {
    pipeline_.reset();
    srb_.reset();
    base_tex_.reset();
    mask_tex_.reset();
    sampler_.reset();
    ubuf_.reset();
    vbuf_.reset();
    rhi_ = nullptr;
}

}  // namespace uv::ui
