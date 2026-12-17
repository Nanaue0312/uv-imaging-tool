#include "core/frame_marker.h"
#include "core/spot_detector.h"
#include "media/ffmpeg_decoder.h"
#include "media/recording_types.h"
#include "media/session_recorder.h"

#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>

#include <cstring>
#include <filesystem>
#include <vector>

using namespace uv::core;
using namespace uv::media;

TEST_CASE("RTSP label sanitizer strips credentials, query, and path", "[media]") {
    REQUIRE(FfmpegDecoder::sanitize_rtsp_label("rtsp://admin:secret123@192.168.1.55:554/stream1?token=abc") ==
            "RTSP (192.168.1.55:554)");
    REQUIRE(FfmpegDecoder::sanitize_rtsp_label("rtsp://10.0.0.8/live") == "RTSP (10.0.0.8)");
    REQUIRE(FfmpegDecoder::sanitize_rtsp_label("rtsps://user:p@ss@cam.local:8554/main") ==
            "RTSP (cam.local:8554)");
}

#ifdef UV_HAS_OPENCV
TEST_CASE("SpotDetector detects synthetic spots and ignores FrameMarker corner", "[spot_detector]") {
    constexpr int w = 1280;
    constexpr int h = 720;
    std::vector<uint8_t> gray(static_cast<size_t>(w) * h, 12);

    // Draw two 5x5 bright spots (area = 25)
    auto draw_spot = [&](int cx, int cy) {
        for (int dy = -2; dy <= 2; ++dy) {
            std::memset(gray.data() + static_cast<size_t>(cy + dy) * w + (cx - 2), 252, 5);
        }
    };
    draw_spot(180, 90);
    draw_spot(420, 210);

    // Encode a valid FrameMarker at bottom-left; its bright cells must NOT be counted as spots
    encode_frame_marker(gray.data(), w, h, w, 1, 99u, 0x1122334455667788ull, 2u);

    DetectionSettings settings;
    settings.white_threshold = 200;
    settings.min_spot_area = 5;
    settings.max_spot_area = 200;
    settings.blur_kernel_size = 1;
    settings.morphology_kernel_size = 1;

    SpotDetector detector;
    const auto res = detector.detect(gray.data(), w, h, w, PixelFormat::Gray8, settings);
    REQUIRE(res.spot_count == 2);
    REQUIRE(res.bounding_boxes.size() == 2);
    REQUIRE(res.device_marker.has_value());
    REQUIRE(res.device_marker->frame_seq == 99u);
    REQUIRE(res.device_marker->stream_id == 0x1122334455667788ull);
}
#endif

TEST_CASE("SessionRecorder writes CSV/session.json and ResultLoader reads them back", "[recording]") {
    const auto tmp = std::filesystem::temp_directory_path() / "uv_cpp_test_session_rec";
    std::filesystem::remove_all(tmp);
    std::filesystem::create_directories(tmp);

    SessionOptions opts;
    opts.output_root = tmp;
    opts.device_name = "TestCam";
    opts.source_fps = 30.0;
    opts.record_video = false;
    opts.export_spot_coordinates = true;
    opts.frame_image_policy = "spots_only";

    std::vector<uint8_t> rgb(64 * 64 * 3, 20);
    std::filesystem::path out_dir;
    {
        SessionRecorder rec(opts);
        out_dir = rec.output_directory();
        rec.append(0, rgb.data(), 64, 64, 64 * 3, 3, {}, std::nullopt, std::nullopt, true, 0.00);
        rec.append(2, rgb.data(), 64, 64, 64 * 3, 3, {{10.5, 20.5}, {30.0, 40.0}}, 77ull, 12u, true, 0.033);
        const auto summary = rec.stop("TestCam", std::make_pair(64, 64), "completed", "usb");
        REQUIRE(summary.total_frames == 2);
        REQUIRE(std::filesystem::is_regular_file(summary.csv_path));
        REQUIRE(std::filesystem::is_regular_file(summary.session_path));
    }

    const auto loaded = load_recording(out_dir);
    REQUIRE(loaded.records.size() == 2);
    REQUIRE(loaded.source_fps.has_value());
    REQUIRE(*loaded.source_fps == Catch::Approx(30.0));
    REQUIRE(loaded.records[0].spot_count == 0);
    REQUIRE(loaded.records[0].image_path.empty());
    REQUIRE(loaded.records[1].spot_count == 2);
    REQUIRE(loaded.records[1].device_stream_id == 77ull);
    REQUIRE(loaded.records[1].device_frame_seq == 12u);
    REQUIRE(loaded.records[1].spot_coordinates.size() == 2);
    REQUIRE(loaded.records[1].spot_coordinates[0].first == Catch::Approx(10.5));
#ifdef UV_HAS_OPENCV
    REQUIRE(loaded.records[1].image_path == "frames/frame_000002.jpg");
    REQUIRE(std::filesystem::is_regular_file(out_dir / loaded.records[1].image_path));
#endif

    std::filesystem::remove_all(tmp);
}
