from PySide6.QtWidgets import QApplication, QGroupBox

from noise_detect.config import AppConfig
from noise_detect.ui.main_window import MainWindow
from noise_detect.camera.capture_worker import VideoDevice


def test_tab_switching_uses_startup_inventory_until_manual_refresh(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    class Camera:
        def __init__(self, name):
            self.name = name
        def id(self):
            return self.name.encode()
        def description(self):
            return self.name
    cameras = [Camera('target'), Camera('reference')]
    calls = {'capture': 0, 'qt': 0}
    def capture_devices():
        calls['capture'] += 1
        return [VideoDevice(0, 'target', 'target')]
    def qt_devices():
        calls['qt'] += 1
        return cameras
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', capture_devices)
    monkeypatch.setattr('noise_detect.ui.main_window.QMediaDevices.videoInputs', qt_devices)
    monkeypatch.setattr('noise_detect.ui.main_window.QCameraDevice', Camera)
    window = MainWindow()
    try:
        assert calls == {'capture': 1, 'qt': 1}
        window.tabs.setCurrentIndex(2)
        window.dac_panel.reference_combo.setCurrentIndex(2)
        window.device_combo.setCurrentIndex(1)
        for index in (0, 2, 1, 2):
            window.tabs.setCurrentIndex(index)
            app.processEvents()
        assert calls == {'capture': 1, 'qt': 1}
        assert window.dac_panel.reference_combo.currentData().id() == b'reference'
        assert window.device_combo.currentData().id() == b'target'
        window.refresh_button.click()
        assert calls == {'capture': 1, 'qt': 2}
        assert window.dac_panel.reference_combo.currentData().id() == b'reference'
        cameras.pop()  # A disconnected reference must not become the target.
        window.refresh_button.click()
        assert window.dac_panel.reference_combo.currentData() is None
        assert window.device_combo.currentData().id() == b'target'
    finally:
        window.close()


def test_windows_refresh_lists_camera_before_stream_is_ready(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from noise_detect.camera import capture_worker

    app = QApplication.instance() or QApplication([])
    camera = VideoDevice(0, 'UV CAM', 'device-path')
    inventory = []
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr(capture_worker.sys, 'platform', 'win32')
    monkeypatch.setattr(capture_worker, '_windows_video_devices', lambda: list(inventory))
    monkeypatch.setattr('noise_detect.ui.main_window.QMediaDevices.videoInputs', lambda: [])
    open_capture = Mock(side_effect=AssertionError('Refresh must not open a stream'))
    monkeypatch.setattr(capture_worker, 'open_video_capture', open_capture)
    window = MainWindow()
    try:
        assert window.device_combo.currentData() is None
        inventory.append(camera)
        window.refresh_button.click()
        assert window.device_combo.currentData() == camera
        assert 'UV CAM' in window.device_combo.currentText()
        inventory.clear()
        window.refresh_button.click()
        assert window.device_combo.currentData() is None
        open_capture.assert_not_called()
    finally:
        window.close()


def test_refresh_enumeration_error_is_visible_and_retry_recovers(tmp_path, monkeypatch):
    from unittest.mock import Mock

    app = QApplication.instance() or QApplication([])
    camera = VideoDevice(0, 'UV CAM', 'device-path')
    probe = Mock(side_effect=[OSError('COM unavailable'), [camera],
                              OSError('COM unavailable'), []])
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', probe)
    monkeypatch.setattr('noise_detect.ui.main_window.QMediaDevices.videoInputs', lambda: [])
    window = MainWindow()
    try:
        assert '设备枚举失败' in window.statusBar().currentMessage()
        window.refresh_button.click()
        assert window.device_combo.currentData() == camera
        window.refresh_button.click()
        assert window.device_combo.currentData() == camera
        assert '列表可能已过期' in window.statusBar().currentMessage()
        window.refresh_button.click()
        assert window.device_combo.currentData() is None
        assert '设备枚举失败' not in window.statusBar().currentMessage()
    finally:
        window.close()


def test_control_groups_do_not_stretch_vertically_with_window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', lambda: [])
    window = MainWindow()
    try:
        window.show()
        for width, height in [(1280, 720), (1600, 1100)]:
            window.resize(width, height)
            app.processEvents()
            for group in window.findChildren(QGroupBox):
                assert group.height() <= group.sizeHint().height() + 2, group.title()
        window.tabs.setCurrentIndex(1)
        app.processEvents()
        group = window.usb_pu_controls_group
        assert group.height() <= group.sizeHint().height() + 2
    finally:
        window.close()


def test_device_bar_stays_fixed_and_recording_controls_belong_to_monitor_tab(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', lambda: [])
    window = MainWindow()
    try:
        window.resize(1400, 850)
        window.show()
        app.processEvents()
        monitor = window.tabs.widget(0)
        for control in (window.output_button, window.output_path_label,
                        window.start_button, window.stop_button, window.view_results_button):
            assert monitor.isAncestorOf(control)
        connection_controls = (window.source_combo, window.device_combo, window.refresh_button,
                               window.open_button, window.close_button)
        before = [control.geometry() for control in connection_controls]
        top_height = window.open_button.parentWidget().height()
        window.tabs.setCurrentIndex(1)
        app.processEvents()
        assert all(control.isVisible() for control in connection_controls)
        assert not window.start_button.isVisible()
        assert not window.output_button.isVisible()
        assert [control.geometry() for control in connection_controls] == before
        assert window.open_button.parentWidget().height() == top_height
        window.tabs.setCurrentIndex(0)
        app.processEvents()
        assert window.start_button.isVisible()
    finally:
        window.close()
