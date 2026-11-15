"""Qt Multimedia preview with one latest-frame slot per physical camera."""
from __future__ import annotations

import threading
import time

import numpy as np
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtMultimedia import QCamera, QMediaCaptureSession, QVideoSink

from .session import BrightnessSample


class CameraPreview(QObject):
    failed = Signal(str)

    def __init__(self, device, parent=None):
        super().__init__(parent)
        self.device_id = bytes(device.id()).decode('utf-8', errors='strict')
        self._lock = threading.Lock()
        self._latest = None
        self._closed = False
        self.camera = QCamera(device, self)
        # Prefer modest preview sizes; full-resolution capture is not needed
        # for monochrome whole-frame mean brightness calibration.
        formats = [f for f in device.videoFormats() if f.resolution().width() >= 640]
        if formats:
            self.camera.setCameraFormat(min(formats, key=lambda f: (
                f.resolution().width() * f.resolution().height(), -f.maxFrameRate())))
        self.sink = QVideoSink(self)
        self.capture = QMediaCaptureSession(self)
        self.capture.setCamera(self.camera)
        self.capture.setVideoSink(self.sink)
        # Timestamp on the delivery thread, not when the GUI eventually polls.
        self.sink.videoFrameChanged.connect(self._receive, Qt.ConnectionType.DirectConnection)
        self.camera.errorOccurred.connect(lambda error, text: self.failed.emit(text))

    def start(self):
        self.camera.start()

    def _receive(self, frame):
        captured_at = time.monotonic()
        if not frame.isValid():
            return
        image = frame.toImage()
        if image.isNull():
            return
        with self._lock:
            if not self._closed:
                self._latest = image, captured_at

    def take_latest(self):
        with self._lock:
            packet, self._latest = self._latest, None
        if packet is None:
            return None
        image, captured_at = packet
        gray = image.convertToFormat(QImage.Format.Format_Grayscale8)
        data = np.frombuffer(gray.constBits(), dtype=np.uint8,
                             count=gray.bytesPerLine() * gray.height())
        mean = float(data.reshape(gray.height(), gray.bytesPerLine())[:, :gray.width()].mean())
        return image, BrightnessSample(mean, captured_at)

    def close(self):
        with self._lock:
            self._closed = True
            self._latest = None
        self.camera.stop()
        self.capture.setCamera(None)
        self.capture.setVideoSink(None)
