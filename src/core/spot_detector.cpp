#include "core/spot_detector.h"

#include <algorithm>
#include <cmath>
#include <stdexcept>
#include <string>

#ifdef UV_HAS_OPENCV
#include <opencv2/imgproc.hpp>
#endif

namespace uv::core {

#ifdef UV_HAS_OPENCV

namespace {

void normalize_to_uint8(const cv::Mat& src, cv::Mat& dst) {
    if (src.depth() == CV_8U) {
        if (src.isContinuous()) {
            src.copyTo(dst);
        } else {
            src.copyTo(dst);
        }
        return;
    }
    cv::Mat as_f64;
    src.convertTo(as_f64, CV_64F);
    double min_val = 0.0;
    double max_val = 0.0;
    cv::minMaxLoc(as_f64.reshape(1), &min_val, &max_val);
    if (max_val <= min_val) {
        dst.create(src.rows, src.cols, CV_MAKETYPE(CV_8U, src.channels()));
        dst.setTo(cv::Scalar::all(0));
        return;
    }
    const double scale = 255.0 / (max_val - min_val);
    as_f64 = (as_f64 - min_val) * scale;
    cv::threshold(as_f64, as_f64, 255.0, 255.0, cv::THRESH_TRUNC);
    cv::threshold(as_f64, as_f64, 0.0, 0.0, cv::THRESH_TOZERO);
    // Python uses astype(np.uint8) after clip(0, 255), which truncates toward zero.
    dst.create(src.rows, src.cols, CV_MAKETYPE(CV_8U, src.channels()));
    const int total = static_cast<int>(as_f64.total()) * as_f64.channels();
    const double* in_ptr = as_f64.ptr<double>();
    uint8_t* out_ptr = dst.ptr<uint8_t>();
    for (int i = 0; i < total; ++i) {
        out_ptr[i] = static_cast<uint8_t>(in_ptr[i]);
    }
}

}  // namespace

SpotDetectionResult SpotDetector::detect(const uint8_t* data,
                                         int width,
                                         int height,
                                         int stride_bytes,
                                         PixelFormat format,
                                         const DetectionSettings& settings) {
    if (!data || width <= 0 || height <= 0) {
        throw std::invalid_argument("相机返回了空画面。");
    }
    int cv_type = CV_8UC1;
    bool is_rgb = false;
    switch (format) {
        case PixelFormat::Gray8:
            cv_type = CV_8UC1;
            break;
        case PixelFormat::Bgr8:
            cv_type = CV_8UC3;
            is_rgb = false;
            break;
        case PixelFormat::Rgb8:
            cv_type = CV_8UC3;
            is_rgb = true;
            break;
        case PixelFormat::Bgra8:
            cv_type = CV_8UC4;
            is_rgb = false;
            break;
        case PixelFormat::Rgba8:
            cv_type = CV_8UC4;
            is_rgb = true;
            break;
    }
    const size_t step = stride_bytes > 0
        ? static_cast<size_t>(stride_bytes)
        : static_cast<size_t>(width) * static_cast<size_t>(CV_ELEM_SIZE(cv_type));
    cv::Mat wrapper(height, width, cv_type, const_cast<uint8_t*>(data), step);
    return detect_mat(wrapper, settings, is_rgb);
}

SpotDetectionResult SpotDetector::detect_mat(const cv::Mat& frame,
                                             const DetectionSettings& settings,
                                             bool input_is_rgb) {
    settings.validate();
    if (frame.empty()) {
        throw std::invalid_argument("相机返回了空画面。");
    }

    const int channels = frame.channels();
    cv::Mat normalized_u8;
    const cv::Mat* src_u8 = &frame;
    if (frame.depth() != CV_8U) {
        normalize_to_uint8(frame, normalized_u8);
        src_u8 = &normalized_u8;
    }

    const cv::Mat* gray_ptr = nullptr;
    if (channels == 1) {
        if (src_u8->isContinuous()) {
            gray_ptr = src_u8;
        } else {
            src_u8->copyTo(gray_buf_);
            gray_ptr = &gray_buf_;
        }
    } else if (channels == 3) {
        cv::cvtColor(*src_u8, gray_buf_, input_is_rgb ? cv::COLOR_RGB2GRAY : cv::COLOR_BGR2GRAY);
        gray_ptr = &gray_buf_;
    } else if (channels == 4) {
        cv::cvtColor(*src_u8, gray_buf_, input_is_rgb ? cv::COLOR_RGBA2GRAY : cv::COLOR_BGRA2GRAY);
        gray_ptr = &gray_buf_;
    } else {
        throw std::invalid_argument("不支持的相机画面通道数：" + std::to_string(channels));
    }

    const cv::Mat& gray = *gray_ptr;

    // Step 1: Optional Gaussian blur (sigma=0 matches OpenCV default in Python)
    const cv::Mat* gray_for_detection = &gray;
    if (settings.blur_kernel_size > 1) {
        cv::GaussianBlur(gray,
                         blur_buf_,
                         cv::Size(settings.blur_kernel_size, settings.blur_kernel_size),
                         0.0);
        gray_for_detection = &blur_buf_;
    }

    // Step 2: Binary threshold
    cv::threshold(*gray_for_detection,
                  mask_buf_,
                  static_cast<double>(settings.white_threshold),
                  255.0,
                  cv::THRESH_BINARY);

    // Step 3: Decode optional device frame marker from unblurred grayscale and mask out its ROI
    auto device_marker = decode_frame_marker(
        gray.ptr<uint8_t>(),
        gray.cols,
        gray.rows,
        static_cast<int>(gray.step),
        1);
    if (device_marker.has_value()) {
        const int rx = std::clamp(device_marker->x, 0, mask_buf_.cols);
        const int ry = std::clamp(device_marker->y, 0, mask_buf_.rows);
        const int rw = std::clamp(device_marker->width, 0, mask_buf_.cols - rx);
        const int rh = std::clamp(device_marker->height, 0, mask_buf_.rows - ry);
        if (rw > 0 && rh > 0) {
            mask_buf_(cv::Rect(rx, ry, rw, rh)).setTo(0);
        }
    }

    // Step 4: Optional morphological opening with all-ones square kernel
    cv::Mat* cc_input = &mask_buf_;
    if (settings.morphology_kernel_size > 1) {
        if (morph_kernel_size_ != settings.morphology_kernel_size) {
            morph_kernel_ = cv::Mat::ones(
                settings.morphology_kernel_size,
                settings.morphology_kernel_size,
                CV_8U);
            morph_kernel_size_ = settings.morphology_kernel_size;
        }
        cv::morphologyEx(mask_buf_, morph_buf_, cv::MORPH_OPEN, morph_kernel_);
        cc_input = &morph_buf_;
    }

    // Step 5: 8-connected components with stats
    const int label_count = cv::connectedComponentsWithStats(
        *cc_input, labels_buf_, stats_buf_, centroids_buf_, 8, CV_32S);

    SpotDetectionResult result;
    result.device_marker = device_marker;
    result.device_marker_checked = true;
    result.bounding_boxes.reserve(static_cast<size_t>(std::max(0, label_count - 1)));

    for (int label = 1; label < label_count; ++label) {
        const int area = stats_buf_.at<int>(label, cv::CC_STAT_AREA);
        if (area >= settings.min_spot_area && area <= settings.max_spot_area) {
            BoundingBox box;
            box.x = stats_buf_.at<int>(label, cv::CC_STAT_LEFT);
            box.y = stats_buf_.at<int>(label, cv::CC_STAT_TOP);
            box.width = stats_buf_.at<int>(label, cv::CC_STAT_WIDTH);
            box.height = stats_buf_.at<int>(label, cv::CC_STAT_HEIGHT);
            result.bounding_boxes.push_back(box);
        }
    }
    result.spot_count = static_cast<int>(result.bounding_boxes.size());
    return result;
}

void SpotDetector::draw_annotations_rgb(cv::Mat& rgb_image,
                                        const std::vector<BoundingBox>& boxes) {
    if (rgb_image.empty() || boxes.empty()) {
        return;
    }
    const cv::Scalar red(255, 0, 0);
    for (size_t i = 0; i < boxes.size(); ++i) {
        const auto& b = boxes[i];
        cv::rectangle(rgb_image,
                      cv::Point(b.x, b.y),
                      cv::Point(b.x + b.width - 1, b.y + b.height - 1),
                      red,
                      2);
        cv::putText(rgb_image,
                    std::to_string(i + 1),
                    cv::Point(b.x, std::max(14, b.y - 4)),
                    cv::FONT_HERSHEY_SIMPLEX,
                    0.45,
                    red,
                    1,
                    cv::LINE_AA);
    }
}

#else

SpotDetectionResult SpotDetector::detect(const uint8_t*,
                                         int,
                                         int,
                                         int,
                                         PixelFormat,
                                         const DetectionSettings&) {
    throw std::runtime_error("OpenCV support is disabled (UV_ENABLE_OPENCV=OFF).");
}

#endif

}  // namespace uv::core
