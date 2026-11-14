"""macOS-only UVC control transport; video capture stays in AVFoundation.

No native imports: Windows/Linux never need to install uvc-util.
"""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from noise_detect.models import UsbPuControlSettings

CONTROL_NAMES = {
    "brightness": "brightness",
    "contrast": "contrast",
    "saturation": "saturation",
    "hue": "hue",
    "sharpness": "sharpness",
    "gamma": "gamma",
    "gain": "gain",
    "backlight_compensation": "backlight-compensation",
    "white_balance_temperature": "white-balance-temp",
}
TIMEOUT_SECONDS = 2.0


class UvcControlError(RuntimeError):
    """A nonfatal control failure, independent of the video stream."""


@dataclass(frozen=True)
class ControlRange:
    minimum: int | None = None
    maximum: int | None = None
    step: int | None = None

    def accepts(self, value: float) -> bool:
        return (
            math.isfinite(value)
            and float(value).is_integer()
            and (self.minimum is None or value >= self.minimum)
            and (self.maximum is None or value <= self.maximum)
            and (
                not self.step or self.step < 0 or self.minimum is None
                or (int(value) - self.minimum) % self.step == 0
            )
        )


def resolve_uvc_util() -> str:
    """Explicit override, app-local binary, then PATH; independent of cwd."""
    override = os.environ.get("NOISE_DETECT_UVC_UTIL")
    if override:
        executable = shutil.which(os.path.expanduser(override))
        if not executable:
            raise UvcControlError(
                "NOISE_DETECT_UVC_UTIL 指向的文件不存在或不可执行；请修正或取消该环境变量以使用内置工具。"
            )
        return executable
    # PyInstaller onefile extracts bundled binaries under _MEIPASS.
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    bundled = root / "tools" / "macos" / "uvc-util"
    executable = shutil.which(str(bundled)) or shutil.which("uvc-util")
    if not executable:
        raise UvcControlError(
            "未找到 uvc-util；请将可执行文件放入应用的 tools/macos/uvc-util，"
            "或设置 NOISE_DETECT_UVC_UTIL 为可执行文件路径。"
        )
    return executable


def macos_usb_identity(unique_id: str) -> tuple[int, int, int]:
    """Decode the known USB camera ID layout: location32 | vendor16 | product16.

    This is not a universal AVFoundation ID format (e.g. Continuity Camera uses
    a UUID). Unknown formats must fail closed, not fall back to a similar name.
    """
    if not re.fullmatch(r"0[xX][0-9a-fA-F]{9,16}", unique_id):
        raise UvcControlError("macOS 设备标识不是可识别的 USB 摄像头标识，无法自动关联 UVC 设备。")
    value = int(unique_id, 16)
    location, vendor, product = value >> 32, (value >> 16) & 0xFFFF, value & 0xFFFF
    if not location:
        raise UvcControlError("macOS 设备标识缺少有效的 USB LocationID。")
    return location, vendor, product


