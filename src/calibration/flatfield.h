#pragma once

#include "core/region_table.h"

#include <cstdint>
#include <filesystem>
#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace uv::calibration {

inline constexpr int kFlatfieldMinFrames = 5;
inline constexpr int kFlatfieldMaxFrames = 160;
inline constexpr size_t kFlatfieldMaxPixels = 4096u * 4096u;

class ScanCancelled : public std::runtime_error {
public:
    explicit ScanCancelled(const std::string& msg = "扫描已取消。") : std::runtime_error(msg) {}
};

using CancelCallback = std::function<bool()>;

struct Candidate {
    int x = 0;
    int y = 0;
    std::string kind;  // "bright" | "dark" | "soft" | "review" | "manual"
    std::vector<double> centers;
    std::vector<double> backgrounds;
    double confidence = 0.0;
    std::string reason;
};

struct ScanResult {
    std::vector<Candidate> candidates;
    uv::core::FlatfieldAssetData asset;
    bool deployable = false;
    std::vector<std::string> warnings;
    std::optional<std::string> source_identity;
};

struct DatasetInfo {
    std::filesystem::path path;
    int frame_count = 0;
    int width = 0;
    int height = 0;
    bool has_manifest = false;
    std::optional<std::string> source_kind;
    std::optional<std::string> source_identity;
    std::optional<std::string> manifest_error;
};

struct AssetSummary {
    int width = 0;
    int height = 0;
    std::string domain;
    int pixel_count = 0;
    int region_count = 0;
    int affine_count = 0;
    int interpolate_count = 0;
    std::optional<std::string> source_kind;
    std::optional<std::string> source_identity;
    bool geometry_confirmed = false;
    bool board_compatible = false;
    std::optional<std::string> board_blocker;
};

struct ImageRgb8 {
    int width = 0;
    int height = 0;
    std::vector<uint8_t> data;  // RGB8 tightly packed (width * height * 3)

    bool empty() const { return width <= 0 || height <= 0 || data.empty(); }
};

struct DatasetScanOutput {
    ScanResult result;
    std::vector<std::filesystem::path> ordered_paths;
    std::vector<double> levels;
};

/**
 * Discover capture-manifest directories or plain image directories under `directory`.
 */
std::vector<std::filesystem::path> discover_datasets(const std::filesystem::path& directory,
                                                     int max_depth = 3);

/**
 * Inspect a capture manifest directory or plain image directory without decoding all frames.
 */
DatasetInfo inspect_dataset(const std::filesystem::path& directory);

/**
 * Load the first valid frame of a capture or plain image directory as contiguous 8-bit RGB.
 */
ImageRgb8 load_reference_frame(const std::filesystem::path& directory);

/**
 * Decode any supported 8-bit image file (BMP/PNG/JPG/TIF) as contiguous 8-bit RGB.
 */
ImageRgb8 load_image_rgb(const std::filesystem::path& path);

/**
 * Save a contiguous 8-bit RGB image as lossless PNG (atomically).
 */
void save_image_png(const std::filesystem::path& path, const ImageRgb8& rgb);

/**
 * Analyze 1 or more selected capture/image directories; sorts by measured brightness.
 * Mirrors Python `noise_detect.defects.flatfield.scan_datasets()`.
 */
DatasetScanOutput scan_datasets(const std::vector<std::filesystem::path>& directories,
                                bool geometry_confirmed = true,
                                bool allow_mixed_sources = true,
                                int sample_count = 64,
                                const CancelCallback& cancel = nullptr);

/**
 * Keep exactly the approved region centers from `asset`.
 * Mirrors Python `flatfield.select_soft()`.
 */
uv::core::FlatfieldAssetData select_soft_regions(
    const uv::core::FlatfieldAssetData& asset,
    const std::vector<std::pair<int, int>>& centers);

/**
 * Append user-marked manual defect pixels (using neighbor interpolation) onto an existing
 * FlatfieldAssetData, skipping pixels already present in `base` and deduplicating manual coordinates.
 * Groups connected manual components (8-connectivity) so each manual spot forms a clean region
 * with its centroid pixel as region id (`cy * width + cx`).
 */
uv::core::FlatfieldAssetData merge_manual_pixels(
    const uv::core::FlatfieldAssetData& base,
    const std::vector<std::pair<int, int>>& manual_pixels);

/**
 * Build Candidate entries describing the connected components of `manual_pixels` (for UI review list
 * and overlay display) alongside their pixel counts.
 */
std::vector<std::pair<Candidate, int>> build_manual_candidates(
    int width,
    int height,
    const std::vector<std::pair<int, int>>& manual_pixels,
    const ImageRgb8* reference_rgb = nullptr);

/**
 * Summarize a FlatfieldAssetData and check 1080p UVCRGN1 compatibility.
 */
AssetSummary summarize_asset(const uv::core::FlatfieldAssetData& asset);

/**
 * Apply a FlatfieldAssetData to an 8-bit RGB frame (preserving chroma via luma delta,
 * matching Python `flatfield.apply_asset()` including `cv::INPAINT_NS` for interpolated pixels).
 */
ImageRgb8 apply_asset_rgb(const ImageRgb8& frame,
                          const uv::core::FlatfieldAssetData& asset,
                          const std::string& domain = "decoded-full",
                          const std::optional<std::string>& source_identity = std::nullopt);

}  // namespace uv::calibration
