"""Bounded, lossless frame capture independent of the latest-only UI preview."""
from __future__ import annotations

import json
import math
import queue
import threading
import time
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QThread

from noise_detect.camera.frames import FramePacket
from noise_detect.defects.storage import atomic_write


class FrameCapture(QThread):
    def __init__(self, directory: Path, duration: float, *, source_kind: str,
                 source_identity: str | None, capacity: int = 16):
        super().__init__()
        if not math.isfinite(duration) or duration <= 0 or capacity < 1:
            raise ValueError('采集时长和队列容量必须大于零。')
        directory.mkdir(parents=True, exist_ok=False)
        self.directory = directory
        self.duration = duration
        self.source_kind = source_kind
        self.source_identity = source_identity
        self.started_at = time.monotonic()
        self.deadline = self.started_at + duration
        self.error: str | None = None
        self.frames: list[dict] = []
        self._queue = queue.Queue(maxsize=capacity)
        self._lock = threading.Lock()
        self._closing = False
        self._accepted_count = 0
        self._max_queue_depth = 0
        self._first_frame_at: float | None = None
        self._last_frame_at: float | None = None
        self._encode_seconds = 0.0
        self._write_seconds = 0.0
        self._written_bytes = 0

    def stats(self) -> dict:
        """Small, consistent snapshot; write timings include OS caching, not durability."""
        with self._lock:
            saved = len(self.frames)
            span = (self._last_frame_at - self._first_frame_at
                    if self._first_frame_at is not None and self._last_frame_at is not None else 0)
            return {
                'accepted_frames': self._accepted_count, 'saved_frames': saved,
                'pending_frames': self._queue.qsize(), 'queue_capacity': self._queue.maxsize,
                'max_queue_depth': self._max_queue_depth,
                'capture_fps': (self._accepted_count - 1) / span if span > 0 else 0.0,
                'mean_encode_ms': self._encode_seconds * 1000 / saved if saved else 0.0,
                'mean_write_ms': self._write_seconds * 1000 / saved if saved else 0.0,
                'written_mib': self._written_bytes / (1024 * 1024),
                'image_fsync': False,
            }

    def submit(self, packet: FramePacket) -> bool:
        with self._lock:
            if self._closing or packet.captured_at < self.started_at:
                return False
            if packet.captured_at >= self.deadline:
                self._closing = True
                return False
            if packet.plain_frame.dtype != np.uint8 or packet.plain_frame.shape != (1080, 1920, 3):
                self.error = '输入不再是 1920×1080 RGB 画面；采集不完整。'
                self._closing = True
                return False
            try:
                # CaptureWorker publishes immutable frames; never copy a full batch into the UI.
                self._queue.put_nowait(packet)
                self._accepted_count += 1
                self._max_queue_depth = max(self._max_queue_depth, self._queue.qsize())
                if self._first_frame_at is None:
                    self._first_frame_at = packet.captured_at
                self._last_frame_at = packet.captured_at
                return True
            except queue.Full:
                self.error = (f'图片保存队列已满（{self._queue.maxsize} 帧）；采集不完整，'
                              '已保留接受的帧。请查看采集 FPS 与编码/写入耗时。')
                self._closing = True
                return False

    def finish(self, error: str | None = None) -> None:
        with self._lock:
            if not self._closing and time.monotonic() < self.deadline:
                self.error = error or '采集提前停止；已保存的图片会保留。'
            self._closing = True

    def run(self) -> None:
        try:
            while True:
                with self._lock:
                    if time.monotonic() >= self.deadline:
                        self._closing = True
                    if self._closing and self._queue.empty():
                        break
                try:
                    packet = self._queue.get(timeout=0.025)
                except queue.Empty:
                    continue
                name = f'frame-{len(self.frames) + 1:06d}.bmp'
                encode_started = time.perf_counter()
                # BMP is lossless and avoids PNG compression throttling acquisition.
                ok, encoded = cv2.imencode('.bmp', cv2.cvtColor(packet.plain_frame, cv2.COLOR_RGB2BGR))
                if not ok:
                    raise OSError('图像编码失败')
                data = encoded.tobytes()
                encode_finished = time.perf_counter()
                # High-rate images use OS write caching, not a blocking flush per frame.
                # Atomic rename still prevents readers seeing a half-written image;
                # sudden power loss may lose recent images. The manifest keeps fsync.
                atomic_write(self.directory / name, data, sync=False)
                write_finished = time.perf_counter()
                with self._lock:
                    self._encode_seconds += encode_finished - encode_started
                    self._write_seconds += write_finished - encode_finished
                    self._written_bytes += len(data)
                    self.frames.append({'file': name, 'sequence': packet.sequence,
                                        'elapsed': packet.captured_at - self.started_at})
        except (OSError, ValueError, RuntimeError, cv2.error):
            self.error = '图片写入失败；采集不完整，已写入图片会保留。'
        finally:
            self.finish()
            while not self._queue.empty():
                self._queue.get_nowait()
            if not self.frames and self.error is None:
                self.error = '指定时间内未收到有效画面。'
            payload = {'version': 1, 'duration': self.duration,
                       'source_kind': self.source_kind, 'source_identity': self.source_identity,
                       'error': self.error, 'frames': self.frames, 'stats': self.stats()}
            try:
                atomic_write(self.directory / 'capture.json',
                             json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8'))
            except OSError:
                self.error = '帧集清单保存失败；已写入的 BMP 图片仍保留。'


def read_frame(path: Path) -> np.ndarray:
    try:
        frame = cv2.imdecode(np.frombuffer(path.read_bytes(), dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    except cv2.error as error:
        raise ValueError('图片内容损坏，无法解码。') from error
    if frame is None or frame.dtype != np.uint8 or frame.shape != (1080, 1920, 3):
        raise ValueError('图片必须是 1920×1080 的 8-bit 三通道图像。')
    return cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
