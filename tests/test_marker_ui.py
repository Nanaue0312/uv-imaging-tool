import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from noise_detect.defects.project import MarkerProject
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


def test_marker_panel_only_freezes_1080p_and_restores_project(app, tmp_path):
    panel = MarkerPanel()
    assert panel.freeze_button.text() == '抓取单帧'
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
    assert panel.project.dirty
    frame[:] = 255
    assert panel.project.frame[0, 0].tolist() == [0, 0, 0]
    panel.project.document.mark([(10, 20)], 1)
    panel.save_to(tmp_path)
    assert not panel.project.dirty
    restored = MarkerPanel()
    restored.load_from(tmp_path)
    assert restored.project.document.marks == {(10, 20): 1}
    assert not restored.project.dirty
    panel.deleteLater()
    restored.deleteLater()


def test_real_worker_ui_freeze_releases_source_and_keeps_snapshot(app, tmp_path, monkeypatch):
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
    while not window.marker_panel.freeze_button.isEnabled() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert window.marker_panel.freeze_button.isEnabled()
    window.marker_panel.freeze_button.click()
    app.processEvents()
    assert window.worker is None
    assert camera.released
    assert window.marker_panel.project.frame[0, 0].tolist() == [17, 17, 17]
    assert window.marker_panel.project.source_kind == 'rtsp'
    assert window.marker_panel.project.source_identity == 'RTSP example.test'
    window.tabs.setCurrentIndex(0)
    assert window.worker is None
    window.close()


def test_main_window_batch_completion_releases_camera(app, tmp_path, monkeypatch):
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
        while capture.stats()['accepted_frames'] < 2 and time.monotonic() < deadline:
            QTest.qWait(10)
        assert capture.stats()['accepted_frames'] >= 2
        capture.deadline = time.monotonic()
        deadline = time.monotonic() + 3
        while panel.frame_capture is not None and time.monotonic() < deadline:
            QTest.qWait(10)
        assert panel.frame_capture is None
        assert panel.frame_combo.count() >= 2
        assert camera.released
        assert window.worker is None
        assert panel.project.frame[0, 0].tolist() == [42, 42, 42]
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
    window.marker_panel.freeze_button.click()
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Cancel)
    window.tabs.setCurrentIndex(0)
    assert window.tabs.currentIndex() == 1
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Discard)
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


def test_gallery_shares_document_history_and_saves_selected_frame(app, tmp_path, monkeypatch):
    from noise_detect.camera.frames import FramePacket
    from noise_detect.defects.frame_capture import FrameCapture
    from noise_detect.defects.project import load_project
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
    panel.save_to(tmp_path / 'project')
    restored = load_project(tmp_path / 'project')
    assert restored.document.marks == {(10, 20): 0}
    assert restored.frame[0, 0].tolist() == [2, 2, 2]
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
    assert not panel.load_button.isEnabled()
    capture.submit(FramePacket(1, capture.started_at, np.zeros((1080, 1920, 3), np.uint8), 30))
    panel.stop_capture()
    assert capture.wait(2000)
    app.processEvents()
    assert panel.frame_capture is None
    assert panel.frame_combo.count() == 1
    assert panel.stack.currentWidget() is panel.canvas
    assert panel.open_capture_button.isEnabled()
    panel.deleteLater()


def test_failed_load_and_cancelled_save_preserve_unsaved_document(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    panel = MarkerPanel()
    panel.set_preview(np.zeros((1080, 1920, 3), np.uint8))
    panel.freeze()
    panel.project.document.mark([(1, 2)], 0)
    original = panel.project
    with pytest.raises(OSError):
        panel.load_from(tmp_path)
    assert panel.project is original
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Save)
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *args: '')
    assert not panel.confirm_discard()
    assert original.dirty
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
