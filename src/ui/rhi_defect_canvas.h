#pragma once

#include "calibration/flatfield.h"

#include <QByteArray>
#include <QPoint>
#include <QPointF>
#include <QRectF>
#include <QRhiWidget>
#include <QSize>
#include <rhi/qrhi.h>

#include <cstdint>
#include <memory>
#include <set>
#include <vector>

class QMouseEvent;
class QResizeEvent;
class QWheelEvent;

namespace uv::ui {

class DefectVectorOverlay;

enum class DefectViewMode {
    Overlay,
    Original,
    Corrected,
};

enum class CanvasToolMode {
    PanSelect,    // Default: drag to pan, click to select candidate
    ManualPaint,  // Left-drag/click paints manual defect pixels; right-drag/middle-drag pans (or right-click erases)
    ManualErase,  // Left-drag/click erases manual defect pixels
};

/**
 * GPU-accelerated calibration review canvas built on QRhiWidget + `defect_overlay.frag`.
 *
 * - Uploads base RGB image (RGBA8) and per-pixel soft-region mask (RGBA8) to GPU textures.
 * - Supports smooth pan (drag), mouse-centered zoom (wheel / buttons), fit-to-view,
 *   1:1 actual size, and focus-on-candidate.
 * - Renders crisp vector crosshairs, checked/unchecked contours, and yellow highlight ring
 *   in a transparent child overlay synced to the GPU pan/zoom transform.
 */
class RhiDefectCanvas : public QRhiWidget {
    Q_OBJECT

public:
    explicit RhiDefectCanvas(QWidget* parent = nullptr);
    ~RhiDefectCanvas() override;

    void clear_view();

    /**
     * Load a standalone RGB image (for ReplayDialog without candidates).
     */
    void set_image(const uv::calibration::ImageRgb8& rgb,
                   bool reset_view = true,
                   bool update_stretch_ref = true);

    /**
     * Load analysis result + reference RGB frame for interactive candidate review.
     */
    void set_result(const uv::calibration::ImageRgb8& original_rgb,
                    const uv::calibration::ScanResult& result);

    void set_checked_indices(const std::set<int>& checked);
    void set_view_mode(DefectViewMode mode,
                       const uv::calibration::ImageRgb8* corrected_rgb = nullptr);

    /**
     * Update manual pixel overlay & manual candidate markers without resetting pan/zoom.
     */
    void set_manual_overlay(const std::vector<std::pair<int, int>>& manual_pixels,
                            const std::vector<uv::calibration::Candidate>& all_candidates,
                            const std::set<int>& checked_indices);

    void set_auto_contrast(bool enabled);
    bool auto_contrast() const { return auto_contrast_; }
    void update_auto_contrast_reference(const uv::calibration::ImageRgb8& rgb);
    bool is_reference_dark() const { return stretch_valid_ && reference_p99_ < 80; }

    void set_tool_mode(CanvasToolMode mode);
    CanvasToolMode tool_mode() const { return tool_mode_; }
    void set_brush_radius(int radius);  // 0 = 1x1 pixel, 1 = 3x3 (r=1), etc.
    int brush_radius() const { return brush_radius_; }

    void highlight_candidate(int index);
    void focus_candidate(int index, double min_scale = 4.0);

    void fit_image();
    void actual_size();
    void zoom_by(double factor);
    double current_zoom() const { return zoom_; }

    // Coordinate mapping helpers used by vector overlay
    QPointF image_to_widget(const QPointF& img_pt) const;
    QPointF widget_to_image(const QPointF& w_pt) const;
    QSize image_size() const { return image_size_; }

signals:
    void candidate_clicked(int index);
    void zoom_changed(double zoom);
    void manual_stroke_applied(const std::vector<std::pair<int, int>>& pixels, bool erase);
    void hover_pixel_changed(int x, int y, bool inside);

protected:
    void initialize(QRhiCommandBuffer* cb) override;
    void render(QRhiCommandBuffer* cb) override;
    void releaseResources() override;
    void resizeEvent(QResizeEvent* event) override;
    void wheelEvent(QWheelEvent* event) override;
    void mousePressEvent(QMouseEvent* event) override;
    void mouseMoveEvent(QMouseEvent* event) override;
    void mouseReleaseEvent(QMouseEvent* event) override;
    void leaveEvent(QEvent* event) override;

private:
    friend class DefectVectorOverlay;

    struct CanvasUniforms {
        float uv_scale_offset[4];  // xy = scale, zw = offset
        float params[4];           // x = hasImage, y = showOverlay, z = overlayOpacity, w = displayEnhance
        float stretch[4];          // x = loNorm, y = invRange, z = gamma, w = unused
    };

    void ensure_textures(QRhi* rhi);
    void recreate_srb(QRhi* rhi);
    void compute_uv_transform(float out_scale_offset[4]) const;
    void upload_rgba_from_rgb(const uv::calibration::ImageRgb8& rgb);
    void rebuild_mask_texture();
    void apply_fit_transform();
    void clamp_pan();
    void notify_view_changed();
    void update_cursor();
    void emit_brush_dab(const QPoint& widget_pos, bool erase);
    void emit_brush_line(const QPoint& from_widget, const QPoint& to_widget, bool erase);

    QRhi* rhi_ = nullptr;
    std::unique_ptr<QRhiBuffer> vbuf_;
    std::unique_ptr<QRhiBuffer> ubuf_;
    std::unique_ptr<QRhiSampler> sampler_;
    std::unique_ptr<QRhiTexture> base_tex_;
    std::unique_ptr<QRhiTexture> mask_tex_;
    std::unique_ptr<QRhiShaderResourceBindings> srb_;
    std::unique_ptr<QRhiGraphicsPipeline> pipeline_;

    QByteArray base_rgba_;
    QByteArray mask_rgba_;
    QSize image_size_;
    bool has_image_ = false;
    bool base_dirty_ = false;
    bool mask_dirty_ = false;
    bool textures_recreate_ = false;

    uv::calibration::ImageRgb8 original_rgb_;
    uv::calibration::ImageRgb8 corrected_rgb_;
    std::vector<uv::calibration::Candidate> candidates_;
    std::vector<std::pair<int, int>> manual_pixels_;
    uv::core::FlatfieldAssetData asset_;
    bool has_result_ = false;
    std::set<int> checked_indices_;
    bool has_checked_filter_ = false;
    DefectViewMode view_mode_ = DefectViewMode::Overlay;
    CanvasToolMode tool_mode_ = CanvasToolMode::PanSelect;
    int brush_radius_ = 1;
    int highlighted_index_ = -1;

    // View transform: widget_pt = (img_pt - pan_center_) * zoom_ + widget_center
    double zoom_ = 1.0;
    QPointF pan_center_;
    bool fit_to_view_ = true;

    bool dragging_ = false;
    bool painting_ = false;
    bool paint_erase_ = false;
    QPoint press_pos_;
    QPoint last_drag_pos_;
    QPoint last_paint_pos_;
    QPoint hover_img_pos_{-1, -1};
    bool hover_inside_ = false;
    bool auto_contrast_ = false;
    bool stretch_valid_ = false;
    float stretch_lo_ = 0.0f;
    float stretch_hi_ = 255.0f;
    int reference_p99_ = 255;

    DefectVectorOverlay* overlay_ = nullptr;
};

}  // namespace uv::ui
