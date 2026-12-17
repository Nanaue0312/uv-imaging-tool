#pragma once

#include <cstdint>
#include <optional>
#include <tuple>
#include <vector>

namespace uv::core {

inline constexpr int kMarkerRows = 10;
inline constexpr int kMarkerCols = 16;
inline constexpr int kMarkerBytes = 20;
inline constexpr uint8_t kMarkerLow = 16;
inline constexpr uint8_t kMarkerHigh = 64;

struct FrameMarker {
    uint8_t camera_id = 0;
    uint64_t stream_id = 0;
    uint32_t frame_seq = 0;
    int x = 0;
    int y = 0;
    int width = 0;
    int height = 0;

    bool operator==(const FrameMarker&) const = default;
};

struct MarkerRegion {
    int x = 0;
    int y = 0;
    int cell = 0;
};

MarkerRegion marker_region(int width, int height);
uint16_t frame_marker_crc16(const uint8_t* data, size_t size);

/**
 * Decode the 10x16 binary frame marker at the bottom-left corner of an image.
 * Supports 1-channel grayscale (channels=1) or 3/4-channel interleaved uint8 frames.
 */
std::optional<FrameMarker> decode_frame_marker(const uint8_t* data,
                                               int width,
                                               int height,
                                               int stride_bytes,
                                               int channels = 1);

/**
 * Encode a test marker in-place into a uint8 grayscale or RGB/BGR buffer.
 */
void encode_frame_marker(uint8_t* data,
                         int width,
                         int height,
                         int stride_bytes,
                         int channels,
                         uint32_t frame_seq,
                         uint64_t stream_id = 1,
                         uint8_t camera_id = 0);

}  // namespace uv::core
