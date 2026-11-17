import time

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QMessageBox

from noise_detect.config import AppConfig
from noise_detect.dac.devices import DeviceDescriptor
from noise_detect.dac.session import BrightnessSample
from noise_detect.ui.main_window import MainWindow


class Camera:
    def __init__(self, name):
        self.name = name

    def id(self):
        return self.name.encode()

    def description(self):
        return self.name


class Preview(QObject):
    failed = Signal(str)

    def __init__(self, device, parent):
        super().__init__(parent)
        self.device_id = device.id().decode()
        self.closed = False
        self.sample_age = 0

    def start(self):
        pass

    def take_latest(self):
        if self.closed:
            return None
        image = QImage(16, 16, QImage.Format.Format_RGB32)
        image.fill(0xff808080)
        return image, BrightnessSample(128.0, time.monotonic() - self.sample_age)

    def close(self):
        self.closed = True


class Connection:
    instances = []

    def __init__(self, descriptor):
        self.identity = descriptor.identity
        self.value = 700 if descriptor.endpoint == 'target' else 900
        self.original = self.value
        self.writes = []
        self.fail_restore = False
        self.mode = 0
        self.mode_writes = []
        self.instances.append(self)

    def read_mode(self):
        return self.mode

    def write_mode(self, value):
        self.mode_writes.append(value)
        self.mode = value

    def read_setpoint(self):
        return self.value

    def write_setpoint(self, value):
        if self.fail_restore and value == self.original:
            raise OSError('disconnect')
        self.writes.append(value)
        self.value = value

    def close(self):
        pass


def wait(app, panel):
    deadline = time.monotonic() + 3
    while panel.busy and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    app.processEvents()
    assert not panel.busy


@pytest.fixture
def window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    cameras = [Camera('target'), Camera('reference')]
    descriptors = [DeviceDescriptor(c.name, c.name, c.name, 'serial:' + c.name, c.name) for c in cameras]
    Connection.instances = []
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', lambda: [])
    monkeypatch.setattr('noise_detect.ui.main_window.QCameraDevice', Camera)
    monkeypatch.setattr('noise_detect.ui.main_window.QMediaDevices.videoInputs', lambda: cameras)
    monkeypatch.setattr('noise_detect.ui.dac_panel.CameraPreview', Preview)
    monkeypatch.setattr('noise_detect.ui.dac_panel.SetpointConnection', Connection)
    monkeypatch.setattr('noise_detect.ui.dac_panel.discover_devices', lambda: descriptors)
    monkeypatch.setattr(QMessageBox, 'question', lambda parent, title, *args:
        QMessageBox.StandardButton.Discard if title == '未保存标定工程' else QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: QMessageBox.StandardButton.Ok)
    win = MainWindow()
    win.show()
    win.tabs.setCurrentIndex(2)
    panel = win.dac_panel
    panel.scan_button.click()
    wait(app, panel)
    win.device_combo.setCurrentIndex(1)
    panel.reference_combo.setCurrentIndex(2)
    # Source selection does not connect or write on its own.
    assert Connection.instances == []
    win.open_button.click()
    panel.poll()
    assert panel.connected
    panel.settle_spin.setValue(0)
    yield app, win, panel
    if panel.active:
        panel.cancel_button.click()
        wait(app, panel)
    win.close()
    app.processEvents()


def test_manual_flow_locks_shared_controls_and_finishes_without_upload(window, tmp_path, monkeypatch):
    app, win, panel = window
    panel.begin_button.click()
    wait(app, panel)
    assert panel.active
    assert not win.device_combo.isEnabled()
    assert not win.usb_pu_controls_group.isEnabled()
    assert not win.tabs.isTabEnabled(0)
    win.tabs.setCurrentIndex(0)
    assert win.tabs.currentIndex() == 2
    for row in range(17):
        panel.point_combo.setCurrentIndex(row)
        panel.point_combo.activated.emit(row)
        wait(app, panel)
        panel.poll()
        panel.record_button.click()
        wait(app, panel)
    assert len(panel.project.points) == 17
    panel.finish_button.click()
    wait(app, panel)
    assert not panel.active
    assert win.tabs.isTabEnabled(0)
    assert [c.value for c in Connection.instances] == [700, 900]
    assert [c.mode for c in Connection.instances] == [0, 0]
    assert Connection.instances[0].mode_writes == [1, 0]
    assert Connection.instances[1].mode_writes == []
    path = tmp_path / 'calibration.json'
    monkeypatch.setattr('noise_detect.ui.dac_panel.QFileDialog.getSaveFileName', lambda *args: (str(path), ''))
    panel.save_button.click()
    assert path.exists() and not panel.dirty
    assert all(c.writes for c in Connection.instances)
    win.tabs.setCurrentIndex(0)
    assert win.tabs.currentIndex() == 0
    assert not panel.connected


