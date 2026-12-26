#include "calibration/adb_deploy.h"

#include "calibration/frame_capture.h"

#include <QCoreApplication>
#include <QDir>
#include <QFileInfo>
#include <QProcess>
#include <QStringList>

#include <algorithm>
#include <array>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <regex>
#include <set>
#include <sstream>

namespace uv::calibration {

namespace {

// Self-contained FIPS 180-4 SHA-256 implementation
class Sha256 {
public:
    Sha256() { reset(); }

    void reset() {
        h_ = {0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au,
              0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u};
        total_bits_ = 0;
        buf_len_ = 0;
    }

    void update(const uint8_t* data, size_t len) {
        total_bits_ += static_cast<uint64_t>(len) * 8ULL;
        size_t offset = 0;
        if (buf_len_ > 0) {
            const size_t take = std::min(len, 64u - buf_len_);
            std::memcpy(buf_.data() + buf_len_, data, take);
            buf_len_ += take;
            offset += take;
            if (buf_len_ == 64) {
                compress(buf_.data());
                buf_len_ = 0;
            }
        }
        while (offset + 64 <= len) {
            compress(data + offset);
            offset += 64;
        }
        if (offset < len) {
            buf_len_ = len - offset;
            std::memcpy(buf_.data(), data + offset, buf_len_);
        }
    }

    std::array<uint8_t, 32> finalize() {
        buf_[buf_len_++] = 0x80;
        if (buf_len_ > 56) {
            std::memset(buf_.data() + buf_len_, 0, 64 - buf_len_);
            compress(buf_.data());
            buf_len_ = 0;
        }
        std::memset(buf_.data() + buf_len_, 0, 56 - buf_len_);
        for (int i = 0; i < 8; ++i) {
            buf_[56 + i] = static_cast<uint8_t>((total_bits_ >> (56 - i * 8)) & 0xFFu);
        }
        compress(buf_.data());

        std::array<uint8_t, 32> out{};
        for (int i = 0; i < 8; ++i) {
            out[static_cast<size_t>(i * 4 + 0)] = static_cast<uint8_t>((h_[i] >> 24) & 0xFFu);
            out[static_cast<size_t>(i * 4 + 1)] = static_cast<uint8_t>((h_[i] >> 16) & 0xFFu);
            out[static_cast<size_t>(i * 4 + 2)] = static_cast<uint8_t>((h_[i] >> 8) & 0xFFu);
            out[static_cast<size_t>(i * 4 + 3)] = static_cast<uint8_t>(h_[i] & 0xFFu);
        }
        return out;
    }

private:
    static uint32_t rotr(uint32_t x, uint32_t n) { return (x >> n) | (x << (32 - n)); }

    void compress(const uint8_t block[64]) {
        static constexpr uint32_t k[64] = {
            0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u, 0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
            0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u, 0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
            0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu, 0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
            0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u, 0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
            0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u, 0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
            0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u, 0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
            0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u, 0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
            0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u, 0x90befffaU, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u,
        };
        uint32_t w[64];
        for (int i = 0; i < 16; ++i) {
            w[i] = (static_cast<uint32_t>(block[i * 4 + 0]) << 24) |
                   (static_cast<uint32_t>(block[i * 4 + 1]) << 16) |
                   (static_cast<uint32_t>(block[i * 4 + 2]) << 8) |
                   static_cast<uint32_t>(block[i * 4 + 3]);
        }
        for (int i = 16; i < 64; ++i) {
            const uint32_t s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
            const uint32_t s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16] + s0 + w[i - 7] + s1;
        }
        uint32_t a = h_[0], b = h_[1], c = h_[2], d = h_[3];
        uint32_t e = h_[4], f = h_[5], g = h_[6], hh = h_[7];
        for (int i = 0; i < 64; ++i) {
            const uint32_t S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
            const uint32_t ch = (e & f) ^ ((~e) & g);
            const uint32_t temp1 = hh + S1 + ch + k[i] + w[i];
            const uint32_t S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
            const uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
            const uint32_t temp2 = S0 + maj;
            hh = g;
            g = f;
            f = e;
            e = d + temp1;
            d = c;
            c = b;
            b = a;
            a = temp1 + temp2;
        }
        h_[0] += a; h_[1] += b; h_[2] += c; h_[3] += d;
        h_[4] += e; h_[5] += f; h_[6] += g; h_[7] += hh;
    }

