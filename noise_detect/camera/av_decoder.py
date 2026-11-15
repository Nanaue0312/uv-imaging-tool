"""Isolated PyAV worker. Never import cv2 or Qt here (FFmpeg ObjC collision).

stdin: one JSON request (URL never appears on argv); stdout: length-prefixed
JSON handshake followed by length-prefixed BGR frames. Errors are sanitized.
"""
from __future__ import annotations

from collections import deque
import json
import struct
import sys
import time


class AvStream:
    def __init__(self, url: str, *, hardware: bool = True, av_api=None, hw_factory=None):
        if av_api is None:
            import av
            from av.codec.hwaccel import HWAccel
            av_api, hw_factory = av, HWAccel
        self.api = av_api
        self.container = None
        self._frames = deque()
        self._first = None
        self.info = {}
        self.startup_errors = 0
        self._open(url, hardware, hw_factory)

    def _open(self, url, hardware, hw_factory):
        acceleration = hw_factory(device_type='videotoolbox', allow_software_fallback=False) if hardware else None
        self.container = self.api.open(url, options={'rtsp_transport': 'tcp'}, timeout=(3.0, 1.0), hwaccel=acceleration)
        try:
            stream = self.container.streams.video[0]
            codec = stream.codec_context.name
            if hardware and codec != 'h264':
                raise ValueError('Only H.264 hardware decode is validated')
            self._packets = iter(self.container.demux(video=0))
            deadline = time.monotonic() + 3.0
            while True:
                try:
                    self._first = self._decode_next()
                    break
                except self.api.error.FFmpegError:
                    self.startup_errors += 1
                    if self.startup_errors >= 90 or time.monotonic() >= deadline:
                        raise ValueError('No valid startup frame') from None
            active = bool(stream.codec_context.is_hwaccel)
            if hardware and not active:
                raise ValueError('Requested hardware decoder is not active')
            self.info = {
                'state': 'hardware' if hardware and active else ('not_applicable' if codec == 'rawvideo' else 'software'),
                'codec': codec, 'width': self._first.shape[1], 'height': self._first.shape[0],
                'fps': float(stream.average_rate or 0), 'startup_errors': self.startup_errors,
                'reason': '',
            }
        except Exception:
            self.close()
            raise

    def _decode_next(self):
        while not self._frames:
            packet = next(self._packets)
            self._frames.extend(packet.decode())
        return self._frames.popleft().to_ndarray(format='bgr24')

    def read(self):
        if self._first is not None:
            frame, self._first = self._first, None
            return frame
        # Once published, a decode error is fatal, not a silently skipped frame.
        return self._decode_next()

    def close(self):
        if self.container is not None:
            self.container.close()
            self.container = None


def _write_message(payload: bytes) -> None:
    sys.stdout.buffer.write(struct.pack('!I', len(payload)))
    sys.stdout.buffer.write(payload)
    sys.stdout.buffer.flush()


def main() -> int:
    stream = None
    published = False
    try:
        request = json.loads(sys.stdin.buffer.readline(65536))
        stream = AvStream(request['url'], hardware=bool(request.get('hardware', True)))
        _write_message(json.dumps(stream.info).encode('utf-8'))
        published = True
        while True:
            _write_message(stream.read().tobytes())
    except Exception:
        if not published:
            try:
                _write_message(b'{"error":"Decoder could not produce a verified first frame"}')
            except (OSError, BrokenPipeError):
                pass
        return 1
    finally:
        if stream is not None:
            stream.close()


if __name__ == '__main__':
    raise SystemExit(main())
