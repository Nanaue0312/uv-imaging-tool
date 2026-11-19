from __future__ import annotations

import queue
import threading
import time

import cv2
from PySide6.QtCore import QThread

from noise_detect.camera.frames import FramePacket
from noise_detect.recording.session import RecordingSession


class BackgroundRecorder(QThread):
    """Bounded frame ownership transfer; only this thread writes the session."""
    def __init__(self, session: RecordingSession, *, device: str,
                 resolution: tuple[int, int] | None, capacity: int = 16):
        super().__init__()
        if capacity < 1:
            raise ValueError('记录队列容量必须大于零。')
        self.session = session
        self.device = device
        self.resolution = resolution
        self.summary = None
        self.error: str | None = None
        self._queue = queue.Queue(maxsize=capacity)
        self._lock = threading.Lock()
        self._closing = False
        self._ended_at: float | None = None
        self._first_sequence: int | None = None
        self._last_sequence: int | None = None
        self.written_count = 0
        self.max_queue_depth = 0
        self._overflow: dict | None = None

    @property
    def encode_info(self):
        return getattr(self.session, 'encode_info', None)

    def submit(self, packet: FramePacket, *, annotated: bool) -> bool:
        with self._lock:
            if self._closing or packet.detection is None:
                return False
            if packet.captured_at < self.session.started_monotonic:
                return False  # This frame predates the recording transaction.
            try:
                self._queue.put_nowait((packet, annotated))
                self.max_queue_depth = max(self.max_queue_depth, self._queue.qsize())
                return True
            except queue.Full:
                self._overflow = {
                    'pending_frames': self._queue.qsize(),
                    'queue_capacity': self._queue.maxsize,
                    'written_frames': self.written_count,
                    'rejected_sequence': packet.sequence,
                    'capture_elapsed_seconds': packet.captured_at - self.session.started_monotonic,
                    'writer': self.session.performance.snapshot(),
                }
                self.error = ('记录队列已满，已停止接受新帧并保留已接受的记录；本次记录不完整。'
                              '请查看 session.json 的 performance 和 source.overflow 诊断。')
                self._closing = True
                self._ended_at = time.monotonic()
                return False

    def finish(self, *, error: str | None = None) -> None:
        with self._lock:
            if error is not None and self.error is None:
                self.error = error
            self._closing = True
            if self._ended_at is None:
                self._ended_at = time.monotonic()

    def run(self) -> None:
        try:
            while True:
                try:
                    packet, annotated = self._queue.get(timeout=0.025)
                except queue.Empty:
                    with self._lock:
                        if self._closing and self._queue.empty():
                            break
                    continue
                detection = packet.detection
                with self.session.performance.measure('annotation'):
                    frame = detection.annotated_frame if annotated else packet.plain_frame
                marker = detection.device_marker
                self.session.append(
                    detection.spot_count, frame,
                    elapsed_seconds=packet.captured_at - self.session.started_monotonic,
                    spot_coordinates=detection.spot_coordinates,
                    device_stream_id=marker.stream_id if marker is not None else None,
                    device_frame_seq=marker.frame_seq if marker is not None else None,
                    device_marker_checked=detection.device_marker_checked,
                )
                if self._first_sequence is None:
                    self._first_sequence = packet.sequence
                    self.resolution = (packet.plain_frame.shape[1], packet.plain_frame.shape[0])
                self._last_sequence = packet.sequence
                self.written_count += 1
        except (OSError, RuntimeError, ValueError, cv2.error):
            # Backend errors may contain sensitive source details; retain a safe message.
            self.error = '记录写入失败；已完成的 CSV 和图片会保留。'
            self.finish()
        finally:
            self.finish()
            while not self._queue.empty():
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break
            duration = max(0.0, self._ended_at - self.session.started_monotonic)
            if self.session.records:
                duration = max(duration, self.session.records[-1].elapsed_seconds)
            try:
                self.summary = self.session.stop(
                    device=self.device, resolution=self.resolution,
                    duration_seconds=duration, status='failed' if self.error else 'completed',
                    source_metadata={
                        'kind': 'live', 'first_capture_sequence': self._first_sequence,
                        'last_capture_sequence': self._last_sequence,
                        'max_queue_depth': self.max_queue_depth, 'queue_capacity': self._queue.maxsize,
                        'overflow': self._overflow, 'error': self.error,
                        'time_basis': 'capture monotonic time - recording start',
                    },
                )
            except (OSError, RuntimeError, ValueError):
                self.error = '会话汇总保存失败；请检查输出目录中的 CSV 和图片。'
            finally:
                self.session.abort()
