import json
import time
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from noise_detect.defects.marking import MarkerProject
from noise_detect.ui.marker_canvas import MarkerCanvas
from noise_detect.ui.marker_panel import MarkerPanel


@pytest.fixture(autouse=True)
def opencv_external_device_boundary(monkeypatch):
    monkeypatch.setenv('NOISE_DETECT_RTSP_DECODER', 'opencv')


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


def test_canvas_maps_view_pixels_and_ignores_margins(app):
    project = MarkerProject(np.zeros((1080, 1920, 3), np.uint8))
    canvas = MarkerCanvas()
    canvas.resize(800, 600)
    canvas.show()
    canvas.set_project(project)
    canvas.fit_image()
    app.processEvents()
    point = canvas.mapFromScene(QPointF(100.5, 200.5))
    expected = canvas.pixel_at(point)
    assert expected is not None
    QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert project.document.marks == {expected: 1}
    canvas.scale(8, 8)
    canvas.centerOn(100.5, 200.5)
    point = canvas.mapFromScene(QPointF(100.5, 200.5))
    assert canvas.pixel_at(point) == (100, 200)
    canvas.mark_type = 0
    QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert project.document.marks[(100, 200)] == 0
    canvas.fit_image()
    outside = canvas.mapFromScene(QPointF(-10, -10))
    assert canvas.pixel_at(outside) is None
    canvas.close()


def test_marker_panel_only_freezes_1080p_and_takes_an_independent_copy(app):
    panel = MarkerPanel()
    assert not panel.manual_toggle.isChecked()
    panel.manual_toggle.click()
    panel.set_preview(np.zeros((720, 1280, 3), np.uint8))
    assert not panel.freeze_button.isEnabled()
    assert not panel.capture_button.isEnabled()
    assert '仅支持预览' in panel.status_label.text()
    assert '1920 × 1080' in panel.status_label.text()
    frame = np.zeros((1080, 1920, 3), np.uint8)
    panel.set_preview(frame)
    assert panel.freeze_button.isEnabled()
    assert panel.capture_button.isEnabled()
    assert '1920 × 1080' in panel.status_label.text()
    panel.freeze_button.click()
    assert panel.project is not None
    frame[:] = 255
    assert panel.project.frame[0, 0].tolist() == [0, 0, 0]
    assert not panel.has_unexported_marks()
    panel.deleteLater()


def test_real_worker_dataset_preview_keeps_camera_until_leaving_tab(app, tmp_path, monkeypatch):
    import cv2
    import time
    from PySide6.QtWidgets import QMessageBox
    from noise_detect.config import AppConfig
    from noise_detect.ui.main_window import MainWindow
    class Camera:
        released = False
        def isOpened(self): return True
        def get(self, prop):
            return {cv2.CAP_PROP_FPS: 30, cv2.CAP_PROP_FRAME_WIDTH: 1920, cv2.CAP_PROP_FRAME_HEIGHT: 1080}.get(prop, 0)
        def read(self):
            time.sleep(0.005)
            return True, np.full((1080, 1920, 3), 17, np.uint8)
        def release(self): self.released = True
    camera = Camera()
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', lambda: [])
    monkeypatch.setattr(cv2, 'VideoCapture', lambda *args: camera)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Discard)
    window = MainWindow()
    window.tabs.setCurrentIndex(1)
    window.source_combo.setCurrentIndex(1)
    window.rtsp_url_edit.setText('rtsp://example.test/live')
    window.open_button.click()
    deadline = time.monotonic() + 3
    while not window.marker_panel.capture_button.isEnabled() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert window.marker_panel.capture_button.isEnabled()
    assert window.worker is not None and not camera.released
    assert window.marker_panel.source_kind == 'rtsp'
    assert window.marker_panel.source_identity == 'RTSP example.test'
    window.tabs.setCurrentIndex(0)
    assert window.worker is None and camera.released
    window.close()


