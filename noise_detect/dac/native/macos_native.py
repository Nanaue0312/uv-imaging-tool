"""Native macOS UVC control transfers (see macos_iohost.m).

The VideoControl interface is exclusively owned by UVCAssistant, so libusb
is refused even for root. The helper uses the IOUSBLib interface plug-in and
sends ControlRequest on pipe 0 without opening the interface, which needs no
ownership and leaves the video stream running.
"""
import os
import pathlib
import subprocess


_SOURCE = pathlib.Path(__file__).with_name("macos_iohost.m")
_CACHE = pathlib.Path.home() / 'Library' / 'Caches' / 'noise-detect-tool' / 'dac-helper'
_CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
_BINARY = _CACHE / "dac_macos_iohost"


def _helper():
    if not _SOURCE.exists():
        raise OSError("缺少 macOS IOUSBHost helper: %s" % _SOURCE)
    if not _BINARY.exists() or _BINARY.stat().st_mtime < _SOURCE.stat().st_mtime:
        tmp = _BINARY.with_suffix(".tmp-%d" % os.getpid())
        try:
            subprocess.run(
                [
                    "clang", "-fobjc-arc", "-framework", "Foundation",
                    "-framework", "IOKit", "-framework", "CoreFoundation",
                    "-Wno-deprecated-declarations",
                    "-mmacosx-version-min=10.15", str(_SOURCE), "-o", str(tmp),
                ], check=True, capture_output=True, text=True, timeout=30,
            )
            os.replace(tmp, _BINARY)
        except FileNotFoundError as exc:
            raise OSError("需要安装 Xcode Command Line Tools（clang）") from exc
        except subprocess.CalledProcessError as exc:
            raise OSError("编译 macOS UVC helper 失败：%s" % exc.stderr.strip()) from exc
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
    return str(_BINARY)


def location_id(bus, ports):
    """IOKit locationID from libusb bus/port numbers (bus<<24 | one nibble per hop)."""
    if not ports or len(ports) > 6 or not 0 <= int(bus) <= 255 or any(not 1 <= int(p) <= 15 for p in ports):
        return None
    loc = (int(bus) & 0xFF) << 24
    for i, p in enumerate(ports):
        loc |= (int(p) & 0xF) << (20 - 4 * i)
    return loc


def control(vid, pid, interface, unit, selector, length, data=None, location=None):
    """Perform one UVC class request (GET_CUR / SET_CUR).

    location (IOKit locationID) selects one of several identical devices.
    """
    op = "set" if data is not None else "get"
    args = [_helper()]
    if location is not None:
        args += ["-l", "%x" % location]
    args += [
        op, "%04x" % vid, "%04x" % pid, str(interface), str(unit),
        "%02x" % selector, str(length),
    ]
    if data is not None:
        if len(data) != length:
            raise ValueError("USB payload length mismatch")
        args.append(bytes(data).hex())
    try:
        result = subprocess.run(args, check=True, capture_output=True, text=True, timeout=5)
    except subprocess.CalledProcessError as exc:
        message = (exc.stderr or exc.stdout).strip()
        raise OSError(message or "UVC control request failed") from exc
    if data is not None:
        return int(result.stdout.strip() or 0)
    raw = bytes.fromhex(result.stdout.strip())
    if len(raw) != length:
        raise OSError("UVC helper returned %d bytes, expected %d" % (len(raw), length))
    return raw
