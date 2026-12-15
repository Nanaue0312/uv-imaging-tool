import time

import pytest
from PySide6.QtCore import QObject, QSize, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QGroupBox, QMessageBox

from noise_detect.config import AppConfig
from noise_detect.dac.devices import DeviceDescriptor
from noise_detect.dac.session import BrightnessSample
from noise_detect.ui.dac_panel import DacPanel
from noise_detect.ui.main_window import MainWindow


class FakeFormat:
    def __init__(self, width, height, fps=30.0):
        self._size = QSize(width, height)
        self._fps = fps

    def resolution(self):
        return self._size

    def maxFrameRate(self):
        return self._fps


class Camera:
    def __init__(self, name, formats=((640, 480), (1280, 720))):
        self.name = name
        self._formats = formats

    def id(self):
        return self.name.encode()

    def description(self):
        return self.name

    def videoFormats(self):
        return [FakeFormat(w, h) for w, h in self._formats]


class Preview(QObject):
    failed = Signal(str)
    instances = []

    def __init__(self, device, parent, *, resolution=None):
        super().__init__(parent)
        self.device_id = device.id().decode()
        self.requested_resolution = resolution
        formats = [(f.resolution().width(), f.resolution().height()) for f in device.videoFormats()]
        if resolution is not None:
            self.resolution_matched = resolution in formats
            self.selected_resolution = resolution if self.resolution_matched else (formats[0] if formats else None)
        else:
            self.resolution_matched = True
            self.selected_resolution = formats[0] if formats else None
        self.actual_resolution = None
        self.simulated_actual_resolution = None
        self.closed = False
        self.sample_age = 0
        Preview.instances.append(self)

    def start(self):
        pass

    def take_latest(self):
        if self.closed:
            return None
        image = QImage(16, 16, QImage.Format.Format_RGB32)
        image.fill(0xff808080)
        self.actual_resolution = self.simulated_actual_resolution or self.selected_resolution or (16, 16)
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
    Preview.instances = []
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', lambda: [])
    monkeypatch.setattr('noise_detect.ui.main_window.QCameraDevice', Camera)
    monkeypatch.setattr('noise_detect.ui.main_window.QMediaDevices.videoInputs', lambda: cameras)
    monkeypatch.setattr('noise_detect.ui.dac_panel.CameraPreview', Preview)
    monkeypatch.setattr('noise_detect.ui.dac_panel.SetpointConnection', Connection)
    monkeypatch.setattr('noise_detect.ui.dac_panel.discover_devices', lambda: descriptors)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)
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
    path = tmp_path / 'dac-lut.zip'
    monkeypatch.setattr('noise_detect.ui.dac_panel.QFileDialog.getSaveFileName', lambda *args: (str(path), ''))
    panel.export_button.click()
    assert path.exists()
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


def test_switching_camera_pair_starts_fresh_without_project_identity_block(window):
    from noise_detect.dac.calibration import CalibrationProject, ManualPoint
    app, win, panel = window
    panel.project = CalibrationProject('another-target', 'another-reference')
    panel.project.record(ManualPoint(0, 123, 100.0, 100.0, '2026-01-01T00:00:00+00:00'))
    panel.render_project()
    panel.begin_button.click()
    wait(app, panel)
    assert panel.active
    assert panel.project.points == ()
    assert (panel.project.target_identity, panel.project.reference_identity) == ('serial:target', 'serial:reference')
    panel.cancel_button.click()
    wait(app, panel)


def test_clear_points_resets_recorded_points(window):
    app, win, panel = window
    panel.begin_button.click()
    wait(app, panel)
    panel.poll()
    panel.record_button.click()
    wait(app, panel)
    assert len(panel.project.points) == 1
    panel.cancel_button.click()
    wait(app, panel)
    assert panel.clear_button.isEnabled()
    assert panel.export_button.isEnabled()
    panel.clear_button.click()
    assert panel.project is None
    assert not panel.clear_button.isEnabled()
    assert not panel.export_button.isEnabled()


def _select_combo_data(combo, target_data):
    index = next(i for i in range(combo.count()) if combo.itemData(i) == target_data)
    combo.setCurrentIndex(index)


