from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from noise_detect.ui.main_window import MainWindow


def main() -> int:
    application = QApplication(sys.argv)
    application.setApplicationName("USB 灰度画面白色光斑统计")
    window = MainWindow()
    window.show()
    return application.exec()