class MacOsUvcControls:
    def __init__(self, device_name: str | None, *, device_unique_id: str | None = None) -> None:
        self.executable = resolve_uvc_util()
        self.location = ""
        listing = self._run("--list-devices")
        devices = re.findall(
            r"^\s*\d+\s+(0x[0-9a-f]+):(0x[0-9a-f]+)\s+(0x[0-9a-f]+)\s+\S+\s+(.+?)\s*$",
            listing, re.MULTILINE | re.IGNORECASE,
        )
        explicit_location = os.environ.get("NOISE_DETECT_UVC_LOCATION_ID")
        if explicit_location:
            try:
                location = int(explicit_location, 0)
            except ValueError as error:
                raise UvcControlError("NOISE_DETECT_UVC_LOCATION_ID 必须为十进制或 0x 开头的 USB location ID。") from error
            matches = [loc for _, _, loc, _ in devices if int(loc, 16) == location]
            if device_unique_id:
                try:
                    identity = macos_usb_identity(device_unique_id)
                except UvcControlError:
                    identity = None  # An explicit override can handle unknown ID formats.
                if identity is not None and not any(
                    (int(loc, 16), int(vendor, 16), int(product, 16)) == identity
                    for vendor, product, loc, _ in devices if int(loc, 16) == location
                ):
                    raise UvcControlError(
                        "NOISE_DETECT_UVC_LOCATION_ID 与所选视频设备标识不一致；"
                        "请取消该环境变量后重新打开设备以自动匹配。"
                    )
        elif device_unique_id:
            identity = macos_usb_identity(device_unique_id)
            matches = [
                loc for vendor, product, loc, _ in devices
                if (int(loc, 16), int(vendor, 16), int(product, 16)) == identity
            ]
            if len(matches) != 1:
                raise UvcControlError(
                    "macOS 设备标识未能唯一对应 UVC 设备（LocationID/VID/PID）；"
                    "请刷新设备列表并重新打开，不会退回名称猜测。"
                )
        else:
            matches = [loc for _, _, loc, name in devices if name == device_name]
        if len(matches) != 1:
            raise UvcControlError(
                "无法唯一匹配 UVC 设备；请用 uvc-util --list-devices 核对设备，"
                "并设置 NOISE_DETECT_UVC_LOCATION_ID。不会使用视频设备索引猜测目标。"
            )
        self.location = matches[0]
        description = self._run("-S", "*")
        self.ranges: dict[str, ControlRange] = {}
        for key, name in CONTROL_NAMES.items():
            block = re.search(rf"^{re.escape(name)} \{{(.*?)^\}}", description, re.MULTILINE | re.DOTALL)
            if block is None:
                continue
            def field(label: str) -> int | None:
                match = re.search(rf"^\s*{label}:\s*(-?\d+)\s*$", block[1], re.MULTILINE)
                return int(match[1]) if match else None
            # These PU selectors are 16-bit scalars. Retain safe wire bounds
            # even when firmware omits GET_MIN/GET_MAX metadata.
            signed = key in {"brightness", "hue"}
            minimum, maximum = field("minimum"), field("maximum")
            self.ranges[key] = ControlRange(
                minimum if minimum is not None else (-32768 if signed else 0),
                maximum if maximum is not None else (32767 if signed else 65535),
                field("step-size"),
            )
        if not self.ranges:
            raise UvcControlError("该设备未报告应用支持的 UVC PU 控制项。")

    def _run(self, *arguments: str) -> str:
        target = ["-L", self.location] if self.location else []
        try:
            result = subprocess.run(
                [self.executable, *target, *arguments],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=TIMEOUT_SECONDS, check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise UvcControlError("uvc-util 请求超时。") from error
        except OSError as error:
            raise UvcControlError(f"无法运行 uvc-util：{error}") from error
        # Some versions print errors even when their process status is zero.
        if result.returncode or "ERROR:" in result.stderr or "ERROR:" in result.stdout:
            detail = (result.stderr or result.stdout).strip()[:500]
            raise UvcControlError(f"uvc-util 操作失败：{detail or result.returncode}")
        return result.stdout

    def read(self) -> dict[str, float]:
        args = [arg for key in self.ranges for arg in ("-g", CONTROL_NAMES[key])]
        output = self._run(*args)
        values: dict[str, float] = {}
        for key in self.ranges:
            match = re.search(rf"^{CONTROL_NAMES[key]}\s*=\s*(-?\d+)\s*$", output, re.MULTILINE)
            if match is None:
                raise UvcControlError(f"uvc-util 未返回有效读数：{key}")
            values[key] = float(match[1])
        return values

    def apply(self, settings: UsbPuControlSettings) -> dict[str, bool]:
        values = settings.active_values()
        invalid = [key for key, value in values.items() if key not in self.ranges or not self.ranges[key].accepts(value)]
        if invalid:
            raise UvcControlError("参数不受支持、不是整数或超出设备范围/步长：" + ", ".join(invalid))
        if not values:
            return {}
        # Always send integer literals. uvc-util interprets decimal literals as
        # normalized fractions, so '1.0' can mean maximum rather than raw 1!
        args = [arg for key, value in values.items() for arg in ("-s", f"{CONTROL_NAMES[key]}={int(value)}")]
        self._run(*args)
        actual = self.read()
        return {key: actual.get(key) == value for key, value in values.items()}
