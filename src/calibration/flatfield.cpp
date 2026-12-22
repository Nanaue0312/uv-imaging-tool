#include "calibration/flatfield.h"

#include "calibration/frame_capture.h"
#include "media/ffmpeg_decoder.h"

#include <nlohmann/json.hpp>

#ifdef UV_HAS_OPENCV
#include <opencv2/core.hpp>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>
#include <opencv2/photo.hpp>
#endif

#include <algorithm>
#include <array>
#include <cctype>
#include <cmath>
#include <cstring>
#include <fstream>
#include <numeric>
#include <queue>
#include <regex>
#include <set>
#include <stdexcept>
#include <unordered_map>
#include <unordered_set>

namespace uv::calibration {

namespace {

constexpr int kBlackDecodedFull = 0;
constexpr int kWhiteDecodedFull = 255;
constexpr int kBlackYLimited = 16;
constexpr int kWhiteYLimited = 235;
constexpr double kMinAffineGain = 0.75;        // matches board firmware gain_q12 >= 3072
constexpr double kMaxAffineGain = 1.8;         // matches board firmware gain_q12 <= 7372
constexpr double kMinLinearDetectGain = 0.55;  // allow detecting bright linear cores < 0.75 for region acceptance
constexpr double kMaxAffineBias = 64.0;        // matches board firmware bias_q6 in [-4096, +4096]

void check_cancel(const CancelCallback& cancel) {
    if (cancel && cancel()) {
        throw ScanCancelled();
    }
}

std::pair<int, int> domain_limits(const std::string& domain) {
    if (domain == "decoded-full") {
        return {kBlackDecodedFull, kWhiteDecodedFull};
    }
    if (domain == "y-limited") {
        return {kBlackYLimited, kWhiteYLimited};
    }
    throw std::invalid_argument("不支持的亮度域：" + domain);
}

void validate_identity(const std::optional<std::string>& identity) {
    if (!identity.has_value()) {
        return;
    }
    const std::string& s = *identity;
    bool all_ws = true;
    for (unsigned char c : s) {
        if (!std::isspace(c)) {
            all_ws = false;
            break;
        }
    }
    if (all_ws || s.size() > 256 || s.find("://") != std::string::npos ||
        s.find('@') != std::string::npos || s.find('\n') != std::string::npos ||
        s.find('\r') != std::string::npos || s.find('\0') != std::string::npos) {
        throw std::invalid_argument("设备来源标识无效。");
    }
}

std::string to_lower_ascii(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) {
        return static_cast<char>(std::tolower(c));
    });
    return s;
}

bool is_supported_image_ext(const std::filesystem::path& p) {
    const std::string ext = to_lower_ascii(p.extension().string());
    return ext == ".bmp" || ext == ".png" || ext == ".jpg" || ext == ".jpeg" ||
           ext == ".tif" || ext == ".tiff";
}

// Natural sort comparator matching Python _natural_sort_key
bool natural_less(const std::filesystem::path& a, const std::filesystem::path& b) {
    const std::string sa = to_lower_ascii(a.filename().string());
    const std::string sb = to_lower_ascii(b.filename().string());
    size_t ia = 0;
    size_t ib = 0;
    while (ia < sa.size() && ib < sb.size()) {
        const bool da = std::isdigit(static_cast<unsigned char>(sa[ia])) != 0;
        const bool db = std::isdigit(static_cast<unsigned char>(sb[ib])) != 0;
        if (da != db) {
            return da;  // digits before text, matching Python (0, int) < (1, str)
        }
        if (da) {
            size_t ea = ia;
            while (ea < sa.size() && std::isdigit(static_cast<unsigned char>(sa[ea]))) ++ea;
            size_t eb = ib;
            while (eb < sb.size() && std::isdigit(static_cast<unsigned char>(sb[eb]))) ++eb;
            // Compare numeric value without overflow
            size_t za = ia;
            while (za < ea && sa[za] == '0') ++za;
            size_t zb = ib;
            while (zb < eb && sb[zb] == '0') ++zb;
            const size_t la = ea - za;
            const size_t lb = eb - zb;
            if (la != lb) return la < lb;
            for (size_t k = 0; k < la; ++k) {
                if (sa[za + k] != sb[zb + k]) return sa[za + k] < sb[zb + k];
            }
            ia = ea;
            ib = eb;
        } else {
            if (sa[ia] != sb[ib]) return sa[ia] < sb[ib];
            ++ia;
            ++ib;
        }
    }
    return sa.size() < sb.size();
}

std::vector<uint8_t> read_file_bytes(const std::filesystem::path& path) {
    std::ifstream ifs(path, std::ios::binary | std::ios::ate);
    if (!ifs) {
        throw std::runtime_error("无法读取文件：" + path.filename().string());
    }
    const std::streamsize sz = ifs.tellg();
    if (sz < 0) {
        throw std::runtime_error("无法获取文件大小：" + path.filename().string());
    }
    std::vector<uint8_t> buf(static_cast<size_t>(sz));
    ifs.seekg(0, std::ios::beg);
    if (sz > 0 && !ifs.read(reinterpret_cast<char*>(buf.data()), sz)) {
        throw std::runtime_error("读取文件内容失败：" + path.filename().string());
    }
    return buf;
}

std::vector<std::filesystem::path> list_dir_images(const std::filesystem::path& directory) {
    if (std::filesystem::is_symlink(directory) || !std::filesystem::is_directory(directory)) {
        throw std::invalid_argument("无效的数据集目录：" + directory.string());
    }
    std::vector<std::filesystem::path> files;
    for (const auto& entry : std::filesystem::directory_iterator(directory)) {
        std::error_code ec;
        if (entry.is_symlink(ec) || !entry.is_regular_file(ec)) {
            continue;
        }
        if (is_supported_image_ext(entry.path())) {
            files.push_back(entry.path());
        }
    }
    std::sort(files.begin(), files.end(), natural_less);
    return files;
}

std::tuple<int, int, int> parse_capture_geometry(const std::filesystem::path& path) {
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs) {
        throw std::invalid_argument("无法读取采集帧头：" + path.filename().string());
    }
    uint8_t hdr[54]{};
    ifs.read(reinterpret_cast<char*>(hdr), 54);
    const std::streamsize n = ifs.gcount();

    int w = 0, h = 0, channels = 0;
    if (n >= 54 && hdr[0] == 'B' && hdr[1] == 'M') {
        uint32_t dib_size = 0;
        std::memcpy(&dib_size, hdr + 14, 4);
        if (dib_size >= 40) {
            int32_t sw = 0, sh = 0;
            uint16_t planes = 0, bits = 0;
            std::memcpy(&sw, hdr + 18, 4);
            std::memcpy(&sh, hdr + 22, 4);
            std::memcpy(&planes, hdr + 26, 2);
            std::memcpy(&bits, hdr + 28, 2);
            if (planes != 1 || (bits != 8 && bits != 24)) {
                throw std::invalid_argument("不支持的 BMP 像素格式。");
            }
            w = sw;
            h = std::abs(sh);
            channels = bits / 8;
        }
    } else if (n >= 33) {
        static constexpr uint8_t kPngSig[16] = {
            0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A,
            0x00, 0x00, 0x00, 0x0D, 0x49, 0x48, 0x44, 0x52,
        };
        if (std::memcmp(hdr, kPngSig, 16) == 0 && hdr[24] == 8 && (hdr[25] == 0 || hdr[25] == 2)) {
            w = (static_cast<int>(hdr[16]) << 24) | (static_cast<int>(hdr[17]) << 16) |
                (static_cast<int>(hdr[18]) << 8) | static_cast<int>(hdr[19]);
            h = (static_cast<int>(hdr[20]) << 24) | (static_cast<int>(hdr[21]) << 16) |
                (static_cast<int>(hdr[22]) << 8) | static_cast<int>(hdr[23]);
            channels = (hdr[25] == 2) ? 3 : 1;
        }
    }
    if (w == 0 || h == 0) {
        throw std::invalid_argument("不支持的采集帧头：" + path.filename().string());
    }
    if (std::min(w, h) < 12 || static_cast<size_t>(w) * static_cast<size_t>(h) > kFlatfieldMaxPixels) {
        throw std::invalid_argument("采集帧尺寸超限。");
    }
    return {w, h, channels};
}

std::vector<size_t> linspace_indices(size_t total, int sample_count) {
    const size_t count = std::min<size_t>(total, static_cast<size_t>(sample_count));
    std::vector<size_t> idx;
    idx.reserve(count);
    if (count == 0) {
        return idx;
    }
    if (count == 1) {
        idx.push_back(0);
        return idx;
    }
    for (size_t i = 0; i < count; ++i) {
        const double pos = static_cast<double>(i) * static_cast<double>(total - 1) /
                           static_cast<double>(count - 1);
        idx.push_back(static_cast<size_t>(pos));  // matches np.linspace(..., dtype=int) truncation
    }
    return idx;
}

struct CaptureManifestParsed {
    std::vector<std::filesystem::path> sampled_paths;
    std::optional<std::filesystem::path> video_path;
    std::vector<size_t> sampled_indices;
    int total_frames = 0;
    std::string source_kind;
    std::optional<std::string> source_identity;
    int width = 0;
    int height = 0;
    int channels = 0;
};

bool is_safe_video_filename(const std::string& name) {
    if (name.empty() || name == "." || name == ".." ||
        name.find('/') != std::string::npos ||
        name.find('\\') != std::string::npos ||
        name.find("..") != std::string::npos) {
        return false;
    }
    const std::filesystem::path p(name);
    if (p.has_parent_path() || p.filename().string() != name) {
        return false;
    }
    const std::string ext = to_lower_ascii(p.extension().string());
    return ext == ".mp4" || ext == ".mkv" || ext == ".avi" || ext == ".mov";
}

CaptureManifestParsed parse_capture_manifest(const std::filesystem::path& directory,
                                             int sample_count,
                                             const CancelCallback& cancel,
                                             bool require_min_frames = true) {
    const auto manifest = directory / "capture.json";
    if (std::filesystem::is_symlink(manifest)) {
        throw std::invalid_argument("采集清单不能是符号链接。");
    }
    const auto bytes = read_file_bytes(manifest);
    nlohmann::json data;
    try {
        data = nlohmann::json::parse(bytes.begin(), bytes.end());
    } catch (const std::exception&) {
        throw std::invalid_argument("采集清单 JSON 解析失败。");
    }
    if (!data.is_object() || !data.contains("version") || !data["version"].is_number_integer() ||
        data["version"].get<int>() != 1 || !data.contains("error") || !data["error"].is_null() ||
        !data.contains("source_kind") || !data["source_kind"].is_string()) {
        throw std::invalid_argument("采集清单版本、来源无效或采集不完整。");
    }
    const std::string kind = data["source_kind"].get<std::string>();
    if (kind != "usb" && kind != "rtsp") {
        throw std::invalid_argument("采集清单版本、来源无效或采集不完整。");
    }
    std::optional<std::string> identity;
    if (data.contains("source_identity") && !data["source_identity"].is_null()) {
        if (!data["source_identity"].is_string()) {
            throw std::invalid_argument("设备来源标识无效。");
        }
        identity = data["source_identity"].get<std::string>();
    }
    validate_identity(identity);

    if (!data.contains("frames") || !data["frames"].is_array() || data["frames"].empty()) {
        throw std::invalid_argument("每档采集的帧数不足。");
    }
    const auto& frames = data["frames"];
    if (require_min_frames && static_cast<int>(frames.size()) < kFlatfieldMinFrames) {
        throw std::invalid_argument("每档采集的帧数不足。");
    }
    if (data.contains("stats")) {
        if (!data["stats"].is_object()) {
            throw std::invalid_argument("采集清单与已保存的帧数不一致。");
        }
        const auto& st = data["stats"];
        for (const char* key : {"saved_frames", "accepted_frames"}) {
            if (st.contains(key) && (!st[key].is_number_integer() ||
                                     st[key].get<int64_t>() != static_cast<int64_t>(frames.size()))) {
                throw std::invalid_argument("采集清单与已保存的帧数不一致。");
            }
        }
    }

    // Video-backed capture manifest (lossless single-file video)
    if (data.contains("video") && data["video"].is_string() && !data["video"].get<std::string>().empty()) {
        const std::string vname = data["video"].get<std::string>();
        if (!is_safe_video_filename(vname)) {
            throw std::invalid_argument("采集视频文件名无效。");
        }
        const auto vp = directory / vname;
        if (std::filesystem::is_symlink(vp) || !std::filesystem::is_regular_file(vp)) {
            throw std::invalid_argument("采集视频文件缺失或不是普通文件。");
        }

        std::unordered_set<int64_t> seen_seqs;
        for (const auto& row : frames) {
            check_cancel(cancel);
            if (!row.is_object() || !row.contains("sequence") || !row["sequence"].is_number_integer()) {
                throw std::invalid_argument("采集帧记录无效。");
            }
            const int64_t seq = row["sequence"].get<int64_t>();
            if (seq < 0 || !seen_seqs.insert(seq).second) {
                throw std::invalid_argument("采集帧序号无效或重复。");
            }
        }

        int w = (data.contains("width") && data["width"].is_number_integer()) ? data["width"].get<int>() : 0;
        int h = (data.contains("height") && data["height"].is_number_integer()) ? data["height"].get<int>() : 0;
        int ch = (data.contains("channels") && data["channels"].is_number_integer()) ? data["channels"].get<int>() : 3;
        if (w <= 0 || h <= 0) {
            uv::media::FfmpegDecoder dec;
            std::string dec_err;
            if (!dec.open_file(vp, /*prefer_hwaccel=*/false, &dec_err)) {
                throw std::invalid_argument("无法打开采集视频：" + dec_err);
            }
            w = dec.width();
            h = dec.height();
            dec.close();
        }
        if (std::min(w, h) < 12 || static_cast<size_t>(w) * static_cast<size_t>(h) > kFlatfieldMaxPixels) {
            throw std::invalid_argument("采集视频尺寸无效或超限。");
        }

        CaptureManifestParsed out;
        out.video_path = vp;
        out.total_frames = static_cast<int>(frames.size());
        out.source_kind = kind;
        out.source_identity = identity;
        out.width = w;
        out.height = h;
        out.channels = ch;
        out.sampled_indices = linspace_indices(frames.size(), sample_count);
        return out;
    }

    // Legacy per-frame BMP/PNG manifest
    static const std::regex kFrameNameRe(R"(^[\w.-]+\.(?:bmp|png)$)", std::regex::icase);
    std::vector<std::filesystem::path> paths;
    paths.reserve(frames.size());
    std::unordered_set<std::string> seen_names;
    std::unordered_set<int64_t> seen_seqs;
    std::optional<std::tuple<int, int, int>> geom;

    for (const auto& row : frames) {
        check_cancel(cancel);
        if (!row.is_object() || !row.contains("file") || !row["file"].is_string() ||
            !row.contains("sequence") || !row["sequence"].is_number_integer()) {
            throw std::invalid_argument("采集帧记录无效。");
        }
        const std::string fname = row["file"].get<std::string>();
        const int64_t seq = row["sequence"].get<int64_t>();
        const std::string lower_name = to_lower_ascii(fname);
        if (!std::regex_match(fname, kFrameNameRe) || seen_names.contains(lower_name) ||
            seq < 0 || seen_seqs.contains(seq)) {
            throw std::invalid_argument("采集文件名或帧序号无效/重复。");
        }
        const auto p = directory / fname;
        if (std::filesystem::is_symlink(p) || !std::filesystem::is_regular_file(p)) {
            throw std::invalid_argument("采集帧缺失或不是普通文件。");
        }
        const auto cur = parse_capture_geometry(p);
        if (geom.has_value() && *geom != cur) {
            throw std::invalid_argument("采集帧尺寸或格式不一致。");
        }
        geom = cur;
        paths.push_back(p);
        seen_names.insert(lower_name);
        seen_seqs.insert(seq);
    }

    CaptureManifestParsed out;
    out.total_frames = static_cast<int>(paths.size());
    out.source_kind = kind;
    out.source_identity = identity;
    out.width = std::get<0>(*geom);
    out.height = std::get<1>(*geom);
    out.channels = std::get<2>(*geom);
    for (size_t idx : linspace_indices(paths.size(), sample_count)) {
        out.sampled_paths.push_back(paths[idx]);
    }
    return out;
}

std::tuple<std::optional<std::string>, std::optional<std::string>, std::optional<std::string>>
read_manifest_metadata(const std::filesystem::path& directory) {
    const auto manifest = directory / "capture.json";
    if (!std::filesystem::exists(manifest) || std::filesystem::is_symlink(manifest)) {
        return {std::nullopt, std::nullopt, std::nullopt};
    }
    try {
        const auto bytes = read_file_bytes(manifest);
        const auto data = nlohmann::json::parse(bytes.begin(), bytes.end());
        if (!data.is_object()) {
            return {std::nullopt, std::nullopt, std::string("采集清单格式无效")};
        }
        std::optional<std::string> kind;
        if (data.contains("source_kind") && data["source_kind"].is_string()) {
            const std::string k = data["source_kind"].get<std::string>();
            if (k == "usb" || k == "rtsp") kind = k;
        }
        std::optional<std::string> identity;
        if (data.contains("source_identity") && data["source_identity"].is_string()) {
            try {
                std::optional<std::string> cand = data["source_identity"].get<std::string>();
                validate_identity(cand);
                identity = cand;
            } catch (const std::exception&) {
                identity = std::nullopt;
            }
        }
        std::optional<std::string> err;
        if (data.contains("error") && !data["error"].is_null()) {
            err = data["error"].is_string() ? data["error"].get<std::string>() : data["error"].dump();
        }
        return {kind, identity, err};
    } catch (const std::exception&) {
        return {std::nullopt, std::nullopt, std::string("采集清单损坏")};
    }
}

#ifdef UV_HAS_OPENCV

// Borgefors 3x3 L2 chamfer distance transform matching OpenCV's
// cv::distanceTransform(..., cv::DIST_L2, 3) without depending on the
// OpenCV 4/5 enum or header layout for cv::DIST_L2.
cv::Mat compute_distance_transform_l2_3x3(const cv::Mat& mask) {
    constexpr float kHvDist = 0.955f;
    constexpr float kDiagDist = 1.3693f;
    const int rows = mask.rows;
    const int cols = mask.cols;
    cv::Mat dist(rows, cols, CV_32FC1, cv::Scalar(0.0f));
    if (rows <= 0 || cols <= 0) {
        return dist;
    }
    const float inf = static_cast<float>(rows + cols) * 2.0f + 1.0f;

    // Forward pass (top-left to bottom-right)
    for (int r = 0; r < rows; ++r) {
        const uint8_t* m = mask.ptr<uint8_t>(r);
        float* d = dist.ptr<float>(r);
        const float* d_prev = (r > 0) ? dist.ptr<float>(r - 1) : nullptr;
        for (int c = 0; c < cols; ++c) {
            if (!m[c]) {
                d[c] = 0.0f;
                continue;
            }
            float best = inf;
            if (d_prev) {
                if (c > 0) best = std::min(best, d_prev[c - 1] + kDiagDist);
                best = std::min(best, d_prev[c] + kHvDist);
                if (c + 1 < cols) best = std::min(best, d_prev[c + 1] + kDiagDist);
            }
            if (c > 0) best = std::min(best, d[c - 1] + kHvDist);
            d[c] = best;
        }
    }

    // Backward pass (bottom-right to top-left)
    for (int r = rows - 1; r >= 0; --r) {
        float* d = dist.ptr<float>(r);
        const float* d_next = (r + 1 < rows) ? dist.ptr<float>(r + 1) : nullptr;
        for (int c = cols - 1; c >= 0; --c) {
            float best = d[c];
            if (best > kHvDist) {
                if (d_next) {
                    if (c + 1 < cols) best = std::min(best, d_next[c + 1] + kDiagDist);
                    best = std::min(best, d_next[c] + kHvDist);
                    if (c > 0) best = std::min(best, d_next[c - 1] + kDiagDist);
                }
                if (c + 1 < cols) best = std::min(best, d[c + 1] + kHvDist);
                d[c] = best;
            }
        }
    }
    return dist;
}

