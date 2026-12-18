#include "core/frame_marker.h"
#include "core/spot_detector.h"
#include "media/ffmpeg_decoder.h"
#include "media/recording_types.h"
#include "media/session_recorder.h"

#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>
#include <nlohmann/json.hpp>

#include <cstring>
#include <filesystem>
#include <fstream>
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
    REQUIRE(loaded.records[1].image_path.empty());
    REQUIRE(loaded.records[1].device_stream_id == 77ull);
    REQUIRE(loaded.records[1].device_frame_seq == 12u);
    REQUIRE(loaded.records[1].spot_coordinates.size() == 2);
    REQUIRE(loaded.records[1].spot_coordinates[0].first == Catch::Approx(10.5));
    REQUIRE_FALSE(std::filesystem::exists(out_dir / "frames"));

    // Verify performance stages are persisted in session.json
    {
        std::ifstream in(out_dir / "session.json");
        REQUIRE(in.good());
        const auto j = nlohmann::json::parse(in);
        REQUIRE(j.contains("performance"));
        REQUIRE(j["performance"]["frames_recorded"] == 2);
        REQUIRE(j["performance"]["frames_dropped"] == 0);
        REQUIRE(j["performance"]["stages"]["csv_write"]["samples"] == 2);
        REQUIRE(j["performance"]["stages"]["append_total"]["samples"] == 2);
        REQUIRE_FALSE(j["performance"]["stages"].contains("jpeg_write"));
    }

    std::filesystem::remove_all(tmp);
}

TEST_CASE("SessionRecorder persists overflow diagnostics and failed status", "[recording]") {
    const auto tmp = std::filesystem::temp_directory_path() / "uv_cpp_test_session_overflow";
    std::filesystem::remove_all(tmp);
    std::filesystem::create_directories(tmp);

    SessionOptions opts;
    opts.output_root = tmp;
    opts.device_name = "OverflowCam";
    opts.source_fps = 30.0;
    opts.record_video = false;

    std::vector<uint8_t> rgb(64 * 64 * 3, 15);
    std::filesystem::path out_dir;
    {
        SessionRecorder rec(opts);
        out_dir = rec.output_directory();
        rec.append(0, rgb.data(), 64, 64, 64 * 3, 3, {}, std::nullopt, std::nullopt, true, 0.00);
        RecordingOverflowSnapshot ov;
        ov.queue_depth = 32;
        ov.queue_capacity = 32;
        ov.saved_frames = 1;
        ov.rejected_frame_seq = 34;
        ov.elapsed_seconds = 1.25;
        ov.active_stage = "video_write";
        rec.set_queue_diagnostics(32, 32, 3, ov);
        const auto summary = rec.stop(
            "OverflowCam", std::make_pair(64, 64), "failed", "usb", nullptr, "queue full");
        REQUIRE(summary.status == "failed");
        REQUIRE(summary.dropped_frames == 3);
        REQUIRE(summary.failure_reason == "queue full");
    }

    const auto loaded = load_recording(out_dir);
    REQUIRE(loaded.status == "failed");
    {
        std::ifstream in(out_dir / "session.json");
        const auto j = nlohmann::json::parse(in);
        REQUIRE(j["status"] == "failed");
        REQUIRE(j["dropped_frames"] == 3);
        REQUIRE(j["error"] == "queue full");
        REQUIRE(j["performance"]["max_queue_depth"] == 32);
        REQUIRE(j["performance"]["queue_capacity"] == 32);
        REQUIRE(j["performance"]["overflow"]["active_stage"] == "video_write");
        REQUIRE(j["performance"]["overflow"]["rejected_frame_seq"] == 34);
    }

    std::filesystem::remove_all(tmp);
}

