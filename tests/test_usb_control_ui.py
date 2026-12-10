from unittest.mock import patch

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from noise_detect.camera.macos_uvc import ControlRange
from noise_detect.config import AppConfig
from noise_detect.ui.main_window import MainWindow


@pytest.fixture
def window(tmp_path):
    application = QApplication.instance() or QApplication([])
    with (
        patch.object(AppConfig, "load", return_value=AppConfig(output_directory=tmp_path)),
        patch.object(AppConfig, "save"),
        patch.object(MainWindow, "_refresh_devices"),
    ):
        widget = MainWindow()
        yield widget
        widget.close()
    assert application is not None


@pytest.mark.parametrize("maximum", [255, 4095, 8191])
@pytest.mark.parametrize("reset", [False, True])
def test_direct_input_uses_reported_range_not_a_default(window, maximum, reset):
    if reset:
        window._handle_usb_pu_capabilities({"saturation": ControlRange(0, 255, 1)})
        window._reset_usb_pu_capabilities()
    window._handle_usb_pu_capabilities({"saturation": ControlRange(0, maximum, 1)})
    saturation = window.usb_pu_control_spins["saturation"]
    assert saturation.minimum() == 0
    assert saturation.maximum() == maximum
    assert not window.usb_pu_apply_timer.isActive()
    for value in [maximum, 0]:
        saturation.setFocus()
        saturation.selectAll()
        QTest.keyClicks(saturation, str(value))
        QTest.keyClick(saturation, Qt.Key.Key_Return)
        assert saturation.value() == value
        assert window._current_usb_pu_controls().saturation == value


def test_capabilities_update_ui_without_queuing_writes(window):
    window._handle_usb_pu_capabilities({"saturation": ControlRange(0, 255, 1)})
    saturation = window.usb_pu_control_spins["saturation"]
    assert saturation.isEnabled()
    assert saturation.maximum() == 255
    assert saturation.decimals() == 0
    assert not window.usb_pu_control_spins["brightness"].isEnabled()
    assert not window.usb_pu_apply_timer.isActive()
    window._handle_usb_pu_control_error("读取范围超时。")
    assert "超时" in window.usb_pu_status_label.text()
    window._reset_usb_pu_capabilities()
    assert not window.usb_pu_control_spins["brightness"].isEnabled()
    assert not saturation.isEnabled()
    assert "禁用" in window.usb_pu_status_label.text()
    assert not window.usb_pu_apply_timer.isActive()


@pytest.mark.parametrize("control", [None, ControlRange(), ControlRange(10, 0, 1),
                                     ControlRange(0, 4095, 0)])
def test_unknown_or_invalid_range_disables_input(window, control):
    window._handle_usb_pu_capabilities({"saturation": control})
    assert not window.usb_pu_control_spins["saturation"].isEnabled()
    assert not window.usb_pu_control_checks["saturation"].isEnabled()


def test_readback_does_not_expand_reported_range(window):
    window._handle_usb_pu_capabilities({"saturation": ControlRange(0, 255, 1)})
    window._handle_usb_pu_controls_ready({"saturation": 4095})
    assert window.usb_pu_control_spins["saturation"].maximum() == 255
    assert not window.usb_pu_apply_timer.isActive()


def test_range_minimum_and_step_come_from_device(window):
    window._handle_usb_pu_capabilities({"brightness": ControlRange(-128, 126, 2)})
    spin = window.usb_pu_control_spins["brightness"]
    assert (spin.minimum(), spin.maximum(), spin.singleStep()) == (-128, 126, 2)


def test_polished_ui_titles_and_glossary_terminology(window):
    assert window.windowTitle() == "UV Image 工具集"
    assert [window.tabs.tabText(i) for i in range(window.tabs.count())] == [
        "噪声监测",
        "画面采集与校正",
        "DAC 曲线标定",
    ]
    assert "缺陷校正表" in window.tabs.tabToolTip(1)
    assert "完整映射表（LUT）" in window.tabs.tabToolTip(2)
    assert "仅用于“噪声监测”" not in window.usb_resolution_combo.toolTip()
