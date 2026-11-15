from PySide6.QtWidgets import QApplication, QGroupBox

from noise_detect.config import AppConfig
from noise_detect.ui.main_window import MainWindow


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
