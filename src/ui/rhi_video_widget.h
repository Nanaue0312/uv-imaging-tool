#pragma once

#include "core/models.h"

#include <QByteArray>
#include <QColor>
#include <QRect>
#include <QRectF>
#include <QSize>
#include <QString>
#include <QRhiWidget>
#include <rhi/qrhi.h>

#include <cstdint>
#include <memory>
#include <vector>

class QResizeEvent;

namespace uv::ui {

class BoxOverlayWidget;

enum class VideoPixelFormat {
    Gray8,
    Rgba8,
};

/**
 * GPU-accelerated video preview widget built on Qt 6.8 QRhiWidget.
 *
 * Uses Direct3D 11 on Windows and Metal on macOS. Uploads raw single-channel
 * R8 grayscale (or RGBA8) frames directly to a persistent GPU texture without
 * CPU-side QPixmap scaling or RGB expansion.
 */
class RhiVideoWidget : public QRhiWidget {
    Q_OBJECT

public:
    explicit RhiVideoWidget(QWidget* parent = nullptr);
    ~RhiVideoWidget() override;

    void present_frame(const uint8_t* pixel_data,
                       int width,
                       int height,
                       int stride_bytes,
                       VideoPixelFormat format);

    void set_bounding_boxes(std::vector<uv::core::BoundingBox> boxes, bool visible = true);
    void set_roi_overlay(const QRect& roi,
                         const QColor& color = QColor(34, 197, 94),
                         const QString& label = QString(),
                         bool dashed = false,
                         bool visible = true);
    void clear_roi_overlay();
    void clear_frame();

    QSize frame_size() const { return frame_size_; }
    QRectF image_display_rect() const;
    QString rhi_backend_name() const;

protected:
    void initialize(QRhiCommandBuffer* cb) override;
    void render(QRhiCommandBuffer* cb) override;
    void releaseResources() override;
    void resizeEvent(QResizeEvent* event) override;

private:
    struct FrameUniforms {
        float uv_scale_offset[4];  // xy = scale, zw = offset
        float params[4];           // x = format (0=R8, 1=RGBA8), y = hasFrame
    };

    void ensure_frame_texture(QRhi* rhi);
    void recreate_srb(QRhi* rhi);
    void compute_letterbox_uv(float out_scale_offset[4]) const;

    QRhi* rhi_ = nullptr;
    std::unique_ptr<QRhiBuffer> vbuf_;
    std::unique_ptr<QRhiBuffer> ubuf_;
    std::unique_ptr<QRhiSampler> sampler_;
    std::unique_ptr<QRhiTexture> frame_tex_;
    std::unique_ptr<QRhiShaderResourceBindings> srb_;
    std::unique_ptr<QRhiGraphicsPipeline> pipeline_;

    QByteArray pending_bytes_;
    QSize frame_size_;
    VideoPixelFormat pixel_format_ = VideoPixelFormat::Gray8;
    bool has_frame_ = false;
    bool texture_dirty_ = false;
    bool texture_format_changed_ = false;

    std::vector<uv::core::BoundingBox> boxes_;
    bool boxes_visible_ = true;
    BoxOverlayWidget* overlay_ = nullptr;
};

}  // namespace uv::ui
