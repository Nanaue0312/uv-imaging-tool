from fractions import Fraction
import os
import pytest
from types import SimpleNamespace

import numpy as np

from noise_detect.camera.av_decoder import AvStream


def test_default_auto_on_mac_requests_hardware(monkeypatch):
    from noise_detect.camera.capture_worker import open_rtsp_capture
    monkeypatch.delenv('NOISE_DETECT_RTSP_DECODER', raising=False)
    monkeypatch.setattr('noise_detect.camera.capture_worker.sys.platform', 'darwin')
    calls = []
    capture = object()
    def create(url, *, hardware):
        calls.append(hardware)
        return capture
    monkeypatch.setattr('noise_detect.camera.accelerated_capture.IsolatedAvCapture', create)
    assert open_rtsp_capture('rtsp://example.test/live') is capture
    assert calls == [True]


def test_auto_on_other_platform_preserves_opencv(monkeypatch):
    import cv2
    from noise_detect.camera.capture_worker import open_rtsp_capture
    monkeypatch.setenv('NOISE_DETECT_RTSP_DECODER', 'auto')
    monkeypatch.setattr('noise_detect.camera.capture_worker.sys.platform', 'linux')
    capture = object()
    monkeypatch.setattr(cv2, 'VideoCapture', lambda *args: capture)
    assert open_rtsp_capture('rtsp://example.test/live') is capture


class DecodeError(Exception):
    pass


class Frame:
    format = SimpleNamespace(name='nv12')
    def to_ndarray(self, *, format):
        assert format == 'bgr24'
        return np.full((12, 16, 3), 42, np.uint8)


class Packet:
    def __init__(self, fail=False): self.fail = fail
    def decode(self):
        if self.fail:
            raise DecodeError('rtsp://user:secret@example.test/live')
        return [Frame()]


class Container:
    def __init__(self, hardware, packets, codec='h264'):
        self.streams = SimpleNamespace(video=[SimpleNamespace(
            codec_context=SimpleNamespace(name=codec, is_hwaccel=hardware), average_rate=Fraction(30),
        )])
        self.packets = packets
        self.closed = False
    def demux(self, **kwargs): return iter(self.packets)
    def close(self): self.closed = True


class Api:
    error = SimpleNamespace(FFmpegError=DecodeError)
    def __init__(self, opener):
        self.open = opener
        self.acceleration_options = []
    def hardware(self, **kwargs):
        self.acceleration_options.append(kwargs)
        return object()


def test_hardware_state_requires_successful_frame_after_startup_errors():
    container = Container(True, [Packet(True), Packet(), Packet()])
    api = Api(lambda *a, **kw: container)
    capture = AvStream('rtsp://user:secret@example.test/live', av_api=api, hw_factory=api.hardware)
    assert capture.info['state'] == 'hardware'
    assert capture.info['startup_errors'] == 1
    assert 'secret' not in str(capture.info)
    assert api.acceleration_options[0]['allow_software_fallback'] is False
    assert capture.info['fps'] == 30
    assert capture.info['width'] == 16
    assert capture.read()[0, 0].tolist() == [42, 42, 42]
    capture.close()
    assert container.closed


def test_runtime_decode_error_is_not_silently_skipped():
    import pytest
    container = Container(True, [Packet(), Packet(True), Packet()])
    api = Api(lambda *a, **kw: container)
    capture = AvStream('rtsp://example.test/live', av_api=api, hw_factory=api.hardware)
    capture.read()
    with pytest.raises(DecodeError):
        capture.read()
    capture.close()


@pytest.mark.skipif(os.name == 'nt', reason='VideoToolbox adapter uses POSIX pipe select; Windows routes RTSP to OpenCV')
def test_isolated_capture_uses_stdin_secret_and_explicit_software_fallback(monkeypatch):
    import subprocess
    import sys
    import cv2
    from noise_detect.camera.accelerated_capture import IsolatedAvCapture
    original = subprocess.Popen
    commands = []
    code = '''
import sys,json,struct
r=json.loads(sys.stdin.buffer.readline())
def send(b):
 sys.stdout.buffer.write(struct.pack('!I',len(b))+b);sys.stdout.buffer.flush()
if r['hardware']:
 send(b'{"error":"unavailable"}')
else:
 send(json.dumps({'state':'software','codec':'h264','width':16,'height':12,'fps':30,'startup_errors':0,'reason':''}).encode())
 send(bytes([42])*16*12*3)
'''
    def launch(command, **kwargs):
        commands.append(command)
        return original([sys.executable, '-c', code], **kwargs)
    monkeypatch.setattr(subprocess, 'Popen', launch)
    capture = IsolatedAvCapture('rtsp://user:secret@example.test/live')
    assert capture.decode_info.state == 'software'
    assert capture.decode_info.reason
    assert all('secret' not in str(command) for command in commands)
    assert len(commands) == 2
    assert capture.get(cv2.CAP_PROP_FRAME_WIDTH) == 16
    ok, frame = capture.read()
    assert ok and frame[0, 0].tolist() == [42, 42, 42]
    assert not capture.read()[0]
    capture.release()
    assert not capture.isOpened()


def test_unavailable_isolated_decoder_keeps_opencv_compatibility(monkeypatch):
    import cv2
    import subprocess
    from noise_detect.camera.capture_worker import open_rtsp_capture
    monkeypatch.setenv('NOISE_DETECT_RTSP_DECODER', 'videotoolbox')
    monkeypatch.setattr('noise_detect.camera.capture_worker.sys.platform', 'darwin')
    def cannot_start(*a, **kw): raise OSError('cannot start decoder')
    monkeypatch.setattr(subprocess, 'Popen', cannot_start)
    fallback = SimpleNamespace(isOpened=lambda: True, read=lambda: (True, np.zeros((2, 2, 3), np.uint8)))
    monkeypatch.setattr(cv2, 'VideoCapture', lambda *a: fallback)
    capture = open_rtsp_capture('rtsp://example.test/live')
    assert capture.isOpened()
    assert capture.decode_info.state == 'unknown'
    assert capture.decode_info.reason
    assert capture.read()[0]
