#include "calibration/flatfield.h"
#include "core/dac_calibration.h"
#include "core/npz_io.h"
#include "core/region_table.h"
#include "core/spot_detector.h"

#include <nlohmann/json.hpp>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <string>

#ifdef UV_HAS_OPENCV
#include <opencv2/imgcodecs.hpp>
#endif

int main(int argc, char* argv[]) {
    if (argc < 2) {
        std::cerr << "Usage: uv_golden_tool <out_dir> [sample_count]\n";
        return 2;
    }
    const std::filesystem::path out_dir(argv[1]);
    std::filesystem::create_directories(out_dir);

    // 1. Export NPZ v2 and UVCRGN1 .bin
    uv::core::FlatfieldAssetData asset;
    asset.version = 2;
    asset.width = 1920;
    asset.height = 1080;
    asset.domain = "decoded-full";
    asset.source_kind = "usb";
    asset.source_identity = "usb:golden-01";
    asset.geometry_confirmed = true;
    asset.x = {100, 101, 200};
    asset.y = {50, 50, 80};
    asset.gain = {1.125f, 1.8f, 1.0f};
    asset.bias = {-2.5f, 3.0f, 0.0f};
    asset.region = {50 * 1920 + 100, 50 * 1920 + 100, 80 * 1920 + 200};
    asset.interpolate = {0, 0, 1};

    uv::core::save_flatfield_npz(out_dir / "cpp_asset.npz", asset);

    const auto region_bin = uv::core::compile_region_table(asset, "SN-GOLDEN-01", "decoded-full");
    {
        std::ofstream out(out_dir / "cpp_regions.bin", std::ios::binary);
        out.write(reinterpret_cast<const char*>(region_bin.data()), static_cast<std::streamsize>(region_bin.size()));
    }

    // 2. Export DAC LUT zip
    std::map<uint16_t, uv::core::DacManualPoint> pts;
    for (uint16_t x : uv::core::kDacNodeX) {
        pts[x] = uv::core::DacManualPoint{
            x,
            static_cast<uint16_t>(x == 4095 ? 4095 : x / 2),
            100.5,
            100.25,
            "2026-12-17T00:00:00+00:00",
        };
    }
    const auto lut_zip = uv::core::export_dac_lut_zip("target-01", "ref-01", pts, "2026-12-17T00:00:00+00:00");
    {
        std::ofstream out(out_dir / "cpp_dac_lut.zip", std::ios::binary);
        out.write(reinterpret_cast<const char*>(lut_zip.data()), static_cast<std::streamsize>(lut_zip.size()));
    }

    // 3. If Python-generated NPZ exists in out_dir, verify C++ loads it identically
    const auto py_npz = out_dir / "py_asset.npz";
    if (std::filesystem::exists(py_npz)) {
        const auto loaded = uv::core::load_flatfield_npz(py_npz);
        if (loaded.x != asset.x || loaded.y != asset.y || loaded.region != asset.region ||
            loaded.interpolate != asset.interpolate || loaded.source_identity != asset.source_identity) {
            std::cerr << "Mismatch loading py_asset.npz!\n";
            return 1;
        }
    }

    // 4. If Python-generated spot test PNG exists, run SpotDetector and dump JSON boxes
#ifdef UV_HAS_OPENCV
    const auto spot_png = out_dir / "spot_test.png";
    if (std::filesystem::exists(spot_png)) {
        cv::Mat img = cv::imread(spot_png.string(), cv::IMREAD_UNCHANGED);
        uv::core::DetectionSettings settings;
        uv::core::SpotDetector detector;
        const auto res = detector.detect_mat(img, settings, false);
        nlohmann::json out_j;
        out_j["spot_count"] = res.spot_count;
        out_j["boxes"] = nlohmann::json::array();
        for (const auto& b : res.bounding_boxes) {
            out_j["boxes"].push_back({b.x, b.y, b.width, b.height});
        }
        if (res.device_marker.has_value()) {
            out_j["marker"] = {
                {"camera_id", res.device_marker->camera_id},
                {"stream_id", res.device_marker->stream_id},
                {"frame_seq", res.device_marker->frame_seq},
            };
        } else {
            out_j["marker"] = nullptr;
        }
        std::ofstream out(out_dir / "cpp_spots.json", std::ios::binary);
        out << out_j.dump(2) << '\n';
    }

    // 5. If Python-generated flatfield datasets exist under out_dir/ff_datasets, run scan_datasets
    const auto ff_dir = out_dir / "ff_datasets";
    if (std::filesystem::exists(ff_dir)) {
        const int sample_count = (argc >= 3)
            ? std::clamp(std::stoi(argv[2]),
                         uv::calibration::kFlatfieldMinFrames,
                         uv::calibration::kFlatfieldMaxFrames)
            : 5;
        const auto discovered = uv::calibration::discover_datasets(ff_dir);
        const auto scan_out = uv::calibration::scan_datasets(discovered, true, true, sample_count);
        nlohmann::json ff_j;
        ff_j["width"] = scan_out.result.asset.width;
        ff_j["height"] = scan_out.result.asset.height;
        ff_j["candidates"] = nlohmann::json::array();
        for (const auto& c : scan_out.result.candidates) {
            ff_j["candidates"].push_back({
                {"x", c.x},
                {"y", c.y},
                {"kind", c.kind},
                {"confidence", c.confidence},
            });
        }
        std::vector<std::pair<int, int>> centers;
        for (const auto& c : scan_out.result.candidates) {
            if (c.kind != "review") centers.emplace_back(c.x, c.y);
        }
        if (!centers.empty()) {
            const auto asset = uv::calibration::select_soft_regions(scan_out.result.asset, centers);
            uv::core::save_flatfield_npz(out_dir / "cpp_ff_scanned.npz", asset);
            ff_j["asset_pixel_count"] = asset.x.size();
        }
        std::ofstream out(out_dir / "cpp_flatfield.json", std::ios::binary);
        out << ff_j.dump(2) << '\n';
    }
#endif

    std::cout << "uv_golden_tool ok\n";
    return 0;
}
