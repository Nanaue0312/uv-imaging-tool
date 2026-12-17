#include "core/frame_marker.h"

#include <algorithm>
#include <array>
#include <limits>
#include <stdexcept>

namespace uv::core {

namespace {

constexpr uint8_t kMagic0 = 0xD3;
constexpr uint8_t kMagic1 = 0x91;
constexpr uint8_t kTail0 = 0x2C;
constexpr uint8_t kTail1 = 0x8D;

std::array<uint8_t, kMarkerBytes> build_packet(uint8_t camera_id, uint64_t stream_id, uint32_t frame_seq) {
    if (stream_id == 0) {
        throw std::invalid_argument("stream_id 必须在 1 到 0xffffffffffffffff 之间。");
    }
    if (frame_seq == 0) {
        throw std::invalid_argument("frame_seq 必须在 1 到 0xffffffff 之间。");
    }

    std::array<uint8_t, kMarkerBytes> payload{};
    payload[0] = kMagic0;
    payload[1] = kMagic1;
    payload[2] = 1;
    payload[3] = camera_id;
    for (int i = 0; i < 8; ++i) {
        payload[4 + i] = static_cast<uint8_t>((stream_id >> (56 - 8 * i)) & 0xFFu);
    }
    for (int i = 0; i < 4; ++i) {
        payload[12 + i] = static_cast<uint8_t>((frame_seq >> (24 - 8 * i)) & 0xFFu);
    }
    const uint16_t crc = frame_marker_crc16(payload.data(), 16);
    payload[16] = static_cast<uint8_t>((crc >> 8) & 0xFFu);
    payload[17] = static_cast<uint8_t>(crc & 0xFFu);
    payload[18] = kTail0;
    payload[19] = kTail1;
    return payload;
}

}  // namespace

MarkerRegion marker_region(int width, int height) {
    if (width < 640 || height < 360) {
        throw std::invalid_argument("画面尺寸过小，不能包含帧标记。");
    }
    const int cell = width / 320;
    return MarkerRegion{
        2 * cell,
        height - (kMarkerRows + 2) * cell,
        cell,
    };
}

uint16_t frame_marker_crc16(const uint8_t* data, size_t size) {
    uint16_t crc = 0xFFFFu;
    for (size_t i = 0; i < size; ++i) {
        crc ^= static_cast<uint16_t>(data[i]) << 8;
        for (int b = 0; b < 8; ++b) {
            if (crc & 0x8000u) {
                crc = static_cast<uint16_t>((crc << 1) ^ 0x1021u);
            } else {
                crc = static_cast<uint16_t>(crc << 1);
            }
        }
    }
    return crc;
}

std::optional<FrameMarker> decode_frame_marker(const uint8_t* data,
                                               int width,
                                               int height,
                                               int stride_bytes,
                                               int channels) {
    if (!data || width < 640 || height < 360 || (channels != 1 && channels < 3)) {
        return std::nullopt;
    }

    const MarkerRegion reg = marker_region(width, height);
    const int inset = std::max(1, reg.cell / 4);
    const int inner = reg.cell - 2 * inset;
    if (inner <= 0) {
        return std::nullopt;
    }

    const int marker_width = kMarkerCols * reg.cell;
    const int marker_height = kMarkerRows * reg.cell;
    if (reg.x < 0 || reg.y < 0 || reg.x + marker_width > width || reg.y + marker_height > height) {
        return std::nullopt;
    }

    std::array<float, kMarkerRows * kMarkerCols> samples{};
    float low = std::numeric_limits<float>::max();
    float high = std::numeric_limits<float>::lowest();
    const float inv_area = 1.0f / static_cast<float>(inner * inner);

    for (int r = 0; r < kMarkerRows; ++r) {
        for (int c = 0; c < kMarkerCols; ++c) {
            double sum = 0.0;
            const int y_start = reg.y + r * reg.cell + inset;
            const int x_start = reg.x + c * reg.cell + inset;
            for (int dy = 0; dy < inner; ++dy) {
                const uint8_t* row = data + static_cast<size_t>(y_start + dy) * stride_bytes;
                if (channels == 1) {
                    for (int dx = 0; dx < inner; ++dx) {
                        sum += static_cast<double>(row[x_start + dx]);
                    }
                } else {
                    for (int dx = 0; dx < inner; ++dx) {
                        const uint8_t* px = row + static_cast<size_t>(x_start + dx) * channels;
                        sum += (static_cast<double>(px[0]) + px[1] + px[2]) / 3.0;
                    }
                }
            }
            const float mean = static_cast<float>(sum * inv_area);
            samples[static_cast<size_t>(r * kMarkerCols + c)] = mean;
            low = std::min(low, mean);
            high = std::max(high, mean);
        }
    }

    if (high - low < 35.0f) {
        return std::nullopt;
    }

    const float threshold = (low + high) * 0.5f;
    std::array<uint8_t, kMarkerBytes> payload{};
    for (int bit = 0; bit < kMarkerRows * kMarkerCols; ++bit) {
        if (samples[static_cast<size_t>(bit)] > threshold) {
            payload[static_cast<size_t>(bit / 8)] |= static_cast<uint8_t>(1u << (7 - (bit % 8)));
        }
    }

    if (payload[0] != kMagic0 || payload[1] != kMagic1 || payload[2] != 1 ||
        payload[18] != kTail0 || payload[19] != kTail1) {
        return std::nullopt;
    }

    const uint16_t stored_crc = static_cast<uint16_t>((static_cast<uint16_t>(payload[16]) << 8) | payload[17]);
    if (stored_crc != frame_marker_crc16(payload.data(), 16)) {
        return std::nullopt;
    }

    uint64_t stream_id = 0;
    for (int i = 0; i < 8; ++i) {
        stream_id = (stream_id << 8) | payload[4 + i];
    }
    uint32_t frame_seq = 0;
    for (int i = 0; i < 4; ++i) {
        frame_seq = (frame_seq << 8) | payload[12 + i];
    }

    return FrameMarker{
        payload[3],
        stream_id,
        frame_seq,
        reg.x,
        reg.y,
        marker_width,
        marker_height,
    };
}

void encode_frame_marker(uint8_t* data,
                         int width,
                         int height,
                         int stride_bytes,
                         int channels,
                         uint32_t frame_seq,
                         uint64_t stream_id,
                         uint8_t camera_id) {
    if (!data || (channels != 1 && channels < 3)) {
        throw std::invalid_argument("不支持的帧形状或空指针。");
    }
    const MarkerRegion reg = marker_region(width, height);
    const auto payload = build_packet(camera_id, stream_id, frame_seq);

    for (int r = 0; r < kMarkerRows; ++r) {
        for (int c = 0; c < kMarkerCols; ++c) {
            const int bit = r * kMarkerCols + c;
            const bool is_high = (payload[static_cast<size_t>(bit / 8)] & (1u << (7 - (bit % 8)))) != 0;
            const uint8_t value = is_high ? kMarkerHigh : kMarkerLow;

            const int y0 = reg.y + r * reg.cell;
            const int x0 = reg.x + c * reg.cell;
            for (int dy = 0; dy < reg.cell; ++dy) {
                uint8_t* row = data + static_cast<size_t>(y0 + dy) * stride_bytes;
                if (channels == 1) {
                    std::fill_n(row + x0, reg.cell, value);
                } else {
                    for (int dx = 0; dx < reg.cell; ++dx) {
                        uint8_t* px = row + static_cast<size_t>(x0 + dx) * channels;
                        px[0] = value;
                        px[1] = value;
                        px[2] = value;
                    }
                }
            }
        }
    }
}

}  // namespace uv::core
