from unittest.mock import Mock, patch

import pytest

from noise_detect.camera.capture_worker import CaptureWorker, VideoSource
from noise_detect.camera.macos_uvc import UvcControlError
from noise_detect.models import DetectionSettings, UsbPuControlSettings


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_opencv_platforms_never_construct_macos_backend(platform):
    worker = CaptureWorker(VideoSource.usb(0), DetectionSettings(), UsbPuControlSettings(saturation=10))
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


def test_macos_does_not_use_opencv_for_pu_controls():
    worker = CaptureWorker(
        VideoSource.usb(9, "Test Camera", device_unique_id="0x113000022070016"),
        DetectionSettings(), UsbPuControlSettings(saturation=10),
    )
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
    worker = CaptureWorker(VideoSource.usb(0), DetectionSettings(), UsbPuControlSettings(saturation=10))
    worker._macos_controls = Mock()
    worker._macos_controls.apply.return_value = {"saturation": False}
    errors = []
    worker.usb_pu_control_error.connect(errors.append)
    with patch("noise_detect.camera.capture_worker.sys.platform", "darwin"):
        worker._apply_pending_usb_pu_controls(Mock())
    assert len(errors) == 1
    assert "回读不一致" in errors[0]
