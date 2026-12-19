#include "core/region_table.h"

#include <miniz.h>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <map>
#include <regex>
#include <stdexcept>
#include <unordered_set>

namespace uv::core {

namespace {

constexpr uint8_t kMagic[8] = {'U', 'V', 'C', 'R', 'G', 'N', '1', '\0'};

uint16_t read_u16_le(const uint8_t* p) {
    return static_cast<uint16_t>(p[0]) | (static_cast<uint16_t>(p[1]) << 8);
}

uint32_t read_u32_le(const uint8_t* p) {
    return static_cast<uint32_t>(p[0]) |
           (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) |
           (static_cast<uint32_t>(p[3]) << 24);
}

void write_u16_le(uint8_t* p, uint16_t v) {
    p[0] = static_cast<uint8_t>(v & 0xFFu);
    p[1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
}

void write_i16_le(uint8_t* p, int16_t v) {
    write_u16_le(p, static_cast<uint16_t>(v));
}

void write_u32_le(uint8_t* p, uint32_t v) {
    p[0] = static_cast<uint8_t>(v & 0xFFu);
    p[1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
    p[2] = static_cast<uint8_t>((v >> 16) & 0xFFu);
    p[3] = static_cast<uint8_t>((v >> 24) & 0xFFu);
}

bool valid_serial(const std::string& serial) {
    static const std::regex pattern(R"(^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$)");
    return std::regex_match(serial, pattern);
}

int round_half_to_even(double v) {
    // Match Python's round() (IEEE round-half-to-even)
    const double f = std::floor(v);
    const double diff = v - f;
    if (diff < 0.5) {
        return static_cast<int>(f);
    }
    if (diff > 0.5) {
        return static_cast<int>(f) + 1;
    }
    const int fi = static_cast<int>(f);
    return (fi % 2 == 0) ? fi : fi + 1;
}

bool has_board_donor(uint32_t index, const std::unordered_set<uint32_t>& entries) {
    const int y = static_cast<int>(index / kRegionTableWidth);
    const int x = static_cast<int>(index % kRegionTableWidth);
    constexpr int kDirs[8][2] = {
        {1, 0}, {-1, 0}, {0, 1}, {0, -1},
        {1, 1}, {1, -1}, {-1, 1}, {-1, -1},
    };
    for (const auto& d : kDirs) {
        for (int step = 1; step <= 16; ++step) {
            const int xx = x + step * d[0];
            const int yy = y + step * d[1];
            if (xx < 0 || xx >= kRegionTableWidth || yy < 0 || yy >= kRegionTableHeight) {
                break;
            }
            const uint32_t candidate = static_cast<uint32_t>(yy * kRegionTableWidth + xx);
            if (!entries.contains(candidate)) {
                return true;
            }
        }
    }
    return false;
}

}  // namespace

void FlatfieldAssetData::validate() const {
    if (width <= 0 || height <= 0) {
        throw std::invalid_argument("区域包图像尺寸无效。");
    }
    const size_t n = x.size();
    if (y.size() != n || gain.size() != n || bias.size() != n || region.size() != n) {
        throw std::invalid_argument("区域包各数组长度不一致。");
    }
    if (!interpolate.empty() && interpolate.size() != n) {
        throw std::invalid_argument("区域包插值标记数组长度不一致。");
    }
    if (domain != "decoded-full" && domain != "y-limited") {
        throw std::invalid_argument("不支持的区域包 Y 域：" + domain);
    }
    for (size_t i = 0; i < n; ++i) {
        if (x[i] < 0 || x[i] >= width || y[i] < 0 || y[i] >= height) {
            throw std::invalid_argument("区域包包含越界像素坐标。");
        }
        if (!std::isfinite(gain[i]) || !std::isfinite(bias[i])) {
            throw std::invalid_argument("区域包包含非有限拟合参数。");
        }
    }
}

bool FlatfieldAssetData::has_interpolation() const {
    return std::any_of(interpolate.begin(), interpolate.end(), [](uint8_t v) { return v != 0; });
}

std::optional<std::pair<int, int>> find_missing_board_donor(const FlatfieldAssetData& asset) {
    if (!asset.has_interpolation() || asset.width != kRegionTableWidth || asset.height != kRegionTableHeight) {
        return std::nullopt;
    }
    std::unordered_set<uint32_t> entries;
    entries.reserve(asset.x.size());
    for (size_t i = 0; i < asset.x.size(); ++i) {
        entries.insert(static_cast<uint32_t>(asset.y[i] * kRegionTableWidth + asset.x[i]));
    }
    for (size_t i = 0; i < asset.x.size(); ++i) {
        if (asset.interpolate[i]) {
            const uint32_t idx = static_cast<uint32_t>(asset.y[i] * kRegionTableWidth + asset.x[i]);
            if (!has_board_donor(idx, entries)) {
                return std::make_pair(static_cast<int>(asset.x[i]), static_cast<int>(asset.y[i]));
            }
        }
    }
    return std::nullopt;
}

std::vector<uint8_t> compile_region_table(const FlatfieldAssetData& asset,
                                          const std::string& confirmed_serial,
                                          const std::string& board_y_domain,
                                          bool native_geometry_confirmed,
                                          bool strict_source,
                                          const std::string& source_identity) {
    asset.validate();
    if (asset.x.empty() || asset.x.size() > kRegionTableMaxEntries) {
        throw std::invalid_argument("区域包必须包含 1..65536 个已审阅像素。");
    }
    if (asset.width != kRegionTableWidth || asset.height != kRegionTableHeight) {
        throw std::invalid_argument("区域包分辨率必须为 1920×1080。");
    }
    if (strict_source) {
        if (!asset.geometry_confirmed) {
            throw std::invalid_argument("区域包必须来自已确认的原生 1920×1080 全幅几何。");
        }
        if (asset.source_kind != "usb" || source_identity.empty() || asset.source_identity != source_identity) {
            throw std::invalid_argument("区域包必须来自与当前来源标识完全一致的 USB 相机。");
        }
    }
    if (asset.domain != "decoded-full") {
        throw std::invalid_argument("板端转换仅接受 decoded-full 拟合系数；板端实际 Y 域须另行确认或选择。");
    }

    uint32_t domain_flag = 0;
    if (board_y_domain == "decoded-full") {
        domain_flag = 1;
    } else if (board_y_domain == "y-limited") {
        domain_flag = 2;
    } else {
        throw std::invalid_argument("必须明确确认板端原生几何及实际 Y 域。");
    }
    if (!native_geometry_confirmed) {
        throw std::invalid_argument("必须明确确认板端原生几何及实际 Y 域。");
    }
    if (!valid_serial(confirmed_serial)) {
        throw std::invalid_argument("需要明确选择的有效 ASCII ADB 序列号（最多 256 字节）。");
    }

    struct Entry {
        int16_t gain_q12;
        int16_t bias_q6;
        uint8_t mode;
    };

    std::map<uint32_t, Entry> entries;
    std::unordered_set<uint32_t> entry_set;
    entry_set.reserve(asset.x.size());

    for (size_t i = 0; i < asset.x.size(); ++i) {
        const uint32_t idx = static_cast<uint32_t>(asset.y[i] * kRegionTableWidth + asset.x[i]);
        const bool interp = !asset.interpolate.empty() && asset.interpolate[i] != 0;
        if (interp) {
            entries[idx] = Entry{4096, 0, 1};
        } else {
            const int gain_q12 = std::clamp<int>(
                round_half_to_even(static_cast<double>(asset.gain[i]) * 4096.0),
                kRegionTableMinGainQ12,
                kRegionTableMaxGainQ12);
            const int bias_q6 = std::clamp<int>(
                round_half_to_even(static_cast<double>(asset.bias[i]) * 64.0),
                kRegionTableMinBiasQ6,
                kRegionTableMaxBiasQ6);
            entries[idx] = Entry{
                static_cast<int16_t>(gain_q12),
                static_cast<int16_t>(bias_q6),
                0,
            };
        }
        entry_set.insert(idx);
    }

    if (entries.size() > kRegionTableMaxEntries) {
        throw std::invalid_argument("合并表超过 65536 个像素。");
    }

    const size_t total_size =
        kRegionTableHeaderSize + confirmed_serial.size() + entries.size() * kRegionTableEntrySize;
    std::vector<uint8_t> blob(total_size, 0);

    std::memcpy(blob.data(), kMagic, 8);
    write_u16_le(blob.data() + 8, 1);
    write_u16_le(blob.data() + 10, static_cast<uint16_t>(kRegionTableHeaderSize));
    write_u32_le(blob.data() + 12, kRegionTableWidth);
    write_u32_le(blob.data() + 16, kRegionTableHeight);
    write_u32_le(blob.data() + 20, domain_flag);
    write_u32_le(blob.data() + 24, static_cast<uint32_t>(entries.size()));
    write_u32_le(blob.data() + 28, static_cast<uint32_t>(confirmed_serial.size()));
    write_u32_le(blob.data() + 32, 0);

    std::memcpy(blob.data() + kRegionTableHeaderSize, confirmed_serial.data(), confirmed_serial.size());

    size_t offset = kRegionTableHeaderSize + confirmed_serial.size();
    for (const auto& [idx, e] : entries) {
        if (e.mode == 1 && !has_board_donor(idx, entry_set)) {
            throw std::invalid_argument(
                "插值像素 (" + std::to_string(idx % kRegionTableWidth) + ", " +
                std::to_string(idx / kRegionTableWidth) + ") 周围没有板端可用的背景样本。");
        }
        write_u32_le(blob.data() + offset, idx);
        write_i16_le(blob.data() + offset + 4, e.gain_q12);
        write_i16_le(blob.data() + offset + 6, e.bias_q6);
        blob[offset + 8] = e.mode;
        // padding bytes [9..11] stay 0
        offset += kRegionTableEntrySize;
    }

    const uint32_t crc = static_cast<uint32_t>(mz_crc32(MZ_CRC32_INIT, blob.data(), blob.size()));
    write_u32_le(blob.data() + 32, crc);
    return blob;
}

RegionTableInfo parse_region_table(const std::vector<uint8_t>& blob) {
    if (blob.size() < kRegionTableHeaderSize) {
        throw std::invalid_argument("区域表文件过小，不是有效的 UVCRGN1 二进制文件。");
    }
    if (std::memcmp(blob.data(), kMagic, 8) != 0) {
        throw std::invalid_argument("文件头魔数不是 UVCRGN1，无法识别该区域表。");
    }
    const uint16_t version = read_u16_le(blob.data() + 8);
    const uint16_t header_size = read_u16_le(blob.data() + 10);
    const uint32_t width = read_u32_le(blob.data() + 12);
    const uint32_t height = read_u32_le(blob.data() + 16);
    const uint32_t flags = read_u32_le(blob.data() + 20);
    const uint32_t entry_count = read_u32_le(blob.data() + 24);
    const uint32_t serial_len = read_u32_le(blob.data() + 28);
    const uint32_t crc = read_u32_le(blob.data() + 32);

    if (version != 1 || header_size != kRegionTableHeaderSize) {
        throw std::invalid_argument("不支持的区域表版本或头长度。");
    }
    if (width != kRegionTableWidth || height != kRegionTableHeight) {
        throw std::invalid_argument("区域表分辨率仅支持 1920×1080。");
    }
    std::string domain;
    if (flags == 1) {
        domain = "decoded-full";
    } else if (flags == 2) {
        domain = "y-limited";
    } else {
        throw std::invalid_argument("区域表 Y 域标志无效。");
    }
    if (entry_count < 1 || entry_count > kRegionTableMaxEntries) {
        throw std::invalid_argument("区域表像素数量无效。");
    }
    if (serial_len < 1 || serial_len > 256) {
        throw std::invalid_argument("区域表序列号长度无效。");
    }

    const size_t expected_len =
        kRegionTableHeaderSize + serial_len + static_cast<size_t>(entry_count) * kRegionTableEntrySize;
    if (blob.size() != expected_len) {
        throw std::invalid_argument("区域表文件长度不匹配。");
    }

    std::vector<uint8_t> zeroed = blob;
    write_u32_le(zeroed.data() + 32, 0);
    const uint32_t computed_crc = static_cast<uint32_t>(mz_crc32(MZ_CRC32_INIT, zeroed.data(), zeroed.size()));
    if (computed_crc != crc) {
        throw std::invalid_argument("区域表 CRC32 校验失败。");
    }

    std::string serial(reinterpret_cast<const char*>(blob.data() + kRegionTableHeaderSize), serial_len);
    if (!valid_serial(serial)) {
        throw std::invalid_argument("区域表中的设备序列号格式无效。");
    }

    const uint32_t total_pixels = kRegionTableWidth * kRegionTableHeight;
    int64_t prev_index = -1;
    uint32_t interpolate_count = 0;
    size_t offset = kRegionTableHeaderSize + serial_len;
    for (uint32_t i = 0; i < entry_count; ++i) {
        const uint32_t idx = read_u32_le(blob.data() + offset);
        const int16_t gain_q12 = static_cast<int16_t>(read_u16_le(blob.data() + offset + 4));
        const int16_t bias_q6 = static_cast<int16_t>(read_u16_le(blob.data() + offset + 6));
        const uint8_t mode = blob[offset + 8];
        const uint8_t pad0 = blob[offset + 9];
        const uint8_t pad1 = blob[offset + 10];
        const uint8_t pad2 = blob[offset + 11];
        offset += kRegionTableEntrySize;
        if (static_cast<int64_t>(idx) <= prev_index || idx >= total_pixels) {
            throw std::invalid_argument("区域表像素索引无序或越界。");
        }
        if (gain_q12 < kRegionTableMinGainQ12 || gain_q12 > kRegionTableMaxGainQ12) {
            throw std::invalid_argument("区域表包含超出板端允许范围 [0.75, 1.80] 的增益参数。");
        }
        if (bias_q6 < kRegionTableMinBiasQ6 || bias_q6 > kRegionTableMaxBiasQ6) {
            throw std::invalid_argument("区域表包含超出板端允许范围 [-64, +64] 的偏置参数。");
        }
        if (mode != 0 && mode != 1) {
            throw std::invalid_argument("区域表包含不支持的像素模式。");
        }
        if (pad0 != 0 || pad1 != 0 || pad2 != 0) {
            throw std::invalid_argument("区域表包含非零保留填充字节。");
        }
        if (mode == 1) {
            ++interpolate_count;
        }
        prev_index = static_cast<int64_t>(idx);
    }

    return RegionTableInfo{
        version,
        width,
        height,
        domain,
        entry_count,
        entry_count - interpolate_count,
        interpolate_count,
        serial,
        crc,
    };
}

FlatfieldAssetData decode_region_table_to_asset(const std::vector<uint8_t>& blob) {
    const RegionTableInfo info = parse_region_table(blob);

    FlatfieldAssetData asset;
    asset.width = static_cast<int>(info.width);
    asset.height = static_cast<int>(info.height);
    asset.domain = info.board_y_domain;
    asset.source_kind = "bin";
    asset.source_identity = info.serial;
    asset.geometry_confirmed = true;

    asset.x.reserve(info.entry_count);
    asset.y.reserve(info.entry_count);
    asset.gain.reserve(info.entry_count);
    asset.bias.reserve(info.entry_count);
    asset.region.reserve(info.entry_count);
    asset.interpolate.reserve(info.entry_count);

    size_t offset = kRegionTableHeaderSize + info.serial.size();
    for (uint32_t i = 0; i < info.entry_count; ++i) {
        const uint32_t idx = read_u32_le(blob.data() + offset);
        const int16_t gain_q12 = static_cast<int16_t>(read_u16_le(blob.data() + offset + 4));
        const int16_t bias_q6 = static_cast<int16_t>(read_u16_le(blob.data() + offset + 6));
        const uint8_t mode = blob[offset + 8];
        offset += kRegionTableEntrySize;

        asset.x.push_back(static_cast<int32_t>(idx % info.width));
        asset.y.push_back(static_cast<int32_t>(idx / info.width));
        asset.gain.push_back(static_cast<float>(gain_q12) / 4096.0f);
        asset.bias.push_back(static_cast<float>(bias_q6) / 64.0f);
        asset.region.push_back(static_cast<int32_t>(idx));
        asset.interpolate.push_back(mode);
    }

    asset.version = asset.has_interpolation() ? 2 : 1;
    asset.validate();
    return asset;
}

}  // namespace uv::core
