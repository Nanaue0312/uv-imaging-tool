#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <utility>
#include <vector>

namespace uv::core {

inline constexpr int kRegionTableWidth = 1920;
inline constexpr int kRegionTableHeight = 1080;
inline constexpr size_t kRegionTableMaxEntries = 65536;
inline constexpr size_t kRegionTableHeaderSize = 36;
inline constexpr size_t kRegionTableEntrySize = 12;
inline constexpr int16_t kRegionTableMinGainQ12 = 3072;   // 0.75 * 4096
inline constexpr int16_t kRegionTableMaxGainQ12 = 7372;   // ~1.80 * 4096
inline constexpr int16_t kRegionTableMinBiasQ6 = -4096;   // -64.0 * 64
inline constexpr int16_t kRegionTableMaxBiasQ6 = 4096;    // +64.0 * 64

struct FlatfieldAssetData {
    int version = 1;
    int width = 0;
    int height = 0;
    std::string domain = "decoded-full";
    std::string source_kind;
    std::string source_identity;
    bool geometry_confirmed = false;

    std::vector<int32_t> x;
    std::vector<int32_t> y;
    std::vector<float> gain;
    std::vector<float> bias;
    std::vector<int32_t> region;
    std::vector<uint8_t> interpolate;  // empty for version 1, or size == x.size() (0/1)

    void validate() const;
    bool has_interpolation() const;
};

struct RegionTableInfo {
    uint16_t version = 0;
    uint32_t width = 0;
    uint32_t height = 0;
    std::string board_y_domain;
    uint32_t entry_count = 0;
    uint32_t affine_count = 0;
    uint32_t interpolate_count = 0;
    std::string serial;
    uint32_t crc32 = 0;
};

std::optional<std::pair<int, int>> find_missing_board_donor(const FlatfieldAssetData& asset);

std::vector<uint8_t> compile_region_table(const FlatfieldAssetData& asset,
                                          const std::string& confirmed_serial,
                                          const std::string& board_y_domain = "decoded-full",
                                          bool native_geometry_confirmed = true,
                                          bool strict_source = false,
                                          const std::string& source_identity = "");

RegionTableInfo parse_region_table(const std::vector<uint8_t>& blob);

FlatfieldAssetData decode_region_table_to_asset(const std::vector<uint8_t>& blob);

}  // namespace uv::core
