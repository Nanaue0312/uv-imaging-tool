#pragma once

#include "core/models.h"

#include <optional>
#include <vector>

namespace uv::core {

inline constexpr int kDefaultSpikeThreshold = 5;

struct RecordingMetrics {
    int total_frames = 0;
    int active_frames = 0;
    double active_rate = 0.0;
    double nonzero_median = 0.0;
    double nonzero_p95 = 0.0;
    int spike_threshold = kDefaultSpikeThreshold;
    int spike_frames = 0;
    double spike_rate = 0.0;
    double duration_seconds = 0.0;
    double source_fps = 0.0;
    int64_t total_spots = 0;
    double spots_per_second = 0.0;
    double spots_per_minute = 0.0;
};

double percentile(const std::vector<int>& values, double probability);
double average_spots_per_frame_group(const std::vector<int>& counts, int frames_per_group);

RecordingMetrics calculate_metrics(const std::vector<FrameRecord>& records,
                                   std::optional<double> duration_seconds = std::nullopt,
                                   std::optional<double> source_fps = std::nullopt,
                                   int spike_threshold = kDefaultSpikeThreshold);

}  // namespace uv::core