cv::Mat decode_image_mat(const std::filesystem::path& path) {
    if (std::filesystem::is_symlink(path) || !std::filesystem::is_regular_file(path)) {
        throw std::invalid_argument("图像文件缺失或为符号链接：" + path.filename().string());
    }
    const auto bytes = read_file_bytes(path);
    cv::Mat raw(1, static_cast<int>(bytes.size()), CV_8UC1, const_cast<uint8_t*>(bytes.data()));
    cv::Mat frame = cv::imdecode(raw, cv::IMREAD_UNCHANGED);
    if (frame.empty() || frame.depth() != CV_8U) {
        throw std::invalid_argument("不是可用的 8-bit 图像：" + path.filename().string());
    }
    const int ch = frame.channels();
    if (ch != 1 && ch != 3 && ch != 4) {
        throw std::invalid_argument("不支持的图像通道数：" + path.filename().string());
    }
    if (std::min(frame.cols, frame.rows) < 12 ||
        static_cast<size_t>(frame.cols) * static_cast<size_t>(frame.rows) > kFlatfieldMaxPixels) {
        throw std::invalid_argument("图像尺寸无效或超限：" + path.filename().string());
    }
    return frame;
}

cv::Mat to_gray_u8(const cv::Mat& frame) {
    if (frame.channels() == 1) {
        return frame.clone();
    }
    cv::Mat gray;
    if (frame.channels() == 4) {
        cv::cvtColor(frame, gray, cv::COLOR_BGRA2GRAY);
    } else {
        cv::cvtColor(frame, gray, cv::COLOR_BGR2GRAY);
    }
    return gray;
}

ImageRgb8 mat_to_rgb8(const cv::Mat& frame) {
    cv::Mat rgb;
    if (frame.channels() == 1) {
        cv::cvtColor(frame, rgb, cv::COLOR_GRAY2RGB);
    } else if (frame.channels() == 4) {
        cv::cvtColor(frame, rgb, cv::COLOR_BGRA2RGB);
    } else {
        cv::cvtColor(frame, rgb, cv::COLOR_BGR2RGB);
    }
    if (!rgb.isContinuous()) {
        rgb = rgb.clone();
    }
    ImageRgb8 out;
    out.width = rgb.cols;
    out.height = rgb.rows;
    out.data.assign(rgb.data, rgb.data + static_cast<size_t>(rgb.total()) * 3u);
    return out;
}

// Compute median of a vector of floats (matching np.median: average of two middle elements for even N)
double median_copy(std::vector<double> vals) {
    if (vals.empty()) return 0.0;
    const size_t n = vals.size();
    const size_t mid = n / 2;
    std::nth_element(vals.begin(), vals.begin() + static_cast<ptrdiff_t>(mid), vals.end());
    const double hi = vals[mid];
    if (n % 2 == 1) {
        return hi;
    }
    const double lo = *std::max_element(vals.begin(), vals.begin() + static_cast<ptrdiff_t>(mid));
    return 0.5 * (lo + hi);
}

float median_4(float a, float b, float c, float d) {
    // Sort 4 floats in a 5-comparison network; return average of middle two (matches np.median on axis=0 of 4 items)
    if (a > b) std::swap(a, b);
    if (c > d) std::swap(c, d);
    if (a > c) std::swap(a, c);
    if (b > d) std::swap(b, d);
    return 0.5f * (b + c);
}

float median_3(float a, float b, float c) {
    if (a > b) std::swap(a, b);
    if (b > c) std::swap(b, c);
    if (a > b) std::swap(a, b);
    return b;
}

struct LevelStats {
    cv::Mat f;     // CV_8UC1 temporal median (t[..., n//2])
    cv::Mat f32;   // CV_32FC1 temporal 20% trimmed mean
    cv::Mat sigma; // CV_32FC1 robust temporal standard deviation
    cv::Mat mad;   // CV_8UC1 temporal MAD (partitioned at n//2)
    cv::Mat low;   // CV_8UC1 temporal 20th percentile (t[..., (n-1)//5])
    cv::Mat high;  // CV_8UC1 temporal 80th percentile (t[..., n-1-(n-1)//5])
    int frame_count = 0;
    int trimmed_count = 0;
    double brightness = 0.0;
    bool clipped = false;
    bool drift = false;
};

LevelStats summarize_gray_frames(const std::vector<cv::Mat>& images,
                                 const std::string& domain,
                                 int expected_w,
                                 int expected_h,
                                 const CancelCallback& cancel) {
    const int n = static_cast<int>(images.size());
    if (n < kFlatfieldMinFrames) {
        throw std::invalid_argument("每档至少需要 " + std::to_string(kFlatfieldMinFrames) + " 个不同帧。");
    }
    if (n > kFlatfieldMaxFrames) {
        throw std::invalid_argument("单档帧数超限，请先等距抽样。");
    }

    std::vector<double> frame_levels;
    frame_levels.reserve(images.size());
    for (const auto& gray : images) {
        check_cancel(cancel);
        if (gray.empty() || gray.type() != CV_8UC1 || gray.cols != expected_w || gray.rows != expected_h) {
            throw std::invalid_argument("图像尺寸或灰度格式不一致。");
        }
        // Median of image[::4, ::4]
        std::vector<double> sub;
        sub.reserve(static_cast<size_t>((gray.rows + 3) / 4) * static_cast<size_t>((gray.cols + 3) / 4));
        for (int r = 0; r < gray.rows; r += 4) {
            const uint8_t* row = gray.ptr<uint8_t>(r);
            for (int c = 0; c < gray.cols; c += 4) {
                sub.push_back(static_cast<double>(row[c]));
            }
        }
        frame_levels.push_back(median_copy(std::move(sub)));
    }

    const int h = expected_h;
    const int w = expected_w;
    LevelStats out;
    out.f = cv::Mat(h, w, CV_8UC1);
    out.f32 = cv::Mat(h, w, CV_32FC1);
    out.sigma = cv::Mat(h, w, CV_32FC1);
    out.mad = cv::Mat(h, w, CV_8UC1);
    out.low = cv::Mat(h, w, CV_8UC1);
    out.high = cv::Mat(h, w, CV_8UC1);

    const int idx_low = (n - 1) / 5;
    const int idx_mid = n / 2;
    const int idx_high = n - 1 - idx_low;
    const int trimmed_n = idx_high - idx_low + 1;
    out.frame_count = n;
    out.trimmed_count = trimmed_n;

    std::vector<uint8_t> vals(static_cast<size_t>(n));
    std::vector<uint8_t> devs(static_cast<size_t>(n));

    for (int y = 0; y < h; ++y) {
        if ((y & 63) == 0) {
            check_cancel(cancel);
        }
        uint8_t* f_row = out.f.ptr<uint8_t>(y);
        float* f32_row = out.f32.ptr<float>(y);
        float* sigma_row = out.sigma.ptr<float>(y);
        uint8_t* mad_row = out.mad.ptr<uint8_t>(y);
        uint8_t* low_row = out.low.ptr<uint8_t>(y);
        uint8_t* high_row = out.high.ptr<uint8_t>(y);

        for (int x = 0; x < w; ++x) {
            double sum_all = 0.0;
            double sum2_all = 0.0;
            uint8_t min_v = 255;
            uint8_t max_v = 0;
            for (int k = 0; k < n; ++k) {
                const uint8_t v = images[static_cast<size_t>(k)].ptr<uint8_t>(y)[x];
                vals[static_cast<size_t>(k)] = v;
                const double dv = static_cast<double>(v);
                sum_all += dv;
                sum2_all += dv * dv;
                if (v < min_v) min_v = v;
                if (v > max_v) max_v = v;
            }
            // Match numpy.partition((i, j, n-1-i)) exact order statistics
            std::nth_element(vals.begin(), vals.begin() + idx_mid, vals.end());
            const uint8_t m = vals[static_cast<size_t>(idx_mid)];
            std::nth_element(vals.begin(), vals.begin() + idx_low, vals.begin() + idx_mid);
            const uint8_t lo = vals[static_cast<size_t>(idx_low)];
            std::nth_element(vals.begin() + idx_mid + 1, vals.begin() + idx_high, vals.end());
            const uint8_t hi = vals[static_cast<size_t>(idx_high)];

            f_row[x] = m;
            low_row[x] = lo;
            high_row[x] = hi;

            double trim_sum = 0.0;
            for (int k = idx_low; k <= idx_high; ++k) {
                trim_sum += static_cast<double>(vals[static_cast<size_t>(k)]);
            }
            f32_row[x] = static_cast<float>(trim_sum / static_cast<double>(std::max(1, trimmed_n)));

            double s_sum = sum_all;
            double s_sum2 = sum2_all;
            int s_cnt = n;
            if (n >= 10) {
                const double dmin = static_cast<double>(min_v);
                const double dmax = static_cast<double>(max_v);
                s_sum -= (dmin + dmax);
                s_sum2 -= (dmin * dmin + dmax * dmax);
                s_cnt = n - 2;
            }
            const double mean_s = s_sum / static_cast<double>(std::max(1, s_cnt));
            const double var_s = std::max(0.0, s_sum2 / static_cast<double>(std::max(1, s_cnt)) - mean_s * mean_s);
            sigma_row[x] = static_cast<float>(std::sqrt(var_s));

            for (int k = 0; k < n; ++k) {
                const int d = static_cast<int>(vals[static_cast<size_t>(k)]) - static_cast<int>(m);
                devs[static_cast<size_t>(k)] = static_cast<uint8_t>(d < 0 ? -d : d);
            }
            std::nth_element(devs.begin(), devs.begin() + idx_mid, devs.end());
            mad_row[x] = devs[static_cast<size_t>(idx_mid)];
        }
    }

    const auto [black, white] = domain_limits(domain);
    size_t clipped_count = 0;
    const size_t total = static_cast<size_t>(w) * static_cast<size_t>(h);
    const uint8_t* f_data = out.f.data;
    for (size_t i = 0; i < total; ++i) {
        if (f_data[i] <= black + 2 || f_data[i] >= white - 2) {
            ++clipped_count;
        }
    }
    const auto [min_lv, max_lv] = std::minmax_element(frame_levels.begin(), frame_levels.end());
    out.brightness = median_copy(frame_levels);
    out.clipped = (static_cast<double>(clipped_count) / static_cast<double>(total)) > 0.05;
    out.drift = (*max_lv - *min_lv) > 6.0;
    return out;
}

LevelStats summarize_frames(const std::vector<std::filesystem::path>& paths,
                            const std::string& domain,
                            int expected_w,
                            int expected_h,
                            const CancelCallback& cancel) {
    std::vector<cv::Mat> images;
    images.reserve(paths.size());

    for (const auto& p : paths) {
        check_cancel(cancel);
        cv::Mat raw = decode_image_mat(p);
        if (raw.cols != expected_w || raw.rows != expected_h) {
            throw std::invalid_argument(
                "图像尺寸不一致：" + p.filename().string() + " 为 " +
                std::to_string(raw.cols) + "×" + std::to_string(raw.rows) + "，期望 " +
                std::to_string(expected_w) + "×" + std::to_string(expected_h) + "。");
        }
        cv::Mat gray = to_gray_u8(raw);
        if (static_cast<int>(images.size()) >= kFlatfieldMaxFrames) {
            throw std::invalid_argument("单档帧数超限，请先等距抽样。");
        }
        images.push_back(std::move(gray));
    }

    return summarize_gray_frames(images, domain, expected_w, expected_h, cancel);
}

LevelStats summarize_video_frames(const std::filesystem::path& video_path,
                                  const std::vector<size_t>& sampled_indices,
                                  const std::string& domain,
                                  int expected_w,
                                  int expected_h,
                                  const CancelCallback& cancel) {
    if (sampled_indices.empty()) {
        throw std::invalid_argument("无损视频抽样帧索引为空。");
    }
    uv::media::FfmpegDecoder decoder;
    std::string dec_err;
    if (!decoder.open_file(video_path, /*prefer_hwaccel=*/false, &dec_err)) {
        throw std::invalid_argument("无法打开采集视频：" + dec_err);
    }

    std::vector<cv::Mat> images;
    images.reserve(sampled_indices.size());
    size_t target_pos = 0;
    size_t decoded_idx = 0;
    uv::media::DecodedFrame decoded;
    while (target_pos < sampled_indices.size()) {
        check_cancel(cancel);
        bool eof = false;
        std::string read_err;
        if (!decoder.read_frame(decoded, /*grayscale_only=*/false, &eof, &read_err)) {
            if (eof) {
                break;
            }
            decoder.close();
            throw std::invalid_argument("解码采集视频帧失败：" + read_err);
        }
        while (target_pos < sampled_indices.size() && sampled_indices[target_pos] == decoded_idx) {
            if (decoded.width != expected_w || decoded.height != expected_h) {
                decoder.close();
                throw std::invalid_argument(
                    "视频帧尺寸不一致：" + video_path.filename().string() + " 为 " +
                    std::to_string(decoded.width) + "×" + std::to_string(decoded.height) + "，期望 " +
                    std::to_string(expected_w) + "×" + std::to_string(expected_h) + "。");
            }
            cv::Mat rgb_mat(decoded.height, decoded.width, CV_8UC3, decoded.data.data(), static_cast<size_t>(decoded.stride));
            cv::Mat gray;
            cv::cvtColor(rgb_mat, gray, cv::COLOR_RGB2GRAY);
            images.push_back(std::move(gray));
            ++target_pos;
        }
        ++decoded_idx;
    }
    decoder.close();

    if (static_cast<int>(images.size()) < kFlatfieldMinFrames) {
        throw std::invalid_argument("采集视频可解码帧数不足（" + std::to_string(images.size()) +
                                    " 帧，至少需要 " + std::to_string(kFlatfieldMinFrames) + " 帧）。");
    }
    return summarize_gray_frames(images, domain, expected_w, expected_h, cancel);
}

cv::Mat wide_dark_proposal(const LevelStats& level) {
    const int h = level.f.rows;
    const int w = level.f.cols;
    const int sh = h / 8;
    const int sw = w / 8;
    if (std::min(sh, sw) < 24) {
        return {};
    }

    const bool low_bright = (level.brightness < 60.0 && level.frame_count >= 12);
    cv::Mat field;
    if (low_bright) {
        cv::resize(level.f32, field, cv::Size(sw, sh), 0, 0, cv::INTER_AREA);
    } else {
        cv::Mat resized_u8;
        cv::resize(level.high, resized_u8, cv::Size(sw, sh), 0, 0, cv::INTER_AREA);
        resized_u8.convertTo(field, CV_32FC1);
    }

    const float c_edge = low_bright
        ? std::clamp(0.10f * static_cast<float>(level.brightness), 2.5f, 5.0f)
        : 5.0f;
    const float c_core = low_bright
        ? std::clamp(0.22f * static_cast<float>(level.brightness), 5.0f, 12.0f)
        : 12.0f;

    cv::Mat contrast(sh, sw, CV_32FC1);
    cv::Mat mask5(sh, sw, CV_8UC1);
    for (int y = 0; y < sh; ++y) {
        const float* fy = field.ptr<float>(y);
        float* cy = contrast.ptr<float>(y);
        uint8_t* m5 = mask5.ptr<uint8_t>(y);
        const int dy = std::min(24, std::min(y, sh - 1 - y));
        const float* f_yp = field.ptr<float>(y + dy);
        const float* f_ym = field.ptr<float>(y - dy);
        for (int x = 0; x < sw; ++x) {
            const int dx = std::min(24, std::min(x, sw - 1 - x));
            const int d = std::min(dx, dy);
            const float p0 = fy[x + dx] + fy[x - dx];
            const float p1 = f_yp[x] + f_ym[x];
            const float p2 = field.ptr<float>(y + d)[x + d] + field.ptr<float>(y - d)[x - d];
            const float p3 = field.ptr<float>(y + d)[x - d] + field.ptr<float>(y - d)[x + d];
            const float c = 0.5f * median_4(p0, p1, p2, p3) - fy[x];
            cy[x] = c;
            m5[x] = (c >= c_edge) ? 1 : 0;
        }
    }

    cv::Mat labels, stats, centroids;
    const int n = cv::connectedComponentsWithStats(mask5, labels, stats, centroids, 8, CV_32S);
    std::vector<int> cores(static_cast<size_t>(n), 0);
    for (int y = 0; y < sh; ++y) {
        const int32_t* lr = labels.ptr<int32_t>(y);
        const float* cr = contrast.ptr<float>(y);
        for (int x = 0; x < sw; ++x) {
            if (cr[x] >= c_core) {
                ++cores[static_cast<size_t>(lr[x])];
            }
        }
    }

    std::vector<uint8_t> keep(static_cast<size_t>(n), 0);
    bool any_keep = false;
    for (int lb = 1; lb < n; ++lb) {
        const int bw = stats.at<int>(lb, cv::CC_STAT_WIDTH);
        const int bh = stats.at<int>(lb, cv::CC_STAT_HEIGHT);
        if (cores[static_cast<size_t>(lb)] >= 8 && std::min(bw, bh) >= 8) {
            keep[static_cast<size_t>(lb)] = 1;
            any_keep = true;
        }
    }
    if (!any_keep) {
        return {};
    }

    cv::Mat proposal(sh, sw, CV_32FC1, cv::Scalar(0.0f));
    for (int y = 0; y < sh; ++y) {
        const int32_t* lr = labels.ptr<int32_t>(y);
        const float* cr = contrast.ptr<float>(y);
        float* pr = proposal.ptr<float>(y);
        for (int x = 0; x < sw; ++x) {
            if (keep[static_cast<size_t>(lr[x])]) {
                pr[x] = cr[x];
            }
        }
    }
    cv::Mat up;
    cv::resize(proposal, up, cv::Size(w, h), 0, 0, cv::INTER_LINEAR);
    return up;
}

struct MasksResult {
    cv::Mat edge;          // CV_8UC1 (0 or 1)
    cv::Mat core;          // CV_8UC1 (0 or 1)
    cv::Mat wide_support;  // CV_8UC1 (0 or 1)
};

