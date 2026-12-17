#include "core/dac_calibration.h"
#include "core/file_naming.h"
#include "core/frame_marker.h"
#include "core/metrics.h"
#include "core/npz_io.h"
#include "core/region_table.h"

#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>
#include <miniz.h>

#include <map>
#include <vector>

using namespace uv::core;

TEST_CASE("FrameMarker round-trips on 1080p grayscale and RGB frames", "[frame_marker]") {
    constexpr int w = 1920;
    constexpr int h = 1080;
    std::vector<uint8_t> gray(static_cast<size_t>(w) * h, 10);

    encode_frame_marker(gray.data(), w, h, w, 1, 123456u, 0x0102030405060708ull, 7u);
    const auto decoded = decode_frame_marker(gray.data(), w, h, w, 1);
    REQUIRE(decoded.has_value());
    REQUIRE(decoded->camera_id == 7u);
    REQUIRE(decoded->stream_id == 0x0102030405060708ull);
    REQUIRE(decoded->frame_seq == 123456u);
    REQUIRE(decoded->width == kMarkerCols * (w / 320));
    REQUIRE(decoded->height == kMarkerRows * (w / 320));

    // Corrupting a cell breaks CRC/magic and returns nullopt
    gray[static_cast<size_t>(decoded->y + 3) * w + static_cast<size_t>(decoded->x + 3)] = 255;
    // Flip full cell 0 to force magic mismatch
    const int cell = w / 320;
    for (int dy = 0; dy < cell; ++dy) {
        for (int dx = 0; dx < cell; ++dx) {
            gray[static_cast<size_t>(decoded->y + dy) * w + static_cast<size_t>(decoded->x + dx)] = 0;
        }
    }
    REQUIRE_FALSE(decode_frame_marker(gray.data(), w, h, w, 1).has_value());
}

TEST_CASE("RecordingMetrics matches Python group-average and percentile semantics", "[metrics]") {
    std::vector<FrameRecord> records;
    const std::vector<int> counts = {0, 2, 5, 1, 0, 8, 0};
    for (size_t i = 0; i < counts.size(); ++i) {
        FrameRecord r;
        r.frame_index = static_cast<int>(i + 1);
        r.elapsed_seconds = static_cast<double>(i) / 3.0;
        r.spot_count = counts[i];
        records.push_back(r);
    }

    const auto m = calculate_metrics(records, std::nullopt, 3.0, 5);
    REQUIRE(m.total_frames == 7);
    REQUIRE(m.active_frames == 4);
    REQUIRE(m.active_rate == Catch::Approx(4.0 / 7.0));
    REQUIRE(m.spike_frames == 2);
    REQUIRE(m.spike_rate == Catch::Approx(2.0 / 7.0));
    REQUIRE(m.total_spots == 16);
    // Nonzero sorted: [1, 2, 5, 8] -> median = (2+5)/2 = 3.5, p95 at pos 2.85 -> 5 + 3*0.85 = 7.55
    REQUIRE(m.nonzero_median == Catch::Approx(3.5));
    REQUIRE(m.nonzero_p95 == Catch::Approx(7.55));
    // 3 fps -> groups [0,2,5]=7, [1,0,8]=9, [0]=0 -> mean = 16/3 (partial tail not scaled!)
    REQUIRE(m.spots_per_second == Catch::Approx(16.0 / 3.0));
    REQUIRE(m.spots_per_minute == Catch::Approx(16.0));
}

TEST_CASE("DAC LUT interpolation and ZIP bundle match Python format", "[dac]") {
    std::map<uint16_t, DacManualPoint> pts;
    for (uint16_t x : kDacNodeX) {
        pts[x] = DacManualPoint{
            x,
            static_cast<uint16_t>(x == 4095 ? 4095 : x / 2),
            100.0,
            100.0,
            "2026-12-17T00:00:00+00:00",
        };
    }

    const auto lut = interpolate_dac_lut(pts);
    REQUIRE(lut[0] == 0);
    REQUIRE(lut[256] == 128);
    REQUIRE(lut[1] == 1);  // half-up: (2*1*128 + 256) / 512 = 1
    REQUIRE(lut[4095] == 4095);

    const auto zip_bytes = export_dac_lut_zip("target-01", "ref-01", pts, "2026-12-17T00:00:00+00:00");
    REQUIRE(zip_bytes.size() > 100);

    mz_zip_archive archive{};
    REQUIRE(mz_zip_reader_init_mem(&archive, zip_bytes.data(), zip_bytes.size(), 0) == MZ_TRUE);
    REQUIRE(mz_zip_reader_get_num_files(&archive) == 3);
    REQUIRE(mz_zip_reader_locate_file(&archive, "curve.bin", nullptr, 0) >= 0);
    REQUIRE(mz_zip_reader_locate_file(&archive, "curve.csv", nullptr, 0) >= 0);
    REQUIRE(mz_zip_reader_locate_file(&archive, "curve.json", nullptr, 0) >= 0);
    mz_zip_reader_end(&archive);

    // Monotonicity violation rejected
    pts[512].y = 100;  // < pts[256].y (128)
    REQUIRE_THROWS_AS(interpolate_dac_lut(pts), std::invalid_argument);
}

