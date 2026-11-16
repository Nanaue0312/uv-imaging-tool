from __future__ import annotations

import subprocess
from unittest.mock import patch

import pytest

from noise_detect.camera.macos_uvc import MacOsUvcControls, UvcControlError
from noise_detect.models import UsbPuControlSettings

LISTING = """Index        Vend:Prod      LocationID   UVC Version  Device name
0            0x1234:0x5678  0x00100000   1.00         Test Camera
"""
DESCRIPTION = """saturation {
  type-description: {
    unsigned 16-bit integer;
  },
  minimum: 0
  maximum: 255
  step-size: 1
  default-value: 64
  current-value: 32
}
white-balance-temp {
  type-description: {
    unsigned 16-bit integer;
  },
  minimum: 2000
  maximum: 6500
  step-size: 100
}
"""


def result(stdout: str = "", stderr: str = "", returncode: int = 0):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.delenv("NOISE_DETECT_UVC_UTIL", raising=False)
    monkeypatch.delenv("NOISE_DETECT_UVC_LOCATION_ID", raising=False)
    with (
        patch("noise_detect.camera.macos_uvc.shutil.which", return_value="/tools/uvc-util"),
        patch("noise_detect.camera.macos_uvc.subprocess.run") as run,
    ):
        run.side_effect = [result(LISTING), result(DESCRIPTION)]
        yield run


def test_discovery_uses_location_not_video_index_and_parses_ranges(transport):
    backend = MacOsUvcControls("Test Camera")
    assert backend.ranges["saturation"].maximum == 255
    assert backend.ranges["white_balance_temperature"].step == 100
    assert "brightness" not in backend.ranges
    assert transport.call_args.args[0] == ["/tools/uvc-util", "-L", "0x00100000", "-S", "*"]
    assert transport.call_args.kwargs["timeout"] == 2.0
    assert "shell" not in transport.call_args.kwargs


def test_write_uses_raw_integer_and_verifies_readback(transport):
    backend = MacOsUvcControls("Test Camera")
    transport.side_effect = [result(), result("saturation = 1\nwhite-balance-temp = 3000\n")]
    assert backend.apply(UsbPuControlSettings(saturation=1.0, white_balance_temperature=3000)) == {
        "saturation": True, "white_balance_temperature": True,
    }
    assert transport.call_args_list[-2].args[0][-4:] == ["-s", "saturation=1", "-s", "white-balance-temp=3000"]


def test_readback_mismatch_is_not_success(transport):
    backend = MacOsUvcControls("Test Camera")
    transport.side_effect = [result(), result("saturation = 32\nwhite-balance-temp = 3000\n")]
    assert backend.apply(UsbPuControlSettings(saturation=1)) == {"saturation": False}


@pytest.mark.parametrize("settings", [
    UsbPuControlSettings(saturation=256),
    UsbPuControlSettings(saturation=0.5),
    UsbPuControlSettings(white_balance_temperature=2050),
    UsbPuControlSettings(brightness=1),
])
def test_invalid_values_never_reach_hardware(transport, settings):
    backend = MacOsUvcControls("Test Camera")
    transport.reset_mock()
    with pytest.raises(UvcControlError):
        backend.apply(settings)
    transport.assert_not_called()


@pytest.mark.parametrize("name,listing", [
    ("Unknown", LISTING),
    (None, LISTING),
    ("Test Camera", LISTING + "1 0x1234:0x5678 0x00200000 1.00 Test Camera\n"),
])
def test_missing_or_ambiguous_device_fails_closed(transport, name, listing):
    transport.side_effect = [result(listing)]
    with pytest.raises(UvcControlError, match="无法唯一匹配"):
        MacOsUvcControls(name)
    assert transport.call_count == 1


def test_explicit_location_handles_different_names(transport, monkeypatch):
    monkeypatch.setenv("NOISE_DETECT_UVC_LOCATION_ID", "0x00100000")
    assert MacOsUvcControls("Different AVFoundation Name").location == "0x00100000"


def test_missing_binary_has_actionable_error():
    with patch("noise_detect.camera.macos_uvc.shutil.which", return_value=None):
        with pytest.raises(UvcControlError, match="NOISE_DETECT_UVC_UTIL"):
            MacOsUvcControls("Test Camera")


@pytest.mark.parametrize("response", [
    result(stderr="ERROR: device busy"),
    result(stderr="device gone", returncode=1),
    result("saturation = nan\n"),
    result(""),
    subprocess.TimeoutExpired("uvc-util", 2),
    OSError("not executable"),
])
def test_read_failures_are_nonfatal_control_errors(transport, response):
    backend = MacOsUvcControls("Test Camera")
    transport.side_effect = [response]
    with pytest.raises(UvcControlError):
        backend.read()


@pytest.mark.parametrize("description", [
    "saturation {\n  step-size: 1\n}\n",
    "saturation {\n  minimum: 0\n  maximum: 4095\n}\n",
    "saturation {\n  minimum: 4095\n  maximum: 0\n  step-size: 1\n}\n",
])
def test_missing_or_invalid_range_is_not_replaced_by_wire_bounds(transport, description):
    transport.side_effect = [result(LISTING), result(description)]
    with pytest.raises(UvcControlError, match="未报告"):
        MacOsUvcControls("Test Camera")


def test_empty_capabilities_are_not_zero_values(transport):
    transport.side_effect = [result(LISTING), result("")]
    with pytest.raises(UvcControlError, match="未报告"):
        MacOsUvcControls("Test Camera")