MasksResult compute_masks(const std::vector<LevelStats>& levels, const CancelCallback& cancel) {
    const int h = levels[0].f.rows;
    const int w = levels[0].f.cols;
    cv::Mat edge = cv::Mat::zeros(h, w, CV_8UC1);
    cv::Mat core = cv::Mat::zeros(h, w, CV_8UC1);
    cv::Mat wide_support = cv::Mat::zeros(h, w, CV_8UC1);

    const int sw = (w + 2) / 3;
    const int sh = (h + 2) / 3;
    constexpr int kRadii[3] = {4, 10, 20};

    for (const auto& level : levels) {
        check_cancel(cancel);
        cv::Mat local;
        cv::medianBlur(level.f32, local, 5);

        cv::Mat small_f, small;
        cv::resize(level.f32, small_f, cv::Size(sw, sh), 0, 0, cv::INTER_AREA);
        cv::medianBlur(small_f, small, 3);

        cv::Mat refs[3];
        for (int ri = 0; ri < 3; ++ri) {
            check_cancel(cancel);
            const int radius = kRadii[ri];
            refs[ri] = cv::Mat(sh, sw, CV_32FC1);
            for (int y = 0; y < sh; ++y) {
                const int v = std::min(radius, std::min(y, sh - 1 - y));
                const float* sy = small.ptr<float>(y);
                const float* s_yp = small.ptr<float>(y + v);
                const float* s_ym = small.ptr<float>(y - v);
                float* dst = refs[ri].ptr<float>(y);
                for (int x = 0; x < sw; ++x) {
                    const int u = std::min(radius, std::min(x, sw - 1 - x));
                    const int d = std::min(u, v);
                    const float p0 = sy[x + u] + sy[x - u];
                    const float p1 = s_yp[x] + s_ym[x];
                    const float p2 = small.ptr<float>(y + d)[x + d] + small.ptr<float>(y - d)[x - d];
                    const float p3 = small.ptr<float>(y + d)[x - d] + small.ptr<float>(y - d)[x + d];
                    dst[x] = 0.5f * median_4(p0, p1, p2, p3);
                }
            }
        }

        cv::Mat ref_med(sh, sw, CV_32FC1);
        for (int y = 0; y < sh; ++y) {
            const float* r0 = refs[0].ptr<float>(y);
            const float* r1 = refs[1].ptr<float>(y);
            const float* r2 = refs[2].ptr<float>(y);
            float* dm = ref_med.ptr<float>(y);
            for (int x = 0; x < sw; ++x) {
                dm[x] = median_3(r0[x], r1[x], r2[x]);
            }
        }

        cv::Mat broad;
        cv::resize(ref_med, broad, cv::Size(w, h), 0, 0, cv::INTER_LINEAR);

        const bool allow_low_bright = (level.frame_count >= 12);
        const float inv_sqrt_trim = 1.0f / std::sqrt(static_cast<float>(std::max(1, level.trimmed_count)));

        for (int y = 0; y < h; ++y) {
            const float* lr = local.ptr<float>(y);
            const float* br = broad.ptr<float>(y);
            const float* f32r = level.f32.ptr<float>(y);
            const float* sigr = level.sigma.ptr<float>(y);
            const uint8_t* lo = level.low.ptr<uint8_t>(y);
            const uint8_t* hi = level.high.ptr<uint8_t>(y);
            const uint8_t* md = level.mad.ptr<uint8_t>(y);
            uint8_t* cr = core.ptr<uint8_t>(y);
            uint8_t* er = edge.ptr<uint8_t>(y);
            for (int x = 0; x < w; ++x) {
                const float ref_hi = std::max(lr[x], br[x]);
                const float ref_lo = std::min(lr[x], br[x]);
                const float dark = ref_hi - static_cast<float>(hi[x]);
                const float bright = static_cast<float>(lo[x]) - ref_lo;
                const float ev = std::max(dark, bright);
                const float mad_f = static_cast<float>(md[x]);
                if (ev >= std::max(8.0f, mad_f * 4.5f)) cr[x] = 1;
                if (ev >= std::max(3.0f, mad_f * 2.5f)) er[x] = 1;

                if (allow_low_bright) {
                    const float dark_f = ref_hi - f32r[x];
                    const float bright_f = f32r[x] - ref_lo;
                    const float ev_f = std::max(dark_f, bright_f);
                    const float bg_est = (dark_f >= bright_f) ? ref_hi : ref_lo;
                    if (bg_est < 60.0f) {
                        const float sigma_f = sigr[x];
                        const float se_f = sigma_f * inv_sqrt_trim;
                        const float core_abs = std::clamp(0.14f * bg_est, 3.5f, 8.0f);
                        const float edge_abs = std::clamp(0.06f * bg_est, 1.5f, 3.0f);
                        if (ev_f >= std::max({core_abs, 4.5f * mad_f, 2.5f * sigma_f, 10.0f * se_f}) &&
                            ev >= std::max(2.0f, 0.5f * core_abs)) {
                            cr[x] = 1;
                        }
                        if (ev_f >= std::max({edge_abs, 2.5f * mad_f, 1.5f * sigma_f, 5.0f * se_f}) &&
                            ev >= 1.0f) {
                            er[x] = 1;
                        }
                    }
                }
            }
        }

        cv::Mat wide = wide_dark_proposal(level);
        if (!wide.empty()) {
            const float w_edge = (level.brightness < 60.0 && level.frame_count >= 12)
                ? std::clamp(0.06f * static_cast<float>(level.brightness), 1.5f, 3.0f)
                : 3.0f;
            const float w_core = (level.brightness < 60.0 && level.frame_count >= 12)
                ? std::clamp(0.22f * static_cast<float>(level.brightness), 5.0f, 12.0f)
                : 12.0f;
            for (int y = 0; y < h; ++y) {
                const float* wr = wide.ptr<float>(y);
                uint8_t* ws = wide_support.ptr<uint8_t>(y);
                uint8_t* cr = core.ptr<uint8_t>(y);
                for (int x = 0; x < w; ++x) {
                    if (wr[x] >= w_edge) ws[x] = 1;
                    if (wr[x] >= w_core) cr[x] = 1;
                }
            }
        }
    }

    cv::Mat edge_out;
    cv::bitwise_or(edge, wide_support, edge_out);
    return {std::move(edge_out), std::move(core), std::move(wide_support)};
}

bool is_oversized(int area, size_t image_size, const cv::Mat& region, const cv::Mat& wide_support_roi) {
    if (static_cast<double>(area) > std::min(131072.0, 0.12 * static_cast<double>(image_size))) {
        return true;
    }
    if (area <= 16384) {
        return false;
    }
    int overlap = 0;
    for (int y = 0; y < region.rows; ++y) {
        const uint8_t* rr = region.ptr<uint8_t>(y);
        const uint8_t* wr = wide_support_roi.ptr<uint8_t>(y);
        for (int x = 0; x < region.cols; ++x) {
            if (rr[x] != 0 && wr[x] != 0) ++overlap;
        }
    }
    return static_cast<double>(overlap) < static_cast<double>(area) / 2.0;
}

// Solve 3-parameter plane least squares via SVD (matching np.linalg.lstsq rank & rcond)
bool solve_plane_lstsq(const std::vector<double>& rx,
                       const std::vector<double>& ry,
                       const std::vector<double>& vals,
                       const std::vector<uint8_t>* mask,
                       std::array<double, 3>& coeff_out,
                       int& rank_out) {
    const size_t n = rx.size();
    size_t m = 0;
    if (mask) {
        for (uint8_t v : *mask) {
            if (v) ++m;
        }
    } else {
        m = n;
    }
    if (m < 3) {
        rank_out = 0;
        return false;
    }

    cv::Mat A(static_cast<int>(m), 3, CV_64FC1);
    cv::Mat b(static_cast<int>(m), 1, CV_64FC1);
    int row = 0;
    for (size_t i = 0; i < n; ++i) {
        if (mask && !(*mask)[i]) continue;
        A.at<double>(row, 0) = rx[i];
        A.at<double>(row, 1) = ry[i];
        A.at<double>(row, 2) = 1.0;
        b.at<double>(row, 0) = vals[i];
        ++row;
    }

    cv::SVD svd(A, cv::SVD::MODIFY_A);
    const double s0 = svd.w.at<double>(0, 0);
    const double cutoff = std::max(static_cast<double>(m), 3.0) * 2.220446049250313e-16 * s0;
    int rank = 0;
    for (int k = 0; k < 3; ++k) {
        if (svd.w.at<double>(k, 0) > cutoff) ++rank;
    }
    rank_out = rank;
    if (rank < 3) {
        return false;
    }

    cv::Mat x;
    svd.backSubst(b, x);
    coeff_out = {x.at<double>(0, 0), x.at<double>(1, 0), x.at<double>(2, 0)};
    return true;
}

// Returns levels.size() x xs.size() float predictions, or empty on failure.
std::vector<std::vector<float>> ring_background(const std::vector<LevelStats>& levels,
                                                const cv::Rect& bounds,
                                                const cv::Mat& ring,
                                                const std::vector<int>& xs,
                                                const std::vector<int>& ys) {
    std::vector<int> all_rx, all_ry;
    for (int y = 0; y < ring.rows; ++y) {
        const uint8_t* rr = ring.ptr<uint8_t>(y);
        for (int x = 0; x < ring.cols; ++x) {
            if (rr[x] != 0) {
                all_rx.push_back(x);
                all_ry.push_back(y);
            }
        }
    }
    if (all_rx.size() < 12) {
        return {};
    }

    const size_t step = std::max<size_t>(1, all_rx.size() / 2000);
    std::vector<double> rx, ry;
    rx.reserve((all_rx.size() + step - 1) / step);
    ry.reserve((all_ry.size() + step - 1) / step);
    for (size_t i = 0; i < all_rx.size(); i += step) {
        rx.push_back(static_cast<double>(all_rx[i]));
        ry.push_back(static_cast<double>(all_ry[i]));
    }
    const size_t nr = rx.size();

    std::vector<std::vector<float>> results;
    results.reserve(levels.size());
    std::vector<double> vals(nr);
    std::vector<double> resid(nr);
    std::vector<uint8_t> keep(nr);

    for (const auto& level : levels) {
        const cv::Mat f_roi = level.f32(bounds);
        for (size_t i = 0; i < nr; ++i) {
            vals[i] = static_cast<double>(
                f_roi.ptr<float>(static_cast<int>(ry[i]))[static_cast<int>(rx[i])]);
        }
        std::array<double, 3> coeff{};
        int rank = 0;
        if (!solve_plane_lstsq(rx, ry, vals, nullptr, coeff, rank) || rank < 3) {
            return {};
        }
        for (size_t i = 0; i < nr; ++i) {
            const double pred = coeff[0] * rx[i] + coeff[1] * ry[i] + coeff[2];
            resid[i] = std::abs(vals[i] - pred);
        }
        const double med_resid = median_copy(resid);
        const double thresh = std::max(3.0, 3.0 * med_resid);
        size_t keep_cnt = 0;
        for (size_t i = 0; i < nr; ++i) {
            keep[i] = (resid[i] <= thresh) ? 1 : 0;
            keep_cnt += keep[i];
        }
        if (static_cast<double>(keep_cnt) / static_cast<double>(nr) < 0.8 || med_resid > 4.0) {
            return {};
        }
        std::array<double, 3> coeff2{};
        int rank2 = 0;
        if (!solve_plane_lstsq(rx, ry, vals, &keep, coeff2, rank2)) {
            return {};
        }
        std::vector<float> pred_out(xs.size());
        for (size_t i = 0; i < xs.size(); ++i) {
            pred_out[i] = static_cast<float>(
                coeff2[0] * static_cast<double>(xs[i]) +
                coeff2[1] * static_cast<double>(ys[i]) + coeff2[2]);
        }
        results.push_back(std::move(pred_out));
    }
    return results;
}

struct AffineFitResult {
    std::vector<uint8_t> ok;
    std::vector<uint8_t> linear_ok;
    std::vector<float> gain;
    std::vector<float> bias;
};

AffineFitResult fit_affine(const std::vector<std::vector<float>>& f,
                           const std::vector<std::vector<float>>& b,
                           int black,
                           int white) {
    const size_t L = f.size();
    const size_t P = L > 0 ? f[0].size() : 0;
    AffineFitResult res;
    res.ok.assign(P, 0);
    res.linear_ok.assign(P, 0);
    res.gain.assign(P, 1.0f);
    res.bias.assign(P, 0.0f);

    const float lo_lim = static_cast<float>(black + 3);
    const float hi_lim = static_cast<float>(white - 3);

    for (size_t p = 0; p < P; ++p) {
        int valid_cnt = 0;
        double sum_x = 0.0, sum_y = 0.0;
        for (size_t l = 0; l < L; ++l) {
            const float fv = f[l][p];
            const float bv = b[l][p];
            if (fv > lo_lim && fv < hi_lim && bv > lo_lim && bv < hi_lim) {
                ++valid_cnt;
                sum_x += fv;
                sum_y += bv;
            }
        }
        const double denom_n = static_cast<double>(std::max(1, valid_cnt));
        const double xm = sum_x / denom_n;
        const double ym = sum_y / denom_n;

        double denom = 0.0;
        double numer = 0.0;
        for (size_t l = 0; l < L; ++l) {
            const float fv = f[l][p];
            const float bv = b[l][p];
            if (fv > lo_lim && fv < hi_lim && bv > lo_lim && bv < hi_lim) {
                const double dx = static_cast<double>(fv) - xm;
                const double dy = static_cast<double>(bv) - ym;
                denom += dx * dx;
                numer += dx * dy;
            }
        }
        const double gain = numer / std::max(denom, 1.0);
        const double bias = ym - gain * xm;

        double max_err = 0.0;
        for (size_t l = 0; l < L; ++l) {
            const float fv = f[l][p];
            const float bv = b[l][p];
            if (fv > lo_lim && fv < hi_lim && bv > lo_lim && bv < hi_lim) {
                max_err = std::max(max_err, std::abs(static_cast<double>(fv) * gain + bias - static_cast<double>(bv)));
            }
        }

        bool monotone = true;
        for (size_t j = 1; j < L && monotone; ++j) {
            const bool vj = (f[j][p] > lo_lim && f[j][p] < hi_lim && b[j][p] > lo_lim && b[j][p] < hi_lim);
            if (!vj) continue;
            for (size_t i = 0; i < j; ++i) {
                const bool vi = (f[i][p] > lo_lim && f[i][p] < hi_lim && b[i][p] > lo_lim && b[i][p] < hi_lim);
                if (!vi) continue;
                bool comparable = true;
                if (L > 3) {
                    comparable = (b[j][p] - b[i][p]) >= 8.0f;
                }
                if (comparable && !((f[j][p] - f[i][p] >= 5.0f) && (b[j][p] - b[i][p] >= 8.0f))) {
                    monotone = false;
                    break;
                }
            }
        }

        const bool valid_stats = (valid_cnt >= 2 && monotone && denom >= 64.0);
        if (valid_stats && gain >= kMinAffineGain && gain <= kMaxAffineGain &&
            std::abs(bias) <= kMaxAffineBias && max_err <= 4.0) {
            res.gain[p] = static_cast<float>(gain);
            res.bias[p] = static_cast<float>(bias);
            res.ok[p] = 1;
            res.linear_ok[p] = 1;
        } else if (valid_stats && gain >= kMinLinearDetectGain && gain <= kMaxAffineGain &&
                   std::abs(bias) <= kMaxAffineBias && max_err <= 4.0) {
            res.linear_ok[p] = 1;
            const double c_gain = std::clamp(gain, kMinAffineGain, kMaxAffineGain);
            const double c_bias = std::clamp(ym - c_gain * xm, -kMaxAffineBias, kMaxAffineBias);
            double c_err = 0.0;
            for (size_t l = 0; l < L; ++l) {
                const float fv = f[l][p];
                const float bv = b[l][p];
                if (fv > lo_lim && fv < hi_lim && bv > lo_lim && bv < hi_lim) {
                    c_err = std::max(c_err, std::abs(static_cast<double>(fv) * c_gain + c_bias - static_cast<double>(bv)));
                }
            }
            res.gain[p] = static_cast<float>(c_gain);
            res.bias[p] = static_cast<float>(c_bias);
            res.ok[p] = (c_err <= 4.0) ? 1 : 0;
        } else {
            res.gain[p] = static_cast<float>(std::clamp(gain, kMinAffineGain, kMaxAffineGain));
            res.bias[p] = static_cast<float>(std::clamp(bias, -kMaxAffineBias, kMaxAffineBias));
            res.ok[p] = 0;
            res.linear_ok[p] = 0;
        }
    }
    return res;
}

std::string hard_kind_for_triple(const std::array<float, 3>& center,
                                 const std::array<float, 3>& bg,
                                 const std::array<const LevelStats*, 3>& lv,
                                 int x,
                                 int y,
                                 int black,
                                 int white,
                                 bool singleton) {
    bool reliable[3]{};
    std::vector<int> active;
    for (int k = 0; k < 3; ++k) {
        reliable[k] = (bg[k] > static_cast<float>(black + 3)) && (bg[k] < static_cast<float>(white - 3));
        if (reliable[k]) active.push_back(k);
    }
    if (active.size() < 2) {
        return {};
    }

    float residual[3]{}, sustained[3]{}, noise[3]{};
    bool stable[3]{};
    bool any_stable = false;
    for (int k = 0; k < 3; ++k) {
        residual[k] = center[k] - bg[k];
        const float lo = static_cast<float>(lv[k]->low.ptr<uint8_t>(y)[x]);
        const float hi = static_cast<float>(lv[k]->high.ptr<uint8_t>(y)[x]);
        noise[k] = static_cast<float>(lv[k]->mad.ptr<uint8_t>(y)[x]);
        sustained[k] = (residual[k] > 0.0f) ? (lo - bg[k]) : (bg[k] - hi);
        stable[k] = reliable[k] && (sustained[k] >= std::max(8.0f, 5.0f * noise[k]));
        if (stable[k]) any_stable = true;
    }
    if (!any_stable) {
        return {};
    }

    const int i = active.front();
    const int k = active.back();
    const float span = bg[k] - bg[i];
    if (span >= 20.0f && (center[k] - center[i]) <= std::max(8.0f, 0.15f * span)) {
        int best_idx = 0;
        float best_val = -2.0f;
        for (int t = 0; t < 3; ++t) {
            const float val = stable[t] ? std::abs(residual[t]) : -1.0f;
            if (val > best_val) {
                best_val = val;
                best_idx = t;
            }
        }
        return residual[best_idx] > 0.0f ? "bright" : "dark";
    }

    bool valid[3]{};
    for (int t = 0; t < 3; ++t) {
        valid[t] = reliable[t] && (center[t] > static_cast<float>(black + 3)) &&
                   (center[t] < static_cast<float>(white - 3));
    }
    if (!singleton || !valid[1] || !stable[1] || sustained[1] < std::max(24.0f, 7.0f * noise[1])) {
        return {};
    }
    const float sign = residual[1] > 0.0f ? 1.0f : -1.0f;
    bool nonlinear = false;
    if (valid[0] && valid[1] && valid[2] && bg[0] + 8.0f < bg[1] && bg[1] < bg[2] - 8.0f) {
        const float expected = center[0] + (center[2] - center[0]) * (bg[1] - bg[0]) / (bg[2] - bg[0]);
        nonlinear = sign * (center[1] - expected) >= std::max(20.0f, 0.14f * (bg[2] - bg[0]));
    } else {
        const int flank = sign > 0.0f ? 0 : 2;
        const int censored = sign > 0.0f ? 2 : 0;
        if (valid[flank] && !valid[censored]) {
            const float delta = sign * (bg[1] - bg[flank]);
            nonlinear = (delta >= 20.0f && std::abs(residual[flank]) <= 12.0f &&
                         sustained[1] >= 40.0f &&
                         sign * (center[1] - center[flank]) >= 1.4f * delta);
        }
    }
    if (!nonlinear) return {};
    return sign > 0.0f ? "bright" : "dark";
}

struct VerifiedMasksResult {
    cv::Mat refined;
    cv::Mat seeds;
    cv::Mat uncertain;
    cv::Mat wide_support;
};