#ifdef UV_HAS_FFMPEG
TEST_CASE("VideoEncoder preserves wall-clock duration for variable-FPS timestamps", "[recording][video]") {
    const auto tmp = std::filesystem::temp_directory_path() / "uv_cpp_test_vfr_encoder";
    std::filesystem::remove_all(tmp);
    std::filesystem::create_directories(tmp);

    // Simulate a camera opened at 16.5 FPS that later speeds up to 30 FPS over 3.0 seconds
    // (20 frames @ ~16.67 FPS covering 0..1.2s, then 54 frames @ 30 FPS covering 1.2..3.0s).
    VideoEncoder enc;
    std::string err;
    REQUIRE(enc.open(tmp / "vfr_test", 160, 120, 16.5, "software", &err));

    std::vector<uint8_t> rgb(160 * 120 * 3, 24);
    double t = 0.0;
    for (int i = 0; i < 20; ++i) {
        rgb[0] = static_cast<uint8_t>(i * 5);
        REQUIRE(enc.write_frame(rgb.data(), 160, 120, 160 * 3, 3, &err, t));
        t += 0.06;
    }
    for (int i = 0; i < 54; ++i) {
        rgb[0] = static_cast<uint8_t>(100 + i * 2);
        REQUIRE(enc.write_frame(rgb.data(), 160, 120, 160 * 3, 3, &err, t));
        t += (1.0 / 30.0);
    }
    const auto out_mp4 = enc.output_path();
    REQUIRE(enc.close(&err));
    REQUIRE(std::filesystem::is_regular_file(out_mp4));

    FfmpegDecoder dec;
    REQUIRE(dec.open_file(out_mp4, false, &err));
    DecodedFrame f;
    int count = 0;
    double last_pts = 0.0;
    bool eof = false;
    while (dec.read_frame(f, false, &eof, &err)) {
        last_pts = f.pts_seconds;
        ++count;
    }
    dec.close();
    REQUIRE(count == 74);
    // Previously 74 frames @ fixed 16.5 fps would have stretched to ~4.48s;
    // with wall-clock PTS it must stay close to ~2.97s.
    REQUIRE(last_pts == Catch::Approx(2.967).margin(0.08));

    // Timestamp-guided random extraction near t=2.0s should hit the expected frame cleanly
    auto extracted = FfmpegDecoder::extract_frame_rgb(out_mp4, 45, 2.0);
    REQUIRE(extracted.has_value());
    REQUIRE(extracted->pts_seconds == Catch::Approx(2.0).margin(0.1));

    std::filesystem::remove_all(tmp);
}

TEST_CASE("SessionRecorder links source_video_path for offline analysis", "[recording]") {
    const auto tmp = std::filesystem::temp_directory_path() / "uv_cpp_test_source_video_link";
    std::filesystem::remove_all(tmp);
    std::filesystem::create_directories(tmp);

    const auto fake_vid = tmp / "input_clip.mp4";
    {
        std::ofstream f(fake_vid, std::ios::binary);
        f << "stub";
    }

    SessionOptions opts;
    opts.output_root = tmp;
    opts.device_name = "OfflineClip";
    opts.source_fps = 30.0;
    opts.record_video = false;
    opts.source_video_path = fake_vid;

    std::filesystem::path out_dir;
    {
        SessionRecorder rec(opts);
        out_dir = rec.output_directory();
        const auto r1 = rec.append(5, nullptr, 64, 64, 0, 0, {{10.0, 10.0}},
                                   std::nullopt, std::nullopt, false, 0.0);
        REQUIRE(r1.image_path.empty());
        const auto summary = rec.stop("OfflineClip", std::make_pair(64, 64), "completed", "video_file");
        REQUIRE(summary.status == "completed");
    }

    REQUIRE_FALSE(std::filesystem::exists(out_dir / "frames"));
    const auto resolved = resolve_session_video_path(out_dir);
    REQUIRE(resolved.has_value());
    REQUIRE(std::filesystem::equivalent(*resolved, fake_vid));

    std::filesystem::remove_all(tmp);
}

TEST_CASE("SessionRecorder names video after session directory (<timestamp>_<device>.mp4)", "[recording][video]") {
    const auto tmp = std::filesystem::temp_directory_path() / "uv_cpp_test_session_video_naming";
    std::filesystem::remove_all(tmp);
    std::filesystem::create_directories(tmp);

    SessionOptions opts;
    opts.output_root = tmp;
    opts.device_name = "Cam.v1";
    opts.source_fps = 30.0;
    opts.record_video = true;
    opts.video_encoder_mode = "software";

    std::vector<uint8_t> rgb(160 * 120 * 3, 40);
    std::filesystem::path out_dir;
    {
        SessionRecorder rec(opts);
        out_dir = rec.output_directory();
        REQUIRE(rec.prepare_video_writer(160, 120));
        rec.append(0, rgb.data(), 160, 120, 160 * 3, 3, {}, std::nullopt, std::nullopt, false, 0.0);
        rec.append(1, rgb.data(), 160, 120, 160 * 3, 3, {{10.0, 20.0}}, std::nullopt, std::nullopt, false, 0.033);
        const auto summary = rec.stop("Cam.v1", std::make_pair(160, 120), "completed", "usb");
        REQUIRE(summary.total_frames == 2);
    }

    const std::string expected_video = out_dir.filename().string() + ".mp4";
    REQUIRE(std::filesystem::is_regular_file(out_dir / expected_video));
    REQUIRE_FALSE(std::filesystem::exists(out_dir / "recording.mp4"));

    const auto loaded = load_recording(out_dir);
    REQUIRE(loaded.video_path.has_value());
    REQUIRE(loaded.video_path->filename().string() == expected_video);

    // Fallback resolution without session.json should still find <session_dir>.mp4
    std::filesystem::remove(out_dir / "session.json");
    const auto fallback = resolve_session_video_path(out_dir);
    REQUIRE(fallback.has_value());
    REQUIRE(fallback->filename().string() == expected_video);

    std::filesystem::remove_all(tmp);
}
#endif
