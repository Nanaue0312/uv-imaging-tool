from __future__ import annotations

import sys
import os

import cv2

from PySide6.QtWidgets import QApplication

from noise_detect.ui.main_window import MainWindow


def main() -> int:
    # Real 1080p USB measurements favor one OpenCV worker over oversubscription.
    # Explicit override permits higher-throughput deployments to tune separately.
    try:
        threads = int(os.environ.get('NOISE_DETECT_OPENCV_THREADS', '1'))
    except ValueError:
        threads = 1
    cv2.setNumThreads(max(1, threads))
    application = QApplication(sys.argv)
    application.setApplicationName("UV Image工具集")
    window = MainWindow()
    window.show()
    return application.exec()