def test_main_window_dataset_completion_preserves_preview(app, tmp_path, monkeypatch):
    import cv2
    import time
    from PySide6.QtWidgets import QMessageBox
    from noise_detect.config import AppConfig
    from noise_detect.ui.main_window import MainWindow

    class Camera:
        released = False
        def isOpened(self): return True
        def get(self, prop):
            return 30 if prop == cv2.CAP_PROP_FPS else 1920
        def read(self):
            time.sleep(0.025)
            return True, np.full((1080, 1920, 3), 42, np.uint8)
        def release(self): self.released = True

    camera = Camera()
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', lambda: [])
    monkeypatch.setattr(cv2, 'VideoCapture', lambda *args: camera)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Discard)
    window = MainWindow()
    window.tabs.setCurrentIndex(1)
    window.source_combo.setCurrentIndex(1)
    window.rtsp_url_edit.setText('rtsp://example.test/live')
    window.open_button.click()
    panel = window.marker_panel
    try:
        deadline = time.monotonic() + 3
        while not panel.capture_button.isEnabled() and time.monotonic() < deadline:
            QTest.qWait(10)
        assert panel.capture_button.isEnabled()
        panel.start_capture(tmp_path / 'capture')
        capture = panel.frame_capture
        # Wait for actual arrivals rather than assuming a loaded runner can
        # acquire two 1080p frames inside an arbitrary 150 ms window.
        deadline = time.monotonic() + 3
        while capture.stats()['accepted_frames'] < 5 and time.monotonic() < deadline:
            QTest.qWait(10)
        assert capture.stats()['accepted_frames'] >= 5
        capture.deadline = time.monotonic()
        deadline = time.monotonic() + 3
        while panel.frame_capture is not None and time.monotonic() < deadline:
            QTest.qWait(10)
        assert panel.frame_capture is None
        assert panel.datasets == [tmp_path / 'capture']
        assert (panel.datasets[0] / 'capture.json').is_file()
        assert not camera.released and window.worker is not None
        assert panel.capture_button.isEnabled()
    finally:
        if panel.frame_capture is not None:
            panel.stop_capture()
            panel.frame_capture.wait(3000)
            app.processEvents()
        window.close()


def test_main_window_tabs_are_exclusive_and_dirty_cancel_keeps_tab(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from noise_detect.config import AppConfig
    from noise_detect.ui.main_window import MainWindow
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', lambda: [])
    window = MainWindow()
    assert window.tabs.count() == 3
    window.tabs.setCurrentIndex(1)
    assert not window.start_button.isEnabled()
    assert not window.analyze_video_button.isEnabled()
    window.marker_panel.set_preview(np.zeros((1080, 1920, 3), np.uint8))
    # Completed acquisitions are on disk: leaving the page needs no CAL export prompt.
    assert window.marker_panel.confirm_discard()
    window.tabs.setCurrentIndex(0)
    assert window.tabs.currentIndex() == 0
    window.close()


def test_canvas_line_drag_is_single_undo_and_delete_is_exact(app):
    project = MarkerProject(np.zeros((1080, 1920, 3), np.uint8))
    canvas = MarkerCanvas()
    canvas.resize(800, 600)
    canvas.show()
    canvas.set_project(project)
    canvas.resetTransform()
    canvas.scale(8, 8)
    canvas.centerOn(100, 100)
    canvas.mode = 'line'
    start = canvas.mapFromScene(QPointF(100.5, 100.5))
    end = canvas.mapFromScene(QPointF(103.5, 102.5))
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(canvas.viewport(), end)
    QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=end)
    assert project.document.marks == {(100, 100): 1, (101, 101): 1, (102, 101): 1, (103, 102): 1}
    project.document.undo()
    assert project.document.marks == {}
    project.document.redo()
    canvas.mode = 'delete'
    adjacent = canvas.mapFromScene(QPointF(100.5, 101.5))
    QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=adjacent)
    assert len(project.document.marks) == 4
    QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    assert len(project.document.marks) == 3
    canvas.close()


