#pragma once

#include "core/dac_calibration.h"
#include "core/region_table.h"

#include <array>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

namespace uv::calibration {

inline constexpr const char* kBoardRegionTarget = "/userdata/uvc-calibration/regions_1920x1080.bin";
inline constexpr const char* kBoardDacCurveTarget = "/userdata/dac_curve.bin";

class DeployError : public std::runtime_error {
public:
    explicit DeployError(const std::string& msg) : std::runtime_error(msg) {}
};

struct AdbDevice {
    std::string serial;
    std::string details;  // Includes transport_id where available

    bool operator==(const AdbDevice& other) const {
        return serial == other.serial && details == other.details;
    }
};

struct DeployReceipt {
    std::string serial;
    std::optional<std::string> backup;
    std::string target = kBoardRegionTarget;
    std::string sha256;
    bool removed = false;

    std::string recovery_command() const;
};

struct CommandResult {
    int exit_code = -1;
    std::string stdout_text;
    std::string stderr_text;
};

using CommandRunner = std::function<CommandResult(const std::vector<std::string>& args, int timeout_ms)>;

/**
 * Pure C++ SHA-256 hex digest helper (zero external crypto dependencies).
 */
std::string sha256_hex(const uint8_t* data, size_t size);
std::string sha256_hex(const std::vector<uint8_t>& data);

/**
 * Match strictly the target camera's ADB device from an online device list.
 * - When `target_serial` is non-empty, only exact or case-insensitive serial match is allowed
 *   (never falls back to another device or name matching).
 * - When `target_serial` is empty, matches a unique trailing hex suffix (>= 6 hex chars)
 *   from `target_name` (after stripping optional trailing `[...]`).
 * - Always excludes `excluded_serial` (e.g., the dual-camera reference device) if provided.
 */
std::optional<AdbDevice> match_target_adb_device(
    const std::vector<AdbDevice>& devices,
    const std::string& target_serial,
    const std::string& target_name = {},
    const std::string& excluded_serial = {});

/**
 * ADB board deployment client mirroring Python `noise_detect.defects.adb_deploy.Adb`:
 * - Online device discovery (`adb devices -l`) with duplicate-serial guard
 * - Safe publish of `UVCRGN1` `.bin` (or auto-compiled `.npz`) to
 *   `/userdata/uvc-calibration/regions_1920x1080.bin` with `.tmp` staging,
 *   `.bak` backup, double SHA-256 pull verification, and recovery command generation
 * - Safe removal of existing `/userdata/uvc-calibration/regions_1920x1080.bin` with `.bak` backup
 * - Pull/export of existing `/userdata/uvc-calibration/regions_1920x1080.bin` from a connected device
 * - Transport-bound read-only `check_reload` and `reload_camera` (`S21appinit restart`)
 */
class AdbClient {
public:
    explicit AdbClient(CommandRunner runner = nullptr);

    std::vector<AdbDevice> devices(const std::optional<std::string>& serial = std::nullopt) const;

    DeployReceipt deploy_region_binary(const std::vector<uint8_t>& payload,
                                       const AdbDevice& device) const;

    DeployReceipt deploy_npz(const uv::core::FlatfieldAssetData& asset,
                             const AdbDevice& device,
                             const std::string& board_y_domain = "decoded-full") const;

    DeployReceipt deploy_dac_lut(const std::array<uint16_t, uv::core::kDacLutSize>& lut,
                                 const AdbDevice& device) const;

    DeployReceipt remove_region_binary(const AdbDevice& device) const;

    std::vector<uint8_t> pull_region_binary(const AdbDevice& device) const;

    void check_reload(const AdbDevice& device, const DeployReceipt& receipt) const;
    void reload_camera(const AdbDevice& device, const DeployReceipt& receipt) const;

private:
    std::string run_adb(const std::vector<std::string>& args, int timeout_ms = 30000) const;

    DeployReceipt publish_bytes(const std::vector<uint8_t>& payload,
                                const std::string& target,
                                const AdbDevice& device,
                                const std::optional<std::string>& source_identity = std::nullopt) const;

    DeployReceipt remove_target(const std::string& target, const AdbDevice& device) const;

    std::vector<uint8_t> pull_target(const std::string& target, const AdbDevice& device) const;

    void camera_service_op(const AdbDevice& device,
                           const DeployReceipt& receipt,
                           bool restart) const;

    CommandRunner runner_;
};

}  // namespace uv::calibration