VerifiedMasksResult compute_verified_masks(const std::vector<LevelStats>& levels,
                                           const CancelCallback& cancel) {
    auto [edge, core, wide_support] = compute_masks(levels, cancel);
    const int h = edge.rows;
    const int w = edge.cols;

    cv::Mat labels, stats, centroids;
    cv::connectedComponentsWithStats(edge, labels, stats, centroids, 8, CV_32S);

    std::set<int> active;
    for (int y = 0; y < h; ++y) {
        const uint8_t* cr = core.ptr<uint8_t>(y);
        const int32_t* lr = labels.ptr<int32_t>(y);
        for (int x = 0; x < w; ++x) {
            if (cr[x] != 0 && lr[x] != 0) {
                active.insert(lr[x]);
            }
        }
    }
    if (active.size() > 4096) {
        throw std::invalid_argument("异常区域过多，不是可用的均匀平场，请重拍。");
    }

    cv::Mat refined = cv::Mat::zeros(h, w, CV_8UC1);
    cv::Mat seeds = cv::Mat::zeros(h, w, CV_8UC1);
    cv::Mat uncertain = cv::Mat::zeros(h, w, CV_8UC1);

    const cv::Mat k7 = cv::Mat::ones(7, 7, CV_8UC1);

    for (int label : active) {
        check_cancel(cancel);
        const int left = stats.at<int>(label, cv::CC_STAT_LEFT);
        const int top = stats.at<int>(label, cv::CC_STAT_TOP);
        const int width = stats.at<int>(label, cv::CC_STAT_WIDTH);
        const int height = stats.at<int>(label, cv::CC_STAT_HEIGHT);
        const int area = stats.at<int>(label, cv::CC_STAT_AREA);

        const int radius = std::min(20, std::max(6, (std::max(width, height) + 2) / 3));
        const int x0 = std::max(0, left - radius);
        const int y0 = std::max(0, top - radius);
        const int x1 = std::min(w, left + width + radius);
        const int y1 = std::min(h, top + height + radius);
        const cv::Rect roi(x0, y0, x1 - x0, y1 - y0);

        cv::Mat labels_roi = labels(roi);
        cv::Mat part = (labels_roi == label);
        part.setTo(1, part);  // 0 or 1

        if (is_oversized(area, static_cast<size_t>(w) * static_cast<size_t>(h), part, wide_support(roi)) ||
            left < 2 || top < 2 || left + width > w - 2 || top + height > h - 2) {
            cv::bitwise_or(refined(roi), part, refined(roi));
            cv::Mat core_part;
            cv::bitwise_and(core(roi), part, core_part);
            cv::bitwise_or(seeds(roi), core_part, seeds(roi));
            continue;
        }

        cv::Mat grow, outer;
        cv::dilate(part, grow, k7);
        cv::dilate(part, outer, cv::Mat::ones(2 * radius + 1, 2 * radius + 1, CV_8UC1));

        cv::Mat edge_roi = edge(roi);
        cv::Mat ring(roi.height, roi.width, CV_8UC1, cv::Scalar(0));
        std::vector<int> xs, ys, rx, ry;
        for (int r = 0; r < roi.height; ++r) {
            const uint8_t* gr = grow.ptr<uint8_t>(r);
            const uint8_t* or_ = outer.ptr<uint8_t>(r);
            const uint8_t* er = edge_roi.ptr<uint8_t>(r);
            const uint8_t* pr = part.ptr<uint8_t>(r);
            const int32_t* lr = labels_roi.ptr<int32_t>(r);
            uint8_t* ring_r = ring.ptr<uint8_t>(r);
            for (int c = 0; c < roi.width; ++c) {
                if (or_[c] && !gr[c] && !er[c]) {
                    ring_r[c] = 1;
                    rx.push_back(c);
                    ry.push_back(r);
                }
                if (gr[c] && (lr[c] == 0 || pr[c] != 0)) {
                    xs.push_back(c);
                    ys.push_back(r);
                }
            }
        }

        std::vector<int> all_x = xs;
        std::vector<int> all_y = ys;
        all_x.insert(all_x.end(), rx.begin(), rx.end());
        all_y.insert(all_y.end(), ry.begin(), ry.end());

        auto b = ring_background(levels, roi, ring, all_x, all_y);
        if (b.empty()) {
            cv::bitwise_or(uncertain(roi), part, uncertain(roi));
            cv::bitwise_or(refined(roi), part, refined(roi));
            cv::Mat core_part;
            cv::bitwise_and(core(roi), part, core_part);
            cv::bitwise_or(seeds(roi), core_part, seeds(roi));
            continue;
        }

        const size_t nx = xs.size();
        const size_t nr = rx.size();
        std::vector<uint8_t> weak(nx, 0), strong(nx, 0);
        std::vector<double> ring_res(nr);

        for (size_t li = 0; li < levels.size(); ++li) {
            const auto& level = levels[li];
            const auto& pred = b[li];
            const cv::Mat f_roi = level.f32(roi);
            const cv::Mat sig_roi = level.sigma(roi);
            const cv::Mat lo_roi = level.low(roi);
            const cv::Mat hi_roi = level.high(roi);
            const cv::Mat mad_roi = level.mad(roi);

            for (size_t i = 0; i < nr; ++i) {
                ring_res[i] = std::abs(static_cast<double>(f_roi.ptr<float>(ry[i])[rx[i]]) -
                                       static_cast<double>(pred[nx + i]));
            }
            const double noise = 1.4826 * median_copy(ring_res);
            const bool allow_low_bright = (level.frame_count >= 12);

            for (size_t i = 0; i < nx; ++i) {
                const int px = xs[i], py = ys[i];
                const double bg = static_cast<double>(pred[i]);
                const double ev = std::max(
                    static_cast<double>(lo_roi.ptr<uint8_t>(py)[px]) - bg,
                    bg - static_cast<double>(hi_roi.ptr<uint8_t>(py)[px]));
                const double sigma = std::max(noise, static_cast<double>(mad_roi.ptr<uint8_t>(py)[px]) * 1.4826);
                if (ev >= std::max(3.0, 2.0 * sigma)) weak[i] = 1;
                if (ev >= std::max(8.0, 3.0 * sigma)) strong[i] = 1;

                if (allow_low_bright && bg < 60.0) {
                    const double ev_f = std::abs(static_cast<double>(f_roi.ptr<float>(py)[px]) - bg);
                    const double t_sigma = static_cast<double>(sig_roi.ptr<float>(py)[px]);
                    const double strong_abs = std::clamp(0.14 * bg, 3.5, 8.0);
                    const double weak_abs = std::clamp(0.06 * bg, 1.5, 3.0);
                    if (ev_f >= std::max({weak_abs, 2.5 * noise, 1.5 * t_sigma}) && ev >= 1.0) {
                        weak[i] = 1;
                    }
                    if (ev_f >= std::max({strong_abs, 3.5 * noise, 2.5 * t_sigma}) &&
                        ev >= std::max(2.0, 0.5 * strong_abs)) {
                        strong[i] = 1;
                    }
                }
            }
        }

        cv::Mat ref_roi = refined(roi);
        cv::Mat seed_roi = seeds(roi);
        for (size_t i = 0; i < nx; ++i) {
            if (weak[i]) ref_roi.ptr<uint8_t>(ys[i])[xs[i]] = 1;
            if (strong[i] && part.ptr<uint8_t>(ys[i])[xs[i]] != 0) {
                seed_roi.ptr<uint8_t>(ys[i])[xs[i]] = 1;
            }
        }
    }

    return {std::move(refined), std::move(seeds), std::move(uncertain), std::move(wide_support)};
}

struct SingleLevelAffineOut {
    std::vector<float> gain;
    std::vector<float> bias;
    std::vector<uint8_t> fill;
};

SingleLevelAffineOut single_level_affine_1d(const std::vector<float>& f_med,
                                            const std::vector<float>& b_med,
                                            const std::vector<float>& distance,
                                            int width,
                                            int height,
                                            int area,
                                            bool use_feather) {
    const size_t n = f_med.size();
    SingleLevelAffineOut out;
    out.gain.resize(n);
    out.bias.resize(n);
    out.fill.assign(n, 0);
    const bool compact = (std::max(width, height) <= 24 && area <= 400);

    for (size_t i = 0; i < n; ++i) {
        const float fm = f_med[i];
        const float bm = b_med[i];
        const bool lit = (bm >= 4.0f) && (fm >= 4.0f);
        const float raw_gain = lit ? std::clamp(bm / std::max(fm, 1.0f),
                                                static_cast<float>(kMinAffineGain),
                                                static_cast<float>(kMaxAffineGain))
                                   : 1.0f;
        const float raw_bias = std::clamp(bm - raw_gain * fm, -64.0f, 64.0f);
        const float residual = std::abs(bm - (raw_gain * fm + raw_bias));
        const bool fill = compact && (residual > 8.0f);
        out.fill[i] = fill ? 1 : 0;
        if (fill) {
            out.gain[i] = 1.0f;
            out.bias[i] = 0.0f;
        } else if (use_feather) {
            const float wt = std::min(1.0f, (distance[i] + 0.5f) / 2.0f);
            out.gain[i] = 1.0f + (raw_gain - 1.0f) * wt;
            out.bias[i] = raw_bias * wt;
        } else {
            out.gain[i] = raw_gain;
            out.bias[i] = raw_bias;
        }
    }
    return out;
}

std::vector<float> column_medians(const std::vector<std::vector<float>>& mat) {
    const size_t L = mat.size();
    const size_t P = L > 0 ? mat[0].size() : 0;
    std::vector<float> out(P, 0.0f);
    std::vector<double> col(L);
    for (size_t p = 0; p < P; ++p) {
        for (size_t l = 0; l < L; ++l) col[l] = static_cast<double>(mat[l][p]);
        out[p] = static_cast<float>(median_copy(col));
    }
    return out;
}

cv::Mat harmonic_background(const cv::Mat& f_med_roi, const cv::Mat& mask_roi, const cv::Mat& exclude_roi) {
    const int h = mask_roi.rows;
    const int w = mask_roi.cols;
    if (std::min(h, w) < 4) {
        return f_med_roi.clone();
    }

    cv::Mat outside(h, w, CV_32FC1, cv::Scalar(0.0f));
    int outside_cnt = 0;
    for (int y = 0; y < h; ++y) {
        const uint8_t* mr = mask_roi.ptr<uint8_t>(y);
        const uint8_t* er = exclude_roi.ptr<uint8_t>(y);
        float* or_ = outside.ptr<float>(y);
        for (int x = 0; x < w; ++x) {
            if (!er[x] && mr[x] == 0) {
                or_[x] = 1.0f;
                ++outside_cnt;
            }
        }
    }
    if (outside_cnt < 12) {
        outside_cnt = 0;
        for (int y = 0; y < h; ++y) {
            const uint8_t* mr = mask_roi.ptr<uint8_t>(y);
            float* or_ = outside.ptr<float>(y);
            for (int x = 0; x < w; ++x) {
                or_[x] = (mr[x] == 0) ? 1.0f : 0.0f;
                if (mr[x] == 0) ++outside_cnt;
            }
        }
    }
    if (outside_cnt == 0) {
        return f_med_roi.clone();
    }

    cv::Mat den, num;
    cv::GaussianBlur(outside, den, cv::Size(11, 11), 2.5);
    cv::GaussianBlur(f_med_roi.mul(outside), num, cv::Size(11, 11), 2.5);

    cv::Mat outside_c(h, w, CV_32FC1);
    for (int y = 0; y < h; ++y) {
        const float* dr = den.ptr<float>(y);
        const float* nr = num.ptr<float>(y);
        const float* fr = f_med_roi.ptr<float>(y);
        float* oc = outside_c.ptr<float>(y);
        for (int x = 0; x < w; ++x) {
            oc[x] = (dr[x] > 1e-3f) ? (nr[x] / std::max(dr[x], 1e-3f)) : fr[x];
        }
    }

    const int scale = (std::min(h, w) >= 64) ? 4 : ((std::min(h, w) >= 32) ? 2 : 1);
    if (scale > 1) {
        const int sh0 = std::max(8, h / scale);
        const int sw0 = std::max(8, w / scale);
        cv::Mat sm0_raw, sm0, so0, sb;
        cv::resize(mask_roi, sm0_raw, cv::Size(sw0, sh0), 0, 0, cv::INTER_AREA);
        sm0 = (sm0_raw > 0);
        sm0.setTo(1, sm0);
        cv::resize(outside_c, so0, cv::Size(sw0, sh0), 0, 0, cv::INTER_AREA);
        cv::inpaint(so0, sm0, sb, 5.0, cv::INPAINT_TELEA);

        constexpr std::pair<int, int> kStages[3] = {{4, 60}, {2, 30}, {1, 15}};
        for (const auto& [s, iters] : kStages) {
            if (s > scale) continue;
            const int sh = (s == 1) ? h : std::max(8, h / s);
            const int sw = (s == 1) ? w : std::max(8, w / s);
            cv::Mat sm, so;
            if (s == 1) {
                sm = mask_roi;
                so = outside_c;
            } else {
                cv::Mat sm_raw;
                cv::resize(mask_roi, sm_raw, cv::Size(sw, sh), 0, 0, cv::INTER_AREA);
                sm = (sm_raw > 0);
                sm.setTo(1, sm);
                cv::resize(outside_c, so, cv::Size(sw, sh), 0, 0, cv::INTER_AREA);
            }
            if (sb.rows != sh || sb.cols != sw) {
                cv::Mat sb_up;
                cv::resize(sb, sb_up, cv::Size(sw, sh), 0, 0, cv::INTER_LINEAR);
                sb = std::move(sb_up);
            }
            so.copyTo(sb, sm == 0);
            cv::Mat bl;
            for (int it = 0; it < iters; ++it) {
                cv::GaussianBlur(sb, bl, cv::Size(5, 5), 1.5);
                bl.copyTo(sb, sm == 1);
            }
        }
        return sb;
    }

    cv::Mat sb;
    cv::inpaint(outside_c, mask_roi, sb, 3.0, cv::INPAINT_TELEA);
    outside_c.copyTo(sb, mask_roi == 0);
    cv::Mat bl;
    for (int it = 0; it < 20; ++it) {
        cv::GaussianBlur(sb, bl, cv::Size(5, 5), 1.5);
        bl.copyTo(sb, mask_roi == 1);
    }
    return sb;
}

struct HaloExpanded {
    cv::Rect roi;
    cv::Mat expanded_mask;
    std::vector<int32_t> ex;
    std::vector<int32_t> ey;
    std::vector<std::vector<float>> f_exp;
    std::vector<std::vector<float>> b_exp;
    std::vector<std::vector<float>> b_harm_levels;
    std::vector<float> dist_exp;
    std::vector<float> f_ref_exp;
    std::vector<float> b_harm_exp;
};

