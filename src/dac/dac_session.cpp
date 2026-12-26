#include "dac/dac_session.h"

#include "calibration/adb_deploy.h"
#include "core/frame_marker.h"
#include "platform/device_control.h"

#ifdef UV_HAS_OPENCV
#include <opencv2/core.hpp>
#include <opencv2/imgproc.hpp>
#endif

#include <algorithm>
#include <array>
#include <cmath>
#include <ctime>
#include <iomanip>
#include <limits>
#include <sstream>

namespace uv::dac {

namespace {

uint16_t validate_code(int value) {
    if (value < 0 || value > 4095) {
        throw std::invalid_argument("设定值/输出码必须在 0..4095 范围内。");
    }
    return static_cast<uint16_t>(value);
}

uint8_t validate_mode(int value) {
    if (value != kDacModeNormal && value != kDacModeCalibrationLinear) {
        throw std::invalid_argument("无效 DAC 模式；需要支持 dac-mode-v1 的固件。");
    }
    return static_cast<uint8_t>(value);
}

bool is_valid_node_x(uint16_t x) {
    return std::find(uv::core::kDacNodeX.begin(), uv::core::kDacNodeX.end(), x) != uv::core::kDacNodeX.end();
}

std::string utc_now_iso() {
    const auto now = std::chrono::system_clock::now();
    const std::time_t tt = std::chrono::system_clock::to_time_t(now);
    std::tm gmt{};
#ifdef _WIN32
    gmtime_s(&gmt, &tt);
#else
    gmtime_r(&tt, &gmt);
#endif
    std::ostringstream oss;
    oss << std::put_time(&gmt, "%Y-%m-%dT%H:%M:%S+00:00");
    return oss.str();
}

class PlatformSetpointDevice final : public SetpointDevice {
public:
    explicit PlatformSetpointDevice(DacDeviceEndpoint ep) : ep_(std::move(ep)) {}

    std::string identity() const override { return ep_.identity; }

    uint16_t read_setpoint() override {
        auto& h = ensure_handle();
        std::string err;
        const auto val = h.read_saturation(&err);
        if (!val.has_value()) {
            throw std::runtime_error("读取 Saturation 设定值失败：" + (err.empty() ? std::string("不支持该控制项") : err));
        }
        return validate_code(*val);
    }

    void write_setpoint(uint16_t value) override {
        validate_code(value);
        auto& h = ensure_handle();
        std::string err;
        if (!h.write_saturation(static_cast<int32_t>(value), &err)) {
            throw std::runtime_error("写入 Saturation 设定值失败：" + err);
        }
    }

    uint16_t read_calibration_max() override {
        std::string err;
        const auto value = ensure_handle().read_calibration_max(&err);
        if (!value) throw std::runtime_error("读取目标机 DAC 标定上限失败：" + err);
        return *value;
    }

    uint8_t read_mode() override {
        auto& h = ensure_handle();
        std::string err;
        const auto m = h.read_mode(&err);
        if (!m.has_value()) {
            throw std::runtime_error("读取 DAC 模式失败：" + (err.empty() ? std::string("设备未响应") : err));
        }
        return validate_mode(*m);
    }

    void write_mode(uint8_t mode) override {
        validate_mode(mode);
        auto& h = ensure_handle();
        std::string err;
        if (!h.write_mode(mode, &err)) {
            throw std::runtime_error("写入 DAC 模式失败：" + err);
        }
    }

private:
    uv::platform::NativeDacHandle& ensure_handle() {
        if (!handle_) {
            std::string err;
            handle_ = uv::platform::open_native_dac_handle(ep_.device_id, &err);
            if (!handle_) {
                throw std::runtime_error("打开 DAC 控制句柄失败：" + (err.empty() ? std::string("设备不可用") : err));
            }
        }
        return *handle_;
    }