def test_brush_drag_clips_edges_and_is_single_undo(app):
    project = MarkerProject(np.zeros((1080, 1920, 3), np.uint8))
    canvas = MarkerCanvas()
    canvas.resize(800, 600)
    canvas.show()
    canvas.set_project(project)
    canvas.resetTransform()
    canvas.scale(8, 8)
    canvas.centerOn(0, 0)
    canvas.mode = 'brush'
    canvas.brush_radius = 2
    canvas.mark_type = 0
    start = canvas.mapFromScene(QPointF(0.5, 0.5))
    end = canvas.mapFromScene(QPointF(5.5, 0.5))
    QTest.mousePress(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(canvas.viewport(), end)
    QTest.mouseRelease(canvas.viewport(), Qt.MouseButton.LeftButton, pos=end)
    marks = project.document.marks
    assert all((x, 0) in marks for x in range(8))
    assert (0, 2) in marks
    assert (0, 3) not in marks
    assert all(x >= 0 and y >= 0 and kind == 0 for (x, y), kind in marks.items())
    project.document.undo()
    assert project.document.marks == {}
    project.document.redo()
    assert project.document.marks == marks
    canvas.close()


def test_gallery_shares_document_history_and_failed_image_switch_is_atomic(app, tmp_path, monkeypatch):
    from noise_detect.camera.frames import FramePacket
    from noise_detect.defects.frame_capture import FrameCapture
    from PySide6.QtWidgets import QMessageBox
    capture = FrameCapture(tmp_path / 'frames', 10, source_kind='usb', source_identity=None)
    for index in (1, 2):
        capture.submit(FramePacket(index, capture.started_at, np.full((1080, 1920, 3), index, np.uint8), 30))
    capture.finish()
    capture.run()
    panel = MarkerPanel()
    panel.open_capture(capture.directory)
    document = panel.project.document
    document.mark([(10, 20)], 0)
    panel.frame_combo.setCurrentIndex(1)
    assert panel.project.document is document
    assert panel.project.frame[0, 0].tolist() == [2, 2, 2]
    panel.edit_history(False)
    assert document.marks == {}
    panel.edit_history(True)
    assert document.marks == {(10, 20): 0}
    (capture.directory / 'frame-000001.bmp').unlink()
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: None)
    panel.frame_combo.setCurrentIndex(0)
    assert panel.frame_combo.currentIndex() == 1
    assert panel.project.document is document
    assert panel.project.frame[0, 0].tolist() == [2, 2, 2]
    panel.deleteLater()


def test_batch_ui_finishes_and_switches_to_gallery(app, tmp_path):
    from noise_detect.camera.frames import FramePacket
    panel = MarkerPanel()
    panel.set_preview(np.zeros((1080, 1920, 3), np.uint8))
    panel.start_capture(tmp_path / 'capture')
    capture = panel.frame_capture
    assert capture is not None
    assert not panel.freeze_button.isEnabled()
    assert not panel.open_capture_button.isEnabled()
    capture.submit(FramePacket(1, capture.started_at, np.zeros((1080, 1920, 3), np.uint8), 30))
    panel.stop_capture()
    assert capture.wait(2000)
    app.processEvents()
    assert panel.frame_capture is None
    assert panel.frame_combo.count() == 1
    assert panel.stack.currentWidget() is panel.canvas
    assert panel.open_capture_button.isEnabled()
    panel.deleteLater()


def test_cancelled_cal_export_and_failed_replacement_preserve_hard_marks(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    panel = MarkerPanel(output_root=tmp_path)
    panel.set_source('usb', 'camera-1', 'Camera')
    panel.set_preview(np.zeros((1080, 1920, 3), np.uint8))
    panel.freeze()
    panel.project.document.mark([(1, 2)], 0)
    original = panel.project
    with pytest.raises(OSError):
        panel.open_capture(tmp_path)
    assert panel.project is original
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *args: ('', ''))
    panel.export_interactive()
    assert panel.has_unexported_marks()
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Cancel)
    assert not panel.begin_preview()
    assert panel.project.document.marks == {(1, 2): 0}
    path = tmp_path / 'points.cal'
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *args: (str(path), ''))
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)
    panel.export_interactive()
    assert path.read_text().endswith('1 2 0\n')
    assert not panel.has_unexported_marks()
    panel.project.document.mark([(8, 7)], 1)
    assert panel.has_unexported_marks()
    panel.edit_history(False)
    assert not panel.has_unexported_marks()
    panel.deleteLater()