std::optional<HaloExpanded> expand_region_halo(const std::vector<LevelStats>& levels,
                                               const cv::Mat& labels,
                                               int label,
                                               const cv::Mat& edge,
                                               const cv::Mat& claimed,
                                               int left,
                                               int top,
                                               int width,
                                               int height,
                                               int black,
                                               int white,
                                               const std::vector<int>& seed_x,
                                               const std::vector<int>& seed_y,
                                               bool need_per_level_harmonic = false) {
    const int h = edge.rows;
    const int w = edge.cols;
    const int halo_pad = std::min(12, std::max(5, std::min(width, height) / 10));
    const int ring_width = std::min(20, std::max(8, std::min(width, height) / 8));
    const int outer_margin = halo_pad + ring_width;
    const int x0 = std::max(0, left - outer_margin);
    const int y0 = std::max(0, top - outer_margin);
    const int x1 = std::min(w, left + width + outer_margin);
    const int y1 = std::min(h, top + height + outer_margin);
    const cv::Rect roi(x0, y0, x1 - x0, y1 - y0);
    const int rh = roi.height;
    const int rw = roi.width;

    const cv::Mat labels_roi = labels(roi);
    const cv::Mat edge_roi = edge(roi);
    const cv::Mat claimed_roi = claimed(roi);

    cv::Mat mask_roi = (labels_roi == label);
    mask_roi.setTo(1, mask_roi);

    const cv::Mat halo_kernel = cv::getStructuringElement(cv::MORPH_ELLIPSE, cv::Size(2 * halo_pad + 1, 2 * halo_pad + 1));
    const cv::Mat outer_kernel = cv::getStructuringElement(cv::MORPH_ELLIPSE, cv::Size(2 * outer_margin + 1, 2 * outer_margin + 1));
    cv::Mat dilated_halo, dilated_outer;
    cv::dilate(mask_roi, dilated_halo, halo_kernel);
    cv::dilate(mask_roi, dilated_outer, outer_kernel);

    cv::Mat outer_ring(rh, rw, CV_8UC1, cv::Scalar(0));
    cv::Mat seed_roi(rh, rw, CV_8UC1, cv::Scalar(0));
    bool any_seed = false;
    for (size_t i = 0; i < seed_x.size(); ++i) {
        const int lx = seed_x[i] - x0;
        const int ly = seed_y[i] - y0;
        if (lx >= 0 && lx < rw && ly >= 0 && ly < rh && claimed_roi.ptr<uint8_t>(ly)[lx] == 0) {
            seed_roi.ptr<uint8_t>(ly)[lx] = 1;
            any_seed = true;
        }
    }
    if (!any_seed) return std::nullopt;

    cv::Mat other_labels(rh, rw, CV_8UC1, cv::Scalar(0));
    cv::Mat search(rh, rw, CV_8UC1, cv::Scalar(0));
    for (int r = 0; r < rh; ++r) {
        const uint8_t* dh = dilated_halo.ptr<uint8_t>(r);
        const uint8_t* do_ = dilated_outer.ptr<uint8_t>(r);
        const uint8_t* er = edge_roi.ptr<uint8_t>(r);
        const uint8_t* cr = claimed_roi.ptr<uint8_t>(r);
        const int32_t* lr = labels_roi.ptr<int32_t>(r);
        uint8_t* or_ = outer_ring.ptr<uint8_t>(r);
        uint8_t* ol = other_labels.ptr<uint8_t>(r);
        uint8_t* sr = search.ptr<uint8_t>(r);
        for (int c = 0; c < rw; ++c) {
            if (do_[c] && !dh[c] && !er[c] && !cr[c]) or_[c] = 1;
            const bool other = (lr[c] != 0 && lr[c] != label);
            ol[c] = other ? 1 : 0;
            if (dh[c] && !other && !cr[c]) sr[c] = 1;
        }
    }

    if (y0 == 0) search.row(0).setTo(0);
    if (y1 == h) search.row(rh - 1).setTo(0);
    if (x0 == 0) search.col(0).setTo(0);
    if (x1 == w) search.col(rw - 1).setTo(0);
    cv::bitwise_or(search, seed_roi, search);

    std::vector<int> sx, sy;
    for (int r = 0; r < rh; ++r) {
        const uint8_t* sr = search.ptr<uint8_t>(r);
        for (int c = 0; c < rw; ++c) {
            if (sr[c]) {
                sx.push_back(c);
                sy.push_back(r);
            }
        }
    }
    if (sx.empty()) return std::nullopt;

    auto b_search = ring_background(levels, roi, outer_ring, sx, sy);
    if (b_search.empty()) return std::nullopt;

    const size_t L = levels.size();
    const size_t NS = sx.size();
    std::vector<std::vector<float>> f_search(L, std::vector<float>(NS));
    for (size_t l = 0; l < L; ++l) {
        for (size_t i = 0; i < NS; ++i) {
            f_search[l][i] = levels[l].f32.ptr<float>(y0 + sy[i])[x0 + sx[i]];
        }
    }
    const auto f_med_s = column_medians(f_search);
    const auto b_med_s = column_medians(b_search);

    cv::Mat b_med_roi = cv::Mat::zeros(rh, rw, CV_32FC1);
    cv::Mat dark_delta = cv::Mat::zeros(rh, rw, CV_32FC1);
    cv::Mat bright_delta = cv::Mat::zeros(rh, rw, CV_32FC1);
    for (size_t i = 0; i < NS; ++i) {
        b_med_roi.ptr<float>(sy[i])[sx[i]] = b_med_s[i];
        const float d = b_med_s[i] - f_med_s[i];
        if (d > 0.0f) {
            dark_delta.ptr<float>(sy[i])[sx[i]] = d;
        } else if (d < 0.0f) {
            bright_delta.ptr<float>(sy[i])[sx[i]] = -d;
        }
    }

    cv::Mat smooth_dark, smooth_bright;
    cv::GaussianBlur(dark_delta, smooth_dark, cv::Size(5, 5), 1.2);
    cv::GaussianBlur(bright_delta, smooth_bright, cv::Size(5, 5), 1.2);

    const bool allow_low_bright = std::any_of(
        levels.begin(), levels.end(), [](const LevelStats& lv) { return lv.frame_count >= 12; });

    cv::Mat candidate_roi(rh, rw, CV_8UC1, cv::Scalar(0));
    for (int r = 0; r < rh; ++r) {
        const uint8_t* sr = search.ptr<uint8_t>(r);
        const uint8_t* sed = seed_roi.ptr<uint8_t>(r);
        const float* bm = b_med_roi.ptr<float>(r);
        const float* dd = dark_delta.ptr<float>(r);
        const float* bd = bright_delta.ptr<float>(r);
        const float* smd = smooth_dark.ptr<float>(r);
        const float* smb = smooth_bright.ptr<float>(r);
        uint8_t* cr = candidate_roi.ptr<uint8_t>(r);
        for (int c = 0; c < rw; ++c) {
            const float halo_smooth_thr = allow_low_bright ? std::clamp(0.05f * bm[c], 1.1f, 2.5f) : 2.5f;
            const float halo_px_thr = allow_low_bright ? std::clamp(0.04f * bm[c], 0.9f, 2.05f) : 2.05f;
            const bool dark_halo = sr[c] && (bm[c] > static_cast<float>(black + 3)) &&
                                   (smd[c] >= halo_smooth_thr) && (dd[c] > halo_px_thr);
            const bool bright_halo = sr[c] && (bm[c] < static_cast<float>(white - 3)) &&
                                     (smb[c] >= halo_smooth_thr) && (bd[c] > halo_px_thr);
            if (dark_halo || bright_halo || sed[c]) cr[c] = 1;
        }
    }

    cv::Mat comp_labels;
    const int n_comp = cv::connectedComponents(candidate_roi, comp_labels, 8, CV_32S);
    if (n_comp <= 1) return std::nullopt;

    std::vector<uint8_t> keep_comp(static_cast<size_t>(n_comp), 0);
    bool any_keep = false;
    for (int r = 0; r < rh; ++r) {
        const uint8_t* sed = seed_roi.ptr<uint8_t>(r);
        const int32_t* cl = comp_labels.ptr<int32_t>(r);
        for (int c = 0; c < rw; ++c) {
            if (sed[c] && cl[c] != 0) {
                keep_comp[static_cast<size_t>(cl[c])] = 1;
                any_keep = true;
            }
        }
    }
    if (!any_keep) return std::nullopt;

    cv::Mat expanded_mask(rh, rw, CV_8UC1, cv::Scalar(0));
    std::vector<int> ex_loc, ey_loc;
    for (int r = 0; r < rh; ++r) {
        const int32_t* cl = comp_labels.ptr<int32_t>(r);
        uint8_t* em = expanded_mask.ptr<uint8_t>(r);
        for (int c = 0; c < rw; ++c) {
            if (keep_comp[static_cast<size_t>(cl[c])]) {
                em[c] = 1;
                ex_loc.push_back(c);
                ey_loc.push_back(r);
            }
        }
    }
    if (ex_loc.empty()) return std::nullopt;

    const cv::Mat dist_map = compute_distance_transform_l2_3x3(expanded_mask);
    auto b_exp = ring_background(levels, roi, outer_ring, ex_loc, ey_loc);
    if (b_exp.empty()) return std::nullopt;

    HaloExpanded out;
    const size_t NE = ex_loc.size();
    out.ex.resize(NE);
    out.ey.resize(NE);
    out.dist_exp.resize(NE);
    out.f_exp.assign(L, std::vector<float>(NE));
    for (size_t i = 0; i < NE; ++i) {
        out.ex[i] = ex_loc[i] + x0;
        out.ey[i] = ey_loc[i] + y0;
        out.dist_exp[i] = dist_map.ptr<float>(ey_loc[i])[ex_loc[i]];
        for (size_t l = 0; l < L; ++l) {
            out.f_exp[l][i] = levels[l].f32.ptr<float>(out.ey[i])[out.ex[i]];
        }
    }
    out.b_exp = std::move(b_exp);

    cv::Mat exclude_roi(rh, rw, CV_8UC1, cv::Scalar(0));
    for (int r = 0; r < rh; ++r) {
        const uint8_t* ol = other_labels.ptr<uint8_t>(r);
        const uint8_t* er = edge_roi.ptr<uint8_t>(r);
        const uint8_t* cr = claimed_roi.ptr<uint8_t>(r);
        const uint8_t* em = expanded_mask.ptr<uint8_t>(r);
        uint8_t* exr = exclude_roi.ptr<uint8_t>(r);
        for (int c = 0; c < rw; ++c) {
            if (ol[c] || ((er[c] || cr[c]) && em[c] == 0)) exr[c] = 1;
        }
    }

    if (need_per_level_harmonic) {
        out.b_harm_levels.resize(L);
        for (size_t l = 0; l < L; ++l) {
            cv::Mat b_harm_l = harmonic_background(levels[l].f32(roi), expanded_mask, exclude_roi);
            out.b_harm_levels[l].resize(NE);
            for (size_t i = 0; i < NE; ++i) {
                out.b_harm_levels[l][i] = b_harm_l.ptr<float>(ey_loc[i])[ex_loc[i]];
            }
        }
    } else {
        // Median across levels over the full ROI
        cv::Mat full_f_med_roi(rh, rw, CV_32FC1);
        std::vector<double> lv_buf(L);
        for (int r = 0; r < rh; ++r) {
            float* dst = full_f_med_roi.ptr<float>(r);
            for (int c = 0; c < rw; ++c) {
                for (size_t l = 0; l < L; ++l) {
                    lv_buf[l] = static_cast<double>(levels[l].f32.ptr<float>(y0 + r)[x0 + c]);
                }
                dst[c] = static_cast<float>(median_copy(lv_buf));
            }
        }
        cv::Mat b_harm_roi = harmonic_background(full_f_med_roi, expanded_mask, exclude_roi);
        out.b_harm_exp.resize(NE);
        out.f_ref_exp.resize(NE);
        for (size_t i = 0; i < NE; ++i) {
            out.b_harm_exp[i] = b_harm_roi.ptr<float>(ey_loc[i])[ex_loc[i]];
            out.f_ref_exp[i] = full_f_med_roi.ptr<float>(ey_loc[i])[ex_loc[i]];
        }
    }

    out.roi = roi;
    out.expanded_mask = std::move(expanded_mask);
    return out;
}

bool has_safe_local_donor(int px,
                          int py,
                          int w,
                          int h,
                          const cv::Mat& mask_roi_mat,
                          const cv::Rect& mask_roi,
                          const cv::Mat& claimed,
                          const cv::Mat& edge) {
    constexpr int kDirs[8][2] = {
        {1, 0}, {-1, 0}, {0, 1}, {0, -1},
        {1, 1}, {1, -1}, {-1, 1}, {-1, -1},
    };
    for (const auto& d : kDirs) {
        for (int step = 1; step <= 16; ++step) {
            const int xx = px + step * d[0];
            const int yy = py + step * d[1];
            if (xx < 0 || xx >= w || yy < 0 || yy >= h) {
                break;
            }
            const bool in_mask =
                (xx >= mask_roi.x && xx < mask_roi.x + mask_roi.width &&
                 yy >= mask_roi.y && yy < mask_roi.y + mask_roi.height &&
                 mask_roi_mat.ptr<uint8_t>(yy - mask_roi.y)[xx - mask_roi.x] != 0);
            if (!in_mask && claimed.ptr<uint8_t>(yy)[xx] == 0 && edge.ptr<uint8_t>(yy)[xx] == 0) {
                return true;
            }
        }
    }
    return false;
}

bool is_uncompensable_pixel(const std::vector<std::vector<float>>& f_mat,
                            const std::vector<std::vector<float>>& b_mat,
                            size_t idx,
                            float fb_gain,
                            float fb_bias,
                            int black,
                            int white) {
    const float lo_lim = static_cast<float>(black + 3);
    const float hi_lim = static_cast<float>(white - 3);
    const float blk_f = static_cast<float>(black);
    const float wht_f = static_cast<float>(white);
    for (size_t l = 0; l < f_mat.size(); ++l) {
        const float bv = b_mat[l][idx];
        if (bv <= lo_lim || bv >= hi_lim) {
            continue;
        }
        const float fv = f_mat[l][idx];
        if (fv <= lo_lim || fv >= hi_lim) {
            return true;
        }
        const float pred = std::clamp(fv * fb_gain + fb_bias, blk_f, wht_f);
        if (std::abs(bv - pred) > 8.0f) {
            return true;
        }
    }
    return false;
}

std::pair<float, float> raw_clamped_affine(float fm, float bm) {
    const bool lit = (bm >= 4.0f) && (fm >= 4.0f);
    const float raw_gain = lit ? std::clamp(bm / std::max(fm, 1.0f),
                                            static_cast<float>(kMinAffineGain),
                                            static_cast<float>(kMaxAffineGain))
                               : 1.0f;
    const float raw_bias = std::clamp(bm - raw_gain * fm, -64.0f, 64.0f);
    return {raw_gain, raw_bias};
}

struct ChunkData {
    std::vector<int32_t> x;
    std::vector<int32_t> y;
    std::vector<float> gain;
    std::vector<float> bias;
    std::vector<int32_t> region;
    std::vector<uint8_t> interpolate;
};

struct RegionsResult {
    std::vector<Candidate> candidates;
    ChunkData arrays;
};