    DacDeviceEndpoint ep_;
    std::unique_ptr<uv::platform::NativeDacHandle> handle_;
};

}  // namespace

double active_brightness(const BrightnessSample& sample, bool use_roi) {
    return (use_roi && sample.has_point_source_metrics) ? sample.roi_mean : sample.mean;
}

PointSourceState evaluate_point_source(const BrightnessSample& sample,
                                       const PointSourceAnalysisOptions& opts) {
    if (!sample.has_point_source_metrics) {
        return PointSourceState::Valid;
    }
    if (sample.bright_area_ratio > opts.max_bright_area_ratio ||
        sample.largest_spot_ratio > opts.max_bright_area_ratio) {
        return PointSourceState::AreaTooLarge;
    }
    if (sample.spot_count > 1) {
        return PointSourceState::MultipleSpots;
    }
    if (sample.spot_count <= 0) {
        return PointSourceState::NoSpot;
    }
    return PointSourceState::Valid;
}

void analyze_point_source_frame(const uint8_t* gray,
                                int width,
                                int height,
                                int stride_bytes,
                                BrightnessSample& sample_out,
                                const PointSourceAnalysisOptions& opts,
                                std::optional<std::pair<double, double>> fallback_center) {
    const double saved_ts = sample_out.captured_at_sec;
    sample_out = BrightnessSample{};
    sample_out.captured_at_sec = saved_ts;

    if (!gray || width <= 0 || height <= 0) {
        return;
    }
    const int stride = (stride_bytes > 0) ? stride_bytes : width;
    const size_t total = static_cast<size_t>(width) * static_cast<size_t>(height);

    uint64_t sum = 0;
    uint64_t sum_sq = 0;
    uint64_t clip_low = 0;
    uint64_t clip_high = 0;
    std::array<uint64_t, 256> hist{};
    for (int y = 0; y < height; ++y) {
        const uint8_t* row = gray + static_cast<size_t>(y) * static_cast<size_t>(stride);
        for (int x = 0; x < width; ++x) {
            const uint8_t v = row[x];
            sum += v;
            sum_sq += static_cast<uint64_t>(v) * static_cast<uint64_t>(v);
            if (v == 0) ++clip_low;
            if (v == 255) ++clip_high;
            ++hist[v];
        }
    }

    const double n = static_cast<double>(total);
    const double mean = static_cast<double>(sum) / n;
    const double var = std::max(0.0, static_cast<double>(sum_sq) / n - mean * mean);
    sample_out.mean = mean;
    sample_out.stddev = std::sqrt(var);
    sample_out.clipped_low_ratio = static_cast<double>(clip_low) / n;
    sample_out.clipped_high_ratio = static_cast<double>(clip_high) / n;

    // Background median from histogram
    uint64_t cum = 0;
    const uint64_t half = total / 2;
    double bg_median = 0.0;
    for (int b = 0; b < 256; ++b) {
        cum += hist[static_cast<size_t>(b)];
        if (cum >= half) {
            bg_median = static_cast<double>(b);
            break;
        }
    }
    const double thresh = std::clamp(bg_median + opts.bg_delta_threshold,
                                     opts.min_threshold,
                                     opts.max_threshold);

    const auto marker = uv::core::decode_frame_marker(gray, width, height, stride, 1);
    int mx0 = 0, my0 = 0, mx1 = 0, my1 = 0;
    if (marker.has_value()) {
        mx0 = std::clamp(marker->x, 0, width);
        my0 = std::clamp(marker->y, 0, height);
        mx1 = std::clamp(marker->x + marker->width, mx0, width);
        my1 = std::clamp(marker->y + marker->height, my0, height);
    }

    int spot_count = 0;
    double largest_area = 0.0;
    double bright_area_ratio = 0.0;
    std::optional<std::pair<double, double>> primary_center;

#ifdef UV_HAS_OPENCV
    cv::Mat mat(height, width, CV_8UC1, const_cast<uint8_t*>(gray), static_cast<size_t>(stride));
    cv::Mat mask;
    cv::threshold(mat, mask, thresh, 255.0, cv::THRESH_BINARY);
    if (marker.has_value() && mx1 > mx0 && my1 > my0) {
        mask(cv::Rect(mx0, my0, mx1 - mx0, my1 - my0)).setTo(0);
    }
    const int bright_pixels = cv::countNonZero(mask);
    bright_area_ratio = static_cast<double>(bright_pixels) / n;

    cv::Mat labels, stats, centroids;
    const int label_count = cv::connectedComponentsWithStats(mask, labels, stats, centroids, 8, CV_32S);

    double best_area = -1.0;
    double best_dist_sq = std::numeric_limits<double>::infinity();
    for (int label = 1; label < label_count; ++label) {
        const int area = stats.at<int>(label, cv::CC_STAT_AREA);
        if (area < opts.min_spot_area) continue;
        ++spot_count;
        const double area_d = static_cast<double>(area);
        if (area_d > largest_area) {
            largest_area = area_d;
        }
        const double cx = centroids.at<double>(label, 0);
        const double cy = centroids.at<double>(label, 1);
        const double ref_cx = fallback_center.has_value() ? fallback_center->first : width * 0.5;
        const double ref_cy = fallback_center.has_value() ? fallback_center->second : height * 0.5;
        const double dx = cx - ref_cx;
        const double dy = cy - ref_cy;
        const double dist_sq = dx * dx + dy * dy;
        if (area_d > best_area + 1e-6 ||
            (std::abs(area_d - best_area) <= 1e-6 && dist_sq < best_dist_sq)) {
            best_area = area_d;
            best_dist_sq = dist_sq;
            primary_center = std::make_pair(cx, cy);
        }
    }
#else
    const int thresh_bin = std::clamp(static_cast<int>(std::floor(thresh)) + 1, 0, 256);
    uint64_t bright_pixels = 0;
    for (int b = thresh_bin; b < 256; ++b) {
        bright_pixels += hist[static_cast<size_t>(b)];
    }
    bright_area_ratio = static_cast<double>(bright_pixels) / n;
    if (static_cast<double>(bright_pixels) >= opts.min_spot_area) {
        spot_count = 1;
        largest_area = static_cast<double>(bright_pixels);
    }
#endif

    const double cx = primary_center.has_value()
        ? primary_center->first
        : (fallback_center.has_value() ? fallback_center->first : width * 0.5);
    const double cy = primary_center.has_value()
        ? primary_center->second
        : (fallback_center.has_value() ? fallback_center->second : height * 0.5);

    const int radius = std::max(
        opts.min_roi_radius,
        static_cast<int>(std::llround(static_cast<double>(std::min(width, height)) * opts.roi_radius_fraction)));
    const int icx = static_cast<int>(std::llround(cx));
    const int icy = static_cast<int>(std::llround(cy));
    const int x0 = std::clamp(icx - radius, 0, width - 1);
    const int y0 = std::clamp(icy - radius, 0, height - 1);
    const int x1 = std::clamp(icx + radius + 1, x0 + 1, width);
    const int y1 = std::clamp(icy + radius + 1, y0 + 1, height);

    uint64_t roi_sum = 0;
    uint64_t roi_cnt = 0;
    for (int y = y0; y < y1; ++y) {
        const uint8_t* row = gray + static_cast<size_t>(y) * static_cast<size_t>(stride);
        for (int x = x0; x < x1; ++x) {
            if (marker.has_value() && x >= mx0 && x < mx1 && y >= my0 && y < my1) {
                continue;
            }
            roi_sum += row[x];
            ++roi_cnt;
        }
    }

    sample_out.has_point_source_metrics = true;
    sample_out.spot_count = spot_count;
    sample_out.bright_area_ratio = bright_area_ratio;
    sample_out.largest_spot_ratio = largest_area / n;
    sample_out.roi_x = x0;
    sample_out.roi_y = y0;
    sample_out.roi_width = x1 - x0;
    sample_out.roi_height = y1 - y0;
    sample_out.roi_mean = (roi_cnt > 0) ? (static_cast<double>(roi_sum) / static_cast<double>(roi_cnt)) : mean;
}

std::vector<DacDeviceEndpoint> discover_dac_devices() {
    std::vector<DacDeviceEndpoint> out;
    const auto cameras = uv::platform::enumerate_usb_cameras();
    for (const auto& cam : cameras) {
        std::string err;
        auto handle = uv::platform::open_native_dac_handle(cam.device_id, &err);
        if (!handle) {
            continue;
        }
        const auto mode_opt = handle->read_mode(&err);
        if (!mode_opt.has_value()) {
            continue;
        }
        const auto sat_opt = handle->read_saturation(&err);
        if (!sat_opt.has_value() || *sat_opt < 0 || *sat_opt > 4095) {
            continue;
        }

        DacDeviceEndpoint ep;
        ep.device_id = cam.device_id;
        ep.friendly_name = cam.friendly_name;
        ep.serial_number = cam.serial_number;
        ep.vendor_id = cam.vendor_id;
        ep.product_id = cam.product_id;
        ep.current_mode = *mode_opt;
        const auto limit = handle->read_calibration_max(&err);
        if (limit && *limit > 0 && *limit <= 4095) ep.calibration_max = limit;
        ep.current_setpoint = static_cast<uint16_t>(*sat_opt);
        if (!cam.serial_number.empty()) {
            ep.identity = "usb:" + cam.serial_number;
        } else {
            const std::vector<uint8_t> id_bytes(cam.device_id.begin(), cam.device_id.end());
            ep.identity = "path:" + uv::calibration::sha256_hex(id_bytes).substr(0, 16);
        }
        out.push_back(std::move(ep));
    }
    return out;
}

std::shared_ptr<SetpointDevice> open_platform_dac_device(const DacDeviceEndpoint& endpoint) {
    return std::make_shared<PlatformSetpointDevice>(endpoint);
}

double ManualDacSession::default_monotonic_seconds() {
    return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

ManualDacSession::ManualDacSession(std::shared_ptr<SetpointDevice> target,
                                   std::shared_ptr<SetpointDevice> reference,
                                   std::map<uint16_t, uv::core::DacManualPoint>& points_store,
                                   bool confirmed,
                                   double settle_seconds,
                                   ClockFn clock,
                                   bool allow_single_target)
    : target_(std::move(target)),
      reference_(std::move(reference)),
      points_(points_store),
      settle_seconds_(settle_seconds),
      clock_(clock ? std::move(clock) : ClockFn(default_monotonic_seconds)),
      ready_at_sec_(std::numeric_limits<double>::infinity()) {
    if (!confirmed) {
        throw std::invalid_argument("必须人工确认曝光增益与场景条件。");
    }
    if (!target_) {
        throw std::invalid_argument("缺少目标设备连接。");
    }
    if (!reference_ && !allow_single_target) {
        throw std::invalid_argument("缺少目标设备或参考设备连接。");
    }
    if (target_->identity().empty()) {
        throw std::invalid_argument("目标设备身份无效。");
    }
    if (reference_) {
        if (reference_->identity().empty() || target_->identity() == reference_->identity()) {
            throw std::invalid_argument("目标设备与参考设备身份无效或重复。");
        }
    }
    if (!std::isfinite(settle_seconds_) || settle_seconds_ < 0.0) {
        throw std::invalid_argument("稳定时间必须为有限非负数。");
    }

    // Read-only backup of participating devices BEFORE any write
    original_target_mode_ = validate_mode(target_->read_mode());
    original_target_setpoint_ = validate_code(target_->read_setpoint());
    if (reference_) {
        original_reference_mode_ = validate_mode(reference_->read_mode());
        original_reference_setpoint_ = validate_code(reference_->read_setpoint());
    } else {
        original_reference_mode_ = kDacModeNormal;
        original_reference_setpoint_ = 0;
    }

    if (original_target_mode_ != kDacModeNormal ||
        (reference_ && original_reference_mode_ != kDacModeNormal)) {
        throw std::invalid_argument("检测到残留线性模式；请先点击“恢复正常模式”并确认，再开始标定。");
    }

    // Discovery can be stale. Never substitute the PU maximum for this limit.
    target_max_ = target_->read_calibration_max();
    if (target_max_ == 0 || target_max_ > 4095) {
        throw std::invalid_argument("目标机返回的 DAC 标定上限无效，请检查固件配置。");
    }
    for (const auto& entry : points_) {
        if (entry.second.y > target_max_) {
            throw std::invalid_argument("已有标定点超过目标机上限 " + std::to_string(target_max_) +
                                        "，请先备份并清空标定点。");
        }
    }

    active_ = true;
    try {
        write_and_verify_mode(*target_, kDacModeCalibrationLinear);
        check_modes();
        ready_at_sec_ = clock_() + settle_seconds_;
    } catch (const std::exception& ex) {
        const auto errs = stop();
        std::string msg = std::string("进入标定模式失败：") + ex.what() + "；";
        if (errs.empty()) {
            msg += "原输入与模式已恢复";
        } else {
            for (size_t i = 0; i < errs.size(); ++i) {
                if (i > 0) msg += "；";
                msg += errs[i];
            }
        }
        throw SessionStartError(msg, errs);
    }
}

void ManualDacSession::require_active() const {
    if (!active_) {
        throw std::runtime_error("标定已停止，需要重新连接并确认后开始。");
    }
}

void ManualDacSession::set_settle_seconds(double settle_seconds) {
    if (!std::isfinite(settle_seconds) || settle_seconds < 0.0) {
        throw std::invalid_argument("稳定时间必须为有限非负数。");
    }
    settle_seconds_ = settle_seconds;
}

void ManualDacSession::write_and_verify_setpoint(SetpointDevice& dev, uint16_t value) {
    validate_code(value);
    dev.write_setpoint(value);
    const uint16_t readback = validate_code(dev.read_setpoint());
    if (readback != value) {
        throw std::runtime_error(
            "输入读回不一致（写入 " + std::to_string(value) + "，读回 " +
            std::to_string(readback) + "），请检查 dac_source 和设备状态。");
    }
}

void ManualDacSession::write_and_verify_mode(SetpointDevice& dev, uint8_t mode) {
    validate_mode(mode);
    dev.write_mode(mode);
    const uint8_t readback = validate_mode(dev.read_mode());
    if (readback != mode) {
        throw std::runtime_error(
            "DAC 模式读回不一致（写入 " + std::to_string(mode) + "，读回 " +
            std::to_string(readback) + "）。");
    }
}

void ManualDacSession::check_modes() const {
    const uint8_t tm = validate_mode(target_->read_mode());
    if (reference_) {
        const uint8_t rm = validate_mode(reference_->read_mode());
        if (tm != kDacModeCalibrationLinear || rm != kDacModeNormal) {
            throw std::runtime_error(
                "DAC 模式变化（目标=" + std::to_string(tm) + "，参考=" + std::to_string(rm) +
                "）：目标必须为线性模式(1)，参考必须为正常模式(0)。");
        }
    } else if (tm != kDacModeCalibrationLinear) {
        throw std::runtime_error(
            "DAC 模式变化（目标=" + std::to_string(tm) + "）：目标必须为线性模式(1)。");
    }
}

void ManualDacSession::verify_modes_now() {
    require_active();
    try {
        check_modes();
    } catch (...) {
        stop();
        throw;
    }
}

void ManualDacSession::select(uint16_t x) {
    require_active();
    validate_code(x);
    if (!is_valid_node_x(x)) {
        throw std::invalid_argument("请选择固定 17 点中的参考输入。");
    }
    const auto it = points_.find(x);
    const uint16_t y = std::min(target_max_, (it != points_.end()) ? it->second.y : x);

    current_x_.reset();
    current_y_.reset();
    ready_at_sec_ = std::numeric_limits<double>::infinity();
    try {
        check_modes();
        if (reference_) {
            write_and_verify_setpoint(*reference_, x);
        }
        write_and_verify_setpoint(*target_, y);
        check_modes();
    } catch (...) {
        stop();
        throw;
    }
    current_x_ = x;
    current_y_ = y;
    ready_at_sec_ = clock_() + settle_seconds_;
}

void ManualDacSession::write_target_raw(uint16_t y) {
    require_active();
    if (y > target_max_) {
        throw std::invalid_argument("目标输出码超出标定范围 0.." + std::to_string(target_max_));
    }
    current_y_.reset();
    ready_at_sec_ = std::numeric_limits<double>::infinity();
    try {
        check_modes();
        write_and_verify_setpoint(*target_, y);
        check_modes();
    } catch (...) {
        stop();
        throw;
    }
    current_y_ = y;
    ready_at_sec_ = clock_() + settle_seconds_;
}

void ManualDacSession::write_reference_raw(uint16_t x) {
    require_active();
    validate_code(x);
    if (!reference_) {
        throw std::invalid_argument("当前为单机目标曲线模式，未连接参考设备。");
    }
    ready_at_sec_ = std::numeric_limits<double>::infinity();
    try {
        check_modes();
        write_and_verify_setpoint(*reference_, x);
        check_modes();
    } catch (...) {
        stop();
        throw;
    }
    current_x_ = x;
    ready_at_sec_ = clock_() + settle_seconds_;
}

void ManualDacSession::adjust(uint16_t y) {
    require_active();
    if (!current_x_.has_value()) {
        throw std::invalid_argument("请先选择参考点。");
    }
    write_target_raw(y);
}

void ManualDacSession::record(const BrightnessSample& reference_sample,
                              const BrightnessSample& target_sample) {
    record_with_meta(reference_sample, target_sample,
                     uv::core::DacPointSource::Manual,
                     uv::core::DacSaturationFlag::None);
}

void ManualDacSession::record_with_meta(const BrightnessSample& reference_sample,
                                        const BrightnessSample& target_sample,
                                        uv::core::DacPointSource source,
                                        uv::core::DacSaturationFlag saturation) {
    require_active();
    if (!reference_) {
        throw std::invalid_argument("单机模式请使用目标曲线记录接口。");
    }
    if (!current_x_.has_value() || !current_y_.has_value()) {
        throw std::invalid_argument("请先选择参考点并成功设置目标输入。");
    }
    try {
        check_modes();
        if (validate_code(reference_->read_setpoint()) != *current_x_ ||
            validate_code(target_->read_setpoint()) != *current_y_) {
            throw std::runtime_error("输入读回不一致，标定停止。");
        }
    } catch (...) {
        stop();
        throw;
    }

    const double now = clock_();
    for (const auto& sample : {reference_sample, target_sample}) {
        const double age = now - sample.captured_at_sec;
        if (!std::isfinite(sample.captured_at_sec) ||
            sample.captured_at_sec < ready_at_sec_ ||
            age < 0.0 || age > 2.0) {
            throw std::invalid_argument("两路画面尚未稳定、已过期或时间无效。");
        }
    }

    uv::core::DacManualPoint pt;
    pt.x = *current_x_;
    pt.y = *current_y_;
    pt.reference_mean = reference_sample.mean;
    pt.target_mean = target_sample.mean;
    pt.recorded_utc = utc_now_iso();
    pt.source = source;
    pt.saturation = saturation;
    pt.validate();
    points_[pt.x] = std::move(pt);
}

void ManualDacSession::record_target_only(double desired_brightness,
                                          const BrightnessSample& target_sample,
                                          uv::core::DacPointSource source,
                                          uv::core::DacSaturationFlag saturation) {
    require_active();
    if (!current_x_.has_value() || !current_y_.has_value()) {
        throw std::invalid_argument("请先选择设定值节点并成功设置目标输出码。");
    }
    if (!std::isfinite(desired_brightness) || desired_brightness < 0.0 || desired_brightness > 255.0) {
        throw std::invalid_argument("目标基准亮度必须在 0..255 内。");
    }
    try {
        check_modes();
        if (validate_code(target_->read_setpoint()) != *current_y_) {
            throw std::runtime_error("目标设备输入读回不一致，标定停止。");
        }
    } catch (...) {
        stop();
        throw;
    }

    const double now = clock_();
    const double age = now - target_sample.captured_at_sec;
    if (!std::isfinite(target_sample.captured_at_sec) ||
        target_sample.captured_at_sec < ready_at_sec_ ||
        age < 0.0 || age > 2.0) {
        throw std::invalid_argument("目标画面尚未稳定、已过期或时间无效。");
    }

    uv::core::DacManualPoint pt;
    pt.x = *current_x_;
    pt.y = *current_y_;
    pt.reference_mean = desired_brightness;
    pt.target_mean = target_sample.mean;
    pt.recorded_utc = utc_now_iso();
    pt.source = source;
    pt.saturation = saturation;
    pt.validate();
    points_[pt.x] = std::move(pt);
}

std::vector<std::string> ManualDacSession::stop() {
    if (!active_) {
        return restore_errors_;
    }
    active_ = false;
    current_x_.reset();
    current_y_.reset();
    ready_at_sec_ = std::numeric_limits<double>::infinity();
    restore_errors_.clear();

    struct RestoreTarget {
        const char* label;
        SetpointDevice* dev;
        uint16_t orig_setpoint;
        uint8_t orig_mode;
    };
    std::vector<RestoreTarget> targets;
    if (reference_) {
        targets.push_back({"参考", reference_.get(), original_reference_setpoint_, original_reference_mode_});
    }
    if (target_) {
        targets.push_back({"目标", target_.get(), original_target_setpoint_, original_target_mode_});
    }

    for (const auto& t : targets) {
        try {
            write_and_verify_setpoint(*t.dev, t.orig_setpoint);
        } catch (const std::exception& ex) {
            restore_errors_.push_back(std::string(t.label) + "输入恢复失败：" + ex.what());
        }
        try {
            int cur_mode = -1;
            try {
                cur_mode = validate_mode(t.dev->read_mode());
            } catch (...) {
                cur_mode = -1;
            }
            if (cur_mode != static_cast<int>(t.orig_mode)) {
                write_and_verify_mode(*t.dev, t.orig_mode);
            }
        } catch (const std::exception& ex) {
            restore_errors_.push_back(std::string(t.label) + "模式恢复失败：" + ex.what());
        }
    }
    return restore_errors_;
}

}  // namespace uv::dac