    std::array<uint32_t, 8> h_{};
    uint64_t total_bits_ = 0;
    std::array<uint8_t, 64> buf_{};
    size_t buf_len_ = 0;
};

std::string trim_copy(const std::string& s) {
    size_t b = 0;
    while (b < s.size() && std::isspace(static_cast<unsigned char>(s[b]))) ++b;
    size_t e = s.size();
    while (e > b && std::isspace(static_cast<unsigned char>(s[e - 1]))) --e;
    return s.substr(b, e - b);
}

std::string ascii_lower(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return s;
}

std::vector<std::string> split_lines(const std::string& s) {
    std::vector<std::string> lines;
    std::istringstream iss(s);
    std::string line;
    while (std::getline(iss, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        lines.push_back(line);
    }
    return lines;
}

bool valid_adb_serial(const std::string& s) {
    static const std::regex kRe(R"(^[A-Za-z0-9][A-Za-z0-9._:-]*$)");
    return std::regex_match(s, kRe);
}

std::vector<uint8_t> read_all_bytes(const std::filesystem::path& p) {
    std::ifstream ifs(p, std::ios::binary | std::ios::ate);
    if (!ifs) {
        throw DeployError("无法读取回读文件：" + p.string());
    }
    const std::streamsize sz = ifs.tellg();
    std::vector<uint8_t> out(static_cast<size_t>(std::max<std::streamsize>(0, sz)));
    ifs.seekg(0, std::ios::beg);
    if (sz > 0) ifs.read(reinterpret_cast<char*>(out.data()), sz);
    return out;
}

QString resolve_adb_executable() {
    if (QCoreApplication::instance()) {
        const QString app_dir = QCoreApplication::applicationDirPath();
#ifdef _WIN32
        const QStringList candidates = {
            QDir(app_dir).filePath(QStringLiteral("adb.exe")),
            QDir(app_dir).filePath(QStringLiteral("platform-tools/adb.exe")),
        };
#else
        const QStringList candidates = {
            QDir(app_dir).filePath(QStringLiteral("adb")),
            QDir(app_dir).filePath(QStringLiteral("../Resources/platform-tools/adb")),
            QDir(app_dir).filePath(QStringLiteral("platform-tools/adb")),
        };
#endif
        for (const QString& candidate : candidates) {
            const QFileInfo fi(candidate);
            if (fi.exists() && fi.isFile()) {
                return fi.absoluteFilePath();
            }
        }
    }
    return QStringLiteral("adb");
}

CommandResult default_qprocess_runner(const std::vector<std::string>& args, int timeout_ms) {
    QProcess proc;
    proc.setProgram(resolve_adb_executable());
    QStringList qargs;
    qargs.reserve(static_cast<int>(args.size()));
    for (const auto& a : args) {
        qargs.push_back(QString::fromUtf8(a.c_str()));
    }
    proc.setArguments(qargs);
    proc.start();
    if (!proc.waitForStarted(5000)) {
        if (proc.error() == QProcess::FailedToStart) {
            throw DeployError("找不到 adb，请安装 Android SDK Platform-Tools 并加入 PATH。");
        }
        throw DeployError("无法启动 adb 进程：" + proc.errorString().toStdString());
    }
    proc.closeWriteChannel();
    if (!proc.waitForFinished(timeout_ms)) {
        proc.kill();
        proc.waitForFinished(2000);
        throw DeployError("ADB 操作超时。");
    }
    CommandResult res;
    res.exit_code = (proc.exitStatus() == QProcess::NormalExit) ? proc.exitCode() : -1;
    res.stdout_text = proc.readAllStandardOutput().toStdString();
    res.stderr_text = proc.readAllStandardError().toStdString();
    return res;
}

}  // namespace

std::string sha256_hex(const uint8_t* data, size_t size) {
    Sha256 ctx;
    if (size > 0 && data) {
        ctx.update(data, size);
    }
    const auto digest = ctx.finalize();
    char hex[65]{};
    for (int i = 0; i < 32; ++i) {
        std::snprintf(hex + i * 2, 3, "%02x", static_cast<unsigned>(digest[static_cast<size_t>(i)]));
    }
    return std::string(hex, 64);
}

std::string sha256_hex(const std::vector<uint8_t>& data) {
    return sha256_hex(data.data(), data.size());
}

std::optional<AdbDevice> match_target_adb_device(
    const std::vector<AdbDevice>& devices,
    const std::string& target_serial,
    const std::string& target_name,
    const std::string& excluded_serial) {
    const std::string want_serial = trim_copy(target_serial);
    const std::string excl_low = ascii_lower(trim_copy(excluded_serial));

    if (!want_serial.empty()) {
        const std::string want_low = ascii_lower(want_serial);
        if (!excl_low.empty() && want_low == excl_low) {
            return std::nullopt;
        }
        std::optional<AdbDevice> exact_match;
        size_t exact_count = 0;
        for (const auto& d : devices) {
            if (d.serial == want_serial) {
                exact_match = d;
                ++exact_count;
            }
        }
        if (exact_count == 1) {
            return exact_match;
        }
        if (exact_count > 1) {
            return std::nullopt;
        }

        std::optional<AdbDevice> ci_match;
        size_t ci_count = 0;
        for (const auto& d : devices) {
            if (ascii_lower(d.serial) == want_low) {
                ci_match = d;
                ++ci_count;
            }
        }
        if (ci_count == 1) {
            return ci_match;
        }
        return std::nullopt;
    }

    std::string cleaned = trim_copy(target_name);
    if (!cleaned.empty() && cleaned.back() == ']') {
        const size_t open_pos = cleaned.rfind(" [");
        if (open_pos != std::string::npos) {
            cleaned = trim_copy(cleaned.substr(0, open_pos));
        }
    }
    const size_t sep_pos = cleaned.find_last_of("-_");
    if (sep_pos == std::string::npos || sep_pos + 1 >= cleaned.size()) {
        return std::nullopt;
    }
    const std::string suffix = cleaned.substr(sep_pos + 1);
    if (suffix.size() < 6) {
        return std::nullopt;
    }
    for (char ch : suffix) {
        if (!std::isxdigit(static_cast<unsigned char>(ch))) {
            return std::nullopt;
        }
    }
    const std::string suffix_low = ascii_lower(suffix);

    std::optional<AdbDevice> matched;
    size_t match_count = 0;
    for (const auto& d : devices) {
        const std::string low_serial = ascii_lower(d.serial);
        if (!excl_low.empty() && low_serial == excl_low) {
            continue;
        }
        if (low_serial.size() >= suffix_low.size() &&
            low_serial.compare(low_serial.size() - suffix_low.size(), suffix_low.size(), suffix_low) == 0) {
            matched = d;
            ++match_count;
        }
    }
    return (match_count == 1) ? matched : std::nullopt;
}

std::string DeployReceipt::recovery_command() const {
    const std::string prefix = "adb -s " + serial + " shell";
    if (removed) {
        if (!backup.has_value() || backup->empty()) {
            return "# 设备上原有文件已移除（无备份）。";
        }
        return "# 已将原区域表备份至设备端：" + *backup +
               "\n# 若需恢复，请核实设备及备份后手工执行（同目录替换，将消耗该备份）：\n" +
               prefix + " mv -f " + *backup + " " + target;
    }
    if (!backup.has_value() || backup->empty()) {
        return "# 部署前没有旧表。若需恢复，请核实仍是该设备及本次文件，再手工移除：\n" +
               prefix + " rm -f " + target;
    }
    return "# 请保存旧表备份路径（设备端）：" + *backup +
           "\n# 若需恢复，请核实设备及备份后手工执行（同目录替换，将消耗该备份）：\n" +
           prefix + " mv -f " + *backup + " " + target;
}

AdbClient::AdbClient(CommandRunner runner)
    : runner_(runner ? std::move(runner) : CommandRunner(default_qprocess_runner)) {}

std::string AdbClient::run_adb(const std::vector<std::string>& args, int timeout_ms) const {
    const CommandResult res = runner_(args, timeout_ms);
    if (res.exit_code != 0) {
        const std::string detail = trim_copy(!res.stderr_text.empty() ? res.stderr_text : res.stdout_text);
        throw DeployError("ADB 操作失败：" + (detail.empty() ? std::to_string(res.exit_code) : detail));
    }
    return trim_copy(res.stdout_text);
}

std::vector<AdbDevice> AdbClient::devices(const std::optional<std::string>& serial) const {
    std::vector<std::string> args;
    if (serial.has_value() && !serial->empty()) {
        args.push_back("-s");
        args.push_back(*serial);
    }
    args.push_back("devices");
    args.push_back("-l");

    const auto lines = split_lines(run_adb(args));
    if (lines.empty() || trim_copy(lines[0]) != "List of devices attached") {
        throw DeployError("无法识别 adb devices -l 的输出。");
    }

    std::vector<AdbDevice> out;
    std::set<std::string> seen;
    for (size_t i = 1; i < lines.size(); ++i) {
        const std::string line = trim_copy(lines[i]);
        if (line.empty()) continue;

        std::istringstream iss(line);
        std::string dev_serial, state;
        if (!(iss >> dev_serial >> state)) continue;
        if (!valid_adb_serial(dev_serial)) continue;
        if (!seen.insert(dev_serial).second) {
            throw DeployError("ADB 序列号重复；请断开无法区分的设备再刷新。");
        }
        std::string details;
        std::getline(iss, details);
        details = trim_copy(details);
        if (state == "device") {
            out.push_back(AdbDevice{dev_serial, details});
        }
    }
    return out;
}

DeployReceipt AdbClient::deploy_region_binary(const std::vector<uint8_t>& payload,
                                              const AdbDevice& device) const {
    uv::core::RegionTableInfo info;
    try {
        info = uv::core::parse_region_table(payload);
    } catch (const std::exception& ex) {
        throw DeployError(ex.what());
    }
    if (info.serial != device.serial) {
        throw DeployError("区域表绑定序列号（" + info.serial + "）与所选设备（" +
                          device.serial + "）不一致，不允许上传。");
    }
    return publish_bytes(payload, kBoardRegionTarget, device, std::nullopt);
}

DeployReceipt AdbClient::deploy_npz(const uv::core::FlatfieldAssetData& asset,
                                    const AdbDevice& device,
                                    const std::string& board_y_domain) const {
    std::vector<uint8_t> payload;
    try {
        const std::string src_id = asset.source_identity.empty() ? device.serial : asset.source_identity;
        payload = uv::core::compile_region_table(
            asset,
            device.serial,
            board_y_domain,
            /*native_geometry_confirmed=*/true,
            /*strict_source=*/false,
            src_id);
    } catch (const std::exception& ex) {
        throw DeployError(ex.what());
    }
    std::optional<std::string> id_opt;
    if (!asset.source_identity.empty()) id_opt = asset.source_identity;
    return publish_bytes(payload, kBoardRegionTarget, device, id_opt);
}

DeployReceipt AdbClient::deploy_dac_lut(const std::array<uint16_t, uv::core::kDacLutSize>& lut,
                                        const AdbDevice& device) const {
    for (size_t i = 0; i < uv::core::kDacLutSize; ++i) {
        if (lut[i] > 4095) {
            throw DeployError("DAC LUT 存在超出 0..4095 范围的值，拒绝部署。");
        }
        if (i > 0 && lut[i] < lut[i - 1]) {
            throw DeployError("DAC LUT 存在非单调下降项，拒绝部署。");
        }
    }
    const auto payload = uv::core::serialize_dac_lut_bin(lut);
    if (payload.size() != uv::core::kDacLutSize * 2) {
        throw DeployError("DAC LUT 二进制长度异常（预期 8192 字节）。");
    }
    return publish_bytes(payload, kBoardDacCurveTarget, device, std::nullopt);
}

DeployReceipt AdbClient::remove_region_binary(const AdbDevice& device) const {
    return remove_target(kBoardRegionTarget, device);
}

std::vector<uint8_t> AdbClient::pull_region_binary(const AdbDevice& device) const {
    return pull_target(kBoardRegionTarget, device);
}

void AdbClient::check_reload(const AdbDevice& device, const DeployReceipt& receipt) const {
    camera_service_op(device, receipt, /*restart=*/false);
}

void AdbClient::reload_camera(const AdbDevice& device, const DeployReceipt& receipt) const {
    camera_service_op(device, receipt, /*restart=*/true);
}

void AdbClient::camera_service_op(const AdbDevice& device,
                                  const DeployReceipt& receipt,
                                  bool restart) const {
    static const std::regex kTransportRe(R"((?:^|\s)transport_id:([1-9][0-9]*)(?:\s|$))");
    static const std::regex kShaRe(R"(^[0-9a-f]{64}$)");
    std::smatch m;
    const bool valid_target = (receipt.target == kBoardRegionTarget || receipt.target == kBoardDacCurveTarget);
    const bool valid_state = receipt.removed
        ? receipt.sha256.empty()
        : std::regex_match(receipt.sha256, kShaRe);
    if (!std::regex_search(device.details, m, kTransportRe) ||
        receipt.serial != device.serial ||
        !valid_target ||
        !valid_adb_serial(device.serial) ||
        !valid_state) {
        throw DeployError("无法绑定本次部署回执与 ADB 连接，不允许自动重载。");
    }

    const auto online = devices(device.serial);
    if (std::find(online.begin(), online.end(), device) == online.end()) {
        throw DeployError("设备离线或 ADB 连接已变化；未发出重启命令。");
    }

    const std::string gadget = "/sys/kernel/config/usb_gadget/rockchip";
    const std::string target_check = receipt.removed
        ? "[ ! -e " + receipt.target + " ] && [ ! -L " + receipt.target + " ] || { echo TABLE_CHANGED; exit; }; "
        : "sum=$(sha256sum " + receipt.target + ") && [ ! -L " + receipt.target + " ] && "
          "[ \"${sum%% *}\" = \"" + receipt.sha256 + "\" ] || { echo TABLE_CHANGED; exit; }; ";
    std::string guard =
        "[ \"$(cat " + gadget + "/strings/0x409/serialnumber)\" = \"" + device.serial + "\" ] && "
        "[ \"$(cat " + gadget + "/functions/uvc.gs1/independent_control)\" = 1 ] && "
        "[ -x /etc/init.d/S20uvcgadget ] && [ -x /etc/init.d/S21appinit ] && "
        "/oem/usr/bin/adb-service status || { echo UNSUPPORTED; exit; }; " +
        target_check;

    std::string action = "echo READY";
    if (restart) {
        action =
            "old=$(pidof rk_mpi_uvc); "
            "if command -v setsid >/dev/null 2>&1; then "
            "setsid /etc/init.d/S21appinit restart </dev/null >/dev/null 2>&1; "
            "else /etc/init.d/S21appinit restart; fi && { "
            "n=0; while [ \"$n\" -lt 10 ]; do new=$(pidof rk_mpi_uvc); "
            "if [ -f /tmp/uvc_app_ready ] && [ -n \"$new\" ] && [ \"$old\" != \"$new\" ]; then "
            "sleep 1; [ \"$(pidof rk_mpi_uvc)\" = \"$new\" ] && { echo CAMERA_UP; exit; }; fi; "
            "n=$((n+1)); sleep 1; done; }";
    }

    const auto reply_lines = split_lines(run_adb({"-t", m[1].str(), "shell", guard + action}, 30000));
    const std::string result = reply_lines.empty() ? std::string{} : trim_copy(reply_lines.back());
    if (result == "TABLE_CHANGED") {
        throw DeployError("设备文件校验与本次回执不符或无法核实；未重启。");
    }
    if (result == "UNSUPPORTED") {
        throw DeployError("未确认目标为就绪的分服务固件；仅支持手动核对与加载。");
    }
    const std::string expected = restart ? "CAMERA_UP" : "READY";
    if (result != expected) {
        throw DeployError("未收到预期的设备回执；请人工核实状态，不要自动重试。");
    }
}

DeployReceipt AdbClient::publish_bytes(const std::vector<uint8_t>& payload,
                                       const std::string& target,
                                       const AdbDevice& device,
                                       const std::optional<std::string>& source_identity) const {
    const std::string& serial = device.serial;
    if (!valid_adb_serial(serial)) {
        throw DeployError("无效的 ADB 序列号。");
    }

    auto check_device = [&]() {
        const auto online = devices(serial);
        if (std::find(online.begin(), online.end(), device) == online.end()) {
            throw DeployError("目标设备已离线或连接已改变；请刷新并重新核对。");
        }
        if (source_identity.has_value()) {
            const std::string trimmed = trim_copy(*source_identity);
            if (!trimmed.empty()) {
                for (const auto& d : online) {
                    if (d.serial == trimmed && d.serial != serial) {
                        throw DeployError("采集来源标识匹配另一台在线设备，不能部署。");
                    }
                }
            }
        }
    };

    auto shell = [&](const std::string& script) {
        return run_adb({"-s", serial, "shell", script});
    };

    auto checked = [&](const std::string& script) {
        const std::string reply = shell(script + " && echo DEPLOY_OK");
        if (reply != "DEPLOY_OK") {
            throw DeployError("设备未确认操作成功：" + (reply.empty() ? std::string("无回应") : reply));
        }
    };

    check_device();
    const size_t slash = target.rfind('/');
    const std::string directory = target.substr(0, slash);
    const std::string name = target.substr(slash + 1);
    if (target == kBoardRegionTarget) {
        checked("[ ! -L " + directory + " ] && mkdir -p " + directory);
    }

    const std::string stem = directory + "/." + name + "." + random_hex_12() + random_hex_12();
    const std::string checksum_hex = sha256_hex(payload);
    const std::string stage = stem + ".tmp";
    const std::string backup = stem + ".bak";

    std::optional<DeployReceipt> receipt;
    bool publishing = false;
    bool stage_created = false;

    const auto work_dir = std::filesystem::temp_directory_path() / ("uv_adb_" + random_hex_12());
    struct TempCleanup {
        std::filesystem::path dir;
        ~TempCleanup() {
            std::error_code ec;
            std::filesystem::remove_all(dir, ec);
        }
    } cleanup{work_dir};

    try {
        checked("set -C; : > " + stage);
        stage_created = true;

        const std::string kind = shell(
            "if [ -L " + target + " ]; then echo other; "
            "elif [ -f " + target + " ]; then echo file; "
            "elif [ ! -e " + target + " ]; then echo absent; "
            "else echo other; fi");

        std::string unchanged;
        if (kind == "file") {
            checked("cp -p " + target + " " + backup + " && cmp -s " + target + " " + backup);
            receipt = DeployReceipt{serial, backup, target, checksum_hex};
            unchanged = "[ -f " + target + " ] && cmp -s " + target + " " + backup;
        } else if (kind == "absent") {
            receipt = DeployReceipt{serial, std::nullopt, target, checksum_hex};
            unchanged = "[ ! -e " + target + " ]";
        } else {
            throw DeployError("目标状态未知或不是常规文件，未替换。");
        }

        std::filesystem::create_directories(work_dir);
        const auto source = work_dir / name;
        const auto readback = work_dir / "readback";
        const auto published = work_dir / "published";

        atomic_write_bytes(source, payload, /*sync=*/false, /*overwrite=*/true);
        run_adb({"-s", serial, "push", source.string(), stage});
        checked("chmod 644 " + stage);
        run_adb({"-s", serial, "pull", stage, readback.string()});
        if (sha256_hex(read_all_bytes(readback)) != checksum_hex) {
            throw DeployError("临时表回读字节不一致。");
        }

        check_device();
        publishing = true;
        checked("[ ! -L " + target + " ] && " + unchanged + " && mv -f " + stage + " " + target);

        run_adb({"-s", serial, "pull", target, published.string()});
        if (sha256_hex(read_all_bytes(published)) != checksum_hex) {
            throw DeployError("最终文件回读字节不一致。");
        }

        return *receipt;
    } catch (const std::exception& exc) {
        std::string message = publishing
            ? "替换结果未确认，请勿重试或重启；重连后先核对最终文件。"
            : "未替换目标表。请检查设备连接、目录权限及可用空间；不会自动 remount。";
        if (receipt.has_value() && (publishing || receipt->backup.has_value())) {
            message += "\n" + receipt->recovery_command();
        }
        if (stage_created) {
            try {
                checked("rm -f " + stage);
            } catch (const std::exception&) {
                message += "\n未能确认清理临时文件：" + stage;
            }
        }
        throw DeployError(std::string(exc.what()) + "\n" + message);
    }
}

DeployReceipt AdbClient::remove_target(const std::string& target, const AdbDevice& device) const {
    const std::string& serial = device.serial;
    if (!valid_adb_serial(serial)) {
        throw DeployError("无效的 ADB 序列号。");
    }

    auto check_device = [&]() {
        const auto online = devices(serial);
        if (std::find(online.begin(), online.end(), device) == online.end()) {
            throw DeployError("目标设备已离线或连接已改变；请刷新并重新核对。");
        }
    };

    auto shell = [&](const std::string& script) {
        return run_adb({"-s", serial, "shell", script});
    };

    auto checked = [&](const std::string& script) {
        const std::string reply = shell(script + " && echo DEPLOY_OK");
        if (reply != "DEPLOY_OK") {
            throw DeployError("设备未确认操作成功：" + (reply.empty() ? std::string("无回应") : reply));
        }
    };

    check_device();
    const std::string kind = shell(
        "if [ -L " + target + " ]; then echo other; "
        "elif [ -f " + target + " ]; then echo file; "
        "elif [ ! -e " + target + " ]; then echo absent; "
        "else echo other; fi");

    if (kind == "absent") {
        return DeployReceipt{serial, std::nullopt, target, "", /*removed=*/true};
    }
    if (kind != "file") {
        throw DeployError("目标状态未知或不是常规文件，未删除。");
    }

    const size_t slash = target.rfind('/');
    const std::string directory = target.substr(0, slash);
    const std::string name = target.substr(slash + 1);
    const std::string stem = directory + "/." + name + "." + random_hex_12() + random_hex_12();
    const std::string backup = stem + ".bak";

    std::optional<DeployReceipt> receipt;
    bool removing = false;
    try {
        checked("cp -p " + target + " " + backup + " && cmp -s " + target + " " + backup);
        receipt = DeployReceipt{serial, backup, target, "", /*removed=*/true};

        check_device();
        removing = true;
        checked("[ ! -L " + target + " ] && [ -f " + target + " ] && cmp -s " + target + " " + backup +
                " && rm -f " + target + " && [ ! -e " + target + " ]");
        return *receipt;
    } catch (const std::exception& exc) {
        std::string message = removing
            ? "删除结果未确认，请勿重试或重启；重连后先核对目标文件状态。"
            : "未删除目标表。请检查设备连接、目录权限及可用空间；不会自动 remount。";
        if (receipt.has_value() && (removing || receipt->backup.has_value())) {
            message += "\n" + receipt->recovery_command();
        }
        throw DeployError(std::string(exc.what()) + "\n" + message);
    }
}

std::vector<uint8_t> AdbClient::pull_target(const std::string& target, const AdbDevice& device) const {
    const std::string& serial = device.serial;
    if (!valid_adb_serial(serial)) {
        throw DeployError("无效的 ADB 序列号。");
    }

    const auto online = devices(serial);
    if (std::find(online.begin(), online.end(), device) == online.end()) {
        throw DeployError("目标设备已离线或连接已改变；请刷新并重新核对。");
    }

    const std::string kind = run_adb({
        "-s", serial, "shell",
        "if [ -L " + target + " ]; then echo other; "
        "elif [ -f " + target + " ]; then echo file; "
        "elif [ ! -e " + target + " ]; then echo absent; "
        "else echo other; fi",
    });

    if (kind == "absent") {
        throw DeployError("设备上不存在区域表文件：" + target);
    }
    if (kind != "file") {
        throw DeployError("目标状态未知或不是常规文件，无法导出。");
    }

    const auto work_dir = std::filesystem::temp_directory_path() / ("uv_adb_pull_" + random_hex_12());
    struct TempCleanup {
        std::filesystem::path dir;
        ~TempCleanup() {
            std::error_code ec;
            std::filesystem::remove_all(dir, ec);
        }
    } cleanup{work_dir};

    std::filesystem::create_directories(work_dir);
    const auto pulled = work_dir / "pulled.bin";
    run_adb({"-s", serial, "pull", target, pulled.string()});
    auto bytes = read_all_bytes(pulled);
    if (bytes.empty()) {
        throw DeployError("从设备导出的文件为空。");
    }
    return bytes;
}

}  // namespace uv::calibration
