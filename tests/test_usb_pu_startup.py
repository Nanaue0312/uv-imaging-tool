import time
from unittest.mock import Mock

import cv2
import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from noise_detect.camera.capture_worker import VideoDevice
from noise_detect.camera.macos_uvc import ControlRange
from noise_detect.config import AppConfig
from noise_detect.models import UsbPuControlSettings
from noise_detect.ui.main_window import MainWindow


class Camera:
    def __init__(self):
        self.writes = []
        self.read_count = 0
        self.values = {}

    def isOpened(self): return True

    def get(self, prop):
        return {cv2.CAP_PROP_FPS: 30, cv2.CAP_PROP_FRAME_WIDTH: 8,
                cv2.CAP_PROP_FRAME_HEIGHT: 8}.get(prop, self.values.get(prop, 7))

    def set(self, prop, value):
        self.writes.append((prop, value))
        self.values[prop] = value
        return True

    def read(self):
        time.sleep(0.01)
        self.read_count += 1
        return True, np.zeros((8, 8, 3), np.uint8)

    def release(self): pass


@pytest.fixture
def setup_window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    camera = Camera()
    native = Mock()
    native.ranges = {'saturation': ControlRange(0, 4095, 1)}
    for module in ('windows_devices', 'linux_controls'):
        monkeypatch.setattr(f'noise_detect.camera.{module}.read_pu_control_ranges',
                            lambda _: native.ranges)
    native.read.return_value = {'saturation': 7}
    native.apply.return_value = {'saturation': True}
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(
        output_directory=tmp_path,
        usb_pu_controls=UsbPuControlSettings(brightness=20, saturation=10),
    ))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices',
                        lambda: [VideoDevice(0, 'Test Camera', 'test-camera')])
    monkeypatch.setattr('noise_detect.ui.main_window.QMediaDevices.videoInputs', lambda: [])
    monkeypatch.setattr('noise_detect.camera.capture_worker.open_capture', lambda source: camera)
    monkeypatch.setattr('noise_detect.camera.capture_worker.MacOsUvcControls', lambda *args, **kwargs: native)
    window = MainWindow()
    yield window, camera, native
    window.close()
    app.processEvents()


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


@pytest.mark.parametrize('platform', ['win32', 'linux', 'darwin'])
@pytest.mark.parametrize('tab', [0, 1])
@pytest.mark.parametrize('value', [11, 4095])
def test_open_does_not_apply_saved_pu_but_explicit_edit_still_works(setup_window, monkeypatch, platform, tab, value):
    window, camera, native = setup_window
    monkeypatch.setattr('noise_detect.camera.capture_worker.sys.platform', platform)
    window.tabs.setCurrentIndex(tab)
    window.open_button.click()
    wait_for(lambda: camera.read_count >= 3 and window.source_fps > 0)
    QTest.qWait(250)  # Readbacks/capability signals must not schedule a write.
    size_properties = {cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT}
    assert [write for write in camera.writes if write[0] not in size_properties] == []
    native.apply.assert_not_called()
    assert not window.usb_pu_apply_timer.isActive()

    saturation = window.usb_pu_control_spins['saturation']
    assert saturation.maximum() == 4095
    saturation.setFocus()
    saturation.selectAll()
    QTest.keyClicks(saturation, str(value))
    QTest.keyClick(saturation, Qt.Key.Key_Return)
    if platform == 'darwin':
        wait_for(lambda: native.apply.called)
        assert native.apply.call_args.args[0].saturation == value
    else:
        wait_for(lambda: (cv2.CAP_PROP_SATURATION, value) in camera.writes)

    window.usb_pu_apply_timer.start(5000)
    window.close_button.click()
    assert not window.usb_pu_apply_timer.isActive()

    # Reopening must not replay values from the previous manual adjustment.
    camera.writes.clear()
    native.apply.reset_mock()
    previous_reads = camera.read_count
    window.open_button.click()
    wait_for(lambda: camera.read_count >= previous_reads + 3 and window.source_fps > 0)
    QTest.qWait(250)
    assert [write for write in camera.writes if write[0] not in size_properties] == []
    native.apply.assert_not_called()


def test_open_cancels_stale_debounced_pu_write(setup_window):
    window, camera, native = setup_window
    window.usb_pu_apply_timer.start(1)
    window.open_button.click()
    wait_for(lambda: camera.read_count >= 3 and window.source_fps > 0)
    QTest.qWait(250)
    assert camera.writes == []
    native.apply.assert_not_called()
    assert not window.usb_pu_apply_timer.isActive()


@pytest.mark.parametrize('platform', ['win32', 'darwin'])
def test_clear_pu_cancels_pending_debounced_write(setup_window, monkeypatch, platform):
    window, camera, native = setup_window
    monkeypatch.setattr('noise_detect.camera.capture_worker.sys.platform', platform)
    window.open_button.click()
    wait_for(lambda: camera.read_count >= 3 and window.source_fps > 0)
    size_properties = {cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT}
    camera.writes.clear()

    saturation = window.usb_pu_control_spins['saturation']
    saturation.setValue(42)
    assert window.usb_pu_apply_timer.isActive()

    window.clear_usb_pu_button.click()
    assert not window.usb_pu_apply_timer.isActive()
    assert '已清空' in window.statusBar().currentMessage()
    QTest.qWait(250)
    assert [write for write in camera.writes if write[0] not in size_properties] == []
    native.apply.assert_not_called()
    assert '已清空' in window.statusBar().currentMessage()
