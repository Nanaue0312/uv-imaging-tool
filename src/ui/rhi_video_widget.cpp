#include "ui/rhi_video_widget.h"

#include <QFile>
#include <QPainter>
#include <QPen>
#include <QResizeEvent>
#include <rhi/qshader.h>

#include <algorithm>
#include <cstring>

namespace uv::ui {

class BoxOverlayWidget : public QWidget {
public:
    explicit BoxOverlayWidget(RhiVideoWidget* parent) : QWidget(parent), video_(parent) {
        setAttribute(Qt::WA_TransparentForMouseEvents, true);
        setAttribute(Qt::WA_NoSystemBackground, true);
        setAttribute(Qt::WA_TranslucentBackground, true);
    }

    void set_data(const std::vector<uv::core::BoundingBox>& boxes, bool visible, bool has_frame) {
        boxes_ = boxes;
        visible_ = visible;
        has_frame_ = has_frame;
        update();
    }

    void set_roi(const QRect& roi,
                 const QColor& color,
                 const QString& label,
                 bool dashed,
                 bool visible) {
        roi_ = roi;
        roi_color_ = color;
        roi_label_ = label;
        roi_dashed_ = dashed;
        roi_visible_ = visible;
        update();
    }

    void set_has_frame(bool has_frame) {
        has_frame_ = has_frame;
        update();
    }

protected:
    void paintEvent(QPaintEvent*) override {
        QPainter painter(this);
        if (!has_frame_) {
            painter.setPen(QColor(148, 163, 184));  // #94a3b8
            painter.drawText(rect(), Qt::AlignCenter, QStringLiteral("摄像头未打开，请选择设备或 RTSP 流并点击“打开画面”"));
            return;
        }
        const bool draw_boxes = visible_ && !boxes_.empty();
        const bool draw_roi = roi_visible_ && roi_.isValid();
        if ((!draw_boxes && !draw_roi) || !video_) {
            return;
        }
        const QSize fs = video_->frame_size();
        if (!fs.isValid() || fs.width() <= 0 || fs.height() <= 0) {
            return;
        }
        const QRectF img_rect = video_->image_display_rect();
        if (img_rect.width() <= 0.0 || img_rect.height() <= 0.0) {
            return;
        }

        const qreal sx = img_rect.width() / static_cast<qreal>(fs.width());
        const qreal sy = img_rect.height() / static_cast<qreal>(fs.height());

        painter.setRenderHint(QPainter::Antialiasing, false);
        QFont font = painter.font();
        font.setPointSize(9);
        font.setBold(true);
        painter.setFont(font);

        if (draw_boxes) {
            QPen pen(QColor(239, 68, 68), 1.8);  // crisp red bounding box
            painter.setPen(pen);
            painter.setBrush(Qt::NoBrush);

            for (size_t i = 0; i < boxes_.size(); ++i) {
                const auto& b = boxes_[i];
                const QRectF r(
                    img_rect.left() + static_cast<qreal>(b.x) * sx,
                    img_rect.top() + static_cast<qreal>(b.y) * sy,
                    std::max<qreal>(2.0, static_cast<qreal>(b.width) * sx),
                    std::max<qreal>(2.0, static_cast<qreal>(b.height) * sy));
                painter.drawRect(r);
                if (boxes_.size() <= 80) {
                    painter.drawText(QPointF(r.left(), std::max<qreal>(img_rect.top() + 12.0, r.top() - 3.0)),
                                     QString::number(i + 1));
                }
            }
        }

        if (draw_roi) {
            const QRectF r(
                img_rect.left() + static_cast<qreal>(roi_.x()) * sx,
                img_rect.top() + static_cast<qreal>(roi_.y()) * sy,
                std::max<qreal>(4.0, static_cast<qreal>(roi_.width()) * sx),
                std::max<qreal>(4.0, static_cast<qreal>(roi_.height()) * sy));

            QPen roi_pen(roi_color_, 2.0, roi_dashed_ ? Qt::DashLine : Qt::SolidLine);
            painter.setPen(roi_pen);
            painter.setBrush(Qt::NoBrush);
            painter.drawRect(r);

            const QPointF center = r.center();
            QPen cross_pen(roi_color_, 1.2);
            painter.setPen(cross_pen);
            painter.drawLine(QPointF(center.x() - 5.0, center.y()), QPointF(center.x() + 5.0, center.y()));
            painter.drawLine(QPointF(center.x(), center.y() - 5.0), QPointF(center.x(), center.y() + 5.0));

            if (!roi_label_.isEmpty()) {
                const QFontMetrics fm(font);
                const int pad_x = 5;
                const int pad_y = 2;
                const qreal badge_w = fm.horizontalAdvance(roi_label_) + 2 * pad_x;
                const qreal badge_h = fm.height() + 2 * pad_y;
                qreal bx = std::clamp(r.left(), img_rect.left(), std::max(img_rect.left(), img_rect.right() - badge_w));
                qreal by = r.top() - badge_h - 2.0;
                if (by < img_rect.top()) {
                    by = r.top() + 2.0;
                }
                const QRectF badge_rect(bx, by, badge_w, badge_h);
                painter.fillRect(badge_rect, QColor(15, 23, 42, 185));
                painter.setPen(roi_color_);
                painter.drawText(badge_rect, Qt::AlignCenter, roi_label_);
            }
        }
    }

private:
    RhiVideoWidget* video_ = nullptr;
    std::vector<uv::core::BoundingBox> boxes_;
    bool visible_ = true;
    bool has_frame_ = false;
    QRect roi_;
    QColor roi_color_ = QColor(34, 197, 94);
    QString roi_label_;
    bool roi_dashed_ = false;
    bool roi_visible_ = false;
};

namespace {

// Full-screen quad as triangle strip: (x, y, u, v)
constexpr float kQuadVertices[] = {
    -1.0f, -1.0f, 0.0f, 1.0f,
     1.0f, -1.0f, 1.0f, 1.0f,
    -1.0f,  1.0f, 0.0f, 0.0f,
     1.0f,  1.0f, 1.0f, 0.0f,
};

QShader load_qsb_shader(const QString& resource_path) {
    QFile file(resource_path);
    if (!file.open(QIODevice::ReadOnly)) {
        qWarning("Failed to open shader resource: %s", qPrintable(resource_path));
        return {};
    }
    return QShader::fromSerialized(file.readAll());
}

QRhiTexture::Format to_rhi_format(VideoPixelFormat fmt) {
    return fmt == VideoPixelFormat::Gray8 ? QRhiTexture::R8 : QRhiTexture::RGBA8;
}

int bytes_per_pixel(VideoPixelFormat fmt) {
    return fmt == VideoPixelFormat::Gray8 ? 1 : 4;
}

}  // namespace

RhiVideoWidget::RhiVideoWidget(QWidget* parent)
    : QRhiWidget(parent) {
    setMinimumSize(320, 200);
#ifdef _WIN32
    setApi(QRhiWidget::Api::Direct3D11);
#elif defined(__APPLE__)
    setApi(QRhiWidget::Api::Metal);
#endif
    overlay_ = new BoxOverlayWidget(this);
    overlay_->setGeometry(rect());
    overlay_->show();
}

RhiVideoWidget::~RhiVideoWidget() {
    releaseResources();
}

void RhiVideoWidget::present_frame(const uint8_t* pixel_data,
                                   int width,
                                   int height,
                                   int stride_bytes,
                                   VideoPixelFormat format) {
    if (!pixel_data || width <= 0 || height <= 0) {
        return;
    }

    const int bpp = bytes_per_pixel(format);
    const int tight_row = width * bpp;
    const int total_bytes = tight_row * height;

    if (pending_bytes_.size() != total_bytes) {
        pending_bytes_.resize(total_bytes);
    }

    if (stride_bytes == tight_row) {
        std::memcpy(pending_bytes_.data(), pixel_data, static_cast<size_t>(total_bytes));
    } else {
        auto* dst = reinterpret_cast<uint8_t*>(pending_bytes_.data());
        for (int y = 0; y < height; ++y) {
            std::memcpy(dst + static_cast<size_t>(y) * tight_row,
                        pixel_data + static_cast<size_t>(y) * stride_bytes,
                        static_cast<size_t>(tight_row));
        }
    }

    if (frame_size_.width() != width || frame_size_.height() != height || pixel_format_ != format) {
        frame_size_ = QSize(width, height);
        pixel_format_ = format;
        texture_format_changed_ = true;
    }
    const bool was_empty = !has_frame_;
    has_frame_ = true;
    texture_dirty_ = true;
    if (was_empty && overlay_) {
        overlay_->set_has_frame(true);
    }
    update();
}

void RhiVideoWidget::set_bounding_boxes(std::vector<uv::core::BoundingBox> boxes, bool visible) {
    boxes_ = std::move(boxes);
    boxes_visible_ = visible;
    if (overlay_) {
        overlay_->set_data(boxes_, boxes_visible_, has_frame_);
    }
    update();
}

void RhiVideoWidget::set_roi_overlay(const QRect& roi,
                                     const QColor& color,
                                     const QString& label,
                                     bool dashed,
                                     bool visible) {
    if (overlay_) {
        overlay_->set_roi(roi, color, label, dashed, visible);
    }
}

void RhiVideoWidget::clear_roi_overlay() {
    if (overlay_) {
        overlay_->set_roi(QRect(), QColor(34, 197, 94), QString(), false, false);
    }
}

void RhiVideoWidget::clear_frame() {
    has_frame_ = false;
    texture_dirty_ = false;
    boxes_.clear();
    if (overlay_) {
        overlay_->set_roi(QRect(), QColor(34, 197, 94), QString(), false, false);
        overlay_->set_data(boxes_, boxes_visible_, false);
    }
    update();
}

QRectF RhiVideoWidget::image_display_rect() const {
    const QSize view = size();
    if (!has_frame_ || !frame_size_.isValid() || view.width() <= 0 || view.height() <= 0) {
        return QRectF(0, 0, view.width(), view.height());
    }
    const qreal view_aspect = static_cast<qreal>(view.width()) / static_cast<qreal>(view.height());
    const qreal frame_aspect = static_cast<qreal>(frame_size_.width()) / static_cast<qreal>(frame_size_.height());
    qreal draw_w = static_cast<qreal>(view.width());
    qreal draw_h = static_cast<qreal>(view.height());
    if (view_aspect > frame_aspect) {
        draw_w = draw_h * frame_aspect;
    } else {
        draw_h = draw_w / frame_aspect;
    }
    const qreal left = (static_cast<qreal>(view.width()) - draw_w) * 0.5;
    const qreal top = (static_cast<qreal>(view.height()) - draw_h) * 0.5;
    return QRectF(left, top, draw_w, draw_h);
}

void RhiVideoWidget::resizeEvent(QResizeEvent* event) {
    QRhiWidget::resizeEvent(event);
    if (overlay_) {
        overlay_->setGeometry(rect());
    }
}

QString RhiVideoWidget::rhi_backend_name() const {
    if (!rhi_) {
        return QStringLiteral("Uninitialized");
    }
    return QString::fromLatin1(rhi_->backendName());
}

void RhiVideoWidget::releaseResources() {
    pipeline_.reset();
    srb_.reset();
    frame_tex_.reset();
    sampler_.reset();
    ubuf_.reset();
    vbuf_.reset();
    rhi_ = nullptr;
}

void RhiVideoWidget::ensure_frame_texture(QRhi* rhi) {
    const QSize target_size = frame_size_.isValid() ? frame_size_ : QSize(1, 1);
    const QRhiTexture::Format target_fmt = to_rhi_format(pixel_format_);

    if (frame_tex_ && frame_tex_->pixelSize() == target_size && frame_tex_->format() == target_fmt) {
        return;
    }

    frame_tex_.reset(rhi->newTexture(target_fmt, target_size, 1, {}));
    frame_tex_->create();
    texture_format_changed_ = false;
    recreate_srb(rhi);
}

void RhiVideoWidget::recreate_srb(QRhi* rhi) {
    if (!ubuf_ || !sampler_ || !frame_tex_) {
        return;
    }
    srb_.reset(rhi->newShaderResourceBindings());
    srb_->setBindings({
        QRhiShaderResourceBinding::uniformBuffer(
            0,
            QRhiShaderResourceBinding::VertexStage | QRhiShaderResourceBinding::FragmentStage,
            ubuf_.get()),
        QRhiShaderResourceBinding::sampledTexture(
            1,
            QRhiShaderResourceBinding::FragmentStage,
            frame_tex_.get(),
            sampler_.get()),
    });
    srb_->create();
    if (pipeline_) {
        pipeline_->setShaderResourceBindings(srb_.get());
    }
}

void RhiVideoWidget::initialize(QRhiCommandBuffer* cb) {
    QRhi* current_rhi = rhi();
    if (rhi_ != current_rhi) {
        releaseResources();
        rhi_ = current_rhi;
    }
    if (!rhi_) {
        return;
    }

    if (!pipeline_) {
        vbuf_.reset(rhi_->newBuffer(QRhiBuffer::Immutable, QRhiBuffer::VertexBuffer, sizeof(kQuadVertices)));
        vbuf_->create();

        ubuf_.reset(rhi_->newBuffer(QRhiBuffer::Dynamic, QRhiBuffer::UniformBuffer, sizeof(FrameUniforms)));
        ubuf_->create();

        sampler_.reset(rhi_->newSampler(
            QRhiSampler::Linear,
            QRhiSampler::Linear,
            QRhiSampler::None,
            QRhiSampler::ClampToEdge,
            QRhiSampler::ClampToEdge));
        sampler_->create();

        ensure_frame_texture(rhi_);

        const QShader vs = load_qsb_shader(QStringLiteral(":/shaders/video_preview.vert.qsb"));
        const QShader fs = load_qsb_shader(QStringLiteral(":/shaders/video_preview.frag.qsb"));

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

        QRhiResourceUpdateBatch* batch = rhi_->nextResourceUpdateBatch();
        batch->uploadStaticBuffer(vbuf_.get(), kQuadVertices);
        // Seed 1x1 black pixel so texture is initialized before first video frame
        const uint8_t zero_px[4] = {0, 0, 0, 255};
        QRhiTextureSubresourceUploadDescription seed_desc(zero_px, bytes_per_pixel(pixel_format_));
        seed_desc.setSourceSize(QSize(1, 1));
        batch->uploadTexture(frame_tex_.get(), QRhiTextureUploadDescription({{0, 0, seed_desc}}));
        cb->resourceUpdate(batch);
    }
}

void RhiVideoWidget::compute_letterbox_uv(float out_scale_offset[4]) const {
    const QSize target_px = renderTarget() ? renderTarget()->pixelSize() : size();
    if (!has_frame_ || !frame_size_.isValid() || target_px.width() <= 0 || target_px.height() <= 0) {
        out_scale_offset[0] = 1.0f;
        out_scale_offset[1] = 1.0f;
        out_scale_offset[2] = 0.0f;
        out_scale_offset[3] = 0.0f;
        return;
    }

    const float view_aspect = static_cast<float>(target_px.width()) / static_cast<float>(target_px.height());
    const float frame_aspect = static_cast<float>(frame_size_.width()) / static_cast<float>(frame_size_.height());

    float sx = 1.0f;
    float sy = 1.0f;
    if (view_aspect > frame_aspect) {
        sx = view_aspect / frame_aspect;
    } else {
        sy = frame_aspect / view_aspect;
    }

    out_scale_offset[0] = sx;
    out_scale_offset[1] = sy;
    out_scale_offset[2] = 0.5f * (1.0f - sx);
    out_scale_offset[3] = 0.5f * (1.0f - sy);
}

void RhiVideoWidget::render(QRhiCommandBuffer* cb) {
    if (!rhi_ || !pipeline_ || !renderTarget()) {
        return;
    }

    if (texture_format_changed_) {
        ensure_frame_texture(rhi_);
    }

    QRhiResourceUpdateBatch* batch = rhi_->nextResourceUpdateBatch();

    if (texture_dirty_ && has_frame_ && frame_tex_ && !pending_bytes_.isEmpty()) {
        QRhiTextureSubresourceUploadDescription sub(pending_bytes_.constData(), pending_bytes_.size());
        sub.setSourceSize(frame_size_);
        sub.setDataStride(static_cast<quint32>(frame_size_.width() * bytes_per_pixel(pixel_format_)));
        batch->uploadTexture(frame_tex_.get(), QRhiTextureUploadDescription({{0, 0, sub}}));
        texture_dirty_ = false;
    }

    FrameUniforms ubo{};
    compute_letterbox_uv(ubo.uv_scale_offset);
    ubo.params[0] = pixel_format_ == VideoPixelFormat::Gray8 ? 0.0f : 1.0f;
    ubo.params[1] = has_frame_ ? 1.0f : 0.0f;
    ubo.params[2] = 0.0f;
    ubo.params[3] = 0.0f;
    batch->updateDynamicBuffer(ubuf_.get(), 0, sizeof(FrameUniforms), &ubo);

    const QSize output_size = renderTarget()->pixelSize();
    const QColor clear_color(15, 23, 42, 255);  // #0f172a

    cb->beginPass(renderTarget(), clear_color, {1.0f, 0}, batch);
    cb->setGraphicsPipeline(pipeline_.get());
    cb->setViewport(QRhiViewport(0, 0, static_cast<float>(output_size.width()), static_cast<float>(output_size.height())));
    cb->setShaderResources(srb_.get());
    const QRhiCommandBuffer::VertexInput vbuf_binding(vbuf_.get(), 0);
    cb->setVertexInput(0, 1, &vbuf_binding);
    cb->draw(4);
    cb->endPass();
}

}  // namespace uv::ui