def test_main_window_background_recording_finishes_and_keeps_artifacts(app, tmp_path, monkeypatch):
    import cv2
    import time
    from noise_detect.config import AppConfig
    from noise_detect.ui.main_window import MainWindow
    from noise_detect.ui.results_dialog import ResultsDialog
    class Camera:
        def isOpened(self): return True
        def get(self, prop): return 30.0 if prop == cv2.CAP_PROP_FPS else 32.0
        def read(self):
            time.sleep(0.005)
            return True, np.zeros((32, 32, 3), np.uint8)
        def release(self): pass
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', lambda: [])
    monkeypatch.setattr(cv2, 'VideoCapture', lambda *args: Camera())
    monkeypatch.setattr(ResultsDialog, 'exec', lambda *args: 0)
    window = MainWindow()
    window.source_combo.setCurrentIndex(1)
    window.rtsp_url_edit.setText('rtsp://user:secret@example.test/live')
    window.open_button.click()
    deadline = time.monotonic() + 3
    while window.source_fps == 0 and time.monotonic() < deadline:
        QTest.qWait(10)
    window.start_button.click()
    recorder = window.recorder
    assert recorder is not None
    deadline = time.monotonic() + 3
    while recorder.written_count < 3 and time.monotonic() < deadline:
        QTest.qWait(10)
    window.stop_button.click()
    deadline = time.monotonic() + 3
    while window.recorder is not None and time.monotonic() < deadline:
        QTest.qWait(10)
    assert window.recorder is None
    assert window.session is None
    assert window.last_results_path.exists()
    assert recorder.summary.total_frames > 0
    assert 'secret' not in recorder.session.session_path.read_text()
    window.close()


def test_close_event_checks_marker_discard_before_closing_dac_connection(app, tmp_path, monkeypatch):
    from PySide6.QtGui import QCloseEvent
    from noise_detect.config import AppConfig
    from noise_detect.ui.main_window import MainWindow

    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', lambda: [])
    monkeypatch.setattr('noise_detect.ui.main_window.QMediaDevices.videoInputs', lambda: [])
    window = MainWindow()
    close_calls = []
    monkeypatch.setattr(window.dac_panel, 'confirm_close', lambda: True)
    monkeypatch.setattr(window.dac_panel, 'close_connection', lambda: close_calls.append('closed'))
    monkeypatch.setattr(window.marker_panel, 'confirm_discard', lambda: False)

    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert close_calls == []

    monkeypatch.setattr(window.marker_panel, 'confirm_discard', lambda: True)
    event2 = QCloseEvent()
    window.closeEvent(event2)
    assert event2.isAccepted()
    assert close_calls == ['closed']
    window.close()


def test_marker_capture_locks_source_controls_and_clears_before_signal(app, tmp_path, monkeypatch):
    from noise_detect.camera.frames import FramePacket
    from noise_detect.config import AppConfig
    from noise_detect.ui.main_window import MainWindow

    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', lambda: [])
    monkeypatch.setattr('noise_detect.ui.main_window.QMediaDevices.videoInputs', lambda: [])
    window = MainWindow()
    window.tabs.setCurrentIndex(1)
    window.source_combo.setCurrentIndex(1)
    window.rtsp_url_edit.setText('rtsp://example.test/live')
    panel = window.marker_panel
    panel.set_preview(np.zeros((1080, 1920, 3), np.uint8))

    observed_during_signal = []
    panel.capture_changed.connect(lambda value: observed_during_signal.append((value, panel.frame_capture)))

    panel.start_capture(tmp_path / 'capture')
    assert not window.open_button.isEnabled()
    assert not window.source_combo.isEnabled()
    capture = panel.frame_capture
    capture.submit(FramePacket(1, capture.started_at, np.zeros((1080, 1920, 3), np.uint8), 30))
    panel.stop_capture()
    assert capture.wait(2000)
    app.processEvents()
    assert observed_during_signal[-1] == (None, None)
    assert window.open_button.isEnabled()
    assert window.source_combo.isEnabled()
    window.close()


def scan_result(deployable=True):
    from noise_detect.defects.flatfield import Candidate, FlatfieldAsset, ScanResult
    coords = np.array([50, 70], np.int32)
    asset = FlatfieldAsset(1920, 1080, 'decoded-full', 'camera-1', 'usb', True,
                           coords, coords, np.array([1.2, 1.1], np.float32), np.zeros(2, np.float32),
                           coords * 1921)
    candidates = tuple(Candidate(x, x, kind, (20., 80., 160.), (25., 92., 180.), 0.9, 'test evidence')
                       for x, kind in [(10, 'bright'), (20, 'dark'), (50, 'soft'), (70, 'soft'), (60, 'review')])
    return ScanResult(candidates, asset, deployable, (), 'camera-1')