RegionsResult analyze_regions(const std::vector<LevelStats>& levels,
                              const std::string& domain,
                              const std::string& review_reason,
                              const CancelCallback& cancel,
                              bool include_points,
                              bool spatial_only,
                              bool two_level) {
    auto [edge, core, uncertain, wide_support] = compute_verified_masks(levels, cancel);
    const int h = edge.rows;
    const int w = edge.cols;

    cv::Mat labels, stats, centroids;
    cv::connectedComponentsWithStats(edge, labels, stats, centroids, 8, CV_32S);

    std::set<int> active;
    for (int y = 0; y < h; ++y) {
        const uint8_t* cr = core.ptr<uint8_t>(y);
        const int32_t* lr = labels.ptr<int32_t>(y);
        for (int x = 0; x < w; ++x) {
            if (cr[x] != 0 && lr[x] != 0) active.insert(lr[x]);
        }
    }
    if (active.size() > 4096) {
        throw std::invalid_argument("异常区域过多，不是可用的均匀平场，请重拍。");
    }

    RegionsResult out;
    cv::Mat claimed = cv::Mat::zeros(h, w, CV_8UC1);
    const auto [black, white] = domain_limits(domain);
    const size_t L = levels.size();

    auto append_pixels = [&](const std::vector<int32_t>& px,
                             const std::vector<int32_t>& py,
                             const std::vector<float>& pg,
                             const std::vector<float>& pb,
                             int32_t owner_id,
                             const std::vector<uint8_t>& pfill) {
        for (size_t i = 0; i < px.size(); ++i) {
            out.arrays.x.push_back(px[i]);
            out.arrays.y.push_back(py[i]);
            out.arrays.gain.push_back(pg[i]);
            out.arrays.bias.push_back(pb[i]);
            out.arrays.region.push_back(owner_id);
            out.arrays.interpolate.push_back(pfill[i]);
            claimed.ptr<uint8_t>(py[i])[px[i]] = 1;
        }
    };

    for (int label : active) {
        check_cancel(cancel);
        const int left = stats.at<int>(label, cv::CC_STAT_LEFT);
        const int top = stats.at<int>(label, cv::CC_STAT_TOP);
        const int width = stats.at<int>(label, cv::CC_STAT_WIDTH);
        const int height = stats.at<int>(label, cv::CC_STAT_HEIGHT);
        const int area = stats.at<int>(label, cv::CC_STAT_AREA);

        const int margin = std::min(32, std::max(6, std::min(width, height) / 8));
        const int x0 = std::max(0, left - margin);
        const int y0 = std::max(0, top - margin);
        const int x1 = std::min(w, left + width + margin);
        const int y1 = std::min(h, top + height + margin);
        const cv::Rect bounds(x0, y0, x1 - x0, y1 - y0);

        cv::Mat mask = (labels(bounds) == label);
        mask.setTo(1, mask);

        std::vector<int> xs, ys;
        std::vector<int32_t> x, y;
        xs.reserve(static_cast<size_t>(area));
        ys.reserve(static_cast<size_t>(area));
        x.reserve(static_cast<size_t>(area));
        y.reserve(static_cast<size_t>(area));
        for (int r = 0; r < mask.rows; ++r) {
            const uint8_t* mr = mask.ptr<uint8_t>(r);
            for (int c = 0; c < mask.cols; ++c) {
                if (mr[c]) {
                    xs.push_back(c);
                    ys.push_back(r);
                    x.push_back(c + x0);
                    y.push_back(r + y0);
                }
            }
        }
        const size_t NP = x.size();
        std::vector<std::vector<float>> f(L, std::vector<float>(NP));
        for (size_t l = 0; l < L; ++l) {
            for (size_t i = 0; i < NP; ++i) {
                f[l][i] = levels[l].f32.ptr<float>(y[i])[x[i]];
            }
        }

        std::string reason;
        bool any_uncertain = false;
        for (size_t i = 0; i < NP; ++i) {
            if (uncertain.ptr<uint8_t>(y[i])[x[i]] != 0) {
                any_uncertain = true;
                break;
            }
        }
        if (left < 2 || top < 2 || left + width > w - 2 || top + height > h - 2) {
            reason = "邻近边界，缺少完整背景环。";
        } else if (is_oversized(area, static_cast<size_t>(w) * static_cast<size_t>(h), mask, wide_support(bounds))) {
            reason = "异常区域过大，需人工复核均匀照明。";
        } else if (any_uncertain) {
            reason = "斑外背景不可靠，请复核。";
        }

        std::vector<std::vector<float>> b;
        if (reason.empty()) {
            cv::Mat d_outer, d_inner;
            cv::dilate(mask, d_outer, cv::Mat::ones(2 * margin - 1, 2 * margin - 1, CV_8UC1));
            cv::dilate(mask, d_inner, cv::Mat::ones(2 * (margin / 4) + 1, 2 * (margin / 4) + 1, CV_8UC1));
            cv::Mat edge_b = edge(bounds);
            cv::Mat ring(bounds.height, bounds.width, CV_8UC1, cv::Scalar(0));
            for (int r = 0; r < bounds.height; ++r) {
                const uint8_t* o = d_outer.ptr<uint8_t>(r);
                const uint8_t* in = d_inner.ptr<uint8_t>(r);
                const uint8_t* er = edge_b.ptr<uint8_t>(r);
                uint8_t* rr = ring.ptr<uint8_t>(r);
                for (int c = 0; c < bounds.width; ++c) {
                    if (o[c] && !in[c] && !er[c]) rr[c] = 1;
                }
            }
            b = ring_background(levels, bounds, ring, xs, ys);
        }
        if (b.empty()) {
            if (reason.empty()) reason = "背景环不可靠。";
            b.assign(L, std::vector<float>(NP));
            for (size_t l = 0; l < L; ++l) {
                std::fill(b[l].begin(), b[l].end(), static_cast<float>(levels[l].brightness));
            }
        }

        const cv::Mat dist_map = compute_distance_transform_l2_3x3(mask);
        std::vector<float> distance(NP);
        for (size_t i = 0; i < NP; ++i) {
            distance[i] = dist_map.ptr<float>(ys[i])[xs[i]];
        }

        size_t j = 0;
        if (area > 4) {
            float best = -1.0f;
            for (size_t i = 0; i < NP; ++i) {
                if (distance[i] > best) {
                    best = distance[i];
                    j = i;
                }
            }
        } else {
            float best = -1.0f;
            for (size_t i = 0; i < NP; ++i) {
                float m = 0.0f;
                for (size_t l = 0; l < L; ++l) {
                    m = std::max(m, std::abs(b[l][i] - f[l][i]));
                }
                if (m > best) {
                    best = m;
                    j = i;
                }
            }
        }

        std::string kind = "review";
        double confidence = 0.0;
        if (reason.empty()) reason = review_reason;

        auto compute_keep_temporal = [&]() {
            std::vector<uint8_t> keep(NP, 0);
            for (size_t l = 0; l < L; ++l) {
                const bool allow_low_bright = (levels[l].frame_count >= 12);
                const float inv_sqrt_trim = 1.0f / std::sqrt(static_cast<float>(std::max(1, levels[l].trimmed_count)));
                for (size_t i = 0; i < NP; ++i) {
                    const float bg = b[l][i];
                    const float mad = static_cast<float>(levels[l].mad.ptr<uint8_t>(y[i])[x[i]]);
                    const float thresh = std::max(6.0f, 4.5f * mad);
                    const float lo = static_cast<float>(levels[l].low.ptr<uint8_t>(y[i])[x[i]]);
                    const float hi = static_cast<float>(levels[l].high.ptr<uint8_t>(y[i])[x[i]]);
                    const bool bright_keep = (bg < static_cast<float>(white - 3)) && ((lo - bg) >= thresh);
                    const bool dark_keep = (bg > static_cast<float>(black + 3)) && ((bg - hi) >= thresh);
                    if (bright_keep || dark_keep) {
                        keep[i] = 1;
                    } else if (allow_low_bright && bg < 60.0f) {
                        const float fv = f[l][i];
                        const float t_sigma = levels[l].sigma.ptr<float>(y[i])[x[i]];
                        const float se = t_sigma * inv_sqrt_trim;
                        const float keep_abs = std::clamp(0.10f * bg, 2.5f, 6.0f);
                        const float ev_f = std::abs(fv - bg);
                        const float ev_iqr = std::max(lo - bg, bg - hi);
                        const bool in_bounds = (fv > bg)
                            ? (bg < static_cast<float>(white - 3))
                            : (bg > static_cast<float>(black + 3));
                        if (in_bounds &&
                            ev_f >= std::max({keep_abs, 4.5f * mad, 2.0f * t_sigma, 8.0f * se}) &&
                            ev_iqr >= std::max(1.5f, 0.4f * keep_abs)) {
                            keep[i] = 1;
                        }
                    }
                }
            }
            return keep;
        };

        if (reason.empty()) {
            double snr = 0.0;
            for (size_t l = 0; l < L; ++l) {
                const double noise = static_cast<double>(levels[l].mad.ptr<uint8_t>(y[j])[x[j]]);
                const double r = std::abs(static_cast<double>(f[l][j] - b[l][j]));
                snr = std::max(snr, r / std::max(2.0, 1.4826 * noise));
            }
            confidence = std::clamp(1.0 - 1.0 / std::max(1.0, snr), 0.0, 0.99);

            auto pick_j_from_keep = [&](const std::vector<uint8_t>& keep) {
                float best = -2.0f;
                size_t best_i = 0;
                for (size_t i = 0; i < NP; ++i) {
                    const float v = keep[i] ? distance[i] : -1.0f;
                    if (v > best) {
                        best = v;
                        best_i = i;
                    }
                }
                return best_i;
            };

            auto fit_pure_gain_and_assign = [&](const std::vector<std::vector<float>>& f_mat,
                                                const std::vector<std::vector<float>>& b_mat,
                                                size_t col,
                                                int px,
                                                int py,
                                                const cv::Mat& reg_mask,
                                                const cv::Rect& reg_roi,
                                                float wt,
                                                float& out_g,
                                                float& out_b,
                                                uint8_t& out_fill,
                                                bool& any_interp) {
                const float lo_lim = static_cast<float>(black + 3);
                const float hi_lim = static_cast<float>(white - 3);
                bool clipped_px = false;
                double num = 0.0;
                double den = 0.0;
                double b_sum = 0.0;
                double f_sum = 0.0;
                int valid_l = 0;
                double b_all_sum = 0.0;
                double f_all_sum = 0.0;
                int valid_bg_l = 0;
                for (size_t l = 0; l < L; ++l) {
                    const float bv = b_mat[l][col];
                    const float fv = f_mat[l][col];
                    if (bv <= lo_lim || bv >= hi_lim) {
                        continue;
                    }
                    b_all_sum += static_cast<double>(bv);
                    f_all_sum += static_cast<double>(fv);
                    ++valid_bg_l;
                    if (fv <= lo_lim || fv >= hi_lim || fv < 4.0f) {
                        clipped_px = true;
                        continue;
                    }
                    num += static_cast<double>(fv) * static_cast<double>(bv);
                    den += static_cast<double>(fv) * static_cast<double>(fv);
                    b_sum += static_cast<double>(bv);
                    f_sum += static_cast<double>(fv);
                    ++valid_l;
                }
                const float g_hat = (den > 0.0) ? static_cast<float>(num / den) : 1.0f;
                const float g_clamped = std::clamp(g_hat,
                                                   static_cast<float>(kMinAffineGain),
                                                   static_cast<float>(kMaxAffineGain));
                const float b_ref = (valid_l > 0)
                    ? static_cast<float>(b_sum / valid_l)
                    : ((valid_bg_l > 0) ? static_cast<float>(b_all_sum / valid_bg_l) : 0.0f);
                const float f_ref = (valid_l > 0)
                    ? static_cast<float>(f_sum / valid_l)
                    : ((valid_bg_l > 0) ? static_cast<float>(f_all_sum / valid_bg_l) : 0.0f);

                float pure_err = 0.0f;
                float pure_rel = 0.0f;
                for (size_t l = 0; l < L; ++l) {
                    const float bv = b_mat[l][col];
                    const float fv = f_mat[l][col];
                    if (bv <= lo_lim || bv >= hi_lim || fv <= lo_lim || fv >= hi_lim || fv < 4.0f) {
                        continue;
                    }
                    const float err = std::abs(bv - g_clamped * fv);
                    pure_err = std::max(pure_err, err);
                    pure_rel = std::max(pure_rel, err / std::max(bv, 10.0f));
                }
                const bool out_of_gain_range =
                    (g_hat < static_cast<float>(kMinAffineGain) - 0.02f) ||
                    (g_hat > static_cast<float>(kMaxAffineGain) + 0.02f);
                const bool needs_interp =
                    clipped_px || (den <= 0.0) ||
                    (out_of_gain_range && (pure_err > 2.5f || pure_rel > 0.08f)) ||
                    (pure_err > std::max(3.5f, 0.12f * b_ref));

                if (needs_interp &&
                    has_safe_local_donor(px, py, w, h, reg_mask, reg_roi, claimed, edge)) {
                    out_g = 1.0f;
                    out_b = 0.0f;
                    out_fill = 1;
                    any_interp = true;
                } else if (needs_interp) {
                    const float raw_b = std::clamp(b_ref - g_clamped * f_ref,
                                                   static_cast<float>(-kMaxAffineBias),
                                                   static_cast<float>(kMaxAffineBias));
                    out_g = 1.0f + (g_clamped - 1.0f) * wt;
                    out_b = raw_b * wt;
                    out_fill = 0;
                } else {
                    out_g = 1.0f + (g_clamped - 1.0f) * wt;
                    out_b = 0.0f;
                    out_fill = 0;
                }
            };

            if (spatial_only) {
                auto keep = compute_keep_temporal();
                if (std::any_of(keep.begin(), keep.end(), [](uint8_t v) { return v != 0; })) {
                    j = pick_j_from_keep(keep);
                    if (area <= 4 && std::max(width, height) <= 3) {
                        std::vector<int32_t> ax, ay;
                        for (size_t i = 0; i < NP; ++i) {
                            if (keep[i] && claimed.ptr<uint8_t>(y[i])[x[i]] == 0) {
                                ax.push_back(x[i]);
                                ay.push_back(y[i]);
                            }
                        }
                        if (!ax.empty()) {
                            if (area == 1) {
                                size_t best_l = 0;
                                float best_r = -1.0f;
                                for (size_t l = 0; l < L; ++l) {
                                    const float ar = std::abs(f[l][j] - b[l][j]);
                                    if (ar > best_r) { best_r = ar; best_l = l; }
                                }
                                kind = (f[best_l][j] - b[best_l][j]) > 0.0f ? "bright" : "dark";
                            } else {
                                kind = "soft";
                            }
                            const size_t n = ax.size();
                            append_pixels(ax, ay, std::vector<float>(n, 1.0f), std::vector<float>(n, 0.0f),
                                          y[j] * w + x[j], std::vector<uint8_t>(n, 1));
                            reason = "多帧持续偏离局部背景；仅对孤立坏点使用邻域插值，不拟合跨亮度系数。";
                        } else {
                            reason = "像素已由邻近区域覆盖。";
                        }
                    } else {
                        kind = "soft";
                        std::vector<int> sx, sy;
                        for (size_t i = 0; i < NP; ++i) {
                            if (keep[i]) { sx.push_back(x[i]); sy.push_back(y[i]); }
                        }
                        auto expanded = expand_region_halo(
                            levels, labels, label, edge, claimed, left, top, width, height,
                            black, white, sx, sy, /*need_per_level_harmonic=*/true);
                        bool any_interp = false;

                        if (expanded.has_value()) {
                            const size_t NE = expanded->ex.size();
                            std::vector<float> g(NE), d(NE);
                            std::vector<uint8_t> fill(NE);
                            for (size_t i = 0; i < NE; ++i) {
                                fit_pure_gain_and_assign(
                                    expanded->f_exp, expanded->b_harm_levels, i,
                                    expanded->ex[i], expanded->ey[i],
                                    expanded->expanded_mask, expanded->roi,
                                    /*wt=*/1.0f, g[i], d[i], fill[i], any_interp);
                            }
                            append_pixels(expanded->ex, expanded->ey, g, d, y[j] * w + x[j], fill);
                        } else {
                            std::vector<size_t> avail_idx;
                            std::vector<int32_t> ax, ay;
                            std::vector<float> adist;
                            for (size_t i = 0; i < NP; ++i) {
                                if (keep[i] && claimed.ptr<uint8_t>(y[i])[x[i]] == 0) {
                                    avail_idx.push_back(i);
                                    ax.push_back(x[i]);
                                    ay.push_back(y[i]);
                                    adist.push_back(distance[i]);
                                }
                            }
                            if (!avail_idx.empty()) {
                                const size_t NA = avail_idx.size();
                                std::vector<std::vector<float>> fa(L, std::vector<float>(NA));
                                std::vector<std::vector<float>> ba(L, std::vector<float>(NA));
                                for (size_t l = 0; l < L; ++l) {
                                    for (size_t k = 0; k < NA; ++k) {
                                        fa[l][k] = f[l][avail_idx[k]];
                                        ba[l][k] = b[l][avail_idx[k]];
                                    }
                                }
                                std::vector<float> g(NA), d(NA);
                                std::vector<uint8_t> fill(NA);
                                for (size_t k = 0; k < NA; ++k) {
                                    const float wt = std::min(1.0f, (adist[k] + 0.5f) / 2.0f);
                                    fit_pure_gain_and_assign(
                                        fa, ba, k, ax[k], ay[k], mask, bounds,
                                        wt, g[k], d[k], fill[k], any_interp);
                                }
                                append_pixels(ax, ay, g, d, y[j] * w + x[j], fill);
                            }
                        }
                        reason = any_interp
                            ? "单档/低亮度纯增益平场补偿：越界或截断核心已切换板端邻域插值。"
                            : "单档/有限亮度局部平场补偿（过原点纯增益校正与双极性晕环外扩，支持直接上板）。";
                    }
                } else {
                    reason = "局部背景偏差未超过帧间噪声阈值。";
                }
            } else if (two_level && (area > 4 || std::max(width, height) > 3)) {
                auto fit = fit_affine(f, b, black, white);
                auto keep = compute_keep_temporal();
                for (size_t i = 0; i < NP; ++i) {
                    if (fit.linear_ok[i]) keep[i] = 1;
                }
                if (std::any_of(keep.begin(), keep.end(), [](uint8_t v) { return v != 0; })) {
                    j = pick_j_from_keep(keep);
                    kind = "soft";
                    std::vector<int> sx, sy;
                    for (size_t i = 0; i < NP; ++i) {
                        if (keep[i]) { sx.push_back(x[i]); sy.push_back(y[i]); }
                    }
                    auto expanded = expand_region_halo(
                        levels, labels, label, edge, claimed, left, top, width, height,
                        black, white, sx, sy, /*need_per_level_harmonic=*/true);
                    bool ok_any = false;
                    bool any_interp = false;
                    if (expanded.has_value()) {
                        auto fit_e = fit_affine(expanded->f_exp, expanded->b_exp, black, white);
                        const size_t NE = expanded->ex.size();
                        std::vector<float> g(NE), d(NE);
                        std::vector<uint8_t> fill(NE);
                        for (size_t i = 0; i < NE; ++i) {
                            if (fit_e.ok[i]) {
                                ok_any = true;
                                const float wt = std::min(1.0f, (expanded->dist_exp[i] + 0.5f) / 2.0f);
                                g[i] = 1.0f + (fit_e.gain[i] - 1.0f) * wt;
                                d[i] = fit_e.bias[i] * wt;
                                fill[i] = 0;
                            } else if (fit_e.linear_ok[i]) {
                                ok_any = true;
                                const float wt = std::min(1.0f, (expanded->dist_exp[i] + 0.5f) / 2.0f);
                                const float fg = 1.0f + (fit_e.gain[i] - 1.0f) * wt;
                                const float fd = fit_e.bias[i] * wt;
                                if (has_safe_local_donor(expanded->ex[i], expanded->ey[i], w, h,
                                                         expanded->expanded_mask, expanded->roi,
                                                         claimed, edge)) {
                                    g[i] = 1.0f;
                                    d[i] = 0.0f;
                                    fill[i] = 1;
                                    any_interp = true;
                                } else {
                                    g[i] = fg;
                                    d[i] = fd;
                                    fill[i] = 0;
                                }
                            } else {
                                fit_pure_gain_and_assign(
                                    expanded->f_exp, expanded->b_harm_levels, i,
                                    expanded->ex[i], expanded->ey[i],
                                    expanded->expanded_mask, expanded->roi,
                                    /*wt=*/1.0f, g[i], d[i], fill[i], any_interp);
                            }
                        }
                        append_pixels(expanded->ex, expanded->ey, g, d, y[j] * w + x[j], fill);
                    } else {
                        ok_any = std::any_of(fit.linear_ok.begin(), fit.linear_ok.end(), [](uint8_t v) { return v != 0; });
                        std::vector<size_t> avail_idx;
                        std::vector<int32_t> ax, ay;
                        std::vector<float> adist;
                        for (size_t i = 0; i < NP; ++i) {
                            if (keep[i] && claimed.ptr<uint8_t>(y[i])[x[i]] == 0) {
                                avail_idx.push_back(i);
                                ax.push_back(x[i]);
                                ay.push_back(y[i]);
                                adist.push_back(distance[i]);
                            }
                        }
                        if (!avail_idx.empty()) {
                            std::vector<std::vector<float>> fa(L, std::vector<float>(avail_idx.size()));
                            std::vector<std::vector<float>> ba(L, std::vector<float>(avail_idx.size()));
                            for (size_t l = 0; l < L; ++l) {
                                for (size_t k = 0; k < avail_idx.size(); ++k) {
                                    fa[l][k] = f[l][avail_idx[k]];
                                    ba[l][k] = b[l][avail_idx[k]];
                                }
                            }
                            std::vector<float> g(avail_idx.size()), d(avail_idx.size());
                            std::vector<uint8_t> fill(avail_idx.size());
                            for (size_t k = 0; k < avail_idx.size(); ++k) {
                                const size_t i = avail_idx[k];
                                const float wt = std::min(1.0f, (adist[k] + 0.5f) / 2.0f);
                                if (fit.ok[i]) {
                                    g[k] = 1.0f + (fit.gain[i] - 1.0f) * wt;
                                    d[k] = fit.bias[i] * wt;
                                    fill[k] = 0;
                                } else if (fit.linear_ok[i]) {
                                    const float fg = 1.0f + (fit.gain[i] - 1.0f) * wt;
                                    const float fd = fit.bias[i] * wt;
                                    if (has_safe_local_donor(x[i], y[i], w, h, mask, bounds,
                                                             claimed, edge)) {
                                        g[k] = 1.0f;
                                        d[k] = 0.0f;
                                        fill[k] = 1;
                                        any_interp = true;
                                    } else {
                                        g[k] = fg;
                                        d[k] = fd;
                                        fill[k] = 0;
                                    }
                                } else {
                                    fit_pure_gain_and_assign(
                                        fa, ba, k, ax[k], ay[k], mask, bounds,
                                        wt, g[k], d[k], fill[k], any_interp);
                                }
                            }
                            append_pixels(ax, ay, g, d, y[j] * w + x[j], fill);
                        }
                    }
                    reason = ok_any
                        ? "双档联合平场校正：已拟合跨亮度线性响应，未通过像素回退纯增益补偿或邻域插值。"
                        : (any_interp
                            ? "双档局部平场补偿：越界或截断核心已切换板端邻域插值。"
                            : "双档局部平场补偿（过原点纯增益校正与双极性晕环外扩，支持直接上板）。");
                } else {
                    reason = "局部背景偏差未超过帧间噪声阈值。";
                }
            } else if (area <= 4 && std::max(width, height) <= 3 && two_level) {
                auto keep = compute_keep_temporal();
                if (std::any_of(keep.begin(), keep.end(), [](uint8_t v) { return v != 0; })) {
                    j = pick_j_from_keep(keep);
                    std::vector<int32_t> ax, ay;
                    for (size_t i = 0; i < NP; ++i) {
                        if (keep[i] && claimed.ptr<uint8_t>(y[i])[x[i]] == 0) {
                            ax.push_back(x[i]);
                            ay.push_back(y[i]);
                        }
                    }
                    if (!ax.empty()) {
                        if (area == 1) {
                            size_t best_l = 0;
                            float best_r = -1.0f;
                            for (size_t l = 0; l < L; ++l) {
                                const float ar = std::abs(f[l][j] - b[l][j]);
                                if (ar > best_r) { best_r = ar; best_l = l; }
                            }
                            kind = (f[best_l][j] - b[best_l][j]) > 0.0f ? "bright" : "dark";
                        } else {
                            kind = "soft";
                        }
                        const size_t n = ax.size();
                        append_pixels(ax, ay, std::vector<float>(n, 1.0f), std::vector<float>(n, 0.0f),
                                      y[j] * w + x[j], std::vector<uint8_t>(n, 1));
                        reason = "双档持续偏离局部背景；孤立坏点使用邻域插值。";
                    } else {
                        reason = "像素已由邻近区域覆盖。";
                    }
                } else {
                    reason = "局部背景偏差未超过帧间噪声阈值。";
                }
            } else if (area <= 4 && std::max(width, height) <= 3) {
                std::string hard;
                for (size_t mid = 1; mid + 1 < L; ++mid) {
                    const std::array<size_t, 3> ix = {0, mid, L - 1};
                    const std::array<float, 3> c3 = {f[ix[0]][j], f[ix[1]][j], f[ix[2]][j]};
                    const std::array<float, 3> b3 = {b[ix[0]][j], b[ix[1]][j], b[ix[2]][j]};
                    const std::array<const LevelStats*, 3> lv3 = {&levels[ix[0]], &levels[ix[1]], &levels[ix[2]]};
                    hard = hard_kind_for_triple(c3, b3, lv3, x[j], y[j], black, white, area == 1);
                    if (!hard.empty()) break;
                }
                if (!hard.empty()) {
                    kind = hard;
                    if (include_points && claimed.ptr<uint8_t>(y[j])[x[j]] == 0) {
                        append_pixels({x[j]}, {y[j]}, {1.0f}, {0.0f}, y[j] * w + x[j], {1});
                    }
                    reason = "多帧持续偏离局部背景，孤立中心跨档响应异常。";
                } else {
                    reason = "微小异常但未确认响应失常，不作为硬坏点。";
                }
            } else {
                auto fit = fit_affine(f, b, black, white);
                size_t ok_cnt = 0;
                for (uint8_t v : fit.linear_ok) ok_cnt += v;

                const float lo_lim = static_cast<float>(black + 3);
                const float hi_lim = static_cast<float>(white - 3);
                bool reliable_core = false;
                for (size_t l = 0; l < L; ++l) {
                    const float sup = std::max(
                        static_cast<float>(levels[l].low.ptr<uint8_t>(y[j])[x[j]]) - b[l][j],
                        b[l][j] - static_cast<float>(levels[l].high.ptr<uint8_t>(y[j])[x[j]]));
                    const bool uncl = (f[l][j] > lo_lim && f[l][j] < hi_lim && b[l][j] > lo_lim && b[l][j] < hi_lim);
                    const float noise_l = static_cast<float>(levels[l].mad.ptr<uint8_t>(y[j])[x[j]]);
                    if (uncl && sup >= 3.0f && sup >= std::max(12.0f, 5.0f * noise_l)) {
                        reliable_core = true;
                        break;
                    }
                }
                size_t any_usable_cnt = 0;
                for (size_t i = 0; i < NP; ++i) {
                    for (size_t l = 0; l < L; ++l) {
                        const float sup = std::max(
                            static_cast<float>(levels[l].low.ptr<uint8_t>(y[i])[x[i]]) - b[l][i],
                            b[l][i] - static_cast<float>(levels[l].high.ptr<uint8_t>(y[i])[x[i]]));
                        const bool uncl = (f[l][i] > lo_lim && f[l][i] < hi_lim && b[l][i] > lo_lim && b[l][i] < hi_lim);
                        if (uncl && sup >= 3.0f) {
                            ++any_usable_cnt;
                            break;
                        }
                    }
                }
                const bool compact = (std::max(width, height) <= 32 && area <= 800);
                const bool can_fill = compact && reliable_core &&
                                      (static_cast<double>(any_usable_cnt) / static_cast<double>(NP) >= 0.8);
                const bool affine_accepted =
                    (static_cast<double>(ok_cnt) / static_cast<double>(NP) >= 0.85) &&
                    (fit.linear_ok[j] || reliable_core);
                if (affine_accepted || can_fill) {
                    std::vector<int> sx, sy;
                    sx.reserve(NP);
                    sy.reserve(NP);
                    for (size_t i = 0; i < NP; ++i) {
                        sx.push_back(x[i]);
                        sy.push_back(y[i]);
                    }
                    auto expanded = expand_region_halo(
                        levels, labels, label, edge, claimed, left, top, width, height,
                        black, white, sx, sy, /*need_per_level_harmonic=*/false);
                    bool any_fill = false;
                    bool any_added = false;
                    if (expanded.has_value()) {
                        auto fit_e = fit_affine(expanded->f_exp, expanded->b_exp, black, white);
                        auto fb = single_level_affine_1d(
                            expanded->f_ref_exp, expanded->b_harm_exp, expanded->dist_exp,
                            width, height, static_cast<int>(expanded->ex.size()), /*use_feather=*/false);
                        const size_t NE = expanded->ex.size();
                        std::vector<float> g(NE), d(NE);
                        std::vector<uint8_t> fill(NE);
                        for (size_t i = 0; i < NE; ++i) {
                            const float wt = std::min(1.0f, (expanded->dist_exp[i] + 0.5f) / 2.0f);
                            if (fit_e.ok[i]) {
                                g[i] = 1.0f + (fit_e.gain[i] - 1.0f) * wt;
                                d[i] = fit_e.bias[i] * wt;
                                fill[i] = 0;
                            } else {
                                float fg = fb.gain[i];
                                float fd = fb.bias[i];
                                bool needs_interp = false;
                                if (fit_e.linear_ok[i]) {
                                    fg = 1.0f + (fit_e.gain[i] - 1.0f) * wt;
                                    fd = fit_e.bias[i] * wt;
                                    needs_interp = true;
                                } else {
                                    if (fb.fill[i]) {
                                        std::tie(fg, fd) = raw_clamped_affine(
                                            expanded->f_ref_exp[i], expanded->b_harm_exp[i]);
                                    }
                                    needs_interp = is_uncompensable_pixel(
                                        expanded->f_exp, expanded->b_exp, i, fg, fd, black, white);
                                }
                                if ((needs_interp || can_fill) &&
                                    has_safe_local_donor(expanded->ex[i], expanded->ey[i], w, h,
                                                         expanded->expanded_mask, expanded->roi,
                                                         claimed, edge)) {
                                    g[i] = 1.0f;
                                    d[i] = 0.0f;
                                    fill[i] = 1;
                                    any_fill = true;
                                } else {
                                    g[i] = fg;
                                    d[i] = fd;
                                    fill[i] = 0;
                                }
                            }
                        }
                        if (NE > 0) {
                            append_pixels(expanded->ex, expanded->ey, g, d, y[j] * w + x[j], fill);
                            any_added = true;
                        }
                    } else {
                        std::vector<size_t> avail_idx;
                        std::vector<int32_t> kx, ky;
                        std::vector<float> adist;
                        for (size_t i = 0; i < NP; ++i) {
                            if (claimed.ptr<uint8_t>(y[i])[x[i]] == 0) {
                                avail_idx.push_back(i);
                                kx.push_back(x[i]);
                                ky.push_back(y[i]);
                                adist.push_back(distance[i]);
                            }
                        }
                        if (!avail_idx.empty()) {
                            std::vector<std::vector<float>> fa(L, std::vector<float>(avail_idx.size()));
                            std::vector<std::vector<float>> ba(L, std::vector<float>(avail_idx.size()));
                            for (size_t l = 0; l < L; ++l) {
                                for (size_t k = 0; k < avail_idx.size(); ++k) {
                                    fa[l][k] = f[l][avail_idx[k]];
                                    ba[l][k] = b[l][avail_idx[k]];
                                }
                            }
                            const auto f_med_a = column_medians(fa);
                            const auto b_med_a = column_medians(ba);
                            auto fb = single_level_affine_1d(
                                f_med_a, b_med_a, adist, width, height, area, /*use_feather=*/true);
                            std::vector<float> kg(avail_idx.size()), kb(avail_idx.size());
                            std::vector<uint8_t> kfill(avail_idx.size());
                            for (size_t k = 0; k < avail_idx.size(); ++k) {
                                const size_t i = avail_idx[k];
                                const float wt = std::min(1.0f, adist[k] / 2.0f);
                                if (fit.ok[i]) {
                                    kg[k] = 1.0f + (fit.gain[i] - 1.0f) * wt;
                                    kb[k] = fit.bias[i] * wt;
                                    kfill[k] = 0;
                                } else {
                                    float fg = fb.gain[k];
                                    float fd = fb.bias[k];
                                    bool needs_interp = false;
                                    if (fit.linear_ok[i]) {
                                        fg = 1.0f + (fit.gain[i] - 1.0f) * wt;
                                        fd = fit.bias[i] * wt;
                                        needs_interp = true;
                                    } else {
                                        if (fb.fill[k]) {
                                            const auto [rg, rb] = raw_clamped_affine(f_med_a[k], b_med_a[k]);
                                            fg = 1.0f + (rg - 1.0f) * wt;
                                            fd = rb * wt;
                                        }
                                        needs_interp = is_uncompensable_pixel(
                                            fa, ba, k, fg, fd, black, white);
                                    }
                                    if ((needs_interp || can_fill) &&
                                        has_safe_local_donor(x[i], y[i], w, h, mask, bounds,
                                                             claimed, edge)) {
                                        kg[k] = 1.0f;
                                        kb[k] = 0.0f;
                                        kfill[k] = 1;
                                        any_fill = true;
                                    } else {
                                        kg[k] = fg;
                                        kb[k] = fd;
                                        kfill[k] = 0;
                                    }
                                }
                            }
                            append_pixels(kx, ky, kg, kb, y[j] * w + x[j], kfill);
                            any_added = true;
                        }
                    }
                    if (any_added) {
                        kind = "soft";
                        reason = any_fill
                            ? "固定异常区域：局部背景补偿，无法可靠拟合的像素使用轮廓外插值。"
                            : "固定异常区域：按斑外背景拟合亮度响应，边缘渐变。";
                    }
                } else {
                    reason = "有效响应或背景证据不足，不能可靠补偿或插值。";
                }
            }
        }

        Candidate cand;
        cand.x = x[j];
        cand.y = y[j];
        cand.kind = kind;
        cand.centers.resize(L);
        cand.backgrounds.resize(L);
        for (size_t l = 0; l < L; ++l) {
            cand.centers[l] = static_cast<double>(f[l][j]);
            cand.backgrounds[l] = static_cast<double>(b[l][j]);
        }
        cand.confidence = confidence;
        cand.reason = reason;
        out.candidates.push_back(std::move(cand));
    }

    return out;
}

