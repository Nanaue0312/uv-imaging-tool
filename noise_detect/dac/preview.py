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

    def __init__(
        self,
        device,
        parent=None,
        *,
        resolution: tuple[int, int] | None = None,
    ):
        """Initialize Qt Multimedia preview for a QCameraDevice.

        When ``resolution`` is given as ``(width, height)``, selects the matching
        ``QCameraFormat`` with the highest ``maxFrameRate()``. If no exact format
        matches, ``resolution_matched`` is ``False`` and selection falls back to
        the default preview format (``width >= 640``, smallest area, highest fps).
        When ``resolution is None``, uses that default preview selection directly.
        """
        super().__init__(parent)
        if resolution is not None and (
            len(resolution) != 2
            or any(type(value) is not int or value <= 0 for value in resolution)
        ):
            raise ValueError('预览分辨率必须包含两个正整数。')
        self.device_id = bytes(device.id()).decode('utf-8', errors='strict')
        self.requested_resolution: tuple[int, int] | None = resolution
        self.selected_resolution: tuple[int, int] | None = None
        self.resolution_matched: bool = True
        self._actual_resolution: tuple[int, int] | None = None
        self._lock = threading.Lock()
        self._latest = None
        self._closed = False
        self.camera = QCamera(device, self)

        all_formats = list(device.videoFormats())
        chosen = None
        if resolution is not None:
            matching = [
                fmt for fmt in all_formats
                if (fmt.resolution().width(), fmt.resolution().height()) == resolution
            ]
            if matching:
                chosen = max(matching, key=lambda fmt: fmt.maxFrameRate())
            else:
                self.resolution_matched = False

        if chosen is None:
            # Prefer modest preview sizes; full-resolution capture is not needed
            # for monochrome whole-frame mean brightness calibration.
            formats = [fmt for fmt in all_formats if fmt.resolution().width() >= 640]
            if formats:
                chosen = min(formats, key=lambda fmt: (
                    fmt.resolution().width() * fmt.resolution().height(), -fmt.maxFrameRate()))

        if chosen is not None:
            self.camera.setCameraFormat(chosen)
            size = chosen.resolution()
            self.selected_resolution = (size.width(), size.height())

        self.sink = QVideoSink(self)
        self.capture = QMediaCaptureSession(self)
        self.capture.setCamera(self.camera)
        self.capture.setVideoSink(self.sink)
        # Timestamp on the delivery thread, not when the GUI eventually polls.
        self.sink.videoFrameChanged.connect(self._receive, Qt.ConnectionType.DirectConnection)
        self.camera.errorOccurred.connect(lambda error, text: self.failed.emit(text))

    @property
    def actual_resolution(self) -> tuple[int, int] | None:
        """Actual delivered frame dimensions `(width, height)`, or None before first frame."""
        with self._lock:
            return self._actual_resolution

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
                self._actual_resolution = (image.width(), image.height())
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
