#include "core/npz_io.h"

#include <miniz.h>
#include <nlohmann/json.hpp>

#include <algorithm>
#include <cstring>
#include <fstream>
#include <regex>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

namespace uv::core {

namespace {

constexpr uint8_t kNpyMagic[6] = {0x93, 'N', 'U', 'M', 'P', 'Y'};

std::vector<uint32_t> utf8_to_ucs4(const std::string& utf8) {
    std::vector<uint32_t> out;
    out.reserve(utf8.size());
    size_t i = 0;
    while (i < utf8.size()) {
        const unsigned char c = static_cast<unsigned char>(utf8[i]);
        uint32_t cp = 0;
        if (c < 0x80) {
            cp = c;
            i += 1;
        } else if ((c & 0xE0) == 0xC0 && i + 1 < utf8.size()) {
            cp = ((c & 0x1Fu) << 6) | (static_cast<unsigned char>(utf8[i + 1]) & 0x3Fu);
            i += 2;
        } else if ((c & 0xF0) == 0xE0 && i + 2 < utf8.size()) {
            cp = ((c & 0x0Fu) << 12) |
                 ((static_cast<unsigned char>(utf8[i + 1]) & 0x3Fu) << 6) |
                 (static_cast<unsigned char>(utf8[i + 2]) & 0x3Fu);
            i += 3;
        } else if ((c & 0xF8) == 0xF0 && i + 3 < utf8.size()) {
            cp = ((c & 0x07u) << 18) |
                 ((static_cast<unsigned char>(utf8[i + 1]) & 0x3Fu) << 12) |
                 ((static_cast<unsigned char>(utf8[i + 2]) & 0x3Fu) << 6) |
                 (static_cast<unsigned char>(utf8[i + 3]) & 0x3Fu);
            i += 4;
        } else {
            throw std::invalid_argument("元数据 UTF-8 编码无效。");
        }
        out.push_back(cp);
    }
    return out;
}

std::string ucs4_to_utf8(const uint32_t* data, size_t count) {
    // Trim trailing null code points (NumPy fixed-width Unicode padding)
    while (count > 0 && data[count - 1] == 0) {
        --count;
    }
    std::string out;
    out.reserve(count);
    for (size_t i = 0; i < count; ++i) {
        const uint32_t cp = data[i];
        if (cp < 0x80) {
            out.push_back(static_cast<char>(cp));
        } else if (cp < 0x800) {
            out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else if (cp < 0x10000) {
            out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else if (cp <= 0x10FFFF) {
            out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else {
            throw std::invalid_argument("元数据包含无效 Unicode 码点。");
        }
    }
    return out;
}

std::vector<uint8_t> build_npy_v1(const std::string& descr,
                                  const std::string& shape_tuple,
                                  const void* payload,
                                  size_t payload_bytes) {
    std::string header = "{'descr': '" + descr + "', 'fortran_order': False, 'shape': " + shape_tuple + ", }";
    // NPY v1.0 total header length (10 + header_len) must be a multiple of 64 bytes, ending with '\n'
    const size_t base_len = 10 + header.size() + 1;
    const size_t padded_len = ((base_len + 63) / 64) * 64;
    header.append(padded_len - base_len, ' ');
    header.push_back('\n');

    if (header.size() > 65535) {
        throw std::runtime_error("NPY v1.0 头过长。");
    }

    std::vector<uint8_t> out(10 + header.size() + payload_bytes);
    std::memcpy(out.data(), kNpyMagic, 6);
    out[6] = 1;
    out[7] = 0;
    const uint16_t hlen = static_cast<uint16_t>(header.size());
    out[8] = static_cast<uint8_t>(hlen & 0xFFu);
    out[9] = static_cast<uint8_t>((hlen >> 8) & 0xFFu);
    std::memcpy(out.data() + 10, header.data(), header.size());
    if (payload_bytes > 0) {
        std::memcpy(out.data() + 10 + header.size(), payload, payload_bytes);
    }
    return out;
}

struct ParsedNpy {
    std::string descr;
    bool fortran_order = false;
    std::vector<size_t> shape;
    const uint8_t* data = nullptr;
    size_t data_bytes = 0;
};

ParsedNpy parse_npy_v1(const std::vector<uint8_t>& buf) {
    if (buf.size() < 10 || std::memcmp(buf.data(), kNpyMagic, 6) != 0) {
        throw std::invalid_argument("校正包字段不是有效的 NPY 文件。");
    }
    if (buf[6] != 1 || buf[7] != 0) {
        throw std::invalid_argument("不支持的校正包字段版本（仅支持 NPY v1.0）。");
    }
    const uint16_t header_len =
        static_cast<uint16_t>(buf[8]) | (static_cast<uint16_t>(buf[9]) << 8);
    if (10u + header_len > buf.size()) {
        throw std::invalid_argument("校正包字段头截断。");
    }

    const std::string header(reinterpret_cast<const char*>(buf.data() + 10), header_len);
    static const std::regex descr_re(R"('descr'\s*:\s*'([^']+)')");
    static const std::regex fortran_re(R"('fortran_order'\s*:\s*(True|False))");
    static const std::regex shape_re(R"('shape'\s*:\s*\(([^)]*)\))");

    std::smatch m_descr, m_fortran, m_shape;
    if (!std::regex_search(header, m_descr, descr_re) ||
        !std::regex_search(header, m_fortran, fortran_re) ||
        !std::regex_search(header, m_shape, shape_re)) {
        throw std::invalid_argument("无法解析 NPY 头字典。");
    }

    ParsedNpy res;
    res.descr = m_descr[1].str();
    res.fortran_order = (m_fortran[1].str() == "True");

    const std::string shape_inner = m_shape[1].str();
    static const std::regex num_re(R"(\d+)");
    auto begin = std::sregex_iterator(shape_inner.begin(), shape_inner.end(), num_re);
    auto end = std::sregex_iterator();
    for (auto it = begin; it != end; ++it) {
        res.shape.push_back(std::stoull(it->str()));
    }

    res.data = buf.data() + 10 + header_len;
    res.data_bytes = buf.size() - (10 + header_len);
    return res;
}

std::vector<uint8_t> extract_zip_member(mz_zip_archive& zip, const std::string& name, size_t max_bytes) {
    const int idx = mz_zip_reader_locate_file(&zip, name.c_str(), nullptr, 0);
    if (idx < 0) {
        throw std::invalid_argument("校正包缺少成员：" + name);
    }
    mz_zip_archive_file_stat stat{};
    if (!mz_zip_reader_file_stat(&zip, static_cast<mz_uint>(idx), &stat)) {
        throw std::invalid_argument("无法读取校正包成员信息：" + name);
    }
    if (stat.m_uncomp_size > max_bytes) {
        throw std::invalid_argument("校正包字段过大：" + name);
    }
    std::vector<uint8_t> out(static_cast<size_t>(stat.m_uncomp_size));
    if (!out.empty() && !mz_zip_reader_extract_to_mem(&zip, static_cast<mz_uint>(idx), out.data(), out.size(), 0)) {
        throw std::invalid_argument("解压校正包成员失败：" + name);
    }
    return out;
}

template <typename T>
std::vector<T> decode_1d_array(const std::vector<uint8_t>& raw,
                               const std::string& expected_descr,
                               size_t max_entries) {
    const ParsedNpy npy = parse_npy_v1(raw);
    if (npy.shape.size() != 1 || npy.shape[0] > max_entries || npy.descr != expected_descr) {
        throw std::invalid_argument("稀疏校正字段结构或类型无效。");
    }
    const size_t count = npy.shape[0];
    if (npy.data_bytes != count * sizeof(T)) {
        throw std::invalid_argument("校正包字段字节长度无效。");
    }
    std::vector<T> result(count);
    if (count > 0) {
        std::memcpy(result.data(), npy.data, npy.data_bytes);
    }
    return result;
}

}  // namespace

void save_flatfield_npz(const std::filesystem::path& path, const FlatfieldAssetData& asset) {
    asset.validate();
    const bool has_interp = asset.has_interpolation();
    const int version = has_interp ? 2 : 1;

    nlohmann::json meta{
        {"version", version},
        {"width", asset.width},
        {"height", asset.height},
        {"domain", asset.domain},
        {"source_kind", asset.source_kind.empty() ? nlohmann::json(nullptr) : nlohmann::json(asset.source_kind)},
        {"source_identity", asset.source_identity.empty() ? nlohmann::json(nullptr) : nlohmann::json(asset.source_identity)},
        {"geometry_confirmed", asset.geometry_confirmed},
    };
    const std::string meta_json = meta.dump();
    const std::vector<uint32_t> meta_ucs4 = utf8_to_ucs4(meta_json);
    const std::string meta_descr = "<U" + std::to_string(std::max<size_t>(1, meta_ucs4.size()));
    std::vector<uint32_t> meta_buf = meta_ucs4;
    if (meta_buf.empty()) {
        meta_buf.push_back(0);
    }

    const size_t n = asset.x.size();
    const std::string shape_1d = "(" + std::to_string(n) + ",)";

    const auto meta_npy = build_npy_v1(meta_descr, "()", meta_buf.data(), meta_buf.size() * sizeof(uint32_t));
    const auto x_npy = build_npy_v1("<i4", shape_1d, asset.x.data(), n * sizeof(int32_t));
    const auto y_npy = build_npy_v1("<i4", shape_1d, asset.y.data(), n * sizeof(int32_t));
    const auto gain_npy = build_npy_v1("<f4", shape_1d, asset.gain.data(), n * sizeof(float));
    const auto bias_npy = build_npy_v1("<f4", shape_1d, asset.bias.data(), n * sizeof(float));
    const auto region_npy = build_npy_v1("<i4", shape_1d, asset.region.data(), n * sizeof(int32_t));

    mz_zip_archive zip{};
    if (!mz_zip_writer_init_heap(&zip, 0, 0)) {
        throw std::runtime_error("初始化 NPZ 归档失败。");
    }

    auto put = [&](const char* name, const std::vector<uint8_t>& bytes) {
        if (!mz_zip_writer_add_mem(&zip, name, bytes.data(), bytes.size(), static_cast<mz_uint>(MZ_DEFAULT_COMPRESSION))) {
            mz_zip_writer_end(&zip);
            throw std::runtime_error(std::string("写入 NPZ 成员失败：") + name);
        }
    };

    put("metadata.npy", meta_npy);
    put("x.npy", x_npy);
    put("y.npy", y_npy);
    put("gain.npy", gain_npy);
    put("bias.npy", bias_npy);
    put("region.npy", region_npy);
    if (has_interp) {
        std::vector<uint8_t> bools(n);
        for (size_t i = 0; i < n; ++i) {
            bools[i] = asset.interpolate[i] ? 1 : 0;
        }
        const auto interp_npy = build_npy_v1("|b1", shape_1d, bools.data(), bools.size());
        put("interpolate.npy", interp_npy);
    }

    void* buf = nullptr;
    size_t size = 0;
    if (!mz_zip_writer_finalize_heap_archive(&zip, &buf, &size)) {
        mz_zip_writer_end(&zip);
        throw std::runtime_error("完成 NPZ 归档失败。");
    }
    mz_zip_writer_end(&zip);

    if (path.has_parent_path()) {
        std::filesystem::create_directories(path.parent_path());
    }
    const auto tmp = path.parent_path() / (path.filename().string() + ".tmp");
    {
        std::ofstream out(tmp, std::ios::binary | std::ios::trunc);
        if (!out.is_open()) {
            mz_free(buf);
            throw std::runtime_error("无法写入 NPZ 文件：" + path.string());
        }
        out.write(static_cast<const char*>(buf), static_cast<std::streamsize>(size));
        out.flush();
        if (!out.good()) {
            mz_free(buf);
            throw std::runtime_error("写入 NPZ 文件失败：" + path.string());
        }
    }
    mz_free(buf);
    std::filesystem::rename(tmp, path);
}

FlatfieldAssetData load_flatfield_npz(const std::filesystem::path& path, size_t max_entries) {
    std::ifstream in(path, std::ios::binary);
    if (!in.is_open()) {
        throw std::invalid_argument("无法打开校正包文件：" + path.string());
    }
    std::vector<uint8_t> file_bytes((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());

    mz_zip_archive zip{};
    if (!mz_zip_reader_init_mem(&zip, file_bytes.data(), file_bytes.size(), 0)) {
        throw std::invalid_argument("校正包不是有效的 ZIP/NPZ 文件。");
    }

    struct ZipGuard {
        mz_zip_archive* z;
        ~ZipGuard() { mz_zip_reader_end(z); }
    } guard{&zip};

    const auto meta_raw = extract_zip_member(zip, "metadata.npy", 8192);
    const ParsedNpy meta_npy = parse_npy_v1(meta_raw);
    if (!meta_npy.shape.empty() || meta_npy.descr.size() < 3 || meta_npy.descr.substr(0, 2) != "<U") {
        throw std::invalid_argument("校正包元数据 NPY 格式无效。");
    }
    const size_t char_count = std::stoull(meta_npy.descr.substr(2));
    if (meta_npy.data_bytes != char_count * sizeof(uint32_t)) {
        throw std::invalid_argument("校正包元数据长度不匹配。");
    }
    std::vector<uint32_t> ucs4(char_count);
    std::memcpy(ucs4.data(), meta_npy.data, meta_npy.data_bytes);
    const std::string meta_str = ucs4_to_utf8(ucs4.data(), ucs4.size());
    const nlohmann::json meta = nlohmann::json::parse(meta_str);

    if (!meta.is_object() || !meta.contains("version") || !meta["version"].is_number_integer()) {
        throw std::invalid_argument("校正包缺少有效版本号。");
    }
    const int version = meta["version"].get<int>();
    if (version != 1 && version != 2) {
        throw std::invalid_argument("不支持的校正包版本。");
    }
    if (meta.contains("interpolate")) {
        throw std::invalid_argument("插值标志不能存储在元数据中。");
    }

    std::set<std::string> expected = {"metadata.npy", "x.npy", "y.npy", "gain.npy", "bias.npy", "region.npy"};
    if (version == 2) {
        expected.insert("interpolate.npy");
    }

    const mz_uint num_files = mz_zip_reader_get_num_files(&zip);
    std::set<std::string> actual;
    for (mz_uint i = 0; i < num_files; ++i) {
        mz_zip_archive_file_stat st{};
        if (mz_zip_reader_file_stat(&zip, i, &st)) {
            actual.insert(st.m_filename);
        }
    }
    if (actual != expected) {
        throw std::invalid_argument("校正包成员列表与版本规范不符。");
    }

    const size_t max_array_bytes = 4 * max_entries + 512;
    FlatfieldAssetData asset;
    asset.version = version;
    asset.width = meta.at("width").get<int>();
    asset.height = meta.at("height").get<int>();
    asset.domain = meta.at("domain").get<std::string>();
    if (meta.contains("source_kind") && meta["source_kind"].is_string()) {
        asset.source_kind = meta["source_kind"].get<std::string>();
    }
    if (meta.contains("source_identity") && meta["source_identity"].is_string()) {
        asset.source_identity = meta["source_identity"].get<std::string>();
    }
    asset.geometry_confirmed = meta.at("geometry_confirmed").get<bool>();

    asset.x = decode_1d_array<int32_t>(extract_zip_member(zip, "x.npy", max_array_bytes), "<i4", max_entries);
    asset.y = decode_1d_array<int32_t>(extract_zip_member(zip, "y.npy", max_array_bytes), "<i4", max_entries);
    asset.gain = decode_1d_array<float>(extract_zip_member(zip, "gain.npy", max_array_bytes), "<f4", max_entries);
    asset.bias = decode_1d_array<float>(extract_zip_member(zip, "bias.npy", max_array_bytes), "<f4", max_entries);
    asset.region = decode_1d_array<int32_t>(extract_zip_member(zip, "region.npy", max_array_bytes), "<i4", max_entries);
    if (version == 2) {
        asset.interpolate =
            decode_1d_array<uint8_t>(extract_zip_member(zip, "interpolate.npy", max_array_bytes), "|b1", max_entries);
    }

    asset.validate();
    return asset;
}

}  // namespace uv::core
