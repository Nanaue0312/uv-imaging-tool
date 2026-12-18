#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>

#include "calibration/adb_deploy.h"
#include "calibration/flatfield.h"
#include "calibration/frame_capture.h"
#include "core/npz_io.h"
#include "core/region_table.h"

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
