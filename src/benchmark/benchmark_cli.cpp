#include "benchmark/benchmark_cli.h"

#include "core/models.h"
#include "core/spot_detector.h"
#include "media/session_recorder.h"

#include <nlohmann/json.hpp>

#include <algorithm>
#include <chrono>
#include <cstring>
#include <filesystem>
#include <iostream>
#include <string>
#include <vector>

#ifdef UV_HAS_OPENCV
#include <opencv2/core.hpp>
#endif

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <psapi.h>
#elif defined(__APPLE__)
#include <mach/mach.h>
#endif

namespace uv::benchmark {

namespace {

uint64_t current_rss_bytes() {
#ifdef _WIN32
    PROCESS_MEMORY_COUNTERS pmc{};
    if (GetProcessMemoryInfo(GetCurrentProcess(), &pmc, sizeof(pmc))) {
        return static_cast<uint64_t>(pmc.WorkingSetSize);
    }
    return 0;
#elif defined(__APPLE__)
    mach_task_basic_info_data_t info{};
    mach_msg_type_number_t count = MACH_TASK_BASIC_INFO_COUNT;
    if (task_info(mach_task_self(), MACH_TASK_BASIC_INFO,
                  reinterpret_cast<task_info_t>(&info), &count) == KERN_SUCCESS) {
        return static_cast<uint64_t>(info.resident_size);
    }
    return 0;
#else
    return 0;
#endif
}

struct StageStats {
    int samples = 0;
    double total_sec = 0.0;
    double max_sec = 0.0;

    void record(double sec) {
        ++samples;
        total_sec += sec;
        max_sec = std::max(max_sec, sec);
    }

    nlohmann::json to_json() const {
        return {
            {"samples", samples},
            {"total_seconds", total_sec},
            {"mean_ms", samples > 0 ? (1000.0 * total_sec / static_cast<double>(samples)) : 0.0},
            {"max_ms", 1000.0 * max_sec},
        };
    }
};

}  // namespace

int run_benchmark_cli(int argc, char** argv) {
    int frames = 300;
    int width = 1920;
    int height = 1080;
    int opencv_threads = 1;
    std::string mode = "monitor";
    bool record_video = false;
    std::string video_encoder = "auto";
    std::filesystem::path output_dir;

    for (int i = 1; i < argc; ++i) {
        const std::string arg = argv[i];
        auto next = [&]() -> std::string {
            return (i + 1 < argc) ? std::string(argv[++i]) : std::string();
        };
        if (arg == "--frames") frames = std::max(1, std::stoi(next()));
        else if (arg == "--width") width = std::max(64, std::stoi(next()));
        else if (arg == "--height") height = std::max(64, std::stoi(next()));
        else if (arg == "--mode") mode = next();
        else if (arg == "--record-video") record_video = true;
        else if (arg == "--video-encoder") video_encoder = next();
        else if (arg == "--output") output_dir = next();
        else if (arg == "--opencv-threads") opencv_threads = std::max(1, std::stoi(next()));
    }

#ifdef UV_HAS_OPENCV
    cv::setNumThreads(opencv_threads);
#endif

    if (mode == "record" && output_dir.empty()) {
        output_dir = std::filesystem::temp_directory_path() / "uv_cpp_benchmark_out";
    }

    // Pre-generate 8 synthetic 1080p grayscale frames with realistic bright spots
    constexpr int kTemplateCount = 8;
    std::vector<std::vector<uint8_t>> templates(kTemplateCount);
    for (int t = 0; t < kTemplateCount; ++t) {
        templates[t].assign(static_cast<size_t>(width) * static_cast<size_t>(height), 18);
        for (int s = 0; s < 5; ++s) {
            const int cx = 120 + ((t * 97 + s * 311) % std::max(1, width - 240));
            const int cy = 100 + ((t * 61 + s * 173) % std::max(1, height - 200));
            for (int dy = -2; dy <= 2; ++dy) {
                std::memset(
                    templates[t].data() + static_cast<size_t>(cy + dy) * static_cast<size_t>(width) + (cx - 2),
                    250, 5);
            }
        }
    }

    uv::core::DetectionSettings settings;
    uv::core::SpotDetector detector;

    std::unique_ptr<uv::media::SessionRecorder> recorder;
    if (mode == "record") {
        uv::media::SessionOptions opts;
        opts.output_root = output_dir;
        opts.settings = settings;
        opts.device_name = "benchmark";
        opts.source_fps = 30.0;
        opts.record_video = record_video;
        opts.video_encoder_mode = video_encoder;
        opts.frame_image_policy = "spots_only";
        recorder = std::make_unique<uv::media::SessionRecorder>(opts);
        if (record_video) {
            recorder->prepare_video_writer(width, height);
        }
    }

    StageStats detect_stats;
    StageStats record_stats;
    std::vector<uint8_t> rgb_scratch;
    if (recorder) {
        rgb_scratch.resize(static_cast<size_t>(width) * static_cast<size_t>(height) * 3ULL);
    }

    int64_t total_spots = 0;
    const auto t_start = std::chrono::steady_clock::now();

    for (int f = 0; f < frames; ++f) {
        const auto& gray = templates[static_cast<size_t>(f % kTemplateCount)];

        const auto td0 = std::chrono::steady_clock::now();
        const auto det = detector.detect(
            gray.data(), width, height, width, uv::core::PixelFormat::Gray8, settings);
        detect_stats.record(std::chrono::duration<double>(std::chrono::steady_clock::now() - td0).count());
        total_spots += det.spot_count;

        if (recorder) {
            const auto tr0 = std::chrono::steady_clock::now();
            recorder->append(
                det.spot_count,
                gray.data(),
                width,
                height,
                width,
                1,
                det.spot_coordinates(),
                std::nullopt,
                std::nullopt,
                det.device_marker_checked);
            record_stats.record(std::chrono::duration<double>(std::chrono::steady_clock::now() - tr0).count());
        }
    }

    if (recorder) {
        recorder->stop("benchmark", std::make_pair(width, height), "completed", "benchmark");
    }

    const double elapsed = std::chrono::duration<double>(std::chrono::steady_clock::now() - t_start).count();

    nlohmann::json report;
    report["runtime"] = "cpp-qt6";
    report["mode"] = mode;
    report["record_video"] = record_video;
    report["frames"] = frames;
    report["dimensions"] = nlohmann::json::array({width, height});
    report["opencv_threads"] = opencv_threads;
    report["total_spots"] = total_spots;
    report["elapsed_seconds"] = elapsed;
    report["throughput_fps"] = static_cast<double>(frames) / std::max(elapsed, 1e-9);
    report["rss_bytes"] = current_rss_bytes();
    report["stages"] = {
        {"detect", detect_stats.to_json()},
        {"record", record_stats.to_json()},
    };
    if (recorder) {
        const auto& ei = recorder->encode_info();
        report["encode_info"] = {
            {"state", ei.state},
            {"backend", ei.backend},
            {"codec", ei.codec},
            {"pixel_format", ei.pixel_format},
            {"color_range", ei.color_range},
            {"reason", ei.reason},
        };
    }

    std::cout << report.dump(2) << std::endl;
    return 0;
}

}  // namespace uv::benchmark