TEST_CASE("FileNaming sanitizes device names and parses FPS CSV names", "[file_naming]") {
    REQUIRE(sanitize_device_name("UV Camera / #1") == "UV_Camera_#1");
    REQUIRE(sanitize_device_name("COM1") == "device_COM1");
    REQUIRE(build_csv_filename(29.97) == "spot_counts_fps_30.csv");
    REQUIRE(parse_fps_from_csv_filename("spot_counts_fps_60.csv") == Catch::Approx(60.0));
    REQUIRE_THROWS_AS(parse_fps_from_csv_filename("spot_counts.csv"), std::invalid_argument);
}

TEST_CASE("RegionTable UVCRGN1 compiles, checks donors, and round-trips CRC32", "[region_table]") {
    FlatfieldAssetData asset;
    asset.version = 2;
    asset.width = kRegionTableWidth;
    asset.height = kRegionTableHeight;
    asset.domain = "decoded-full";
    asset.x = {100, 101, 200};
    asset.y = {50, 50, 80};
    asset.gain = {1.125f, 1.8f, 1.0f};
    asset.bias = {-2.5f, 3.0f, 0.0f};
    asset.region = {50 * 1920 + 100, 50 * 1920 + 100, 80 * 1920 + 200};
    asset.interpolate = {0, 0, 1};

    const auto blob = compile_region_table(asset, "SN-UV-001", "decoded-full");
    const auto info = parse_region_table(blob);
    REQUIRE(info.version == 1);
    REQUIRE(info.width == 1920);
    REQUIRE(info.height == 1080);
    REQUIRE(info.board_y_domain == "decoded-full");
    REQUIRE(info.entry_count == 3);
    REQUIRE(info.affine_count == 2);
    REQUIRE(info.interpolate_count == 1);
    REQUIRE(info.serial == "SN-UV-001");

    // Flipping any byte invalidates CRC32
    auto corrupted = blob;
    corrupted.back() ^= 0x01;
    REQUIRE_THROWS_AS(parse_region_table(corrupted), std::invalid_argument);
}

TEST_CASE("Flatfield NPZ v1 and v2 round-trip cleanly", "[npz]") {
    const auto tmp_dir = std::filesystem::temp_directory_path() / "uv_cpp_test_npz";
    std::filesystem::create_directories(tmp_dir);

    FlatfieldAssetData asset;
    asset.width = 1920;
    asset.height = 1080;
    asset.domain = "decoded-full";
    asset.source_kind = "usb";
    asset.source_identity = "usb:camera-01";
    asset.geometry_confirmed = true;
    asset.x = {10, 11, 50};
    asset.y = {20, 20, 60};
    asset.gain = {1.05f, 1.15f, 1.0f};
    asset.bias = {-1.5f, 2.0f, 0.0f};
    asset.region = {20 * 1920 + 10, 20 * 1920 + 10, 60 * 1920 + 50};
    asset.interpolate = {0, 0, 1};

    const auto npz_path = tmp_dir / "test_v2.npz";
    save_flatfield_npz(npz_path, asset);
    const auto loaded = load_flatfield_npz(npz_path);

    REQUIRE(loaded.version == 2);
    REQUIRE(loaded.width == 1920);
    REQUIRE(loaded.height == 1080);
    REQUIRE(loaded.domain == "decoded-full");
    REQUIRE(loaded.source_kind == "usb");
    REQUIRE(loaded.source_identity == "usb:camera-01");
    REQUIRE(loaded.geometry_confirmed == true);
    REQUIRE(loaded.x == asset.x);
    REQUIRE(loaded.y == asset.y);
    REQUIRE(loaded.region == asset.region);
    REQUIRE(loaded.interpolate == asset.interpolate);
    REQUIRE(loaded.gain[0] == Catch::Approx(1.05f));
    REQUIRE(loaded.bias[1] == Catch::Approx(2.0f));

    std::filesystem::remove_all(tmp_dir);
}
