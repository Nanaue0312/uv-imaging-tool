#include "core/metrics.h"

#include <algorithm>
#include <cmath>
#include <numeric>
#include <stdexcept>

namespace uv::core {

double percentile(const std::vector<int>& values, double probability) {
    if (values.empty()) {
        return 0.0;
    }
    std::vector<int> ordered = values;
    std::sort(ordered.begin(), ordered.end());
    const double position = static_cast<double>(ordered.size() - 1) * probability;
    const auto lower = static_cast<size_t>(std::floor(position));
    const auto upper = static_cast<size_t>(std::ceil(position));
    if (lower == upper) {
        return static_cast<double>(ordered[lower]);
    }
    const double fraction = position - static_cast<double>(lower);
    return static_cast<double>(ordered[lower]) +
           static_cast<double>(ordered[upper] - ordered[lower]) * fraction;
}

double average_spots_per_frame_group(const std::vector<int>& counts, int frames_per_group) {
    if (frames_per_group < 1) {
        throw std::invalid_argument("每组帧数必须大于 0。");
    }
    if (counts.empty()) {
        return 0.0;
    }

    int64_t total_sum = 0;
    size_t group_count = 0;
    const auto step = static_cast<size_t>(frames_per_group);
    for (size_t start = 0; start < counts.size(); start += step) {
        const size_t end = std::min(counts.size(), start + step);
        for (size_t i = start; i < end; ++i) {
            total_sum += counts[i];
        }
        ++group_count;
    }
    return static_cast<double>(total_sum) / static_cast<double>(group_count);
}

RecordingMetrics calculate_metrics(const std::vector<FrameRecord>& records,
                                   std::optional<double> duration_seconds,
                                   std::optional<double> source_fps,
                                   int spike_threshold) {
    if (spike_threshold < 1) {
        throw std::invalid_argument("尖峰阈值必须大于 0。");
    }

    std::vector<int> counts;
    counts.reserve(records.size());
    std::vector<int> nonzero_counts;
    int spike_frames = 0;
    int64_t total_spots = 0;
    double measured_duration = 0.0;

    for (const auto& rec : records) {
        counts.push_back(rec.spot_count);
        if (rec.spot_count > 0) {
            nonzero_counts.push_back(rec.spot_count);
        }
        if (rec.spot_count >= spike_threshold) {
            ++spike_frames;
        }
        total_spots += rec.spot_count;
        measured_duration = std::max(measured_duration, rec.elapsed_seconds);
    }

    const int total_frames = static_cast<int>(counts.size());
    const int active_frames = static_cast<int>(nonzero_counts.size());
    const double fps = std::max(0.0, source_fps.value_or(0.0));
    const double requested_duration = duration_seconds.has_value() ? std::max(0.0, *duration_seconds) : 0.0;

    double duration = 0.0;
    double spots_per_second = 0.0;
    double spots_per_minute = 0.0;

    if (fps > 0.0 && total_frames > 0) {
        duration = static_cast<double>(total_frames) / fps;
        // Match Python's round() behavior for standard FPS values
        const int frames_per_second = std::max(1, static_cast<int>(std::llround(fps)));
        spots_per_second = average_spots_per_frame_group(counts, frames_per_second);
        spots_per_minute = average_spots_per_frame_group(counts, frames_per_second * 60);
    } else {
        duration = requested_duration > 0.0 ? requested_duration : measured_duration;
        spots_per_second = duration > 0.0 ? static_cast<double>(total_spots) / duration : 0.0;
        spots_per_minute = duration > 0.0 ? static_cast<double>(total_spots) * 60.0 / duration : 0.0;
    }

    RecordingMetrics m;
    m.total_frames = total_frames;
    m.active_frames = active_frames;
    m.active_rate = total_frames > 0 ? static_cast<double>(active_frames) / total_frames : 0.0;
    m.nonzero_median = percentile(nonzero_counts, 0.5);
    m.nonzero_p95 = percentile(nonzero_counts, 0.95);
    m.spike_threshold = spike_threshold;
    m.spike_frames = spike_frames;
    m.spike_rate = total_frames > 0 ? static_cast<double>(spike_frames) / total_frames : 0.0;
    m.duration_seconds = duration;
    m.source_fps = fps;
    m.total_spots = total_spots;
    m.spots_per_second = spots_per_second;
    m.spots_per_minute = spots_per_minute;
    return m;
}

}  // namespace uv::core