def test_review_click_never_marks_and_only_selected_candidates_merge(app, tmp_path):
    from types import SimpleNamespace
    from noise_detect.ui.flatfield_scan_dialog import ScanDialog
    from noise_detect.ui.flatfield_replay_dialog import ReplayDialog
    from noise_detect.defects.flatfield import load_asset
    rgb = np.zeros((1080, 1920, 3), np.uint8)
    p = MarkerProject(rgb, source_identity='camera-1')
    p.document.mark([(30, 40)], 1)
    d = ScanDialog(None, p)
    d.directories = tuple(tmp_path / c for c in 'lmh')
    d.show()
    d.finished_scan(SimpleNamespace(error=None, cancelled=False, result=(scan_result(), rgb)))
    assert not d.table.item(4, 0).flags() & Qt.ItemFlag.ItemIsUserCheckable
    assert not any(d.table.item(i, 0).checkState() == Qt.CheckState.Checked for i in range(5))
    d.canvas.resetTransform(); d.canvas.scale(3, 3); d.canvas.centerOn(50.5, 50.5)
    point = d.canvas.mapFromScene(QPointF(50.5, 50.5))
    QTest.mouseClick(d.canvas.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert d.table.currentRow() == 2
    assert 'test evidence' in d.detail.text() and '80.0/92.0' in d.detail.text()
    assert p.document.marks == {(30, 40): 1}
    for i in (0, 1, 2):
        d.table.item(i, 0).setCheckState(Qt.CheckState.Checked)
    d.merge()
    assert p.document.marks == {(30, 40): 1, (10, 10): 1, (20, 20): 0}
    p.document.undo()
    assert p.document.marks == {(30, 40): 1}
    path = tmp_path / 'selection.npz'
    path.write_bytes(p.scan.asset)
    replay = ReplayDialog(None, load_asset(path), d.directories)
    assert list(replay.asset.x) == [50]
    assert not replay.preview_button.isEnabled()
    replay.confirm.setChecked(True)
    assert replay.preview_button.isEnabled()
    replay.close(); d.close()


def test_merge_rejects_preview_conflicts_and_preserves_prior_soft_fit():
    from noise_detect.defects.marking import ScanRecord
    from noise_detect.ui.flatfield_scan_dialog import merge_review
    rgb = np.zeros((1080, 1920, 3), np.uint8)
    p = MarkerProject(rgb, source_identity='camera-1')
    previous = ScanRecord(('old-low', 'old-mid', 'old-high'), b'old package', soft_export='old.npz')
    p.scan = previous
    dirs = ('low', 'mid', 'high')
    with pytest.raises(ValueError):
        merge_review(p, scan_result(False), rgb, dirs, [0])
    p.document.mark([(10, 10)], 0)
    with pytest.raises(ValueError, match='冲突'):
        merge_review(p, scan_result(), rgb, dirs, [0, 1, 2])
    assert p.scan is previous and p.document.marks == {(10, 10): 0} and not p.native_confirmed
    with pytest.raises(ValueError):
        merge_review(p, scan_result(), rgb, dirs, [4])
    merge_review(p, scan_result(), rgb, dirs, [1])
    assert p.document.marks == {(10, 10): 0, (20, 20): 0}
    assert p.scan.directories == dirs and p.scan.asset_directories == previous.directories
    assert p.scan.asset == previous.asset and p.scan.soft_export == previous.soft_export


def test_cancelled_worker_never_publishes_even_if_compute_finishes(app, monkeypatch, tmp_path):
    import threading
    from noise_detect.ui import flatfield_scan_dialog as module
    rgb = np.zeros((1080, 1920, 3), np.uint8)
    release = threading.Event()
    def scan(*args, **kwargs):
        assert release.wait(3)
        return scan_result()
    monkeypatch.setattr(module.ff, 'scan_capture_dirs', scan)
    monkeypatch.setattr(module, 'reference_frame', lambda _: rgb)
    d = module.ScanDialog(None, None)
    for path, label in zip(d.paths, 'lmh'):
        path.setText(str(tmp_path / label))
    d.scan()
    assert d.job is not None and not d.inputs.isEnabled()
    d.reject(); release.set()
    assert d.job.wait(3000)
    app.processEvents()
    assert d.result is None and not d.merge_button.isEnabled() and d.inputs.isEnabled()
    d.close()


def test_pc_batch_writes_separate_lossless_files_and_checks_origin(tmp_path):
    import cv2
    import json
    from noise_detect.ui.flatfield_replay_dialog import batch_replay
    source = tmp_path / 'input'; source.mkdir()
    path = source / 'independent.png'
    data = cv2.imencode('.png', np.full((1080, 1920, 3), 100, np.uint8))[1].tobytes()
    path.write_bytes(data)
    asset = scan_result().asset
    out = tmp_path / 'corrected'
    assert batch_replay([path], asset, set(), out, lambda: False) == 1
    assert path.read_bytes() == data
    rgb = cv2.imdecode(np.frombuffer(next(out.iterdir()).read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    assert rgb[50, 50, 0] == 120 and rgb[49, 49, 0] == 100
    with pytest.raises(FileExistsError):
        batch_replay([path], asset, set(), source, lambda: False)
    with pytest.raises(ValueError, match='拟合'):
        batch_replay([path], asset, {source}, tmp_path / 'invalid', lambda: False)
    (source / 'capture.json').write_text(json.dumps({'source_identity': 'different-device'}))
    with pytest.raises(ValueError, match='设备'):
        batch_replay([path], asset, set(), tmp_path / 'mismatch', lambda: False)


def test_deployment_is_separate_and_requires_explicit_geometry(app, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from noise_detect.ui import adb_deploy_dialog
    panel = MarkerPanel()
    panel.source_identity = 'camera-1'
    panel.set_preview(np.zeros((1080, 1920, 3), np.uint8)); panel.freeze()
    assert panel.deploy_button.isEnabled()  # Region-only NPZ does not require hard marks.
    panel.project.document.mark([(1, 2)], 1); panel.canvas.refresh_marks()
    calls = []
    monkeypatch.setattr(adb_deploy_dialog, 'open_deploy_dialog', lambda *args: calls.append(args))
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.No)
    panel.deploy_button.click()
    assert not calls and not panel.project.native_confirmed
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)
    panel.deploy_button.click()
    assert calls == [(panel, {(1, 2): 1}, 'camera-1')]
    panel.close()


def test_region_only_deployment_from_active_or_external_file(app, tmp_path, monkeypatch):
    from noise_detect.defects.flatfield import save_asset
    from noise_detect.ui import adb_deploy_dialog
    panel = MarkerPanel(output_root=tmp_path)
    calls = []
    monkeypatch.setattr(adb_deploy_dialog, 'open_deploy_dialog', lambda *args: calls.append(args))
    panel.deploy_button.click()
    assert calls == [(panel, {}, None)]
    panel.set_source('usb', 'camera-1', 'Camera')
    path = tmp_path / 'external.npz'
    save_asset(path, scan_result().asset)
    panel.load_external_asset(path)
    panel.deploy_button.click()
    assert calls[-1] == (panel, {}, 'camera-1', path.read_bytes())
    panel.close()


def test_legacy_manual_export_warns_and_preserves_original(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    panel = MarkerPanel()
    panel.source_kind = 'rtsp'
    panel.set_preview(np.zeros((1080, 1920, 3), np.uint8)); panel.freeze()
    panel.project.document.mark([(7, 9)], 0); panel.canvas.refresh_marks()
    assert not panel.deploy_button.isEnabled()
    path = tmp_path / 'points.cal'; path.write_bytes(b'previous')
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *a: (str(path), ''))
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.StandardButton.No)
    panel.export_interactive()
    assert path.read_bytes() == b'previous'
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.StandardButton.Yes)
    panel.export_interactive()
    assert path.read_text().endswith('7 9 0\n')
    assert next(tmp_path.glob('*.bak')).read_bytes() == b'previous'
    assert not panel.project.native_confirmed and not panel.deploy_button.isEnabled()
    panel.close()


