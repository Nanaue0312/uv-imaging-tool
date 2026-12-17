#pragma once

#include <array>
#include <cstdint>
#include <map>
#include <string>
#include <vector>

namespace uv::core {

inline constexpr size_t kDacNodeCount = 17;
inline constexpr size_t kDacLutSize = 4096;
inline constexpr std::array<uint16_t, kDacNodeCount> kDacNodeX = {
    0, 256, 512, 768, 1024, 1280, 1536, 1792, 2048,
    2304, 2560, 2816, 3072, 3328, 3584, 3840, 4095,
};

struct DacManualPoint {
    uint16_t x = 0;
    uint16_t y = 0;
    double reference_mean = 0.0;
    double target_mean = 0.0;
    std::string recorded_utc;

    void validate() const;
};

/**
 * Validate 17 manual points (fixed NODE_X, monotonic non-decreasing y in [0, 4095])
 * and compute the 4096-entry LUT using exact integer half-up linear interpolation.
 */
std::array<uint16_t, kDacLutSize> interpolate_dac_lut(const std::map<uint16_t, DacManualPoint>& points);

/**
 * Serialize the 4096-entry LUT to little-endian uint16 binary (8192 bytes).
 */
std::vector<uint8_t> serialize_dac_lut_bin(const std::array<uint16_t, kDacLutSize>& lut);

/**
 * Export complete dac-lut.zip bundle (curve.bin, curve.csv, curve.json)
 * byte-compatible with the Python implementation.
 */
std::vector<uint8_t> export_dac_lut_zip(const std::string& target_identity,
                                        const std::string& reference_identity,
                                        const std::map<uint16_t, DacManualPoint>& points,
                                        const std::string& created_utc = "");

}  // namespace uv::core
