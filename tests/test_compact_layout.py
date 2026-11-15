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
