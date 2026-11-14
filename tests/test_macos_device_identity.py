import json
import subprocess
from unittest.mock import Mock, patch

import pytest

from noise_detect.camera.capture_worker import (
    CaptureWorker, VideoDevice, VideoSource, _macos_video_devices, probe_video_devices,
)
from noise_detect.camera.macos_uvc import MacOsUvcControls, UvcControlError, macos_usb_identity
from noise_detect.models import DetectionSettings
from noise_detect.ui.main_window import MainWindow

UNIQUE_ID = "0x113000022070016"
LISTING = "0 0x2207:0x0016 0x01130000 1.00 UVC\n"
DESCRIPTION = "saturation {\n  minimum: 0\n  maximum: 255\n  step-size: 1\n}\n"


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.delenv("NOISE_DETECT_UVC_LOCATION_ID", raising=False)
    with (
        patch("noise_detect.camera.macos_uvc.resolve_uvc_util", return_value="/tools/uvc-util"),
        patch("noise_detect.camera.macos_uvc.subprocess.run") as run,
    ):
        run.side_effect = [
            subprocess.CompletedProcess([], 0, LISTING, ""),
            subprocess.CompletedProcess([], 0, DESCRIPTION, ""),
        ]
        yield run


@pytest.mark.parametrize("unique_id", [UNIQUE_ID, "0x0113000022070016", "0X0113000022070016"])
def test_known_usb_identity_layout(unique_id):
    assert macos_usb_identity(unique_id) == (0x01130000, 0x2207, 0x0016)


def test_different_names_match_using_usb_identity(transport):
    backend = MacOsUvcControls("UV CAM-EC50C064", device_unique_id=UNIQUE_ID)
    assert backend.location == "0x01130000"
    assert transport.call_args.args[0][1:3] == ["-L", "0x01130000"]


def test_identical_devices_are_disambiguated_by_location(transport):
    transport.side_effect = [
        subprocess.CompletedProcess([], 0, "1 0x2207:0x0016 0x02130000 1.00 UVC\n" + LISTING, ""),
        subprocess.CompletedProcess([], 0, DESCRIPTION, ""),
    ]
    assert MacOsUvcControls("UVC", device_unique_id=UNIQUE_ID).location == "0x01130000"


@pytest.mark.parametrize("unique_id", [
    "0x0213000022070016",  # stale location
    "0x0113000022080016",  # wrong vendor at same location
    "0x0113000022070017",  # wrong product at same location
    "7EDB17FD-5DA3-423A-A901-CB6000000001",  # Continuity Camera
    "0xgarbage", "0x0000000022070016", "0x10000000022070016",
])
def test_known_identifier_never_falls_back_to_matching_name(transport, unique_id):
    with pytest.raises(UvcControlError):
        MacOsUvcControls("UVC", device_unique_id=unique_id)
    assert transport.call_count == 1  # no capability or control request


def test_stale_manual_override_is_rejected(transport, monkeypatch):
    monkeypatch.setenv("NOISE_DETECT_UVC_LOCATION_ID", "0x02130000")
    with pytest.raises(UvcControlError, match="取消该环境变量"):
        MacOsUvcControls("UVC", device_unique_id=UNIQUE_ID)


def test_matching_manual_override_still_works(transport, monkeypatch):
    monkeypatch.setenv("NOISE_DETECT_UVC_LOCATION_ID", "0x01130000")
    assert MacOsUvcControls("UVC", device_unique_id=UNIQUE_ID).location == "0x01130000"


def test_profiler_preserves_names_ids_and_indices():
    payload = {"SPCameraDataType": [
        {"_name": "UV CAM-EC50C064", "spcamera_unique-id": UNIQUE_ID},
        {"_name": "iPhone", "spcamera_unique-id": "phone-uuid"},
        {"spcamera_unique-id": "unknown"},
        {"_name": "Legacy"},
    ]}
    response = subprocess.CompletedProcess([], 0, json.dumps(payload), "")
    with patch("noise_detect.camera.capture_worker.subprocess.run", return_value=response):
        devices = _macos_video_devices()
    assert devices == [
        VideoDevice(0, "UV CAM-EC50C064", UNIQUE_ID),
        VideoDevice(1, "iPhone", "phone-uuid"),
        VideoDevice(2, "USB 视频设备 2", "unknown"),
        VideoDevice(3, "Legacy"),
    ]


def test_identity_survives_probe_ui_source_and_worker(transport):
    device = VideoDevice(0, "UV CAM-EC50C064", UNIQUE_ID)
    capture = Mock()
    capture.isOpened.return_value = True
    with (
        patch("noise_detect.camera.capture_worker.sys.platform", "darwin"),
        patch("noise_detect.camera.capture_worker._macos_video_devices", return_value=[device]),
        patch("noise_detect.camera.capture_worker.open_video_capture", return_value=capture),
    ):
        devices = probe_video_devices()
        window = Mock()
        window._is_rtsp_source.return_value = False
        window.device_combo.currentData.return_value = devices[0]
        source = MainWindow._selected_source(window)
        assert source == VideoSource.usb(0, device.name, device_unique_id=UNIQUE_ID)
        worker = CaptureWorker(source, DetectionSettings())
        worker._initialize_usb_pu_controls()
        assert worker._macos_controls is not None
        assert worker._macos_controls.location == "0x01130000"