def test_reference_resolution_options_persistence_and_invalidation():
    QApplication.instance() or QApplication([])
    panel = DacPanel()
    try:
        cam_a = Camera('ref-a', ((1280, 720), (640, 480), (640, 480)))
        cam_b = Camera('ref-b', ((1920, 1080),))
        cam_empty = Camera('ref-empty', ())
        assert not panel.reference_resolution_combo.isEnabled()
        assert '参考设备' in panel.reference_resolution_status.text()

        panel.set_cameras([cam_a, cam_b, cam_empty])
        panel.reference_combo.setCurrentIndex(1)
        combo = panel.reference_resolution_combo
        assert combo.isEnabled()
        assert [combo.itemData(i) for i in range(combo.count())] == [None, (640, 480), (1280, 720)]
        assert combo.itemText(0) == '设备默认'

        _select_combo_data(combo, (1280, 720))
        panel.reference_combo.setCurrentIndex(2)
        assert [combo.itemData(i) for i in range(combo.count())] == [None, (1920, 1080)]
        assert combo.currentData() is None

        panel.reference_combo.setCurrentIndex(1)
        assert combo.currentData() == (1280, 720)

        # Refresh with unchanged formats preserves per-device selection.
        cam_a_refreshed = Camera('ref-a', ((640, 480), (1280, 720)))
        panel.set_cameras([cam_a_refreshed, cam_b, cam_empty])
        assert combo.currentData() == (1280, 720)

        # Refresh removing previously chosen format clears it back to 设备默认.
        cam_a_shrunk = Camera('ref-a', ((640, 480),))
        panel.set_cameras([cam_a_shrunk, cam_b, cam_empty])
        assert combo.currentData() is None
        assert [combo.itemData(i) for i in range(combo.count())] == [None, (640, 480)]

        # Re-adding the old format does not resurrect the invalidated choice.
        panel.set_cameras([Camera('ref-a', ((640, 480), (1280, 720))), cam_b, cam_empty])
        assert combo.currentData() is None

        # Camera reporting no supported formats disables combo and shows warning status.
        panel.reference_combo.setCurrentIndex(3)
        assert not combo.isEnabled()
        assert combo.count() == 1
        assert '设备默认' in panel.reference_resolution_status.text()
    finally:
        panel.close()


def test_target_and_reference_resolutions_forwarded_and_locked_during_session(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    target_cam = Camera('target', ((640, 480), (1920, 1080)))
    ref_cam = Camera('reference', ((640, 480), (1280, 720)))
    descriptors = [DeviceDescriptor(c.name, c.name, c.name, 'serial:' + c.name, c.name) for c in (target_cam, ref_cam)]
    Connection.instances = []
    Preview.instances = []
    monkeypatch.setattr('noise_detect.ui.dac_panel.CameraPreview', Preview)
    monkeypatch.setattr('noise_detect.ui.dac_panel.SetpointConnection', Connection)
    monkeypatch.setattr('noise_detect.ui.dac_panel.discover_devices', lambda: descriptors)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)

    panel = DacPanel()
    try:
        panel.set_cameras([target_cam, ref_cam])
        panel.scan_button.click()
        wait(app, panel)
        panel.reference_combo.setCurrentIndex(2)
        _select_combo_data(panel.reference_resolution_combo, (1280, 720))
        assert panel.reference_resolution_combo.isEnabled()

        panel.open_target(target_cam, target_resolution=(1920, 1080))
        assert len(Preview.instances) == 2
        assert Preview.instances[0].device_id == 'reference'
        assert Preview.instances[0].requested_resolution == (1280, 720)
        assert Preview.instances[1].device_id == 'target'
        assert Preview.instances[1].requested_resolution == (1920, 1080)

        # Locked while connected
        assert not panel.reference_resolution_combo.isEnabled()
        assert '等待' in panel.preview_resolution_labels[0].text()
        assert '等待' in panel.preview_resolution_labels[1].text()

        panel.poll()
        assert '1280 × 720' in panel.preview_resolution_labels[0].text()
        assert '已匹配所选' in panel.preview_resolution_labels[0].text()
        assert '1920 × 1080' in panel.preview_resolution_labels[1].text()
        assert '已匹配所选' in panel.preview_resolution_labels[1].text()
        assert '1280 × 720' in panel.reference_resolution_status.text()
        assert '已采用所选分辨率' in panel.reference_resolution_status.text()

        # Locked while active calibration session runs
        panel.begin_button.click()
        wait(app, panel)
        assert panel.active
        assert not panel.reference_resolution_combo.isEnabled()
        panel.cancel_button.click()
        wait(app, panel)

        # Locked while busy even if disconnected
        panel.close_connection()
        assert panel.reference_resolution_combo.isEnabled()
        assert panel.preview_resolution_labels[0].text() == '分辨率：未连接'
        assert panel.preview_resolution_labels[1].text() == '分辨率：未连接'

        panel.job = object()
        panel.refresh()
        assert not panel.reference_resolution_combo.isEnabled()
        assert '暂不可更改' in panel.reference_resolution_status.text()
        panel.job = None
        panel.refresh()
        assert panel.reference_resolution_combo.isEnabled()
    finally:
        if panel.active:
            panel.cancel_button.click()
            wait(app, panel)
        panel.close_connection()
        panel.close()


