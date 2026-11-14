from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from noise_detect.camera.macos_uvc import ControlRange
from noise_detect.config import AppConfig
from noise_detect.ui.main_window import MainWindow


def test_capabilities_update_ui_without_queuing_writes(tmp_path):
    application = QApplication.instance() or QApplication([])
    with (
        patch.object(AppConfig, "load", return_value=AppConfig(output_directory=tmp_path)),
        patch.object(AppConfig, "save"),
        patch.object(MainWindow, "_refresh_devices"),
    ):
        window = MainWindow()
        window._handle_usb_pu_capabilities({"saturation": ControlRange(0, 255, 1)})
        saturation = window.usb_pu_control_spins["saturation"]
        assert saturation.isEnabled()
        assert saturation.maximum() == 255
        assert saturation.decimals() == 0
        assert not window.usb_pu_control_spins["brightness"].isEnabled()
        assert not window.usb_pu_apply_timer.isActive()
        window._handle_usb_pu_control_error("uvc-util 请求超时。")
        assert "超时" in window.usb_pu_status_label.text()
        window._reset_usb_pu_capabilities()
        assert window.usb_pu_control_spins["brightness"].isEnabled()
        assert saturation.maximum() == 1000
        assert saturation.decimals() == 2
        assert not window.usb_pu_status_label.text()
        assert not window.usb_pu_apply_timer.isActive()
        window.close()
    assert application is not None
