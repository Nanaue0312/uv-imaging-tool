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
    panel.set_preview(np.zeros((720, 1280, 3), np.uint8))
    assert not panel.freeze_button.isEnabled()
    frame = np.zeros((1080, 1920, 3), np.uint8)
    panel.set_preview(frame)
    assert panel.freeze_button.isEnabled()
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


def test_main_window_tabs_are_exclusive_and_dirty_cancel_keeps_tab(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from noise_detect.config import AppConfig
    from noise_detect.ui.main_window import MainWindow
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', lambda: [])
    window = MainWindow()
    assert window.tabs.count() == 2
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