uv::core::FlatfieldAssetData make_asset(int w,
                                        int h,
                                        const std::string& domain,
                                        const std::optional<std::string>& source_kind,
                                        const std::optional<std::string>& source_identity,
                                        bool geometry_confirmed,
                                        ChunkData&& arrays) {
    uv::core::FlatfieldAssetData asset;
    asset.width = w;
    asset.height = h;
    asset.domain = domain;
    asset.source_kind = source_kind.value_or("");
    asset.source_identity = source_identity.value_or("");
    asset.geometry_confirmed = geometry_confirmed;
    asset.x = std::move(arrays.x);
    asset.y = std::move(arrays.y);
    asset.gain = std::move(arrays.gain);
    asset.bias = std::move(arrays.bias);
    asset.region = std::move(arrays.region);
    asset.interpolate = std::move(arrays.interpolate);
    asset.version = asset.has_interpolation() ? 2 : 1;
    return asset;
}

ScanResult analyze_levels(const std::vector<LevelStats>& levels,
                          const std::string& domain,
                          const std::optional<std::string>& source_kind,
                          const std::optional<std::string>& source_identity,
                          bool geometry_confirmed,
                          const CancelCallback& cancel,
                          bool datasets) {
    std::vector<std::string> warnings;
    if (std::any_of(levels.begin(), levels.end(), [](const LevelStats& v) { return v.clipped; })) {
        warnings.push_back("平场大面积黑白截断，请重拍。");
    }
    if (std::any_of(levels.begin(), levels.end(), [](const LevelStats& v) { return v.drift; })) {
        warnings.push_back("同档亮度漂移，请稳定后重新采集。");
    }

    std::vector<double> brightness;
    brightness.reserve(levels.size());
    for (const auto& v : levels) brightness.push_back(v.brightness);

    bool separated = false;
    if (datasets) {
        if (brightness.size() >= 3) {
            for (size_t i = 1; i + 1 < brightness.size(); ++i) {
                if (brightness.front() + 12.0 <= brightness[i] && brightness[i] <= brightness.back() - 12.0) {
                    separated = true;
                    break;
                }
            }
        }
    } else {
        separated = true;
        for (size_t i = 1; i < brightness.size(); ++i) {
            if (brightness[i] - brightness[i - 1] < 12.0) {
                separated = false;
                break;
            }
        }
    }

    const bool two_level = datasets && !separated && levels.size() >= 2 &&
                           (brightness.back() - brightness.front() >= 12.0);
    if (!datasets && !separated) {
        warnings.push_back("三档亮度未充分递增，请按低、中、高重拍。");
    }

    std::string review_reason;
    for (size_t i = 0; i < warnings.size(); ++i) {
        if (i > 0) review_reason += ' ';
        review_reason += warnings[i];
    }
    check_cancel(cancel);

    auto reg = analyze_regions(
        levels, domain, review_reason, cancel,
        /*include_points=*/datasets,
        /*spatial_only=*/datasets && !separated && !two_level,
        /*two_level=*/two_level);

    const int h = levels[0].f.rows;
    const int w = levels[0].f.cols;
    if (w != 1920 || h != 1080 || !geometry_confirmed || source_kind != "usb" ||
        !source_identity.has_value() || source_identity->empty()) {
        warnings.push_back("设备或原生 1080p 全幅几何未确认；仅供 PC 复核，不可部署。");
    }

    ScanResult out;
    out.candidates = std::move(reg.candidates);
    out.asset = make_asset(w, h, domain, source_kind, source_identity, geometry_confirmed, std::move(reg.arrays));
    out.deployable = warnings.empty();
    out.warnings = std::move(warnings);
    out.source_identity = source_identity;
    check_cancel(cancel);
    return out;
}

#endif  // UV_HAS_OPENCV

}  // namespace

std::vector<std::filesystem::path> discover_datasets(const std::filesystem::path& directory,
                                                     int max_depth) {
    if (std::filesystem::is_symlink(directory) || !std::filesystem::is_directory(directory)) {
        return {};
    }
    const auto resolved_root = std::filesystem::weakly_canonical(directory);
    if (std::filesystem::is_regular_file(resolved_root / "capture.json")) {
        return {resolved_root};
    }
    const auto direct_images = list_dir_images(resolved_root);
    if (static_cast<int>(direct_images.size()) >= kFlatfieldMinFrames) {
        return {resolved_root};
    }

    std::vector<std::filesystem::path> found;
    std::set<std::filesystem::path> seen;
    std::queue<std::pair<std::filesystem::path, int>> q;
    q.push({resolved_root, 0});

    while (!q.empty()) {
        auto [current, depth] = q.front();
        q.pop();
        if (depth >= max_depth) continue;

        std::vector<std::filesystem::path> children;
        std::error_code ec;
        for (const auto& entry : std::filesystem::directory_iterator(current, ec)) {
            if (ec) break;
            std::error_code ec2;
            if (entry.is_symlink(ec2) || !entry.is_directory(ec2)) continue;
            const std::string name = entry.path().filename().string();
            if (!name.empty() && name[0] == '.') continue;
            children.push_back(entry.path());
        }
        std::sort(children.begin(), children.end(), natural_less);

        for (const auto& child : children) {
            const auto resolved = std::filesystem::weakly_canonical(child);
            if (seen.contains(resolved)) continue;
            if (std::filesystem::is_regular_file(resolved / "capture.json")) {
                found.push_back(resolved);
                seen.insert(resolved);
                continue;
            }
            std::vector<std::filesystem::path> imgs;
            try {
                imgs = list_dir_images(resolved);
            } catch (const std::exception&) {
                imgs.clear();
            }
            if (static_cast<int>(imgs.size()) >= kFlatfieldMinFrames) {
                found.push_back(resolved);
                seen.insert(resolved);
                continue;
            }
            q.push({resolved, depth + 1});
        }
    }

    if (found.empty() && !direct_images.empty()) {
        return {resolved_root};
    }
    std::sort(found.begin(), found.end());
    found.erase(std::unique(found.begin(), found.end()), found.end());
    return found;
}

DatasetInfo inspect_dataset(const std::filesystem::path& directory) {
    const auto resolved = std::filesystem::canonical(directory);
    if (std::filesystem::is_symlink(resolved) || !std::filesystem::is_directory(resolved)) {
        throw std::invalid_argument("无效的数据集目录：" + directory.string());
    }
    const auto manifest = resolved / "capture.json";
    if (std::filesystem::is_regular_file(manifest) && !std::filesystem::is_symlink(manifest)) {
        try {
            const auto parsed = parse_capture_manifest(resolved, kFlatfieldMaxFrames, nullptr, /*require_min_frames=*/false);
            DatasetInfo info;
            info.path = resolved;
            info.frame_count = parsed.total_frames;
            info.width = parsed.width;
            info.height = parsed.height;
            info.has_manifest = true;
            info.source_kind = parsed.source_kind;
            info.source_identity = parsed.source_identity;
            info.manifest_error = std::nullopt;
            return info;
        } catch (const std::exception&) {
            // Fall through to partial video manifest or plain image inspection
        }

        // Partial/error video manifest: still expose frame count, dimensions, and manifest_error
        try {
            const auto bytes = read_file_bytes(manifest);
            const auto data = nlohmann::json::parse(bytes.begin(), bytes.end());
            if (data.is_object() && data.contains("video") && data["video"].is_string() &&
                !data["video"].get<std::string>().empty()) {
                const std::string vname = data["video"].get<std::string>();
                if (is_safe_video_filename(vname)) {
                    const auto vp = resolved / vname;
                    if (!std::filesystem::is_symlink(vp) && std::filesystem::is_regular_file(vp)) {
                        int w = (data.contains("width") && data["width"].is_number_integer()) ? data["width"].get<int>() : 0;
                        int h = (data.contains("height") && data["height"].is_number_integer()) ? data["height"].get<int>() : 0;
                        int nframes = (data.contains("frames") && data["frames"].is_array())
                                          ? static_cast<int>(data["frames"].size())
                                          : 0;
                        if (w <= 0 || h <= 0 || nframes <= 0) {
                            uv::media::FfmpegDecoder dec;
                            if (dec.open_file(vp, /*prefer_hwaccel=*/false)) {
                                if (w <= 0) w = dec.width();
                                if (h <= 0) h = dec.height();
                                if (nframes <= 0) nframes = static_cast<int>(dec.estimated_total_frames());
                                dec.close();
                            }
                        }
                        if (w > 0 && h > 0 && nframes > 0) {
                            const auto [kind, identity, err_text] = read_manifest_metadata(resolved);
                            DatasetInfo info;
                            info.path = resolved;
                            info.frame_count = nframes;
                            info.width = w;
                            info.height = h;
                            info.has_manifest = true;
                            info.source_kind = kind;
                            info.source_identity = identity;
                            info.manifest_error = err_text;
                            return info;
                        }
                    }
                }
            }
        } catch (const std::exception&) {
            // Fall through to plain image inspection
        }
    }

    const auto files = list_dir_images(resolved);
    if (files.empty()) {
        throw std::invalid_argument("目录中未找到支持的图像或无损视频文件：" +
                                    resolved.filename().string());
    }
#ifdef UV_HAS_OPENCV
    const cv::Mat first = decode_image_mat(files.front());
    const int w = first.cols;
    const int h = first.rows;
#else
    throw std::runtime_error("当前构建未启用 OpenCV，无法解析图像。");
#endif
    const auto [kind, identity, err_text] = read_manifest_metadata(resolved);
    DatasetInfo info;
    info.path = resolved;
    info.frame_count = static_cast<int>(files.size());
    info.width = w;
    info.height = h;
    info.has_manifest = std::filesystem::is_regular_file(manifest) && !std::filesystem::is_symlink(manifest);
    info.source_kind = kind;
    info.source_identity = identity;
    info.manifest_error = err_text;
    return info;
}

ImageRgb8 load_image_rgb(const std::filesystem::path& path) {
#ifdef UV_HAS_OPENCV
    return mat_to_rgb8(decode_image_mat(path));
#else
    (void)path;
    throw std::runtime_error("当前构建未启用 OpenCV，无法解码图像。");
#endif
}

void save_image_png(const std::filesystem::path& path, const ImageRgb8& rgb) {
#ifdef UV_HAS_OPENCV
    if (rgb.empty()) {
        throw std::invalid_argument("无法保存空图像。");
    }
    cv::Mat rgb_mat(rgb.height, rgb.width, CV_8UC3, const_cast<uint8_t*>(rgb.data.data()));
    cv::Mat bgr;
    cv::cvtColor(rgb_mat, bgr, cv::COLOR_RGB2BGR);
    std::vector<uint8_t> encoded;
    if (!cv::imencode(".png", bgr, encoded)) {
        throw std::runtime_error("PNG 图像编码失败。");
    }
    atomic_write_bytes(path, encoded, /*sync=*/true, /*overwrite=*/true);
#else
    (void)path;
    (void)rgb;
    throw std::runtime_error("当前构建未启用 OpenCV，无法保存 PNG。");
#endif
}

ImageRgb8 load_reference_frame(const std::filesystem::path& directory) {
    const auto resolved = std::filesystem::canonical(directory);
    const auto manifest = resolved / "capture.json";
    if (std::filesystem::is_regular_file(manifest) && !std::filesystem::is_symlink(manifest)) {
        try {
            const auto bytes = read_file_bytes(manifest);
            const auto data = nlohmann::json::parse(bytes.begin(), bytes.end());
            if (data.is_object()) {
                if (data.contains("video") && data["video"].is_string() &&
                    !data["video"].get<std::string>().empty()) {
                    const std::string vname = data["video"].get<std::string>();
                    if (is_safe_video_filename(vname)) {
                        const auto vp = resolved / vname;
                        if (!std::filesystem::is_symlink(vp) && std::filesystem::is_regular_file(vp)) {
                            uv::media::FfmpegDecoder dec;
                            std::string err;
                            if (dec.open_file(vp, /*prefer_hwaccel=*/false, &err)) {
                                uv::media::DecodedFrame decoded;
                                bool eof = false;
                                const bool ok = dec.read_frame(decoded, /*grayscale_only=*/false, &eof, &err);
                                dec.close();
                                if (ok && decoded.width > 0 && decoded.height > 0 && decoded.channels == 3) {
                                    ImageRgb8 out;
                                    out.width = decoded.width;
                                    out.height = decoded.height;
                                    out.data = std::move(decoded.data);
                                    return out;
                                }
                            }
                        }
                    }
                }
                if (data.contains("frames") && data["frames"].is_array() &&
                    !data["frames"].empty() && data["frames"][0].is_object() &&
                    data["frames"][0].contains("file") && data["frames"][0]["file"].is_string()) {
                    const std::string first_name = data["frames"][0]["file"].get<std::string>();
                    static const std::regex kRe(R"(^[\w.-]+\.(?:bmp|png)$)", std::regex::icase);
                    if (std::regex_match(first_name, kRe)) {
                        return load_image_rgb(resolved / first_name);
                    }
                }
            }
        } catch (const std::exception&) {
            // Fall back to plain image list
        }
    }
    const auto files = list_dir_images(resolved);
    if (files.empty()) {
        throw std::invalid_argument("目录中没有可显示的参考图像：" + resolved.filename().string());
    }
    return load_image_rgb(files.front());
}