def test_disconnect_restores_other_device_and_clears_stale_images(window):
    app, win, panel = window
    panel.begin_button.click()
    wait(app, panel)
    Connection.instances[1].fail_restore = True
    panel.previews[1].failed.emit('camera lost')
    wait(app, panel)
    assert not panel.active and not panel.connected
    assert panel.project.sessions[-1]['restore_errors']
    assert Connection.instances[0].value == 700
    assert not panel.record_button.isEnabled()
    assert all(label.text() == '未连接' for label in panel.image_labels)
    assert panel.dirty


def test_stale_stream_stops_session_even_without_camera_error_signal(window):
    app, win, panel = window
    panel.begin_button.click()
    wait(app, panel)
    panel.previews[0].sample_age = 3
    panel.poll()
    wait(app, panel)
    assert not panel.active and not panel.connected
    assert [c.value for c in Connection.instances] == [700, 900]
    assert panel.fault


def test_close_waits_for_restoration_before_destroying_window(window):
    app, win, panel = window
    panel.begin_button.click()
    wait(app, panel)
    assert win.close() is False
    wait(app, panel)
    assert not panel.active
    assert [c.value for c in Connection.instances] == [700, 900]
    assert win.close() is True


def test_unapplied_target_value_disables_recording(window):
    app, win, panel = window
    panel.begin_button.click()
    wait(app, panel)
    panel.poll()
    assert panel.record_button.isEnabled()
    panel.target_spin.setValue(100)
    panel.poll()
    assert not panel.record_button.isEnabled()
    panel.record_button.click()
    assert panel.project.points == ()
    panel.apply_button.click()
    wait(app, panel)
    panel.poll()
    panel.record_button.click()
    wait(app, panel)
    assert panel.project.points[0].y == 100


def test_rescan_failure_is_not_hidden_by_previous_restoration(window, monkeypatch):
    app, win, panel = window
    panel.begin_button.click()
    wait(app, panel)
    panel.cancel_button.click()
    wait(app, panel)
    win.close_button.click()
    def denied():
        raise RuntimeError('permission denied')
    monkeypatch.setattr('noise_detect.ui.dac_panel.discover_devices', denied)
    panel.scan_button.click()
    wait(app, panel)
    assert 'permission denied' in panel.status.text()
    assert panel.catalog == []


def test_residual_mode_can_be_explicitly_recovered_before_start(window):
    app, win, panel = window
    target, reference = Connection.instances
    target.mode = 1
    panel.begin_button.click()
    wait(app, panel)
    assert not panel.active
    assert '残留' in panel.status.text()
    assert target.writes == reference.writes == []
    panel.recover_mode_button.click()
    wait(app, panel)
    assert target.mode == reference.mode == 0
    assert [c.value for c in Connection.instances] == [700, 900]
    panel.poll()
    panel.begin_button.click()
    wait(app, panel)
    assert panel.active and target.mode == 1 and reference.mode == 0
    assert not panel.recover_mode_button.isEnabled()
    panel.cancel_button.click()
    wait(app, panel)
    assert target.mode == reference.mode == 0


def test_partial_mode_start_failure_keeps_session_evidence_in_ui(window, monkeypatch):
    app, win, panel = window
    target, reference = Connection.instances
    original = target.write_mode
    def lost_response(value):
        original(value)
        if value == 1:
            raise TimeoutError('reply lost')
    monkeypatch.setattr(target, 'write_mode', lost_response)
    panel.begin_button.click()
    wait(app, panel)
    assert not panel.active and panel.fault
    assert target.mode == reference.mode == 0
    assert panel.project.sessions[-1]['target_linear_verified'] is False
    assert panel.project.sessions[-1]['restore_errors'] == []
    assert 'reply lost' in panel.status.text()
    assert panel.dirty


def test_saved_project_from_different_devices_is_read_only(window):
    from noise_detect.dac.calibration import CalibrationProject
    app, win, panel = window
    panel.project = CalibrationProject('another-target', 'another-reference')
    panel.begin_button.click()
    wait(app, panel)
    assert not panel.active
    assert all(not c.writes for c in Connection.instances)
