#include "core/config.h"

#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>

#include <filesystem>
#include <fstream>

using namespace uv::core;

TEST_CASE("DetectionSettings validates bounds and odd kernel sizes", "[config]") {
    DetectionSettings s;
    REQUIRE_NOTHROW(s.validate());

    SECTION("white_threshold out of range") {
        s.white_threshold = 256;
        REQUIRE_THROWS_AS(s.validate(), std::invalid_argument);
        s.white_threshold = -1;
        REQUIRE_THROWS_AS(s.validate(), std::invalid_argument);
    }

    SECTION("even kernel size rejected") {
        s.blur_kernel_size = 4;
        REQUIRE_THROWS_AS(s.validate(), std::invalid_argument);
        s.blur_kernel_size = 3;
        s.morphology_kernel_size = 2;
        REQUIRE_THROWS_AS(s.validate(), std::invalid_argument);
    }

    SECTION("max_spot_area < min_spot_area rejected") {
        s.min_spot_area = 20;
        s.max_spot_area = 10;
        REQUIRE_THROWS_AS(s.validate(), std::invalid_argument);
    }
}

TEST_CASE("AppConfig round-trips JSON compatible with Python schema", "[config]") {
    const auto tmp_dir = std::filesystem::temp_directory_path() / "uv_cpp_test_config";
    std::filesystem::create_directories(tmp_dir);
    const auto cfg_path = tmp_dir / "config.json";

    AppConfig original;
    original.detection.white_threshold = 195;
    original.detection.min_spot_area = 8;
    original.detection.max_spot_area = 400;
    original.detection.blur_kernel_size = 5;
    original.detection.morphology_kernel_size = 3;
    original.output_directory = tmp_dir / "custom_out";
    original.usb_pu_controls.brightness = 42.5;
    original.usb_pu_controls.saturation = 128.0;
    original.export_spot_coordinates = true;

    original.save(cfg_path);

    const AppConfig loaded = AppConfig::load(cfg_path);
    REQUIRE(loaded.detection == original.detection);
    REQUIRE(loaded.output_directory == original.output_directory);
    REQUIRE(loaded.usb_pu_controls.brightness.has_value());
    REQUIRE(*loaded.usb_pu_controls.brightness == Catch::Approx(42.5));
    REQUIRE(loaded.usb_pu_controls.saturation.has_value());
    REQUIRE(*loaded.usb_pu_controls.saturation == Catch::Approx(128.0));
    REQUIRE_FALSE(loaded.usb_pu_controls.gain.has_value());
    REQUIRE(loaded.export_spot_coordinates == true);
    REQUIRE(loaded.module_output_directory(kModuleNoiseDetect) == original.output_directory / "noise-detect");

    std::filesystem::remove_all(tmp_dir);
}

TEST_CASE("AppConfig loads legacy output_directory and string bool safely", "[config]") {
    const auto tmp_dir = std::filesystem::temp_directory_path() / "uv_cpp_test_legacy";
    std::filesystem::create_directories(tmp_dir);
    const auto cfg_path = tmp_dir / "legacy.json";

    {
        std::ofstream out(cfg_path);
        out << R"({
            "detection": {"white_threshold": 210},
            "output_directory": "/custom/legacy/root",
            "export_spot_coordinates": "true"
        })";
    }

    const AppConfig loaded = AppConfig::load(cfg_path);
    REQUIRE(loaded.detection.white_threshold == 210);
    REQUIRE(loaded.output_directory == std::filesystem::path("/custom/legacy/root"));
    REQUIRE(loaded.export_spot_coordinates == true);

    std::filesystem::remove_all(tmp_dir);
}

TEST_CASE("default_output_directory uses dedicated app subfolder under system temp and migrates raw temp", "[config]") {
    const auto def_dir = default_output_directory();
    REQUIRE(def_dir.filename() == kAppTempDirName);

    const auto tmp_dir = std::filesystem::temp_directory_path() / "uv_cpp_test_temp_migrate";
    std::filesystem::create_directories(tmp_dir);
    const auto cfg_path = tmp_dir / "raw_temp.json";

    const auto raw_temp = def_dir.parent_path();
    {
        std::ofstream out(cfg_path);
        out << "{\"output_root\": \"" << raw_temp.generic_string() << "\"}";
    }

    const AppConfig loaded = AppConfig::load(cfg_path);
    REQUIRE(loaded.output_directory == def_dir);

    std::filesystem::remove_all(tmp_dir);
}

TEST_CASE("BoundingBox computes exact pixel center matching Python DetectionResult", "[models]") {
    const BoundingBox box{20, 10, 5, 5};
    const auto [cx, cy] = box.center();
    REQUIRE(cx == Catch::Approx(22.0));
    REQUIRE(cy == Catch::Approx(12.0));
}