def capture_level(panel, level, rgb, *, abort=False):
    """Supply camera packets to the real writer; let its finished signal update the UI."""
    from noise_detect.camera.frames import FramePacket
    panel.set_preview(rgb)
    panel.level_buttons[level].click()
    capture = panel.frame_capture
    assert capture is not None
    try:
        for i in range(1 if abort else 5):
            assert capture.submit(FramePacket(i + 1, capture.started_at + i / 30, rgb, 30))
    finally:
        if abort:
            panel.stop_capture()
        else:
            capture.deadline = time.monotonic()
        assert capture.wait(10000)
    directory = capture.directory
    QApplication.processEvents()
    assert panel.frame_capture is None
    return directory


def test_three_levels_to_reviewed_package_and_live_verification(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox
    from noise_detect.defects.frame_capture import read_frame
    from noise_detect.defects.flatfield import load_asset
    from noise_detect.ui.flatfield_scan_dialog import ScanDialog

    panel = MarkerPanel(output_root=tmp_path)
    panel.set_source('usb', 'camera-1', 'Camera')
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *a: pytest.fail('unexpected folder chooser'))
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.StandardButton.Yes)
    for level, brightness in zip(('low', 'mid', 'high'), (40, 100, 200)):
        rgb = np.full((1080, 1920, 3), brightness, np.uint8)
        rgb[48:57, 68:77] = round(brightness * .7)
        rgb[90, 80] = 250
        directory = capture_level(panel, level, rgb)
        assert directory == panel.task_directory / level
        assert panel.level_paths[level] == directory
        meta = json.loads((directory / 'capture.json').read_text(encoding='utf-8'))
        assert meta['error'] is None and meta['source_identity'] == 'camera-1'
        assert len(meta['frames']) == 5
        assert panel.freeze_button.isEnabled()  # Each level returns to the same live preview.
    task = panel.task_directory
    assert task.parent == tmp_path and task.name.startswith('Camera_')

    def review(dialog):
        assert [Path(field.text()) for field in dialog.paths] == [task / k for k in ('low', 'mid', 'high')]
        dialog.geometry.setChecked(True)
        dialog.scan_button.click()
        assert dialog.job is not None and dialog.job.wait(60000)
        app.processEvents()
        assert dialog.merge_button.isEnabled(), dialog.status.text()
        kinds = {c.kind for c in dialog.result.candidates}
        assert {'soft', 'bright'} <= kinds
        dialog.all_button.click()
        dialog.merge_button.click()
        return QDialog.result(dialog)

    monkeypatch.setattr(ScanDialog, 'exec', review)
    panel.scan_interactive()
    package = task / 'run-001' / 'flatfield.npz'
    assert panel.current_asset_path == package
    assert load_asset(package).source_identity == 'camera-1'
    package_bytes = package.read_bytes()
    assert panel.project.document.marks[(80, 90)] == 1 and panel.has_unexported_marks()

    # A newly arrived frame, not the last fitting image or a cached preview, is evidence.
    panel.preview_label.setFixedSize(1920, 1080)  # Sample the displayed comparison at native scale.
    frame = np.full((1080, 1920, 3), 150, np.uint8)
    frame[48:57, 68:77] = (107, 105, 103)
    panel.set_preview(rgb)
    panel.request_verification()
    original = package.parent / 'verify' / '000001-original.png'
    panel.set_preview(rgb, captured_at=0.)  # A delayed delivery of a pre-request packet is not independent.
    assert not original.exists()
    panel.set_preview(frame)
    assert panel.verification_path == original
    np.testing.assert_array_equal(read_frame(original), frame)
    before, after = panel.verification_frames
    np.testing.assert_array_equal(before, frame)
    assert after[52, 72, 1] > before[52, 72, 1]
    assert after[10, 10].tolist() == before[10, 10].tolist()
    for checked, expected in ((True, after), (False, before)):
        panel.verification_toggle.setChecked(checked)
        displayed = panel.preview_label.pixmap().toImage()
        assert displayed.pixelColor(72, 52).getRgb()[:3] == tuple(expected[52, 72])
    panel.save_corrected_button.click()
    np.testing.assert_array_equal(read_frame(original.with_name('000001-corrected.png')), after)
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: pytest.fail('unchanged connection already confirmed'))
    panel.verify_button.click()  # Repeat directly from comparison without reopening the camera.
    panel.set_preview(frame)
    assert panel.verification_path == original.with_name('000002-original.png')
    panel.continue_button.click()
    assert panel.stack.currentWidget() is panel.preview_label and panel.verification_frames is None
    assert package.read_bytes() == package_bytes
    assert panel.has_unexported_marks()
    assert not list(tmp_path.rglob('project.json')) and not list(tmp_path.rglob('frame-*.png'))
    panel.close()


