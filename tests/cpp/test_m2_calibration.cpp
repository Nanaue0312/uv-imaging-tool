#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>

#include "calibration/adb_deploy.h"
#include "calibration/flatfield.h"
#include "calibration/frame_capture.h"
#include "core/npz_io.h"
#include "core/region_table.h"
#include "media/ffmpeg_decoder.h"

#include <nlohmann/json.hpp>

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <map>
#include <vector>

namespace {

std::filesystem::path make_temp_dir(const std::string& tag) {
    auto p = std::filesystem::temp_directory_path() / ("uv_m2_test_" + tag + "_" + uv::calibration::random_hex_12());
    std::filesystem::create_directories(p);
    return p;
}

void write_synthetic_dataset(const std::filesystem::path& dir,
                             int width,
                             int height,
                             int num_frames,
                             uint8_t base_level,
                             bool with_defects) {
    std::filesystem::create_directories(dir);
    nlohmann::json frames = nlohmann::json::array();
    for (int f = 0; f < num_frames; ++f) {
        std::vector<uint8_t> rgb(static_cast<size_t>(width) * static_cast<size_t>(height) * 3u, base_level);
        if (with_defects) {
            // 1) Dead pixel at (80, 60) stuck at 0 across all levels
            const size_t dead_idx = (static_cast<size_t>(60) * static_cast<size_t>(width) + 80u) * 3u;
            rgb[dead_idx] = rgb[dead_idx + 1] = rgb[dead_idx + 2] = 0;

            // 2) Hot pixel at (140, 90) stuck at 255
            const size_t hot_idx = (static_cast<size_t>(90) * static_cast<size_t>(width) + 140u) * 3u;
            rgb[hot_idx] = rgb[hot_idx + 1] = rgb[hot_idx + 2] = 255;

            // 3) Soft dark dust/attenuation patch centered at (220, 120) with 0.65x attenuation
            for (int dy = -2; dy <= 2; ++dy) {
                for (int dx = -2; dx <= 2; ++dx) {
                    if (dx * dx + dy * dy <= 5) {
                        const uint8_t v = static_cast<uint8_t>(std::lround(base_level * 0.65));
                        const size_t idx =
                            (static_cast<size_t>(120 + dy) * static_cast<size_t>(width) + static_cast<size_t>(220 + dx)) * 3u;
                        rgb[idx] = rgb[idx + 1] = rgb[idx + 2] = v;
                    }
                }
            }
        }

        char fname[64];
        std::snprintf(fname, sizeof(fname), "frame-%06d.bmp", f + 1);
        // Reuse FrameCapture BMP layout via OpenCV or direct PNG/BMP save
        // Use simple 24-bit BMP writer
        const int row_stride = width * 3;
        const int pad = (4 - (row_stride % 4)) % 4;
        const int bmp_stride = row_stride + pad;
        const uint32_t pixel_bytes = static_cast<uint32_t>(bmp_stride) * static_cast<uint32_t>(height);
        const uint32_t file_size = 54u + pixel_bytes;
        std::vector<uint8_t> bmp(file_size, 0);
        bmp[0] = 'B';
        bmp[1] = 'M';
        auto put32 = [&](size_t off, uint32_t v) {
            bmp[off] = static_cast<uint8_t>(v & 0xFFu);
            bmp[off + 1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
            bmp[off + 2] = static_cast<uint8_t>((v >> 16) & 0xFFu);
            bmp[off + 3] = static_cast<uint8_t>((v >> 24) & 0xFFu);
        };
        auto put16 = [&](size_t off, uint16_t v) {
            bmp[off] = static_cast<uint8_t>(v & 0xFFu);
            bmp[off + 1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
        };
        put32(2, file_size);
        put32(10, 54);
        put32(14, 40);
        put32(18, static_cast<uint32_t>(width));
        put32(22, static_cast<uint32_t>(height));
        put16(26, 1);
        put16(28, 24);
        put32(34, pixel_bytes);
        uint8_t* dst_base = bmp.data() + 54;
        for (int y = 0; y < height; ++y) {
            const uint8_t* src_row = rgb.data() + static_cast<size_t>(height - 1 - y) * static_cast<size_t>(row_stride);
            uint8_t* dst_row = dst_base + static_cast<size_t>(y) * static_cast<size_t>(bmp_stride);
            for (int x = 0; x < width; ++x) {
                dst_row[x * 3 + 0] = src_row[x * 3 + 2];
                dst_row[x * 3 + 1] = src_row[x * 3 + 1];
                dst_row[x * 3 + 2] = src_row[x * 3 + 0];
            }
        }
        uv::calibration::atomic_write_bytes(dir / fname, bmp, /*sync=*/false, /*overwrite=*/true);
        frames.push_back({{"file", fname}, {"sequence", f + 1}, {"elapsed", f * 0.033}});
    }

    nlohmann::json meta = {
        {"version", 1},
        {"duration", 1.0},
        {"source_kind", "usb"},
        {"source_identity", "usb:test-cam"},
        {"error", nullptr},
        {"frames", frames},
        {"stats", {{"saved_frames", num_frames}}},
    };
    uv::calibration::atomic_write_text(dir / "capture.json", meta.dump(2), /*sync=*/false, /*overwrite=*/true);
}

}  // namespace

TEST_CASE("M2 FrameCapture writes lossless 1920x1080 video dataset and capture.json", "[m2][capture]") {
    const auto parent = make_temp_dir("capture");
    const auto bad_dir = parent / "capture-bad";
    {
        // Non-1080p frames should fail the capture cleanly and record an error
        uv::calibration::FrameCapture bad_cap(bad_dir, 5.0, "usb", std::string("usb:unit-01"), 8);
        bad_cap.start();
        std::vector<uint8_t> wrong(640u * 480u * 3u, 100);
        REQUIRE_FALSE(bad_cap.submit_rgb(wrong.data(), 640, 480, 640 * 3, 1));
        bad_cap.finish();
        bad_cap.wait();
        REQUIRE_FALSE(bad_cap.error().empty());
        REQUIRE(bad_cap.saved_count() == 0);
    }

    const auto dir = uv::calibration::next_capture_directory(parent, "uniform_dark");
    {
        // Use short 0.15s duration so normal completion happens cleanly after deadline
        uv::calibration::FrameCapture cap(dir, 0.15, "usb", std::string("usb:unit-01"), 8);
        cap.start();

        // 1920x1080 RGB frame with distinct R/G/B values to verify bit-exact lossless round-trip
        std::vector<uint8_t> rgb(1920u * 1080u * 3u, 123);
        rgb[0] = 42;
        rgb[1] = 43;
        rgb[2] = 44;
        rgb[1919 * 3 + 0] = 200;
        rgb[1919 * 3 + 1] = 150;
        rgb[1919 * 3 + 2] = 100;
        REQUIRE(cap.submit_rgb(rgb.data(), 1920, 1080, 1920 * 3, 10));

        // 1920x1080 grayscale frame should also be accepted and converted cleanly
        std::vector<uint8_t> gray(1920u * 1080u, 123);
        gray[0] = 42;
        gray[1919] = 200;
        REQUIRE(cap.submit_frame(gray.data(), 1920, 1080, 1, 1920, 11));

        // Let the capture run to its natural deadline (matching normal completion)
        cap.wait();

        REQUIRE(cap.error().empty());
        REQUIRE(cap.saved_count() == 2);
    }

    const std::string expected_video = dir.filename().string() + ".mp4";
    REQUIRE(dir.filename().string().find("_uniform_dark") != std::string::npos);
    REQUIRE(std::filesystem::is_regular_file(dir / expected_video));
    REQUIRE_FALSE(std::filesystem::exists(dir / "capture.mp4"));
    REQUIRE(std::filesystem::is_regular_file(dir / "capture.json"));
    REQUIRE_FALSE(std::filesystem::exists(dir / "frame-000001.bmp"));

    // Verify discover_datasets + inspect_dataset + bit-exact pixel lossless round-trip
    const auto found = uv::calibration::discover_datasets(dir);
    REQUIRE(found.size() == 1);
    const auto info = uv::calibration::inspect_dataset(found[0]);
    REQUIRE(info.frame_count == 2);
    REQUIRE(info.width == 1920);
    REQUIRE(info.height == 1080);
    REQUIRE(info.has_manifest);
    REQUIRE_FALSE(info.manifest_error.has_value());
    REQUIRE(info.source_kind.has_value());
    REQUIRE(*info.source_kind == "usb");
    REQUIRE(info.source_identity.has_value());
    REQUIRE(*info.source_identity == "usb:unit-01");

    const auto ref = uv::calibration::load_reference_frame(found[0]);
    REQUIRE(ref.width == 1920);
    REQUIRE(ref.height == 1080);
    REQUIRE(ref.data[0] == 42);
    REQUIRE(ref.data[1] == 43);
    REQUIRE(ref.data[2] == 44);
    REQUIRE(ref.data[1919 * 3 + 0] == 200);
    REQUIRE(ref.data[1919 * 3 + 1] == 150);
    REQUIRE(ref.data[1919 * 3 + 2] == 100);

    std::filesystem::remove_all(parent);
}

TEST_CASE("M2 Flatfield scan_datasets works end-to-end on FrameCapture lossless video datasets", "[m2][capture][flatfield]") {
    const auto root = make_temp_dir("video_flatfield");
    auto capture_level = [&](const std::string& name, uint8_t base_level) {
        const auto dir = root / name;
        uv::calibration::FrameCapture cap(dir, 0.2, "usb", std::string("usb:video-cam"), 16);
        cap.start();

        std::vector<uint8_t> rgb(1920u * 1080u * 3u, base_level);
        // Dead pixel at (300, 200)
        const size_t dead_idx = (200u * 1920u + 300u) * 3u;
        rgb[dead_idx] = rgb[dead_idx + 1] = rgb[dead_idx + 2] = 0;
        // Hot pixel at (600, 400)
        const size_t hot_idx = (400u * 1920u + 600u) * 3u;
        rgb[hot_idx] = rgb[hot_idx + 1] = rgb[hot_idx + 2] = 255;

        const auto t0 = std::chrono::steady_clock::now();
        for (int i = 0; i < 6; ++i) {
            const auto ts = t0 + std::chrono::milliseconds(i * 15);
            REQUIRE(cap.submit_rgb(rgb.data(), 1920, 1080, 1920 * 3, i + 1, ts));
        }
        cap.wait();
        REQUIRE(cap.error().empty());
        REQUIRE(cap.saved_count() == 6);
        return dir;
    };

    const auto ds1 = capture_level("lvl_060", 60);
    const auto ds2 = capture_level("lvl_120", 120);
    const auto ds3 = capture_level("lvl_180", 180);

    const auto scan_out = uv::calibration::scan_datasets({ds1, ds2, ds3}, true, false, 6);
    REQUIRE(scan_out.result.asset.width == 1920);
    REQUIRE(scan_out.result.asset.height == 1080);
    REQUIRE(scan_out.ordered_paths.size() == 3);

    bool found_dark = false;
    bool found_bright = false;
    for (const auto& c : scan_out.result.candidates) {
        if (std::abs(c.x - 300) <= 1 && std::abs(c.y - 200) <= 1 && (c.kind == "dark" || c.kind == "soft")) {
            found_dark = true;
        }
        if (std::abs(c.x - 600) <= 1 && std::abs(c.y - 400) <= 1 && c.kind == "bright") {
            found_bright = true;
        }
    }
    REQUIRE(found_dark);
    REQUIRE(found_bright);

    std::filesystem::remove_all(root);
}

TEST_CASE("M2 Flatfield scan_datasets detects bright/dark/soft defects and apply_asset_rgb corrects them",
          "[m2][flatfield]") {
    const auto root = make_temp_dir("flatfield");
    const auto ds1 = root / "lvl_060";
    const auto ds2 = root / "lvl_120";
    const auto ds3 = root / "lvl_180";

    write_synthetic_dataset(ds1, 320, 240, 5, 60, true);
    write_synthetic_dataset(ds2, 320, 240, 5, 120, true);
    write_synthetic_dataset(ds3, 320, 240, 5, 180, true);

    const auto scan_out = uv::calibration::scan_datasets({ds1, ds2, ds3}, true, true, 5);
    REQUIRE(scan_out.result.asset.width == 320);
    REQUIRE(scan_out.result.asset.height == 240);
    REQUIRE(scan_out.result.asset.domain == "decoded-full");
    REQUIRE(scan_out.ordered_paths.size() == 3);

    bool found_dark = false;
    bool found_bright = false;
    bool found_soft = false;
    for (const auto& c : scan_out.result.candidates) {
        if (std::abs(c.x - 80) <= 1 && std::abs(c.y - 60) <= 1 && (c.kind == "dark" || c.kind == "soft")) found_dark = true;
        if (std::abs(c.x - 140) <= 1 && std::abs(c.y - 90) <= 1 && c.kind == "bright") found_bright = true;
        if (std::abs(c.x - 220) <= 2 && std::abs(c.y - 120) <= 2 && (c.kind == "soft" || c.kind == "dark")) found_soft = true;
    }
    REQUIRE(found_dark);
    REQUIRE(found_bright);
    REQUIRE(found_soft);

    // Build selected asset & verify apply_asset_rgb restores background uniformity
    std::vector<std::pair<int, int>> centers;
    for (const auto& c : scan_out.result.candidates) {
        centers.emplace_back(c.x, c.y);
    }
    const auto asset = uv::calibration::select_soft_regions(scan_out.result.asset, centers);
    const auto summary = uv::calibration::summarize_asset(asset);
    REQUIRE(summary.pixel_count > 0);
    REQUIRE_FALSE(summary.board_compatible);  // 320x240 is not 1920x1080

    const auto ref = uv::calibration::load_reference_frame(ds2);
    const auto corrected = uv::calibration::apply_asset_rgb(ref, asset);
    REQUIRE(corrected.width == 320);
    REQUIRE(corrected.height == 240);

    // Dead pixel (80,60), hot pixel (140,90), and soft center (220,120) should all be close to 120
    auto pix = [&](int x, int y) -> int {
        return static_cast<int>(corrected.data[(static_cast<size_t>(y) * 320u + static_cast<size_t>(x)) * 3u]);
    };
    REQUIRE(std::abs(pix(80, 60) - 120) <= 3);
    REQUIRE(std::abs(pix(140, 90) - 120) <= 3);
    REQUIRE(std::abs(pix(220, 120) - 120) <= 3);

    // NPZ round-trip
    const auto npz_path = root / "out.npz";
    uv::core::save_flatfield_npz(npz_path, asset);
    const auto reloaded = uv::core::load_flatfield_npz(npz_path);
    REQUIRE(reloaded.x == asset.x);
    REQUIRE(reloaded.y == asset.y);
    REQUIRE(reloaded.interpolate == asset.interpolate);

    std::filesystem::remove_all(root);
}

TEST_CASE("M2 Flatfield 3-level scan repairs large linear bright spot with gain below 0.75 without holes",
          "[m2][flatfield]") {
    const auto root = make_temp_dir("bright_gain");
    auto write_level = [&](const std::string& name, uint8_t bg) {
        const auto dir = root / name;
        std::filesystem::create_directories(dir);
        constexpr int w = 320;
        constexpr int h = 240;
        constexpr int cx = 160;
        constexpr int cy = 120;
        constexpr int num_frames = 5;
        nlohmann::json frames = nlohmann::json::array();

        for (int f = 0; f < num_frames; ++f) {
            std::vector<uint8_t> rgb(static_cast<size_t>(w) * static_cast<size_t>(h) * 3u, bg);
            // Large 42x24 linear bright patch (bbox > 32px) with core at ~1.45x background
            // (true gain ~0.69 < 0.75) and soft outer skirt tapering to 1.0x.
            for (int y = cy - 12; y <= cy + 11; ++y) {
                for (int x = cx - 21; x <= cx + 20; ++x) {
                    const double nx = (static_cast<double>(x - cx) / 21.0);
                    const double ny = (static_cast<double>(y - cy) / 12.0);
                    const double r = std::sqrt(nx * nx + ny * ny);
                    if (r >= 1.0) continue;
                    // Flat ~1.45x plateau inside r <= 0.45, smooth taper outside
                    double mult = 1.45;
                    if (r > 0.45) {
                        const double t = (r - 0.45) / 0.55;
                        mult = 1.0 + 0.45 * (1.0 - t);
                    }
                    const uint8_t v = static_cast<uint8_t>(std::clamp<int>(
                        static_cast<int>(std::lround(static_cast<double>(bg) * mult)), 0, 255));
                    const size_t idx = (static_cast<size_t>(y) * static_cast<size_t>(w) + static_cast<size_t>(x)) * 3u;
                    rgb[idx] = rgb[idx + 1] = rgb[idx + 2] = v;
                }
            }

            char fname[64];
            std::snprintf(fname, sizeof(fname), "frame-%06d.bmp", f + 1);
            const int row_stride = w * 3;
            const int pad = (4 - (row_stride % 4)) % 4;
            const int bmp_stride = row_stride + pad;
            const uint32_t pixel_bytes = static_cast<uint32_t>(bmp_stride) * static_cast<uint32_t>(h);
            const uint32_t file_size = 54u + pixel_bytes;
            std::vector<uint8_t> bmp(file_size, 0);
            bmp[0] = 'B';
            bmp[1] = 'M';
            auto put32 = [&](size_t off, uint32_t v) {
                bmp[off] = static_cast<uint8_t>(v & 0xFFu);
                bmp[off + 1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
                bmp[off + 2] = static_cast<uint8_t>((v >> 16) & 0xFFu);
                bmp[off + 3] = static_cast<uint8_t>((v >> 24) & 0xFFu);
            };
            auto put16 = [&](size_t off, uint16_t v) {
                bmp[off] = static_cast<uint8_t>(v & 0xFFu);
                bmp[off + 1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
            };
            put32(2, file_size);
            put32(10, 54);
            put32(14, 40);
            put32(18, static_cast<uint32_t>(w));
            put32(22, static_cast<uint32_t>(h));
            put16(26, 1);
            put16(28, 24);
            put32(34, pixel_bytes);
            uint8_t* dst_base = bmp.data() + 54;
            for (int y = 0; y < h; ++y) {
                const uint8_t* src_row = rgb.data() + static_cast<size_t>(h - 1 - y) * static_cast<size_t>(row_stride);
                uint8_t* dst_row = dst_base + static_cast<size_t>(y) * static_cast<size_t>(bmp_stride);
                for (int x = 0; x < w; ++x) {
                    dst_row[x * 3 + 0] = src_row[x * 3 + 2];
                    dst_row[x * 3 + 1] = src_row[x * 3 + 1];
                    dst_row[x * 3 + 2] = src_row[x * 3 + 0];
                }
            }
            uv::calibration::atomic_write_bytes(dir / fname, bmp, /*sync=*/false, /*overwrite=*/true);
            frames.push_back({{"file", fname}, {"sequence", f + 1}, {"elapsed", f * 0.033}});
        }
        nlohmann::json meta = {
            {"version", 1},
            {"duration", 1.0},
            {"source_kind", "usb"},
            {"source_identity", "usb:test-cam"},
            {"error", nullptr},
            {"frames", frames},
            {"stats", {{"saved_frames", num_frames}}},
        };
        uv::calibration::atomic_write_text(dir / "capture.json", meta.dump(2), /*sync=*/false, /*overwrite=*/true);
        return dir;
    };

    const auto ds1 = write_level("lvl_040", 40);
    const auto ds2 = write_level("lvl_080", 80);
    const auto ds3 = write_level("lvl_140", 140);

    const auto scan_out = uv::calibration::scan_datasets({ds1, ds2, ds3}, true, true, 5);
    bool found_soft = false;
    for (const auto& c : scan_out.result.candidates) {
        if (c.kind == "soft" && std::abs(c.x - 160) <= 22 && std::abs(c.y - 120) <= 13) {
            found_soft = true;
        }
    }
    REQUIRE(found_soft);

    const auto& asset = scan_out.result.asset;
    std::map<std::pair<int, int>, size_t> lookup;
    for (size_t i = 0; i < asset.x.size(); ++i) {
        lookup[{asset.x[i], asset.y[i]}] = i;
    }

    // Every pixel in asset must be board-legal (interpolate=1 or gain in [0.75, 1.80] and |bias| <= 64).
    for (size_t i = 0; i < asset.x.size(); ++i) {
        const uint8_t interp = asset.interpolate.empty() ? 0 : asset.interpolate[i];
        if (interp == 0) {
            REQUIRE(asset.gain[i] >= 0.75f);
            REQUIRE(asset.gain[i] <= 1.8f);
            REQUIRE(std::abs(asset.bias[i]) <= 64.0f);
        } else {
            REQUIRE(interp == 1);
        }
    }

    // Every core pixel (r <= 0.45) must be covered (no holes), and core pixels with unconstrained
    // gain < 0.75 that have a 16 px donor are promoted to mode=1 interpolation.
    int core_checked = 0;
    int core_interp = 0;
    for (int y = 120 - 12; y <= 120 + 11; ++y) {
        for (int x = 160 - 21; x <= 160 + 20; ++x) {
            const double nx = static_cast<double>(x - 160) / 21.0;
            const double ny = static_cast<double>(y - 120) / 12.0;
            if (std::sqrt(nx * nx + ny * ny) <= 0.45) {
                ++core_checked;
                REQUIRE(lookup.contains({x, y}));
                const size_t idx = lookup.at({x, y});
                const uint8_t interp = asset.interpolate.empty() ? 0 : asset.interpolate[idx];
                if (interp == 1) {
                    ++core_interp;
                } else {
                    REQUIRE(asset.gain[idx] >= 0.75f);
                    REQUIRE(asset.gain[idx] <= 1.8f);
                }
            }
        }
    }
    REQUIRE(core_checked > 50);
    REQUIRE(core_interp > 0);

    const auto ref = uv::calibration::load_reference_frame(ds3);
    const auto corrected = uv::calibration::apply_asset_rgb(ref, asset);
    int max_err = 0;
    for (int y = 120 - 14; y <= 120 + 14; ++y) {
        for (int x = 160 - 23; x <= 160 + 23; ++x) {
            const int v = static_cast<int>(corrected.data[(static_cast<size_t>(y) * 320u + static_cast<size_t>(x)) * 3u]);
            max_err = std::max(max_err, std::abs(v - 140));
        }
    }
    REQUIRE(max_err <= 4);

    std::filesystem::remove_all(root);
}

TEST_CASE("M2 Flatfield 3-level scan interpolates saturated core inside large bright spot without holes",
          "[m2][flatfield]") {
    const auto root = make_temp_dir("bright_sat_core");
    auto write_level = [&](const std::string& name, uint8_t bg) {
        const auto dir = root / name;
        std::filesystem::create_directories(dir);
        constexpr int w = 320;
        constexpr int h = 240;
        constexpr int cx = 160;
        constexpr int cy = 120;
        constexpr int num_frames = 5;
        nlohmann::json frames = nlohmann::json::array();

        for (int f = 0; f < num_frames; ++f) {
            std::vector<uint8_t> rgb(static_cast<size_t>(w) * static_cast<size_t>(h) * 3u, bg);
            // Large 42x20 soft bright patch (~1.3x)
            for (int y = cy - 10; y <= cy + 9; ++y) {
                for (int x = cx - 21; x <= cx + 20; ++x) {
                    const double nx = static_cast<double>(x - cx) / 21.0;
                    const double ny = static_cast<double>(y - cy) / 10.0;
                    const double r = std::sqrt(nx * nx + ny * ny);
                    if (r >= 1.0) continue;
                    double mult = 1.30;
                    if (r > 0.5) {
                        const double t = (r - 0.5) / 0.5;
                        mult = 1.0 + 0.30 * (1.0 - t);
                    }
                    const uint8_t v = static_cast<uint8_t>(std::clamp<int>(
                        static_cast<int>(std::lround(static_cast<double>(bg) * mult)), 0, 255));
                    const size_t idx = (static_cast<size_t>(y) * static_cast<size_t>(w) + static_cast<size_t>(x)) * 3u;
                    rgb[idx] = rgb[idx + 1] = rgb[idx + 2] = v;
                }
            }
            // 3x3 saturated/stuck hot core at (160, 120)
            for (int y = cy - 1; y <= cy + 1; ++y) {
                for (int x = cx - 1; x <= cx + 1; ++x) {
                    const size_t idx = (static_cast<size_t>(y) * static_cast<size_t>(w) + static_cast<size_t>(x)) * 3u;
                    rgb[idx] = rgb[idx + 1] = rgb[idx + 2] = 255;
                }
            }

            char fname[64];
            std::snprintf(fname, sizeof(fname), "frame-%06d.bmp", f + 1);
            const int row_stride = w * 3;
            const int pad = (4 - (row_stride % 4)) % 4;
            const int bmp_stride = row_stride + pad;
            const uint32_t pixel_bytes = static_cast<uint32_t>(bmp_stride) * static_cast<uint32_t>(h);
            const uint32_t file_size = 54u + pixel_bytes;
            std::vector<uint8_t> bmp(file_size, 0);
            bmp[0] = 'B';
            bmp[1] = 'M';
            auto put32 = [&](size_t off, uint32_t v) {
                bmp[off] = static_cast<uint8_t>(v & 0xFFu);
                bmp[off + 1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
                bmp[off + 2] = static_cast<uint8_t>((v >> 16) & 0xFFu);
                bmp[off + 3] = static_cast<uint8_t>((v >> 24) & 0xFFu);
            };
            auto put16 = [&](size_t off, uint16_t v) {
                bmp[off] = static_cast<uint8_t>(v & 0xFFu);
                bmp[off + 1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
            };
            put32(2, file_size);
            put32(10, 54);
            put32(14, 40);
            put32(18, static_cast<uint32_t>(w));
            put32(22, static_cast<uint32_t>(h));
            put16(26, 1);
            put16(28, 24);
            put32(34, pixel_bytes);
            uint8_t* dst_base = bmp.data() + 54;
            for (int y = 0; y < h; ++y) {
                const uint8_t* src_row = rgb.data() + static_cast<size_t>(h - 1 - y) * static_cast<size_t>(row_stride);
                uint8_t* dst_row = dst_base + static_cast<size_t>(y) * static_cast<size_t>(bmp_stride);
                for (int x = 0; x < w; ++x) {
                    dst_row[x * 3 + 0] = src_row[x * 3 + 2];
                    dst_row[x * 3 + 1] = src_row[x * 3 + 1];
                    dst_row[x * 3 + 2] = src_row[x * 3 + 0];
                }
            }
            uv::calibration::atomic_write_bytes(dir / fname, bmp, /*sync=*/false, /*overwrite=*/true);
            frames.push_back({{"file", fname}, {"sequence", f + 1}, {"elapsed", f * 0.033}});
        }
        nlohmann::json meta = {
            {"version", 1},
            {"duration", 1.0},
            {"source_kind", "usb"},
            {"source_identity", "usb:test-cam"},
            {"error", nullptr},
            {"frames", frames},
            {"stats", {{"saved_frames", num_frames}}},
        };
        uv::calibration::atomic_write_text(dir / "capture.json", meta.dump(2), /*sync=*/false, /*overwrite=*/true);
        return dir;
    };

    const auto ds1 = write_level("lvl_040", 40);
    const auto ds2 = write_level("lvl_080", 80);
    const auto ds3 = write_level("lvl_140", 140);

    const auto scan_out = uv::calibration::scan_datasets({ds1, ds2, ds3}, true, true, 5);
    const auto& asset = scan_out.result.asset;
    REQUIRE(asset.has_interpolation());

    std::map<std::pair<int, int>, size_t> lookup;
    for (size_t i = 0; i < asset.x.size(); ++i) {
        lookup[{asset.x[i], asset.y[i]}] = i;
    }

    // All 9 stuck hot pixels must be present and marked interpolate == 1
    for (int y = 119; y <= 121; ++y) {
        for (int x = 159; x <= 161; ++x) {
            REQUIRE(lookup.contains({x, y}));
            const size_t idx = lookup.at({x, y});
            REQUIRE(asset.interpolate[idx] == 1);
        }
    }

    // Verify 16-step board donor check passes when mapped to 1920x1080 coordinates
    uv::core::FlatfieldAssetData as_1080 = asset;
    as_1080.width = 1920;
    as_1080.height = 1080;
    REQUIRE_FALSE(uv::core::find_missing_board_donor(as_1080).has_value());

    const auto ref = uv::calibration::load_reference_frame(ds3);
    const auto corrected = uv::calibration::apply_asset_rgb(ref, asset);
    int max_err = 0;
    for (int y = 120 - 12; y <= 120 + 12; ++y) {
        for (int x = 160 - 23; x <= 160 + 23; ++x) {
            const int v = static_cast<int>(corrected.data[(static_cast<size_t>(y) * 320u + static_cast<size_t>(x)) * 3u]);
            max_err = std::max(max_err, std::abs(v - 140));
        }
    }
    REQUIRE(max_err <= 4);

    std::filesystem::remove_all(root);
}

TEST_CASE("M2 Manual pixel marking merges into FlatfieldAssetData, applies inpainting, and compiles to UVCRGN1", "[m2][manual]") {
    // 1. Base 1920x1080 asset with 1 auto affine pixel
    uv::core::FlatfieldAssetData base;
    base.version = 1;
    base.width = 1920;
    base.height = 1080;
    base.domain = "decoded-full";
    base.source_kind = "usb";
    base.source_identity = "SN-MANUAL-01";
    base.geometry_confirmed = true;
    base.x = {100};
    base.y = {100};
    base.gain = {1.1f};
    base.bias = {0.0f};
    base.region = {100 * 1920 + 100};

    // 2. User manually marks two disconnected missed defects:
    //    - A 2x2 cluster around (500, 400) plus a duplicate of existing auto pixel (100, 100)
    //    - A single pixel at (900, 600)
    const std::vector<std::pair<int, int>> manual_pts = {
        {100, 100},  // already covered by auto asset -> must not duplicate
        {500, 400}, {501, 400}, {500, 401}, {501, 401},
        {900, 600},
    };

    const auto merged = uv::calibration::merge_manual_pixels(base, manual_pts);
    REQUIRE(merged.version == 2);
    REQUIRE(merged.x.size() == 6);  // 1 auto + 4 + 1 manual (no duplicate for (100,100))
    REQUIRE(merged.has_interpolation());
    REQUIRE(merged.interpolate[0] == 0);
    for (size_t i = 1; i < merged.interpolate.size(); ++i) {
        REQUIRE(merged.interpolate[i] == 1);
    }

    // Connected components check via build_manual_candidates
    const auto cands = uv::calibration::build_manual_candidates(1920, 1080, {{500, 400}, {501, 400}, {900, 600}});
    REQUIRE(cands.size() == 2);
    REQUIRE(cands[0].first.kind == "manual");
    REQUIRE(cands[0].second == 2);
    REQUIRE(cands[1].first.kind == "manual");
    REQUIRE(cands[1].second == 1);

    // Compiles cleanly to board UVCRGN1 binary with valid donors
    REQUIRE_FALSE(uv::core::find_missing_board_donor(merged).has_value());
    const auto blob = uv::core::compile_region_table(merged, "SN-MANUAL-01", "decoded-full");
    const auto info = uv::core::parse_region_table(blob);
    REQUIRE(info.entry_count == 6);
    REQUIRE(info.affine_count == 1);
    REQUIRE(info.interpolate_count == 5);

    // Apply on a synthetic 64x64 frame with a missed dark spot at (30, 30)
    uv::calibration::ImageRgb8 frame;
    frame.width = 64;
    frame.height = 64;
    frame.data.assign(64u * 64u * 3u, 150);
    const size_t defect_off = (30u * 64u + 30u) * 3u;
    frame.data[defect_off + 0] = 10;
    frame.data[defect_off + 1] = 10;
    frame.data[defect_off + 2] = 10;

    uv::core::FlatfieldAssetData empty_64;
    empty_64.width = 64;
    empty_64.height = 64;
    empty_64.domain = "decoded-full";
    const auto manual_only = uv::calibration::merge_manual_pixels(empty_64, {{30, 30}});
    const auto fixed = uv::calibration::apply_asset_rgb(frame, manual_only);
    REQUIRE(std::abs(static_cast<int>(fixed.data[defect_off]) - 150) <= 2);
}

TEST_CASE("M2 AdbClient SHA-256, device discovery, safe publish, and reload verification", "[m2][adb]") {
    // 1. Standard FIPS 180-4 SHA-256 test vector ("abc")
    const std::vector<uint8_t> abc = {'a', 'b', 'c'};
    REQUIRE(uv::calibration::sha256_hex(abc) ==
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");

    // 2. Build a valid 1920x1080 UVCRGN1 payload
    uv::core::FlatfieldAssetData asset;
    asset.version = 2;
    asset.width = 1920;
    asset.height = 1080;
    asset.domain = "decoded-full";
    asset.source_kind = "usb";
    asset.source_identity = "SN-UNIT-42";
    asset.geometry_confirmed = true;
    asset.x = {100, 101};
    asset.y = {50, 50};
    asset.gain = {1.25f, 1.0f};
    asset.bias = {-1.0f, 0.0f};
    asset.region = {50 * 1920 + 100, 50 * 1920 + 100};
    asset.interpolate = {0, 1};
    const auto blob = uv::core::compile_region_table(asset, "SN-UNIT-42", "decoded-full");

    // Simulated remote filesystem on device
    std::map<std::string, std::vector<uint8_t>> remote_fs;
    remote_fs[uv::calibration::kBoardRegionTarget] = {'O', 'L', 'D'};
    bool service_restarted = false;

    uv::calibration::CommandRunner mock_runner = [&](const std::vector<std::string>& args, int) {
        uv::calibration::CommandResult res;
        res.exit_code = 0;

        auto has = [&](const std::string& token) {
            return std::find(args.begin(), args.end(), token) != args.end();
        };
        if (has("devices") && has("-l")) {
            res.stdout_text =
                "List of devices attached\n"
                "SN-UNIT-42             device usb:1-1 product:rv1126 model:uvcam transport_id:7\n"
                "OFFLINE-01             offline transport_id:8\n";
            return res;
        }
        if (has("push")) {
            const auto it = std::find(args.begin(), args.end(), "push");
            const std::filesystem::path src(*(it + 1));
            const std::string dst = *(it + 2);
            std::ifstream ifs(src, std::ios::binary | std::ios::ate);
            const auto sz = ifs.tellg();
            std::vector<uint8_t> data(static_cast<size_t>(sz));
            ifs.seekg(0);
            ifs.read(reinterpret_cast<char*>(data.data()), sz);
            remote_fs[dst] = std::move(data);
            return res;
        }
        if (has("pull")) {
            const auto it = std::find(args.begin(), args.end(), "pull");
            const std::string src = *(it + 1);
            const std::filesystem::path dst(*(it + 2));
            if (remote_fs.find(src) == remote_fs.end()) {
                res.exit_code = 1;
                res.stderr_text = "remote object does not exist";
                return res;
            }
            std::ofstream ofs(dst, std::ios::binary);
            const auto& data = remote_fs.at(src);
            ofs.write(reinterpret_cast<const char*>(data.data()), static_cast<std::streamsize>(data.size()));
            return res;
        }
        if (has("shell")) {
            const std::string cmd = args.back();
            if (cmd.find("mkdir -p") != std::string::npos) {
                res.stdout_text = "DEPLOY_OK\n";
                return res;
            }
            if (cmd.find("set -C;") != std::string::npos) {
                res.stdout_text = "DEPLOY_OK\n";
                return res;
            }
            if (cmd.find("elif [ -f ") != std::string::npos) {
                res.stdout_text = remote_fs.count(uv::calibration::kBoardRegionTarget) ? "file\n" : "absent\n";
                return res;
            }
            if (cmd.find("cp -p ") != std::string::npos) {
                // Backup existing target to .bak
                const auto bak_pos = cmd.find(".bak");
                const auto start_sp = cmd.rfind(' ', bak_pos);
                const std::string bak_path = cmd.substr(start_sp + 1, (bak_pos + 4) - (start_sp + 1));
                remote_fs[bak_path] = remote_fs[uv::calibration::kBoardRegionTarget];
                res.stdout_text = "DEPLOY_OK\n";
                return res;
            }
            if (cmd.find("chmod 644 ") != std::string::npos) {
                res.stdout_text = "DEPLOY_OK\n";
                return res;
            }
            if (cmd.find("mv -f ") != std::string::npos) {
                std::string tmp_path;
                for (const auto& [k, v] : remote_fs) {
                    if (k.find(".tmp") != std::string::npos) tmp_path = k;
                }
                remote_fs[uv::calibration::kBoardRegionTarget] = remote_fs[tmp_path];
                remote_fs.erase(tmp_path);
                res.stdout_text = "DEPLOY_OK\n";
                return res;
            }
            if (cmd.find("S21appinit") != std::string::npos) {
                if (cmd.find("restart") != std::string::npos) {
                    service_restarted = true;
                    res.stdout_text = "CAMERA_UP\n";
                } else {
                    res.stdout_text = "READY\n";
                }
                return res;
            }
        }
        return res;
    };

    uv::calibration::AdbClient adb(mock_runner);
    const auto devs = adb.devices();
    REQUIRE(devs.size() == 1);
    REQUIRE(devs[0].serial == "SN-UNIT-42");

    // Deploy .bin and verify receipt + backup + recovery command
    const auto receipt = adb.deploy_region_binary(blob, devs[0]);
    REQUIRE(receipt.serial == "SN-UNIT-42");
    REQUIRE(receipt.sha256 == uv::calibration::sha256_hex(blob));
    REQUIRE(receipt.backup.has_value());
    REQUIRE(receipt.recovery_command().find("mv -f") != std::string::npos);

    // Wrong serial must be rejected
    uv::calibration::AdbDevice wrong_dev{"OTHER-SN", "transport_id:9"};
    REQUIRE_THROWS_AS(adb.deploy_region_binary(blob, wrong_dev), uv::calibration::DeployError);

    // Check reload + actual reload
    REQUIRE_NOTHROW(adb.check_reload(devs[0], receipt));
    REQUIRE_FALSE(service_restarted);
    REQUIRE_NOTHROW(adb.reload_camera(devs[0], receipt));
    REQUIRE(service_restarted);

    // 3. Also verify DAC LUT deployment to /userdata/dac_curve.bin + reload
    std::map<std::string, std::vector<uint8_t>> dac_fs;
    dac_fs[uv::calibration::kBoardDacCurveTarget] = {'P', 'R', 'E'};
    bool dac_restarted = false;
    uv::calibration::CommandRunner dac_runner = [&](const std::vector<std::string>& args, int) {
        uv::calibration::CommandResult res;
        res.exit_code = 0;
        auto has = [&](const std::string& token) {
            return std::find(args.begin(), args.end(), token) != args.end();
        };
        if (has("devices") && has("-l")) {
            res.stdout_text =
                "List of devices attached\n"
                "SN-UNIT-42             device usb:1-1 product:rv1126 model:uvcam transport_id:7\n";
            return res;
        }
        if (has("push")) {
            const auto it = std::find(args.begin(), args.end(), "push");
            const std::filesystem::path src(*(it + 1));
            const std::string dst = *(it + 2);
            std::ifstream ifs(src, std::ios::binary | std::ios::ate);
            const auto sz = ifs.tellg();
            std::vector<uint8_t> data(static_cast<size_t>(sz));
            ifs.seekg(0);
            ifs.read(reinterpret_cast<char*>(data.data()), sz);
            dac_fs[dst] = std::move(data);
            return res;
        }
        if (has("pull")) {
            const auto it = std::find(args.begin(), args.end(), "pull");
            const std::string src = *(it + 1);
            const std::filesystem::path dst(*(it + 2));
            std::ofstream ofs(dst, std::ios::binary);
            const auto& data = dac_fs.at(src);
            ofs.write(reinterpret_cast<const char*>(data.data()), static_cast<std::streamsize>(data.size()));
            return res;
        }
        if (has("shell")) {
            const std::string cmd = args.back();
            if (cmd.find("elif [ -f ") != std::string::npos) {
                res.stdout_text = dac_fs.count(uv::calibration::kBoardDacCurveTarget) ? "file\n" : "absent\n";
                return res;
            }
            if (cmd.find("mv -f ") != std::string::npos) {
                std::string tmp_path;
                for (const auto& [k, v] : dac_fs) {
                    if (k.find(".tmp") != std::string::npos) tmp_path = k;
                }
                dac_fs[uv::calibration::kBoardDacCurveTarget] = dac_fs[tmp_path];
                dac_fs.erase(tmp_path);
                res.stdout_text = "DEPLOY_OK\n";
                return res;
            }
            if (cmd.find("S21appinit") != std::string::npos) {
                if (cmd.find("restart") != std::string::npos) {
                    dac_restarted = true;
                    res.stdout_text = "CAMERA_UP\n";
                } else {
                    res.stdout_text = "READY\n";
                }
                return res;
            }
            res.stdout_text = "DEPLOY_OK\n";
            return res;
        }
        return res;
    };

    uv::calibration::AdbClient dac_adb(dac_runner);
    std::array<uint16_t, uv::core::kDacLutSize> lut{};
    for (size_t i = 0; i < uv::core::kDacLutSize; ++i) lut[i] = static_cast<uint16_t>(i);
    const auto dac_receipt = dac_adb.deploy_dac_lut(lut, devs[0]);
    REQUIRE(dac_receipt.target == uv::calibration::kBoardDacCurveTarget);
    REQUIRE(dac_receipt.backup.has_value());
    REQUIRE(dac_fs.at(uv::calibration::kBoardDacCurveTarget).size() == 8192);
    REQUIRE_NOTHROW(dac_adb.check_reload(devs[0], dac_receipt));
    REQUIRE_NOTHROW(dac_adb.reload_camera(devs[0], dac_receipt));
    REQUIRE(dac_restarted);

    // Non-monotonic LUT must be rejected
    lut[100] = 50;
    REQUIRE_THROWS_AS(dac_adb.deploy_dac_lut(lut, devs[0]), uv::calibration::DeployError);
}

TEST_CASE("M2 AdbClient remove_region_binary backs up, removes, handles absent/non-regular, and guards reload",
          "[m2][adb]") {
    const std::string target = uv::calibration::kBoardRegionTarget;
    const std::vector<uint8_t> original = {'U', 'V', 'C', 'R', 'G', 'N', '1', 0x42};
    std::map<std::string, std::vector<uint8_t>> remote_fs;
    std::string forced_kind;  // non-empty overrides target kind probe
    bool saw_cp = false;
    bool saw_rm = false;
    bool service_restarted = false;
    bool saw_absent_reload_guard = false;
    bool force_table_changed = false;

    uv::calibration::CommandRunner mock_runner = [&](const std::vector<std::string>& args, int) {
        uv::calibration::CommandResult res;
        res.exit_code = 0;

        auto has = [&](const std::string& token) {
            return std::find(args.begin(), args.end(), token) != args.end();
        };
        if (has("devices") && has("-l")) {
            res.stdout_text =
                "List of devices attached\n"
                "SN-RM-01               device usb:1-2 product:rv1126 model:uvcam transport_id:12\n";
            return res;
        }
        if (has("shell")) {
            const std::string cmd = args.back();
            if (cmd.find("elif [ -f ") != std::string::npos) {
                if (!forced_kind.empty()) {
                    res.stdout_text = forced_kind + "\n";
                } else {
                    res.stdout_text = remote_fs.count(target) ? "file\n" : "absent\n";
                }
                return res;
            }
            if (cmd.find("cp -p ") != std::string::npos) {
                saw_cp = true;
                const auto bak_pos = cmd.find(".bak");
                const auto start_sp = cmd.rfind(' ', bak_pos);
                const std::string bak_path = cmd.substr(start_sp + 1, (bak_pos + 4) - (start_sp + 1));
                remote_fs[bak_path] = remote_fs.at(target);
                res.stdout_text = "DEPLOY_OK\n";
                return res;
            }
            if (cmd.find("rm -f ") != std::string::npos) {
                saw_rm = true;
                remote_fs.erase(target);
                res.stdout_text = "DEPLOY_OK\n";
                return res;
            }
            if (cmd.find("S21appinit") != std::string::npos) {
                if (cmd.find("[ ! -e " + target + " ]") != std::string::npos &&
                    cmd.find("sha256sum") == std::string::npos) {
                    saw_absent_reload_guard = true;
                }
                if (force_table_changed) {
                    res.stdout_text = "TABLE_CHANGED\n";
                    return res;
                }
                if (cmd.find("restart") != std::string::npos) {
                    service_restarted = true;
                    res.stdout_text = "CAMERA_UP\n";
                } else {
                    res.stdout_text = "READY\n";
                }
                return res;
            }
        }
        return res;
    };

    uv::calibration::AdbClient adb(mock_runner);
    const auto devs = adb.devices();
    REQUIRE(devs.size() == 1);

    // 1. Existing file: creates exact .bak backup, removes target, verifies reload guard
    remote_fs[target] = original;
    const auto receipt = adb.remove_region_binary(devs[0]);
    REQUIRE(saw_cp);
    REQUIRE(saw_rm);
    REQUIRE(receipt.removed);
    REQUIRE(receipt.serial == "SN-RM-01");
    REQUIRE(receipt.target == target);
    REQUIRE(receipt.sha256.empty());
    REQUIRE(receipt.backup.has_value());
    REQUIRE(remote_fs.count(target) == 0);
    REQUIRE(remote_fs.at(*receipt.backup) == original);
    REQUIRE(receipt.recovery_command().find("mv -f") != std::string::npos);

    REQUIRE_NOTHROW(adb.check_reload(devs[0], receipt));
    REQUIRE(saw_absent_reload_guard);
    REQUIRE_FALSE(service_restarted);
    REQUIRE_NOTHROW(adb.reload_camera(devs[0], receipt));
    REQUIRE(service_restarted);

    // 2. Reload safety guards on removed receipt
    auto bad_receipt = receipt;
    bad_receipt.sha256 = uv::calibration::sha256_hex(original);
    REQUIRE_THROWS_AS(adb.check_reload(devs[0], bad_receipt), uv::calibration::DeployError);

    force_table_changed = true;
    REQUIRE_THROWS_AS(adb.check_reload(devs[0], receipt), uv::calibration::DeployError);
    force_table_changed = false;

    // 3. Already absent: returns removed receipt without backup, skips cp/rm
    saw_cp = false;
    saw_rm = false;
    const auto absent_receipt = adb.remove_region_binary(devs[0]);
    REQUIRE(absent_receipt.removed);
    REQUIRE_FALSE(absent_receipt.backup.has_value());
    REQUIRE(absent_receipt.sha256.empty());
    REQUIRE_FALSE(saw_cp);
    REQUIRE_FALSE(saw_rm);

    // 4. Non-regular / symlink target: throws and leaves target untouched
    remote_fs[target] = original;
    forced_kind = "other";
    REQUIRE_THROWS_AS(adb.remove_region_binary(devs[0]), uv::calibration::DeployError);
    REQUIRE(remote_fs.at(target) == original);
    REQUIRE_FALSE(saw_cp);
    REQUIRE_FALSE(saw_rm);
}

TEST_CASE("M2 RegionTable clamps compiled values and enforces firmware parameter bounds on parse",
          "[m2][region_table]") {
    auto recompute_crc = [](std::vector<uint8_t>& blob) {
        blob[32] = blob[33] = blob[34] = blob[35] = 0;
        uint32_t crc = 0xFFFFFFFFu;
        for (uint8_t b : blob) {
            crc ^= b;
            for (int k = 0; k < 8; ++k) {
                crc = (crc & 1u) ? ((crc >> 1) ^ 0xEDB88320u) : (crc >> 1);
            }
        }
        crc ^= 0xFFFFFFFFu;
        blob[32] = static_cast<uint8_t>(crc & 0xFFu);
        blob[33] = static_cast<uint8_t>((crc >> 8) & 0xFFu);
        blob[34] = static_cast<uint8_t>((crc >> 16) & 0xFFu);
        blob[35] = static_cast<uint8_t>((crc >> 24) & 0xFFu);
    };
    auto read_i16 = [](const std::vector<uint8_t>& b, size_t off) {
        return static_cast<int16_t>(static_cast<uint16_t>(b[off]) | (static_cast<uint16_t>(b[off + 1]) << 8));
    };
    auto write_i16 = [](std::vector<uint8_t>& b, size_t off, int16_t v) {
        const auto u = static_cast<uint16_t>(v);
        b[off] = static_cast<uint8_t>(u & 0xFFu);
        b[off + 1] = static_cast<uint8_t>((u >> 8) & 0xFFu);
    };

    const std::string serial = "TESTSERIAL01";
    uv::core::FlatfieldAssetData asset;
    asset.version = 2;
    asset.width = uv::core::kRegionTableWidth;
    asset.height = uv::core::kRegionTableHeight;
    asset.domain = "decoded-full";
    asset.geometry_confirmed = true;
    asset.source_kind = "usb";
    asset.source_identity = serial;
    asset.x = {10, 20};
    asset.y = {10, 20};
    asset.gain = {0.60f, 2.20f};
    asset.bias = {-80.0f, 80.0f};
    asset.region = {1, 2};
    asset.interpolate = {0, 0};

    const auto compiled = uv::core::compile_region_table(asset, serial, "decoded-full", true, false, serial);
    REQUIRE_NOTHROW(uv::core::parse_region_table(compiled));

    const size_t entry0 = uv::core::kRegionTableHeaderSize + serial.size();
    const size_t entry1 = entry0 + uv::core::kRegionTableEntrySize;
    REQUIRE(read_i16(compiled, entry0 + 4) == uv::core::kRegionTableMinGainQ12);
    REQUIRE(read_i16(compiled, entry0 + 6) == uv::core::kRegionTableMinBiasQ6);
    REQUIRE(read_i16(compiled, entry1 + 4) == uv::core::kRegionTableMaxGainQ12);
    REQUIRE(read_i16(compiled, entry1 + 6) == uv::core::kRegionTableMaxBiasQ6);

    // gain_q12 = 3071 (< 0.75) must be rejected
    {
        auto bad = compiled;
        write_i16(bad, entry0 + 4, 3071);
        recompute_crc(bad);
        REQUIRE_THROWS_AS(uv::core::parse_region_table(bad), std::invalid_argument);
    }
    // gain_q12 = 7373 (> 1.80) must be rejected
    {
        auto bad = compiled;
        write_i16(bad, entry0 + 4, 7373);
        recompute_crc(bad);
        REQUIRE_THROWS_AS(uv::core::parse_region_table(bad), std::invalid_argument);
    }
    // bias_q6 = -4097 (< -64) must be rejected
    {
        auto bad = compiled;
        write_i16(bad, entry0 + 6, -4097);
        recompute_crc(bad);
        REQUIRE_THROWS_AS(uv::core::parse_region_table(bad), std::invalid_argument);
    }
    // non-zero padding byte must be rejected
    {
        auto bad = compiled;
        bad[entry0 + 9] = 1;
        recompute_crc(bad);
        REQUIRE_THROWS_AS(uv::core::parse_region_table(bad), std::invalid_argument);
    }
}

TEST_CASE("M2 DeployReceipt recovery_command prefixes comments with # for shell execution", "[m2][adb]") {
    auto split_lines = [](const std::string& text) {
        std::vector<std::string> lines;
        size_t start = 0;
        while (start <= text.size()) {
            const size_t nl = text.find('\n', start);
            if (nl == std::string::npos) {
                lines.push_back(text.substr(start));
                break;
            }
            lines.push_back(text.substr(start, nl - start));
            start = nl + 1;
        }
        return lines;
    };

    const std::string serial = "SN-TEST-01";
    const std::string target = "/userdata/regions_1920x1080.bin";
    const std::string backup = "/userdata/.regions_1920x1080.abc.bak";
    const std::string prefix = "adb -s " + serial + " shell ";

    SECTION("deployed with backup") {
        uv::calibration::DeployReceipt rec{serial, backup, target, "deadbeef", /*removed=*/false};
        const auto lines = split_lines(rec.recovery_command());
        REQUIRE(lines.size() == 3);
        REQUIRE(lines[0].rfind("# ", 0) == 0);
        REQUIRE(lines[1].rfind("# ", 0) == 0);
        REQUIRE(lines[2] == prefix + "mv -f " + backup + " " + target);
        REQUIRE(lines[2][0] != '#');
    }

    SECTION("deployed without backup") {
        uv::calibration::DeployReceipt rec{serial, std::nullopt, target, "deadbeef", /*removed=*/false};
        const auto lines = split_lines(rec.recovery_command());
        REQUIRE(lines.size() == 2);
        REQUIRE(lines[0].rfind("# ", 0) == 0);
        REQUIRE(lines[1] == prefix + "rm -f " + target);
        REQUIRE(lines[1][0] != '#');
    }

    SECTION("removed with backup") {
        uv::calibration::DeployReceipt rec{serial, backup, target, "", /*removed=*/true};
        const auto lines = split_lines(rec.recovery_command());
        REQUIRE(lines.size() == 3);
        REQUIRE(lines[0].rfind("# ", 0) == 0);
        REQUIRE(lines[1].rfind("# ", 0) == 0);
        REQUIRE(lines[2] == prefix + "mv -f " + backup + " " + target);
        REQUIRE(lines[2][0] != '#');
    }

    SECTION("removed without backup") {
        uv::calibration::DeployReceipt rec{serial, std::nullopt, target, "", /*removed=*/true};
        const std::string text = rec.recovery_command();
        const auto lines = split_lines(text);
        REQUIRE(lines.size() == 1);
        REQUIRE(lines[0].rfind("# ", 0) == 0);
        REQUIRE(text.find("rm -f") == std::string::npos);
        REQUIRE(text.find("mv -f") == std::string::npos);
    }
}

TEST_CASE("M2 AdbClient pull_region_binary pulls regular file and rejects absent/non-regular/offline",
          "[m2][adb]") {
    const std::string target = uv::calibration::kBoardRegionTarget;
    const std::vector<uint8_t> original = {'U', 'V', 'C', 'R', 'G', 'N', '1', 0x42, 0x7F};
    std::map<std::string, std::vector<uint8_t>> remote_fs;
    std::string forced_kind;

    uv::calibration::CommandRunner mock_runner = [&](const std::vector<std::string>& args, int) {
        uv::calibration::CommandResult res;
        res.exit_code = 0;

        auto has = [&](const std::string& token) {
            return std::find(args.begin(), args.end(), token) != args.end();
        };
        if (has("devices") && has("-l")) {
            res.stdout_text =
                "List of devices attached\n"
                "SN-PULL-01             device usb:1-3 product:rv1126 model:uvcam transport_id:15\n";
            return res;
        }
        if (has("shell")) {
            const std::string cmd = args.back();
            if (cmd.find("elif [ -f ") != std::string::npos) {
                if (!forced_kind.empty()) {
                    res.stdout_text = forced_kind + "\n";
                } else {
                    res.stdout_text = remote_fs.count(target) ? "file\n" : "absent\n";
                }
                return res;
            }
        }
        if (has("pull")) {
            const auto it = std::find(args.begin(), args.end(), "pull");
            REQUIRE(it + 2 < args.end());
            const std::string remote_path = *(it + 1);
            const std::string local_path = *(it + 2);
            const auto& bytes = remote_fs.at(remote_path);
            std::ofstream ofs(local_path, std::ios::binary);
            ofs.write(reinterpret_cast<const char*>(bytes.data()), static_cast<std::streamsize>(bytes.size()));
            return res;
        }
        return res;
    };

    uv::calibration::AdbClient adb(mock_runner);
    const auto devs = adb.devices();
    REQUIRE(devs.size() == 1);

    // 1. Regular file present: returns exact bytes
    remote_fs[target] = original;
    const auto pulled = adb.pull_region_binary(devs[0]);
    REQUIRE(pulled == original);

    // 2. Absent file: throws DeployError
    remote_fs.erase(target);
    REQUIRE_THROWS_AS(adb.pull_region_binary(devs[0]), uv::calibration::DeployError);

    // 3. Symlink / non-regular file: throws DeployError
    remote_fs[target] = original;
    forced_kind = "other";
    REQUIRE_THROWS_AS(adb.pull_region_binary(devs[0]), uv::calibration::DeployError);
    forced_kind.clear();

    // 4. Offline / mismatched device: throws DeployError
    uv::calibration::AdbDevice other{"OTHER-SN", "transport_id:99"};
    REQUIRE_THROWS_AS(adb.pull_region_binary(other), uv::calibration::DeployError);
}

TEST_CASE("M2 match_target_adb_device matches only the target camera safely", "[m2][adb]") {
    const uv::calibration::AdbDevice target_dev{"cc05bb006ea5565c", "usb:51576832X product:UVT02U transport_id:1"};
    const uv::calibration::AdbDevice ref_dev{"cc05bb00bbc517b8", "usb:51576833X product:UVT02U transport_id:2"};
    const std::vector<uv::calibration::AdbDevice> online = {ref_dev, target_dev};

    // 1. Exact serial match among multiple online ADB devices
    const auto exact = uv::calibration::match_target_adb_device(
        online, "cc05bb006ea5565c", "UVT02U-6EA5565C", "cc05bb00bbc517b8");
    REQUIRE(exact.has_value());
    REQUIRE(exact->serial == target_dev.serial);

    // 2. Case-insensitive serial match (Windows uppercase PnP serial vs lowercase ADB serial)
    const auto ci = uv::calibration::match_target_adb_device(
        online, "CC05BB006EA5565C", "UVT02U-6EA5565C");
    REQUIRE(ci.has_value());
    REQUIRE(ci->serial == target_dev.serial);

    // 3. Target serial offline while reference device is online -> no match (never fall back)
    const auto offline = uv::calibration::match_target_adb_device(
        {ref_dev}, "cc05bb006ea5565c", "UVT02U-BBC517B8");
    REQUIRE_FALSE(offline.has_value());

    // 4. Target serial equals excluded reference serial -> rejected
    const auto excluded = uv::calibration::match_target_adb_device(
        online, "cc05bb00bbc517b8", "UVT02U-BBC517B8", "cc05bb00bbc517b8");
    REQUIRE_FALSE(excluded.has_value());

    // 5. Empty target serial with unique hex suffix in target name (with and without hash tag)
    const auto suffix_plain = uv::calibration::match_target_adb_device(
        online, "", "UVT02U-6EA5565C", "cc05bb00bbc517b8");
    REQUIRE(suffix_plain.has_value());
    REQUIRE(suffix_plain->serial == target_dev.serial);

    const auto suffix_tagged = uv::calibration::match_target_adb_device(
        online, "", "UVT02U-6EA5565C [abcd1234]", "cc05bb00bbc517b8");
    REQUIRE(suffix_tagged.has_value());
    REQUIRE(suffix_tagged->serial == target_dev.serial);

    // 6. Empty target serial with non-hex, short suffix, or generic name -> no match
    REQUIRE_FALSE(uv::calibration::match_target_adb_device(online, "", "USB Video Device").has_value());
    REQUIRE_FALSE(uv::calibration::match_target_adb_device(online, "", "UVT02U-5565C").has_value());
    REQUIRE_FALSE(uv::calibration::match_target_adb_device(online, "", "UVT02U-ZZZZZZ").has_value());

    // 7. Empty target serial with ambiguous suffix across two devices -> no match
    const std::vector<uv::calibration::AdbDevice> ambiguous = {
        {"aa01bb006ea5565c", "transport_id:1"},
        {"cc05bb006ea5565c", "transport_id:2"},
    };
    REQUIRE_FALSE(uv::calibration::match_target_adb_device(ambiguous, "", "UVT02U-6EA5565C").has_value());
}

TEST_CASE("M2 decode_region_table_to_asset decodes affine/interpolated entries and previews via apply_asset_rgb",
          "[m2][region_table]") {
    const std::string serial = "TESTDECODE01";
    uv::core::FlatfieldAssetData asset;
    asset.version = 2;
    asset.width = uv::core::kRegionTableWidth;
    asset.height = uv::core::kRegionTableHeight;
    asset.domain = "decoded-full";
    asset.geometry_confirmed = true;
    asset.source_kind = "usb";
    asset.source_identity = serial;
    asset.x = {10, 20};
    asset.y = {12, 24};
    asset.gain = {1.25f, 1.0f};
    asset.bias = {-12.5f, 0.0f};
    asset.region = {1, 2};
    asset.interpolate = {0, 1};

    const auto compiled = uv::core::compile_region_table(asset, serial, "decoded-full", true, false, serial);
    const auto decoded = uv::core::decode_region_table_to_asset(compiled);

    REQUIRE(decoded.version == 2);
    REQUIRE(decoded.width == uv::core::kRegionTableWidth);
    REQUIRE(decoded.height == uv::core::kRegionTableHeight);
    REQUIRE(decoded.domain == "decoded-full");
    REQUIRE(decoded.source_kind == "bin");
    REQUIRE(decoded.source_identity == serial);
    REQUIRE(decoded.geometry_confirmed);
    REQUIRE(decoded.x == asset.x);
    REQUIRE(decoded.y == asset.y);
    REQUIRE(decoded.interpolate == asset.interpolate);
    REQUIRE(decoded.gain.size() == 2);
    REQUIRE(decoded.bias.size() == 2);
    REQUIRE(std::abs(decoded.gain[0] - asset.gain[0]) <= (1.0f / 4096.0f));
    REQUIRE(std::abs(decoded.bias[0] - asset.bias[0]) <= (1.0f / 64.0f));
    REQUIRE(std::abs(decoded.gain[1] - 1.0f) <= (1.0f / 4096.0f));
    REQUIRE(std::abs(decoded.bias[1] - 0.0f) <= (1.0f / 64.0f));

    // Apply decoded asset on a 1920x1080 RGB frame
    uv::calibration::ImageRgb8 frame;
    frame.width = uv::core::kRegionTableWidth;
    frame.height = uv::core::kRegionTableHeight;
    frame.data.assign(static_cast<size_t>(frame.width) * static_cast<size_t>(frame.height) * 3u, 100);
    // Make interpolated pixel clearly distinct from surrounding background
    const size_t interp_off = (static_cast<size_t>(24) * static_cast<size_t>(frame.width) + 20u) * 3u;
    frame.data[interp_off + 0] = 240;
    frame.data[interp_off + 1] = 240;
    frame.data[interp_off + 2] = 240;

    const auto corrected = uv::calibration::apply_asset_rgb(frame, decoded, decoded.domain);
    const size_t affine_off = (static_cast<size_t>(12) * static_cast<size_t>(frame.width) + 10u) * 3u;
    REQUIRE(corrected.data[affine_off] != frame.data[affine_off]);
    REQUIRE(corrected.data[interp_off] != frame.data[interp_off]);

    // Corrupted/truncated blob must throw std::invalid_argument
    std::vector<uint8_t> truncated(compiled.begin(), compiled.begin() + 16);
    REQUIRE_THROWS_AS(uv::core::decode_region_table_to_asset(truncated), std::invalid_argument);
    auto bad_crc = compiled;
    bad_crc.back() ^= 0xFFu;
    REQUIRE_THROWS_AS(uv::core::decode_region_table_to_asset(bad_crc), std::invalid_argument);
}

TEST_CASE("M2 Video frame extraction applies decoded UVCRGN1 .bin cleanly across frames",
          "[m2][video][region_table]") {
    const auto root = make_temp_dir("video_bin_preview");
    const auto cap_dir = root / "20261219_154900_preview";
    constexpr int w = uv::core::kRegionTableWidth;
    constexpr int h = uv::core::kRegionTableHeight;

    {
        uv::calibration::FrameCapture cap(cap_dir, 2.0, "usb", "TESTVID01", 8);
        cap.start();
        std::vector<uint8_t> frame1(static_cast<size_t>(w) * static_cast<size_t>(h) * 3u, 100);
        std::vector<uint8_t> frame2(static_cast<size_t>(w) * static_cast<size_t>(h) * 3u, 140);
        const auto t0 = std::chrono::steady_clock::now();
        REQUIRE(cap.submit_rgb(frame1.data(), w, h, w * 3, 1, t0));
        REQUIRE(cap.submit_rgb(frame2.data(), w, h, w * 3, 2, t0 + std::chrono::milliseconds(33)));
        cap.finish();
        cap.wait();
        REQUIRE(cap.saved_count() == 2);
    }

    const auto manifest_path = cap_dir / "capture.json";
    std::ifstream ifs(manifest_path);
    nlohmann::json manifest;
    ifs >> manifest;
    const auto video_path = cap_dir / manifest.at("video").get<std::string>();
    REQUIRE(std::filesystem::is_regular_file(video_path));

    const std::string serial = "TESTVID01";
    uv::core::FlatfieldAssetData asset;
    asset.version = 2;
    asset.width = w;
    asset.height = h;
    asset.domain = "decoded-full";
    asset.geometry_confirmed = true;
    asset.source_kind = "usb";
    asset.source_identity = serial;
    asset.x = {100};
    asset.y = {100};
    asset.gain = {1.25f};
    asset.bias = {-10.0f};
    asset.region = {1};
    asset.interpolate = {0};

    const auto compiled = uv::core::compile_region_table(asset, serial, "decoded-full", true, false, serial);
    const auto decoded_asset = uv::core::decode_region_table_to_asset(compiled);

    const auto f1 = uv::media::FfmpegDecoder::extract_frame_rgb(video_path, 1);
    const auto f2 = uv::media::FfmpegDecoder::extract_frame_rgb(video_path, 2);
    REQUIRE(f1.has_value());
    REQUIRE(f2.has_value());
    REQUIRE(f1->width == w);
    REQUIRE(f1->height == h);
    REQUIRE(f1->channels == 3);
    REQUIRE(f2->channels == 3);

    const size_t px_off = (static_cast<size_t>(100) * static_cast<size_t>(w) + 100u) * 3u;
    uv::calibration::ImageRgb8 rgb1{f1->width, f1->height, f1->data};
    uv::calibration::ImageRgb8 rgb2{f2->width, f2->height, f2->data};
    const auto out1 = uv::calibration::apply_asset_rgb(rgb1, decoded_asset, decoded_asset.domain);
    const auto out2 = uv::calibration::apply_asset_rgb(rgb2, decoded_asset, decoded_asset.domain);

    REQUIRE(out1.data[px_off] != rgb1.data[px_off]);
    REQUIRE(out2.data[px_off] != rgb2.data[px_off]);
    REQUIRE(out1.data[px_off] != out2.data[px_off]);

    std::error_code ec;
    std::filesystem::remove_all(root, ec);
}

TEST_CASE("M2 Flatfield low-brightness narrow-span scan detects weak spots, avoids bias drift, and interpolates out-of-range cores",
          "[m2][flatfield]") {
    const auto root = make_temp_dir("low_bright_narrow");
    constexpr int w = 320;
    constexpr int h = 240;
    constexpr int num_frames = 24;

    auto paint_scene = [&](std::vector<uint8_t>& rgb, uint8_t bg, int frame_idx) {
        rgb.assign(static_cast<size_t>(w) * static_cast<size_t>(h) * 3u, bg);

        auto set_px = [&](int x, int y, double val) {
            const uint8_t v = static_cast<uint8_t>(std::clamp<int>(static_cast<int>(std::lround(val)), 0, 255));
            const size_t idx = (static_cast<size_t>(y) * static_cast<size_t>(w) + static_cast<size_t>(x)) * 3u;
            rgb[idx] = rgb[idx + 1] = rgb[idx + 2] = v;
        };

        // 1) Soft dark spot around (80, 60) with 22% attenuation (only ~5.7 DN at bg=26)
        for (int dy = -5; dy <= 5; ++dy) {
            for (int dx = -5; dx <= 5; ++dx) {
                const double r = std::hypot(static_cast<double>(dx), static_cast<double>(dy));
                if (r > 5.0) continue;
                const double t = (r <= 2.5) ? 1.0 : (1.0 - (r - 2.5) / 2.5);
                set_px(80 + dx, 60 + dy, static_cast<double>(bg) * (1.0 - 0.22 * t));
            }
        }

        // 2) Thin dark horizontal line at y=170, x=[190..215] with 18% attenuation (~4.7 DN at bg=26)
        for (int y = 169; y <= 171; ++y) {
            for (int x = 190; x <= 215; ++x) {
                const double atten = (y == 170) ? 0.18 : 0.08;
                set_px(x, y, static_cast<double>(bg) * (1.0 - atten));
            }
        }

        // 3) Bipolar sharp flake around (210, 80): bright edge 1.75x (gain~0.57 < 0.75) adjacent to dark shadow 0.45x (gain~2.22 > 1.80)
        for (int dy = -3; dy <= 3; ++dy) {
            for (int dx = -5; dx <= 5; ++dx) {
                if (dy < 0) {
                    set_px(210 + dx, 80 + dy, static_cast<double>(bg) * 1.75);
                } else if (dy > 0) {
                    set_px(210 + dx, 80 + dy, static_cast<double>(bg) * 0.45);
                } else {
                    set_px(210 + dx, 80 + dy, static_cast<double>(bg) * 1.25);
                }
            }
        }

        // 4) Low-value dark spot around (100, 160) with 0.588x transmittance (f~12 < 16 at bg=21, true gain ~1.70)
        for (int dy = -2; dy <= 2; ++dy) {
            for (int dx = -2; dx <= 2; ++dx) {
                if (dx * dx + dy * dy <= 5) {
                    set_px(100 + dx, 160 + dy, static_cast<double>(bg) * 0.588);
                }
            }
        }

        // Deterministic ±1 DN temporal jitter to mimic real camera quantization noise
        for (int y = 0; y < h; ++y) {
            for (int x = 0; x < w; ++x) {
                const uint32_t hval = static_cast<uint32_t>(x * 73856093u ^ y * 19349663u ^ frame_idx * 83492791u);
                const int bucket = static_cast<int>(hval % 5u);
                const int delta = (bucket == 0) ? -1 : ((bucket == 4) ? 1 : 0);
                if (delta != 0) {
                    const size_t idx = (static_cast<size_t>(y) * static_cast<size_t>(w) + static_cast<size_t>(x)) * 3u;
                    const uint8_t v = static_cast<uint8_t>(std::clamp<int>(static_cast<int>(rgb[idx]) + delta, 0, 255));
                    rgb[idx] = rgb[idx + 1] = rgb[idx + 2] = v;
                }
            }
        }
    };

    auto write_level = [&](const std::string& name, uint8_t bg) {
        const auto dir = root / name;
        std::filesystem::create_directories(dir);
        nlohmann::json frames = nlohmann::json::array();
        std::vector<uint8_t> rgb;
        for (int f = 0; f < num_frames; ++f) {
            paint_scene(rgb, bg, f);
            char fname[64];
            std::snprintf(fname, sizeof(fname), "frame-%06d.bmp", f + 1);
            const int row_stride = w * 3;
            const int pad = (4 - (row_stride % 4)) % 4;
            const int bmp_stride = row_stride + pad;
            const uint32_t pixel_bytes = static_cast<uint32_t>(bmp_stride) * static_cast<uint32_t>(h);
            const uint32_t file_size = 54u + pixel_bytes;
            std::vector<uint8_t> bmp(file_size, 0);
            bmp[0] = 'B';
            bmp[1] = 'M';
            auto put32 = [&](size_t off, uint32_t v) {
                bmp[off] = static_cast<uint8_t>(v & 0xFFu);
                bmp[off + 1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
                bmp[off + 2] = static_cast<uint8_t>((v >> 16) & 0xFFu);
                bmp[off + 3] = static_cast<uint8_t>((v >> 24) & 0xFFu);
            };
            auto put16 = [&](size_t off, uint16_t v) {
                bmp[off] = static_cast<uint8_t>(v & 0xFFu);
                bmp[off + 1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
            };
            put32(2, file_size);
            put32(10, 54);
            put32(14, 40);
            put32(18, static_cast<uint32_t>(w));
            put32(22, static_cast<uint32_t>(h));
            put16(26, 1);
            put16(28, 24);
            put32(34, pixel_bytes);
            uint8_t* dst_base = bmp.data() + 54;
            for (int y = 0; y < h; ++y) {
                const uint8_t* src_row = rgb.data() + static_cast<size_t>(h - 1 - y) * static_cast<size_t>(row_stride);
                uint8_t* dst_row = dst_base + static_cast<size_t>(y) * static_cast<size_t>(bmp_stride);
                for (int x = 0; x < w; ++x) {
                    dst_row[x * 3 + 0] = src_row[x * 3 + 2];
                    dst_row[x * 3 + 1] = src_row[x * 3 + 1];
                    dst_row[x * 3 + 2] = src_row[x * 3 + 0];
                }
            }
            uv::calibration::atomic_write_bytes(dir / fname, bmp, /*sync=*/false, /*overwrite=*/true);
            frames.push_back({{"file", fname}, {"sequence", f + 1}, {"elapsed", f * 0.033}});
        }
        nlohmann::json meta = {
            {"version", 1},
            {"duration", 1.0},
            {"source_kind", "usb"},
            {"source_identity", "usb:low-cam"},
            {"error", nullptr},
            {"frames", frames},
            {"stats", {{"saved_frames", num_frames}}},
        };
        uv::calibration::atomic_write_text(dir / "capture.json", meta.dump(2), /*sync=*/false, /*overwrite=*/true);
        return dir;
    };

    const auto ds1 = write_level("lvl_021", 21);
    const auto ds2 = write_level("lvl_026", 26);

    const auto scan_out = uv::calibration::scan_datasets({ds1, ds2}, true, true, 24);
    const auto& asset = scan_out.result.asset;

    auto found_near = [&](int cx, int cy, int rx, int ry) {
        for (const auto& c : scan_out.result.candidates) {
            if (c.kind != "review" && std::abs(c.x - cx) <= rx && std::abs(c.y - cy) <= ry) {
                return true;
            }
        }
        return false;
    };
    REQUIRE(found_near(80, 60, 6, 6));     // weak soft dark spot
    REQUIRE(found_near(202, 170, 15, 3));  // thin dark horizontal line
    REQUIRE(found_near(210, 80, 8, 5));    // bipolar sharp flake
    REQUIRE(found_near(100, 160, 4, 4));   // low-value dark spot (f < 16)

    std::map<std::pair<int, int>, size_t> lookup;
    for (size_t i = 0; i < asset.x.size(); ++i) {
        lookup[{asset.x[i], asset.y[i]}] = i;
    }

    // Bipolar flake out-of-range bright/dark core pixels must be promoted to interpolate == 1
    REQUIRE(lookup.contains({210, 78}));
    REQUIRE(lookup.contains({210, 82}));
    const uint8_t i_bright = asset.interpolate.empty() ? 0 : asset.interpolate[lookup.at({210, 78})];
    const uint8_t i_dark = asset.interpolate.empty() ? 0 : asset.interpolate[lookup.at({210, 82})];
    REQUIRE(i_bright == 1);
    REQUIRE(i_dark == 1);

    // Low-value dark spot (100, 160) must use pure multiplicative gain (bias == 0, gain ~ 1.70)
    REQUIRE(lookup.contains({100, 160}));
    const size_t idx_low = lookup.at({100, 160});
    const uint8_t low_interp = asset.interpolate.empty() ? 0 : asset.interpolate[idx_low];
    REQUIRE(low_interp == 0);
    REQUIRE(asset.gain[idx_low] >= 1.55f);
    REQUIRE(asset.gain[idx_low] <= 1.80f);
    REQUIRE(std::abs(asset.bias[idx_low]) <= 0.1f);

    // Verify 16 px board donor check passes when mapped to 1920x1080 coordinates
    uv::core::FlatfieldAssetData as_1080 = asset;
    as_1080.width = 1920;
    as_1080.height = 1080;
    REQUIRE_FALSE(uv::core::find_missing_board_donor(as_1080).has_value());

    // Build noise-free test frames at bg=26 and extrapolated 3x brightness bg=80
    auto make_clean_frame = [&](uint8_t bg) {
        uv::calibration::ImageRgb8 img;
        img.width = w;
        img.height = h;
        img.data.assign(static_cast<size_t>(w) * static_cast<size_t>(h) * 3u, bg);
        auto set_px = [&](int x, int y, double val) {
            const uint8_t v = static_cast<uint8_t>(std::clamp<int>(static_cast<int>(std::lround(val)), 0, 255));
            const size_t idx = (static_cast<size_t>(y) * static_cast<size_t>(w) + static_cast<size_t>(x)) * 3u;
            img.data[idx] = img.data[idx + 1] = img.data[idx + 2] = v;
        };
        for (int dy = -5; dy <= 5; ++dy) {
            for (int dx = -5; dx <= 5; ++dx) {
                const double r = std::hypot(static_cast<double>(dx), static_cast<double>(dy));
                if (r > 5.0) continue;
                const double t = (r <= 2.5) ? 1.0 : (1.0 - (r - 2.5) / 2.5);
                set_px(80 + dx, 60 + dy, static_cast<double>(bg) * (1.0 - 0.22 * t));
            }
        }
        for (int y = 169; y <= 171; ++y) {
            for (int x = 190; x <= 215; ++x) {
                const double atten = (y == 170) ? 0.18 : 0.08;
                set_px(x, y, static_cast<double>(bg) * (1.0 - atten));
            }
        }
        for (int dy = -3; dy <= 3; ++dy) {
            for (int dx = -5; dx <= 5; ++dx) {
                if (dy < 0) set_px(210 + dx, 80 + dy, static_cast<double>(bg) * 1.75);
                else if (dy > 0) set_px(210 + dx, 80 + dy, static_cast<double>(bg) * 0.45);
                else set_px(210 + dx, 80 + dy, static_cast<double>(bg) * 1.25);
            }
        }
        for (int dy = -2; dy <= 2; ++dy) {
            for (int dx = -2; dx <= 2; ++dx) {
                if (dx * dx + dy * dy <= 5) {
                    set_px(100 + dx, 160 + dy, static_cast<double>(bg) * 0.588);
                }
            }
        }
        return img;
    };

    auto check_max_err = [&](uint8_t bg, int limit) {
        const auto frame = make_clean_frame(bg);
        const auto corrected = uv::calibration::apply_asset_rgb(frame, asset);
        auto max_roi_err = [&](int x0, int x1, int y0, int y1) {
            int me = 0;
            for (int y = y0; y <= y1; ++y) {
                for (int x = x0; x <= x1; ++x) {
                    const int v = static_cast<int>(corrected.data[(static_cast<size_t>(y) * w + static_cast<size_t>(x)) * 3u]);
                    me = std::max(me, std::abs(v - static_cast<int>(bg)));
                }
            }
            return me;
        };
        REQUIRE(max_roi_err(73, 87, 53, 67) <= limit);
        REQUIRE(max_roi_err(188, 217, 168, 172) <= limit);
        REQUIRE(max_roi_err(203, 217, 75, 85) <= limit);
        REQUIRE(max_roi_err(96, 104, 156, 164) <= limit);
    };

    check_max_err(26, 2);
    check_max_err(80, 4);

    std::error_code ec;
    std::filesystem::remove_all(root, ec);
}
