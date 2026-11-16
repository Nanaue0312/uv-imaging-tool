from unittest.mock import Mock, patch

import pytest

from noise_detect.camera.capture_worker import CaptureWorker, VideoSource
from noise_detect.camera.macos_uvc import ControlRange, UvcControlError
from noise_detect.models import DetectionSettings, UsbPuControlSettings


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_opencv_platforms_never_construct_macos_backend(platform, monkeypatch):
    module = "windows_devices" if platform == "win32" else "linux_controls"
    monkeypatch.setattr(f"noise_detect.camera.{module}.read_pu_control_ranges",
                        lambda _: {"saturation": ControlRange(0, 4095, 1)})
    worker = CaptureWorker(VideoSource.usb(0), DetectionSettings())
    worker.update_usb_pu_controls(UsbPuControlSettings(saturation=10))
    capture = Mock()
    capture.set.return_value = True
    capture.get.return_value = 10.0
    with (
        patch("noise_detect.camera.capture_worker.sys.platform", platform),
        patch("noise_detect.camera.capture_worker.MacOsUvcControls") as native,
    ):
        worker._initialize_usb_pu_controls()
        worker._apply_pending_usb_pu_controls(capture)
        worker._read_usb_pu_controls(capture)
    native.assert_not_called()
    capture.set.assert_called_once()
    assert capture.get.called


def test_windows_reports_driver_ranges_for_selected_identity():
    from noise_detect.camera.macos_uvc import ControlRange

    worker = CaptureWorker(
        VideoSource.usb(2, "Camera", device_unique_id="device-path"), DetectionSettings(),
    )
    capabilities = []
    worker.usb_pu_capabilities_ready.connect(capabilities.append)
    ranges = {"saturation": ControlRange(0, 4095, 1)}
    with (
        patch("noise_detect.camera.capture_worker.sys.platform", "win32"),
        patch("noise_detect.camera.windows_devices.read_pu_control_ranges", create=True,
              return_value=ranges) as query,
    ):
        worker._initialize_usb_pu_controls()
    query.assert_called_once_with("device-path")
    assert capabilities == [ranges]


@pytest.mark.parametrize("value", [4096, 1.5, 3])
def test_invalid_opencv_pu_value_never_reaches_hardware(value):
    worker = CaptureWorker(VideoSource.usb(0), DetectionSettings())
    worker._usb_pu_ranges = {"saturation": ControlRange(0, 4094, 2)}
    worker.update_usb_pu_controls(UsbPuControlSettings(saturation=value))
    capture = Mock()
    errors = []
    worker.usb_pu_control_error.connect(errors.append)
    with patch("noise_detect.camera.capture_worker.sys.platform", "win32"):
        worker._apply_pending_usb_pu_controls(capture)
    capture.set.assert_not_called()
    assert errors


def test_range_query_failure_disables_controls_without_stopping_capture():
    worker = CaptureWorker(VideoSource.usb(0, device_unique_id="missing"), DetectionSettings())
    capabilities, errors, camera_errors = [], [], []
    worker.usb_pu_capabilities_ready.connect(capabilities.append)
    worker.usb_pu_control_error.connect(errors.append)
    worker.camera_error.connect(camera_errors.append)
    with (
        patch("noise_detect.camera.capture_worker.sys.platform", "win32"),
        patch("noise_detect.camera.windows_devices.read_pu_control_ranges", side_effect=OSError("query failed")),
    ):
        worker._initialize_usb_pu_controls()
        worker.update_usb_pu_controls(UsbPuControlSettings(saturation=10))
        capture = Mock()
        worker._apply_pending_usb_pu_controls(capture)
    assert capabilities == [{}]
    assert errors[0] == "query failed"
    assert not camera_errors
    capture.set.assert_not_called()


def test_macos_does_not_use_opencv_for_pu_controls():
    worker = CaptureWorker(
        VideoSource.usb(9, "Test Camera", device_unique_id="0x113000022070016"),
        DetectionSettings(),
    )
    worker.update_usb_pu_controls(UsbPuControlSettings(saturation=10))
    capture = Mock()
    with (
        patch("noise_detect.camera.capture_worker.sys.platform", "darwin"),
        patch("noise_detect.camera.capture_worker.MacOsUvcControls") as native,
    ):
        backend = native.return_value
        backend.read.return_value = {"saturation": 10.0}
        backend.apply.return_value = {"saturation": True}
        worker._initialize_usb_pu_controls()
        worker._apply_pending_usb_pu_controls(capture)
        worker._read_usb_pu_controls(capture)
    native.assert_called_once_with("Test Camera", device_unique_id="0x113000022070016")
    backend.apply.assert_called_once_with(UsbPuControlSettings(saturation=10))
    capture.set.assert_not_called()
    capture.get.assert_not_called()


def test_missing_tool_does_not_stop_capture():
    worker = CaptureWorker(VideoSource.usb(0, "Test Camera"), DetectionSettings())
    capture = Mock()
    capture.get.return_value = 30.0
    capture.isOpened.return_value = True
    errors = []
    camera_errors = []
    worker.usb_pu_control_error.connect(errors.append)
    worker.camera_error.connect(camera_errors.append)

    def read_frame():
        worker.stop()
        return False, None

    capture.read.side_effect = read_frame
    with (
        patch("noise_detect.camera.capture_worker.sys.platform", "darwin"),
        patch("noise_detect.camera.capture_worker.open_capture", return_value=capture),
        patch("noise_detect.camera.capture_worker.MacOsUvcControls", side_effect=UvcControlError("tool missing")),
    ):
        worker.run()
    assert errors == ["tool missing"]
    assert not camera_errors
    capture.read.assert_called_once()
    capture.release.assert_called_once()
    capture.set.assert_not_called()


def test_rtsp_never_initializes_uvc():
    worker = CaptureWorker(VideoSource.rtsp("rtsp://example.test/live"), DetectionSettings())
    capture = Mock()
    capture.get.return_value = 30.0
    worker.stop()
    with (
        patch("noise_detect.camera.capture_worker.open_capture", return_value=capture),
        patch("noise_detect.camera.capture_worker.MacOsUvcControls") as native,
    ):
        worker.run()
    native.assert_not_called()


def test_write_failure_is_reported_separately_from_camera_failure():
    worker = CaptureWorker(VideoSource.usb(0), DetectionSettings())
    worker.update_usb_pu_controls(UsbPuControlSettings(saturation=10))
    worker._macos_controls = Mock()
    worker._macos_controls.apply.return_value = {"saturation": False}
    errors = []
    worker.usb_pu_control_error.connect(errors.append)
    with patch("noise_detect.camera.capture_worker.sys.platform", "darwin"):
        worker._apply_pending_usb_pu_controls(Mock())
    assert len(errors) == 1
    assert "回读不一致" in errors[0]
