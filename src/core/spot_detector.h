#pragma once

#include "core/frame_marker.h"
#include "core/models.h"

#include <cstdint>
#include <optional>
#include <vector>

#ifdef UV_HAS_OPENCV
#include <opencv2/core.hpp>
#endif

namespace uv::core {

enum class PixelFormat {
    Gray8,
    Bgr8,
    Rgb8,
    Bgra8,
    Rgba8,
};

struct SpotDetectionResult {
    int spot_count = 0;
    std::vector<BoundingBox> bounding_boxes;
    std::optional<FrameMarker> device_marker;
    bool device_marker_checked = false;

    std::vector<std::pair<double, double>> spot_coordinates() const {
        std::vector<std::pair<double, double>> coords;
        coords.reserve(bounding_boxes.size());
        for (const auto& box : bounding_boxes) {
            coords.push_back(box.center());
        }
        return coords;
    }
};

/**
 * Reusable noise spot detector using OpenCV C++ with pre-allocated scratch buffers.
 *
 * Designed to be single-threaded per instance (e.g. one instance on the analysis
 * worker thread) so cv::Mat buffers are reused across frames with zero heap
 * churn once steady state is reached.
 */
class SpotDetector {
public:
    SpotDetector() = default;

    /**
     * Detect noise spots in a raw image buffer.
     * Matches Python noise_detect.detection.spot_detector.SpotDetector 1:1.
     */
    SpotDetectionResult detect(const uint8_t* data,
                               int width,
                               int height,
                               int stride_bytes,
                               PixelFormat format,
                               const DetectionSettings& settings);

#ifdef UV_HAS_OPENCV
    /**
     * Detect directly from a cv::Mat (CV_8UC1 / CV_8UC3 BGR / CV_8UC4 BGRA,
     * or arbitrary depth which is min-max normalized to uint8).
     */
    SpotDetectionResult detect_mat(const cv::Mat& frame,
                                   const DetectionSettings& settings,
                                   bool input_is_rgb = false);

    /**
     * Produce an annotated RGB image (red boxes + 1-based index labels) only when
     * needed for recording / JPEG saving.
     */
    static void draw_annotations_rgb(cv::Mat& rgb_image,
                                     const std::vector<BoundingBox>& boxes);
#endif

private:
#ifdef UV_HAS_OPENCV
    cv::Mat gray_buf_;
    cv::Mat blur_buf_;
    cv::Mat mask_buf_;
    cv::Mat morph_buf_;
    cv::Mat labels_buf_;
    cv::Mat stats_buf_;
    cv::Mat centroids_buf_;
    cv::Mat morph_kernel_;
    int morph_kernel_size_ = 0;
#endif
};

}  // namespace uv::core