def test_incomplete_recapture_preserves_last_good_level_and_manifest(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    panel = MarkerPanel(output_root=tmp_path)
    panel.set_source('usb', 'camera-1', 'Camera')
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.StandardButton.Yes)
    rgb = np.full((1080, 1920, 3), 40, np.uint8)
    good = capture_level(panel, 'low', rgb)
    old_manifest = (good / 'capture.json').read_bytes()
    failed = capture_level(panel, 'low', rgb, abort=True)
    assert failed != good and failed.parent == good.parent
    assert json.loads((failed / 'capture.json').read_text(encoding='utf-8'))['error']
    assert (good / 'capture.json').read_bytes() == old_manifest
    assert panel.level_paths['low'] == good
    assert not list(tmp_path.rglob('*.npz'))
    panel.close()


@pytest.fixture
def external_run(app, tmp_path):
    from noise_detect.defects.flatfield import save_asset
    source = tmp_path / 'reviewed.npz'
    save_asset(source, scan_result().asset)
    panel = MarkerPanel(output_root=tmp_path / 'output')
    panel.set_source('usb', 'camera-1', 'Camera')
    rgb = np.full((1080, 1920, 3), 100, np.uint8)
    panel.set_preview(rgb)
    panel.load_external_asset(source)
    yield panel, source, rgb
    panel.close()


