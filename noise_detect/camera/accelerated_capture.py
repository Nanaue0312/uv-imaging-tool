"""OpenCV-compatible RTSP reader backed by an isolated PyAV process.

PyAV and OpenCV wheels ship conflicting AVFoundation ObjC classes. Keeping
PyAV in a process that never imports cv2 avoids undefined runtime behavior.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import select
import struct
import subprocess
import sys
import time

import cv2
import numpy as np


@dataclass(frozen=True)
class DecodeInfo:
    state: str = 'unknown'
    backend: str = 'OpenCV'
    codec: str = ''
    reason: str = '后端未提供活动硬解证据'
    startup_errors: int = 0

    @property
    def label(self) -> str:
        state = {'hardware': '硬件解码', 'software': '软件解码',
                 'not_applicable': '无需解码', 'unknown': '未知'}[self.state]
        return f'解码状态：{state} · {self.backend} {self.codec}' + (f' · {self.reason}' if self.reason else '')


class CaptureWithInfo:
    """Attach observable fallback status to an opaque OpenCV extension object."""
    def __init__(self, capture, info: DecodeInfo):
        self.capture = capture
        self.decode_info = info

    def __getattr__(self, name):
        return getattr(self.capture, name)


class IsolatedAvCapture:
    def __init__(self, url: str, *, hardware: bool = True):
        self.process: subprocess.Popen | None = None
        self._opened = False
        self.decode_info = DecodeInfo()
        try:
            self._start(url, hardware)
        except (OSError, ValueError, RuntimeError, TimeoutError):
            self.release()
            if not hardware:
                raise RuntimeError('RTSP 软件解码会话无法启动。') from None
            try:
                self._start(url, False)
                info = self.decode_info
                self.decode_info = DecodeInfo(info.state, info.backend, info.codec,
                                             '硬解未能启动，已重新连接并使用软件解码', info.startup_errors)
            except (OSError, ValueError, RuntimeError, TimeoutError):
                self.release()
                raise RuntimeError('RTSP 硬件及软件解码会话均无法启动。') from None

    def _start(self, url: str, hardware: bool) -> None:
        if getattr(sys, 'frozen', False):
            command = [sys.executable, '--decoder-worker']
        else:
            command = [sys.executable, '-m', 'noise_detect.camera.av_decoder']
        environment = os.environ.copy()
        if not getattr(sys, 'frozen', False):
            root = str(Path(__file__).resolve().parents[2])
            environment['PYTHONPATH'] = root + os.pathsep + environment.get('PYTHONPATH', '')
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, bufsize=0, env=environment)
        request = json.dumps({'url': url, 'hardware': hardware}).encode('utf-8') + b'\n'
        self.process.stdin.write(request)
        self.process.stdin.close()
        header = json.loads(self._message(16384, timeout=12).decode('utf-8'))
        if not isinstance(header, dict) or 'error' in header:
            raise ValueError('Decoder handshake failed')
        width, height = header.get('width'), header.get('height')
        if (type(width) is not int or type(height) is not int or min(width, height) < 1
                or width * height * 3 > 256 * 1024 * 1024):
            raise ValueError('Invalid decoded dimensions')
        state = header.get('state')
        if state not in ('hardware', 'software', 'not_applicable'):
            raise ValueError('Invalid decoder state')
        if hardware and state != 'hardware':
            raise ValueError('Hardware decoder not confirmed')
        self.width, self.height = width, height
        fps = float(header.get('fps', 0))
        self.fps = fps if math.isfinite(fps) and fps > 0 else 0.0
        codec = header.get('codec', '')
        if not isinstance(codec, str) or not codec.isalnum() or len(codec) > 32:
            raise ValueError('Invalid codec description')
        self.decode_info = DecodeInfo(state, 'VideoToolbox / PyAV' if state == 'hardware' else 'PyAV',
                                     codec, '', int(header.get('startup_errors', 0)))
        self._opened = True

    def _exact(self, size: int, deadline: float) -> bytes:
        result = bytearray()
        descriptor = self.process.stdout.fileno()
        while len(result) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([descriptor], [], [], remaining)[0]:
                raise TimeoutError('Decoder read timed out')
            chunk = os.read(descriptor, min(size - len(result), 1024 * 1024))
            if not chunk:
                raise RuntimeError('Decoder ended')
            result.extend(chunk)
        return bytes(result)

    def _message(self, maximum: int, *, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        size = struct.unpack('!I', self._exact(4, deadline))[0]
        if size < 1 or size > maximum:
            raise ValueError('Invalid decoder message size')
        return self._exact(size, deadline)

    def isOpened(self) -> bool:
        return self._opened

    def getBackendName(self) -> str:
        return 'PYAV_VIDEOTOOLBOX' if self.decode_info.state == 'hardware' else 'PYAV_SOFTWARE'

    def get(self, property_id: int) -> float:
        return float({cv2.CAP_PROP_FRAME_WIDTH: self.width,
                      cv2.CAP_PROP_FRAME_HEIGHT: self.height,
                      cv2.CAP_PROP_FPS: self.fps}.get(property_id, 0))

    def read(self):
        if not self._opened:
            return False, None
        try:
            data = self._message(self.width * self.height * 3, timeout=3)
            if len(data) != self.width * self.height * 3:
                raise ValueError('Frame size changed')
            return True, np.frombuffer(data, np.uint8).reshape(self.height, self.width, 3)
        except (OSError, ValueError, RuntimeError, TimeoutError):
            self.release()
            return False, None

    def release(self) -> None:
        self._opened = False
        process, self.process = self.process, None
        if process is not None:
            if process.stdin and not process.stdin.closed:
                process.stdin.close()
            if process.stdout:
                process.stdout.close()
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=1)