def test_preview_resolution_mismatch_and_fallback_status(monkeypatch):
    app = QApplication.instance() or QApplication([])
    target_cam = Camera('target', ((640, 480), (1280, 720)))
    ref_cam = Camera('reference', ((640, 480), (1280, 720)))
    descriptors = [DeviceDescriptor(c.name, c.name, c.name, 'serial:' + c.name, c.name) for c in (target_cam, ref_cam)]
    Connection.instances = []
    Preview.instances = []
    monkeypatch.setattr('noise_detect.ui.dac_panel.CameraPreview', Preview)
    monkeypatch.setattr('noise_detect.ui.dac_panel.SetpointConnection', Connection)
    monkeypatch.setattr('noise_detect.ui.dac_panel.discover_devices', lambda: descriptors)

    panel = DacPanel()
    try:
        panel.set_cameras([target_cam, ref_cam])
        panel.scan_button.click()
        wait(app, panel)
        panel.reference_combo.setCurrentIndex(2)
        _select_combo_data(panel.reference_resolution_combo, (1280, 720))

        # Case 1: requested target resolution is not declared in device formats
        panel.open_target(target_cam, target_resolution=(1920, 1080))
        assert '未匹配' in panel.status.text()
        assert '未匹配' in panel.preview_resolution_labels[1].text()

        # Case 2: reference device declared (1280, 720) but delivers (640, 480) frames
        Preview.instances[0].simulated_actual_resolution = (640, 480)
        panel.poll()
        assert '640 × 480' in panel.preview_resolution_labels[0].text()
        assert '未采用所选 1280 × 720' in panel.preview_resolution_labels[0].text()
        assert '未采用所选 1280 × 720' in panel.reference_resolution_status.text()
        assert '640 × 480' in panel.preview_resolution_labels[1].text()
        assert '未采用所选 1920 × 1080' in panel.preview_resolution_labels[1].text()
    finally:
        panel.close_connection()
        panel.close()


def test_dac_panel_labels_follow_glossary_and_formal_wording(window):
    _app, _win, panel = window
    titles = [group.title() for group in panel.findChildren(QGroupBox)]
    assert '双相机配置与结果导出' in titles
    assert '人工亮度标定控制' in titles
    assert panel.begin_button.text() == '开始标定'
    assert panel.clear_button.text() == '清空标定点'
    assert panel.apply_button.text() == '应用输出码'
    assert panel.record_button.text() == '记录 / 更新标定点'
    assert panel.export_button.text() == '导出 LUT (ZIP)'
    assert not hasattr(panel, 'new_button')
    assert not hasattr(panel, 'load_button')
    assert not hasattr(panel, 'save_button')
    headers = [panel.table.horizontalHeaderItem(i).text() for i in range(4)]
    assert headers == ['设定值 x', '输出码 y', '参考亮度', '目标亮度']
    assert '整幅平均灰度' in panel.brightness_label.text()