def test_bad_or_mismatched_npz_and_hard_only_review_keep_active_package(external_run, tmp_path, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace
    from PySide6.QtWidgets import QDialog, QMessageBox
    from noise_detect.defects.flatfield import save_asset
    from noise_detect.ui.flatfield_scan_dialog import ScanDialog
    panel, source, rgb = external_run
    active = panel.current_asset_path
    original_bytes = source.read_bytes()
    assert active != source and active.read_bytes() == original_bytes
    rejected = tmp_path / 'bad.npz'
    rejected.write_bytes(b'not a package')
    with pytest.raises(ValueError):
        panel.load_external_asset(rejected)
    save_asset(rejected, replace(scan_result().asset, source_identity='different-device'))
    with pytest.raises(ValueError, match='不匹配'):
        panel.load_external_asset(rejected)

    def hard_only(dialog):
        dialog.directories = tuple(tmp_path / k for k in ('low', 'mid', 'high'))
        dialog.finished_scan(SimpleNamespace(error=None, cancelled=False, result=(scan_result(), rgb)))
        dialog.table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        dialog.merge_button.click()
        return QDialog.result(dialog)

    monkeypatch.setattr(ScanDialog, 'exec', hard_only)
    panel.scan_interactive()
    assert panel.project.document.marks == {(10, 10): 1} and panel.has_unexported_marks()
    # Declining to lose unexported hard points must abort the new-task action itself.
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.StandardButton.Cancel)
    panel.new_task_button.click()
    assert panel.project.document.marks == {(10, 10): 1}
    assert panel.current_asset_path == active
    assert list(panel.task_directory.glob('run-*')) == [active.parent]
    assert active.read_bytes() == source.read_bytes() == original_bytes


@pytest.mark.parametrize('failure', ['write', 'apply'])
def test_external_live_verification_failure_reports_evidence_and_can_retry(external_run, monkeypatch, failure):
    from PySide6.QtWidgets import QMessageBox
    from noise_detect.defects.frame_capture import read_frame
    from noise_detect.ui import marker_panel
    panel, source, rgb = external_run
    package = panel.current_asset_path
    original = package.parent / 'verify' / '000001-original.png'
    warnings = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[-1]))
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.No)
    panel.verify_button.click()
    panel.set_preview(rgb)
    assert not original.exists() and panel.verify_button.isEnabled()
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)

    def fail(*args, **kwargs):
        raise OSError(failure + ' failed')

    with monkeypatch.context() as stub:
        if failure == 'write':
            stub.setattr(marker_panel.scan_files, 'save_verification', fail)
        else:
            stub.setattr(marker_panel.ff, 'apply_asset', fail)
        panel.verify_button.click()
        panel.set_preview(rgb)
    assert panel.verification_frames is None and panel.verify_button.isEnabled()
    assert '等待' not in panel.capture_status.text()
    assert 'failed' in panel.capture_status.text() or any('failed' in text for text in warnings)
    if failure == 'apply':
        np.testing.assert_array_equal(read_frame(original), rgb)
        assert str(original) in panel.capture_status.text()
    else:
        assert not original.exists()
    panel.verify_button.click()
    panel.set_preview(rgb)
    assert panel.verification_path.name == ('000002-original.png' if failure == 'apply' else original.name)
    before, after = panel.verification_frames
    assert before[50, 50].tolist() == [100] * 3 and after[50, 50].tolist() == [120] * 3
    assert package.read_bytes() == source.read_bytes()