DatasetScanOutput scan_datasets(const std::vector<std::filesystem::path>& directories,
                                bool geometry_confirmed,
                                bool allow_mixed_sources,
                                int sample_count,
                                const CancelCallback& cancel) {
#ifndef UV_HAS_OPENCV
    (void)directories;
    (void)geometry_confirmed;
    (void)allow_mixed_sources;
    (void)sample_count;
    (void)cancel;
    throw std::runtime_error("当前构建未启用 OpenCV，无法执行平场分析。");
#else
    check_cancel(cancel);
    if (sample_count < kFlatfieldMinFrames || sample_count > kFlatfieldMaxFrames) {
        throw std::invalid_argument("单组抽样帧数无效。");
    }
    if (directories.empty()) {
        throw std::invalid_argument("请选择至少一个数据集，不能重复选择同一目录。");
    }

    std::vector<std::filesystem::path> paths;
    std::set<std::filesystem::path> unique_paths;
    for (const auto& d : directories) {
        const auto resolved = std::filesystem::canonical(d);
        if (!unique_paths.insert(resolved).second) {
            throw std::invalid_argument("请选择至少一个数据集，不能重复选择同一目录。");
        }
        paths.push_back(resolved);
    }

    struct LoadedDir {
        std::vector<std::filesystem::path> files;
        std::optional<std::filesystem::path> video_path;
        std::vector<size_t> sampled_indices;
        std::optional<std::string> source_kind;
        std::optional<std::string> source_identity;
        int width = 0;
        int height = 0;
    };

    std::vector<LoadedDir> loaded;
    loaded.reserve(paths.size());
    for (const auto& p : paths) {
        check_cancel(cancel);
        LoadedDir ld;
        const auto manifest = p / "capture.json";
        bool used_manifest = false;
        if (std::filesystem::is_regular_file(manifest) && !std::filesystem::is_symlink(manifest)) {
            try {
                auto parsed = parse_capture_manifest(p, sample_count, cancel);
                ld.files = std::move(parsed.sampled_paths);
                ld.video_path = std::move(parsed.video_path);
                ld.sampled_indices = std::move(parsed.sampled_indices);
                ld.source_kind = parsed.source_kind;
                ld.source_identity = parsed.source_identity;
                ld.width = parsed.width;
                ld.height = parsed.height;
                used_manifest = true;
            } catch (const ScanCancelled&) {
                throw;
            } catch (const std::exception&) {
                const auto imgs = list_dir_images(p);
                if (static_cast<int>(imgs.size()) < kFlatfieldMinFrames) {
                    throw;
                }
            }
        }
        if (!used_manifest) {
            const auto imgs = list_dir_images(p);
            if (static_cast<int>(imgs.size()) < kFlatfieldMinFrames) {
                throw std::invalid_argument(
                    p.filename().string() + " 图像数量不足（" + std::to_string(imgs.size()) +
                    " 张，至少需要 " + std::to_string(kFlatfieldMinFrames) + " 张）。");
            }
            const cv::Mat first = decode_image_mat(imgs.front());
            ld.width = first.cols;
            ld.height = first.rows;
            for (size_t idx : linspace_indices(imgs.size(), sample_count)) {
                ld.files.push_back(imgs[idx]);
            }
            auto [k, id, _err] = read_manifest_metadata(p);
            ld.source_kind = k;
            ld.source_identity = id;
        }
        loaded.push_back(std::move(ld));
    }

    const int width = loaded[0].width;
    const int height = loaded[0].height;
    for (const auto& ld : loaded) {
        if (ld.width != width || ld.height != height) {
            throw std::invalid_argument("所选数据集图像尺寸不一致，不能联合分析。");
        }
    }

    using SourceKey = std::pair<std::optional<std::string>, std::optional<std::string>>;
    std::set<SourceKey> sources;
    std::set<std::string> distinct_ids;
    for (const auto& ld : loaded) {
        sources.insert({ld.source_kind, ld.source_identity});
        if (ld.source_identity.has_value() && !ld.source_identity->empty()) {
            distinct_ids.insert(*ld.source_identity);
        }
    }
    std::vector<std::string> extra_warnings;
    std::optional<std::string> kind, identity;
    if (sources.size() == 1) {
        kind = loaded[0].source_kind;
        identity = loaded[0].source_identity;
    } else if (!allow_mixed_sources) {
        throw std::invalid_argument("数据集的设备或来源不一致，不能联合分析。");
    } else if (distinct_ids.size() > 1) {
        extra_warnings.push_back("所选数据集包含不同设备标识，已按统一尺寸联合分析。");
    }

    struct RankedLevel {
        LevelStats level;
        std::filesystem::path path;
    };
    std::vector<RankedLevel> ranked;
    ranked.reserve(paths.size());
    for (size_t i = 0; i < paths.size(); ++i) {
        LevelStats lv = loaded[i].video_path.has_value()
                            ? summarize_video_frames(*loaded[i].video_path, loaded[i].sampled_indices,
                                                     "decoded-full", width, height, cancel)
                            : summarize_frames(loaded[i].files, "decoded-full", width, height, cancel);
        ranked.push_back({std::move(lv), paths[i]});
    }
    std::stable_sort(ranked.begin(), ranked.end(), [](const RankedLevel& a, const RankedLevel& b) {
        return a.level.brightness < b.level.brightness;
    });

    std::vector<LevelStats> good_levels;
    std::vector<std::filesystem::path> good_paths;
    for (const auto& r : ranked) {
        if (!r.level.clipped && !r.level.drift) {
            good_levels.push_back(r.level);
            good_paths.push_back(r.path);
        }
    }

    ScanResult result;
    std::vector<std::filesystem::path> ordered_paths;
    std::vector<double> out_levels;

    if (!good_levels.empty()) {
        for (const auto& lv : good_levels) out_levels.push_back(lv.brightness);
        ordered_paths = std::move(good_paths);
        result = analyze_levels(good_levels, "decoded-full", kind, identity, geometry_confirmed, cancel, /*datasets=*/true);
    } else {
        std::vector<LevelStats> all_levels;
        for (const auto& r : ranked) {
            all_levels.push_back(r.level);
            ordered_paths.push_back(r.path);
            out_levels.push_back(r.level.brightness);
        }
        auto reg = analyze_regions(all_levels, "decoded-full", "", cancel, /*include_points=*/true,
                                   /*spatial_only=*/true, /*two_level=*/false);
        result.candidates = std::move(reg.candidates);
        result.asset = make_asset(width, height, "decoded-full", kind, identity, geometry_confirmed, std::move(reg.arrays));
        result.deployable = !result.asset.x.empty();
        result.source_identity = identity;
        if (width != 1920 || height != 1080 || !geometry_confirmed || kind != "usb" ||
            !identity.has_value() || identity->empty()) {
            result.warnings.push_back("设备或原生 1080p 全幅几何未确认；仅供 PC 复核或手动转换，不可直接按设备身份绑定。");
        }
        extra_warnings.push_back("所选数据集存在亮度截断或漂移，已按显著异常像素生成插值规则，请复核后再使用。");
    }

    for (const auto& wmsg : extra_warnings) {
        result.warnings.push_back(wmsg);
    }
    for (const auto& r : ranked) {
        if (r.level.clipped || r.level.drift) {
            std::string desc = r.path.filename().string() + "（灰度 " +
                               std::to_string(static_cast<int>(std::llround(r.level.brightness))) + "）：";
            if (r.level.clipped && r.level.drift) desc += "截断、亮度漂移。";
            else if (r.level.clipped) desc += "截断。";
            else desc += "亮度漂移。";
            result.warnings.push_back(std::move(desc));
        }
    }

    return DatasetScanOutput{std::move(result), std::move(ordered_paths), std::move(out_levels)};
#endif
}

uv::core::FlatfieldAssetData select_soft_regions(
    const uv::core::FlatfieldAssetData& asset,
    const std::vector<std::pair<int, int>>& centers) {
    asset.validate();
    std::unordered_set<int32_t> existing_regions(asset.region.begin(), asset.region.end());
    std::unordered_set<int32_t> wanted;
    for (const auto& [cx, cy] : centers) {
        if (cx < 0 || cx >= asset.width || cy < 0 || cy >= asset.height) {
            throw std::invalid_argument("软斑中心坐标无效。");
        }
        const int32_t rid = cy * asset.width + cx;
        if (!existing_regions.contains(rid)) {
            throw std::invalid_argument("所选中心不是此校正包的软斑。");
        }
        wanted.insert(rid);
    }

    uv::core::FlatfieldAssetData out;
    out.width = asset.width;
    out.height = asset.height;
    out.domain = asset.domain;
    out.source_kind = asset.source_kind;
    out.source_identity = asset.source_identity;
    out.geometry_confirmed = asset.geometry_confirmed;

    const bool has_interp = !asset.interpolate.empty();
    for (size_t i = 0; i < asset.x.size(); ++i) {
        if (wanted.contains(asset.region[i])) {
            out.x.push_back(asset.x[i]);
            out.y.push_back(asset.y[i]);
            out.gain.push_back(asset.gain[i]);
            out.bias.push_back(asset.bias[i]);
            out.region.push_back(asset.region[i]);
            if (has_interp) {
                out.interpolate.push_back(asset.interpolate[i]);
            }
        }
    }
    out.version = out.has_interpolation() ? 2 : 1;
    return out;
}

namespace {

struct ManualComponent {
    int cx = 0;
    int cy = 0;
    std::vector<std::pair<int, int>> pixels;
};

std::vector<ManualComponent> group_manual_components(
    int width,
    int height,
    const std::vector<std::pair<int, int>>& manual_pixels) {
    if (width <= 0 || height <= 0 || manual_pixels.empty()) {
        return {};
    }
    std::set<std::pair<int, int>> unique_pts;
    for (const auto& [px, py] : manual_pixels) {
        if (px >= 0 && px < width && py >= 0 && py < height) {
            unique_pts.insert({px, py});
        }
    }
    if (unique_pts.empty()) {
        return {};
    }

    std::vector<ManualComponent> components;
    std::set<std::pair<int, int>> visited;
    constexpr int kDx[8] = {-1, 0, 1, -1, 1, -1, 0, 1};
    constexpr int kDy[8] = {-1, -1, -1, 0, 0, 1, 1, 1};

    for (const auto& seed : unique_pts) {
        if (visited.contains(seed)) continue;
        ManualComponent comp;
        std::vector<std::pair<int, int>> queue;
        queue.push_back(seed);
        visited.insert(seed);

        size_t head = 0;
        double sum_x = 0.0;
        double sum_y = 0.0;
        while (head < queue.size()) {
            const auto cur = queue[head++];
            comp.pixels.push_back(cur);
            sum_x += static_cast<double>(cur.first);
            sum_y += static_cast<double>(cur.second);
            for (int d = 0; d < 8; ++d) {
                const std::pair<int, int> nb{cur.first + kDx[d], cur.second + kDy[d]};
                if (unique_pts.contains(nb) && !visited.contains(nb)) {
                    visited.insert(nb);
                    queue.push_back(nb);
                }
            }
        }

        // Pick the pixel in the component closest to its geometric centroid
        const double mean_x = sum_x / static_cast<double>(comp.pixels.size());
        const double mean_y = sum_y / static_cast<double>(comp.pixels.size());
        double best_d2 = std::numeric_limits<double>::infinity();
        std::pair<int, int> best_pt = comp.pixels.front();
        for (const auto& p : comp.pixels) {
            const double dx = static_cast<double>(p.first) - mean_x;
            const double dy = static_cast<double>(p.second) - mean_y;
            const double d2 = dx * dx + dy * dy;
            if (d2 < best_d2) {
                best_d2 = d2;
                best_pt = p;
            }
        }
        comp.cx = best_pt.first;
        comp.cy = best_pt.second;
        components.push_back(std::move(comp));
    }

    std::sort(components.begin(), components.end(), [](const ManualComponent& a, const ManualComponent& b) {
        if (a.cy != b.cy) return a.cy < b.cy;
        return a.cx < b.cx;
    });
    return components;
}

}  // namespace

uv::core::FlatfieldAssetData merge_manual_pixels(
    const uv::core::FlatfieldAssetData& base,
    const std::vector<std::pair<int, int>>& manual_pixels) {
    base.validate();
    uv::core::FlatfieldAssetData out = base;
    if (manual_pixels.empty()) {
        return out;
    }

    std::unordered_set<uint64_t> existing;
    existing.reserve(base.x.size() + manual_pixels.size());
    for (size_t i = 0; i < base.x.size(); ++i) {
        existing.insert(static_cast<uint64_t>(base.y[i]) * static_cast<uint64_t>(base.width) +
                        static_cast<uint64_t>(base.x[i]));
    }

    std::vector<std::pair<int, int>> fresh_manual;
    fresh_manual.reserve(manual_pixels.size());
    for (const auto& [px, py] : manual_pixels) {
        if (px < 0 || px >= base.width || py < 0 || py >= base.height) {
            continue;
        }
        const uint64_t key = static_cast<uint64_t>(py) * static_cast<uint64_t>(base.width) +
                             static_cast<uint64_t>(px);
        if (!existing.contains(key)) {
            fresh_manual.emplace_back(px, py);
        }
    }
    if (fresh_manual.empty()) {
        return out;
    }

    if (out.interpolate.empty() && !out.x.empty()) {
        out.interpolate.assign(out.x.size(), 0);
    }

    const auto comps = group_manual_components(base.width, base.height, fresh_manual);
    for (const auto& comp : comps) {
        const int32_t rid = comp.cy * base.width + comp.cx;
        for (const auto& [px, py] : comp.pixels) {
            out.x.push_back(px);
            out.y.push_back(py);
            out.gain.push_back(1.0f);
            out.bias.push_back(0.0f);
            out.region.push_back(rid);
            out.interpolate.push_back(1);
        }
    }
    out.version = out.has_interpolation() ? 2 : 1;
    out.validate();
    return out;
}

std::vector<std::pair<Candidate, int>> build_manual_candidates(
    int width,
    int height,
    const std::vector<std::pair<int, int>>& manual_pixels,
    const ImageRgb8* reference_rgb) {
    std::vector<std::pair<Candidate, int>> out;
    const auto comps = group_manual_components(width, height, manual_pixels);
    out.reserve(comps.size());

    auto sample_luma = [&](int x, int y) -> double {
        if (!reference_rgb || reference_rgb->empty() ||
            x < 0 || x >= reference_rgb->width || y < 0 || y >= reference_rgb->height) {
            return 0.0;
        }
        const size_t off = (static_cast<size_t>(y) * static_cast<size_t>(reference_rgb->width) +
                            static_cast<size_t>(x)) * 3u;
        const double r = reference_rgb->data[off + 0];
        const double g = reference_rgb->data[off + 1];
        const double b = reference_rgb->data[off + 2];
        return 0.299 * r + 0.587 * g + 0.114 * b;
    };

    for (const auto& comp : comps) {
        Candidate c;
        c.x = comp.cx;
        c.y = comp.cy;
        c.kind = "manual";
        c.confidence = 1.0;
        c.reason = "人工手动标记缺陷（共 " + std::to_string(comp.pixels.size()) +
                   " 像素，使用邻域插值补偿；与自动检出区域合并导出和上板）。";
        if (reference_rgb && !reference_rgb->empty() &&
            reference_rgb->width == width && reference_rgb->height == height) {
            const double center_y = sample_luma(comp.cx, comp.cy);
            // Estimate local ring background (radius 6) for informative readout
            double bg_sum = 0.0;
            int bg_cnt = 0;
            for (int dy = -6; dy <= 6; ++dy) {
                for (int dx = -6; dx <= 6; ++dx) {
                    if (std::max(std::abs(dx), std::abs(dy)) < 5) continue;
                    const int nx = comp.cx + dx;
                    const int ny = comp.cy + dy;
                    if (nx >= 0 && nx < width && ny >= 0 && ny < height) {
                        bg_sum += sample_luma(nx, ny);
                        ++bg_cnt;
                    }
                }
            }
            c.centers.push_back(center_y);
            c.backgrounds.push_back(bg_cnt > 0 ? bg_sum / static_cast<double>(bg_cnt) : center_y);
        }
        out.emplace_back(std::move(c), static_cast<int>(comp.pixels.size()));
    }
    return out;
}

AssetSummary summarize_asset(const uv::core::FlatfieldAssetData& asset) {
    asset.validate();
    AssetSummary s;
    s.width = asset.width;
    s.height = asset.height;
    s.domain = asset.domain;
    s.pixel_count = static_cast<int>(asset.x.size());
    std::unordered_set<int32_t> unique_regions(asset.region.begin(), asset.region.end());
    s.region_count = static_cast<int>(unique_regions.size());
    int interp_cnt = 0;
    for (uint8_t f : asset.interpolate) {
        if (f != 0) ++interp_cnt;
    }
    s.interpolate_count = interp_cnt;
    s.affine_count = s.pixel_count - interp_cnt;
    if (!asset.source_kind.empty()) s.source_kind = asset.source_kind;
    if (!asset.source_identity.empty()) s.source_identity = asset.source_identity;
    s.geometry_confirmed = asset.geometry_confirmed;

    if (s.pixel_count == 0) {
        s.board_blocker = "校正包中没有任何像素规则。";
    } else if (static_cast<size_t>(s.pixel_count) > uv::core::kRegionTableMaxEntries) {
        s.board_blocker = "像素数（" + std::to_string(s.pixel_count) + "）超过板端上限 65536。";
    } else if (asset.width != uv::core::kRegionTableWidth || asset.height != uv::core::kRegionTableHeight) {
        s.board_blocker = "当前尺寸为 " + std::to_string(asset.width) + "×" +
                          std::to_string(asset.height) + "，板端仅支持 1920×1080。";
    } else if (asset.domain != "decoded-full") {
        s.board_blocker = "当前亮度域为 " + asset.domain + "，板端转换仅支持 decoded-full。";
    }
    s.board_compatible = !s.board_blocker.has_value();
    return s;
}

ImageRgb8 apply_asset_rgb(const ImageRgb8& frame,
                          const uv::core::FlatfieldAssetData& asset,
                          const std::string& domain,
                          const std::optional<std::string>& source_identity) {
#ifndef UV_HAS_OPENCV
    (void)frame;
    (void)asset;
    (void)domain;
    (void)source_identity;
    throw std::runtime_error("当前构建未启用 OpenCV，无法应用校正包。");
#else
    asset.validate();
    if (domain != asset.domain ||
        (source_identity.has_value() && *source_identity != asset.source_identity)) {
        throw std::invalid_argument("校正包亮度域或设备不匹配。");
    }
    if (frame.width != asset.width || frame.height != asset.height || frame.empty()) {
        throw std::invalid_argument("校正包与独立帧的尺寸不匹配。");
    }

    const auto [lo_lim, hi_lim] = domain_limits(domain);
    cv::Mat rgb_mat(frame.height, frame.width, CV_8UC3, const_cast<uint8_t*>(frame.data.data()));
    cv::Mat gray;
    cv::cvtColor(rgb_mat, gray, cv::COLOR_RGB2GRAY);

    const size_t n = asset.x.size();
    std::vector<float> before(n);
    std::vector<float> after(n);
    for (size_t i = 0; i < n; ++i) {
        const float bv = static_cast<float>(gray.ptr<uint8_t>(asset.y[i])[asset.x[i]]);
        before[i] = bv;
        const float raw = std::clamp(bv * asset.gain[i] + asset.bias[i],
                                     static_cast<float>(lo_lim), static_cast<float>(hi_lim));
        after[i] = std::nearbyint(raw);
    }

    if (asset.has_interpolation()) {
        cv::Mat donors = gray.clone();
        for (size_t i = 0; i < n; ++i) {
            donors.ptr<uint8_t>(asset.y[i])[asset.x[i]] = static_cast<uint8_t>(after[i]);
        }
        cv::Mat mask = cv::Mat::zeros(gray.rows, gray.cols, CV_8UC1);
        for (size_t i = 0; i < n; ++i) {
            if (asset.interpolate[i] != 0) {
                mask.ptr<uint8_t>(asset.y[i])[asset.x[i]] = 1;
                donors.ptr<uint8_t>(asset.y[i])[asset.x[i]] = 0;
            }
        }
        cv::Mat inpainted;
        cv::inpaint(donors, mask, inpainted, 3.0, cv::INPAINT_NS);
        for (size_t i = 0; i < n; ++i) {
            if (asset.interpolate[i] != 0) {
                const int v = std::clamp<int>(inpainted.ptr<uint8_t>(asset.y[i])[asset.x[i]], lo_lim, hi_lim);
                after[i] = static_cast<float>(v);
            }
        }
    }

    ImageRgb8 output = frame;
    for (size_t i = 0; i < n; ++i) {
        const float delta = after[i] - before[i];
        const size_t off = (static_cast<size_t>(asset.y[i]) * static_cast<size_t>(frame.width) +
                            static_cast<size_t>(asset.x[i])) * 3u;
        for (size_t ch = 0; ch < 3; ++ch) {
            const float v = std::clamp(static_cast<float>(output.data[off + ch]) + delta, 0.0f, 255.0f);
            output.data[off + ch] = static_cast<uint8_t>(v);
        }
    }
    return output;
#endif
}

}  // namespace uv::calibration
