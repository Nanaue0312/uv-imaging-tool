import json
import subprocess
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QImage

from noise_detect.camera.resolutions import camera_device_resolutions
from noise_detect.dac.devices import (
    DeviceDescriptor, SetpointConnection, discover_devices, match_device, request, video_key,
)
from noise_detect.dac.preview import CameraPreview


def descriptor(**kwargs):
    return DeviceDescriptor('usb:1:2', 'same model', '0x1200000022070016', 'usb:2207:0016:serial', '1:4', **kwargs)


def test_matching_requires_exact_address_not_same_model(monkeypatch):
    monkeypatch.setattr('noise_detect.dac.devices.sys.platform', 'darwin')
    device = descriptor()
    assert match_device('0x01200000022070016', [device]) == device
    with pytest.raises(ValueError):
        match_device('different-camera', [device])
    with pytest.raises(ValueError):
        match_device(device.video_id, [device, device])


def test_windows_capture_property_guid_is_not_physical_identity():
    assert video_key('\\\\?\\USB#VID_1234&PID_5678#SERIAL#{VIDEO}\\GLOBAL', 'win32') == video_key(
        '\\\\?\\usb#vid_1234&pid_5678#serial#{CONTROL}#node=4', 'win32')


def test_duplicate_serial_and_missing_serial_cannot_resume_after_rediscovery(monkeypatch):
    rows = [dict(endpoint='/dev/video0', label='camera', video_id='/dev/video0',
                 serial_identity='duplicate', attachment='1'),
            dict(endpoint='/dev/video2', label='camera', video_id='/dev/video2',
                 serial_identity='duplicate', attachment='2')]
    monkeypatch.setattr('noise_detect.dac.devices.request', lambda *_: rows)
    first, second = discover_devices(), discover_devices()
    assert first[0].identity != first[1].identity
    assert first[0].identity != second[0].identity
    assert first[0].fingerprint()['serial_identity'] == 'duplicate'
    missing = DeviceDescriptor('a', 'b', 'c', None, 'd')
    assert missing.identity.startswith('connection:')


def test_native_process_timeout_and_safe_operation_protocol(monkeypatch):
    seen = []
    def run(command, **kwargs):
        message = json.loads(kwargs['input'])
        seen.append((command, message))
        return SimpleNamespace(returncode=0, stdout=json.dumps({'ok': True, 'value': 123}))
    monkeypatch.setattr(subprocess, 'run', run)
    connection = SetpointConnection(descriptor())
    assert connection.read_setpoint() == 123
    connection.write_setpoint(512)
    assert seen[-1][1]['operation'] == 'write'
    assert seen[-1][1]['value'] == 512
    assert all('serial' not in str(command) for command, _ in seen)
    with pytest.raises(ValueError):
        connection.write_setpoint(True)
    connection.close()
    with pytest.raises(RuntimeError, match='关闭'):
        connection.read_setpoint()
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 45)
    monkeypatch.setattr(subprocess, 'run', timeout)
    with pytest.raises(RuntimeError, match='超时'):
        request({'operation': 'read'})


def test_windowed_frozen_worker_does_not_require_standard_streams(monkeypatch):
    from pathlib import Path
    monkeypatch.setattr('noise_detect.dac.devices.sys.frozen', True, raising=False)
    def run(command, **kwargs):
        assert command[1] == '--dac-worker'
        message = json.loads(Path(command[2]).read_text())
        assert message['operation'] == 'read'
        Path(command[3]).write_text(json.dumps({'ok': True, 'value': 120}))
        return SimpleNamespace(returncode=0, stdout=None)
    monkeypatch.setattr(subprocess, 'run', run)
    assert request({'operation': 'read'}) == 120


def test_worker_refuses_replaced_device_before_any_write(monkeypatch):
    from noise_detect.dac.worker import execute
    writes = []
    fake = SimpleNamespace(close=lambda: None, set_saturation=writes.append, get_saturation=lambda: 100)
    monkeypatch.setattr('noise_detect.dac.worker.backend', lambda: SimpleNamespace(open_device=lambda _: fake))
    monkeypatch.setattr('noise_detect.dac.worker.describe', lambda *_: {
        'endpoint': 'old', 'label': '', 'video_id': 'v', 'serial_identity': 'replacement', 'attachment': '2'})
    with pytest.raises(RuntimeError, match='身份'):
        execute({'operation': 'write', 'device': {'endpoint': 'old', 'video_id': 'v',
                 'serial_identity': 'original', 'attachment': '1'}, 'value': 300})
    assert writes == []


def test_windows_composite_usb_serial_reads_parent_device_id(monkeypatch):
    from noise_detect.dac import worker

    monkeypatch.setattr(worker.sys, 'platform', 'win32')
    endpoint = (
        r'\\?\usb#vid_2207&pid_0016&mi_00#7&3a7dc882&0&0000'
        r'#{6994ad05-93ef-11d0-a3cc-00a0c9223196}\global#node=3'
    )
    fake_backend = SimpleNamespace(
        usb_instance_ids=lambda _video_id: (
            r'USB\VID_2207&PID_0016&MI_00\7&3A7DC882&0&0000',
            r'USB\VID_2207&PID_0016\4AE970BFBCA8D3A1',
        )
    )
    monkeypatch.setattr(worker, 'backend', lambda: fake_backend)
    info = worker.describe(endpoint, 'UVT02 USB-BCA8D3A1', None)
    assert info['serial_identity'] == 'usb:2207:0016:4ae970bfbca8d3a1'


def test_windows_composite_usb_without_hardware_serial_stays_none(monkeypatch):
    from noise_detect.dac import worker

    monkeypatch.setattr(worker.sys, 'platform', 'win32')
    endpoint = (
        r'\\?\usb#vid_2207&pid_0016&mi_00#7&3a7dc882&0&0000'
        r'#{6994ad05-93ef-11d0-a3cc-00a0c9223196}\global#node=3'
    )
    # Parent has Windows-generated '&' instance ID or a different hub VID/PID.
    fake_backend = SimpleNamespace(
        usb_instance_ids=lambda _video_id: (
            r'USB\VID_2207&PID_0016&MI_00\7&3A7DC882&0&0000',
            r'USB\VID_2207&PID_0016\6&1234abcd&0&2',
            r'USB\VID_05E3&PID_0610\HUBSERIAL',
        )
    )
    monkeypatch.setattr(worker, 'backend', lambda: fake_backend)
    info = worker.describe(endpoint, 'UVT02', None)
    assert info['serial_identity'] is None


def test_windows_non_composite_usb_serial_parsed_directly(monkeypatch):
    from noise_detect.dac import worker

    monkeypatch.setattr(worker.sys, 'platform', 'win32')
    called = []
    monkeypatch.setattr(worker, 'backend', lambda: called.append(True))
    endpoint = (
        r'\\?\usb#vid_1234&pid_5678#ABC123456'
        r'#{6994ad05-93ef-11d0-a3cc-00a0c9223196}\global#node=2'
    )
    info = worker.describe(endpoint, 'Cam', None)
    assert info['serial_identity'] == 'usb:1234:5678:abc123456'
    assert called == []


@dataclass
class _FakeCameraFormat:
    width: int
    height: int
    fps: float = 30.0

    def resolution(self) -> QSize:
        return QSize(self.width, self.height)

    def maxFrameRate(self) -> float:
        return self.fps


class _FakeCameraDevice:
    def __init__(self, identity: str, formats: list[_FakeCameraFormat]) -> None:
        self._identity = identity
        self._formats = formats

    def id(self) -> bytes:
        return self._identity.encode("utf-8")

    def videoFormats(self) -> list[_FakeCameraFormat]:
        return list(self._formats)


def test_camera_device_resolutions_deduplicates_filters_and_sorts():
    device = _FakeCameraDevice("cam-1", [
        _FakeCameraFormat(1280, 720, 60.0),
        _FakeCameraFormat(640, 480, 30.0),
        _FakeCameraFormat(640, 480, 60.0),
        _FakeCameraFormat(0, 0, 30.0),
        _FakeCameraFormat(1920, 1080, 30.0),
    ])
    assert camera_device_resolutions(device) == ((640, 480), (1280, 720), (1920, 1080))
    with pytest.raises(ValueError):
        camera_device_resolutions(_FakeCameraDevice("empty", []))
    with pytest.raises(ValueError):
        camera_device_resolutions(None)


def _patch_preview_qt(monkeypatch):
    created_cameras = []

    class _FakeSignal:
        def __init__(self) -> None:
            self.slots = []

        def connect(self, slot, *_args) -> None:
            self.slots.append(slot)

    class _FakeQCamera:
        def __init__(self, device, parent=None) -> None:
            self.device = device
            self.parent = parent
            self.selected_format = None
            self.started = False
            self.stopped = False
            self.errorOccurred = _FakeSignal()
            created_cameras.append(self)

        def setCameraFormat(self, fmt) -> None:
            self.selected_format = fmt

        def start(self) -> None:
            self.started = True

        def stop(self) -> None:
            self.stopped = True

    class _FakeQVideoSink:
        def __init__(self, parent=None) -> None:
            self.videoFrameChanged = _FakeSignal()

    class _FakeQMediaCaptureSession:
        def __init__(self, parent=None) -> None:
            self.camera = None
            self.sink = None

        def setCamera(self, camera) -> None:
            self.camera = camera

        def setVideoSink(self, sink) -> None:
            self.sink = sink

    monkeypatch.setattr("noise_detect.dac.preview.QCamera", _FakeQCamera)
    monkeypatch.setattr("noise_detect.dac.preview.QVideoSink", _FakeQVideoSink)
    monkeypatch.setattr("noise_detect.dac.preview.QMediaCaptureSession", _FakeQMediaCaptureSession)
    return created_cameras


def test_camera_preview_selects_requested_or_default_format(monkeypatch):
    cameras = _patch_preview_qt(monkeypatch)
    formats = [
        _FakeCameraFormat(320, 240, 60.0),
        _FakeCameraFormat(640, 480, 30.0),
        _FakeCameraFormat(1280, 720, 30.0),
        _FakeCameraFormat(1280, 720, 60.0),
        _FakeCameraFormat(1920, 1080, 30.0),
    ]
    device = _FakeCameraDevice("dac-cam", formats)

    default_preview = CameraPreview(device)
    assert default_preview.requested_resolution is None
    assert default_preview.selected_resolution == (640, 480)
    assert default_preview.resolution_matched is True
    assert cameras[-1].selected_format == formats[1]

    matched_preview = CameraPreview(device, resolution=(1280, 720))
    assert matched_preview.requested_resolution == (1280, 720)
    assert matched_preview.selected_resolution == (1280, 720)
    assert matched_preview.resolution_matched is True
    assert cameras[-1].selected_format == formats[3]

    fallback_preview = CameraPreview(device, resolution=(2560, 1440))
    assert fallback_preview.requested_resolution == (2560, 1440)
    assert fallback_preview.selected_resolution == (640, 480)
    assert fallback_preview.resolution_matched is False
    assert cameras[-1].selected_format == formats[1]


def test_camera_preview_tracks_actual_resolution_and_validates_input(monkeypatch):
    _patch_preview_qt(monkeypatch)
    device = _FakeCameraDevice("dac-cam", [_FakeCameraFormat(640, 480, 30.0)])
    preview = CameraPreview(device, resolution=(640, 480))
    assert preview.actual_resolution is None

    class _FakeFrame:
        def __init__(self, width: int, height: int, valid: bool = True) -> None:
            self._width = width
            self._height = height
            self._valid = valid

        def isValid(self) -> bool:
            return self._valid

        def toImage(self) -> QImage:
            img = QImage(self._width, self._height, QImage.Format.Format_RGB32)
            img.fill(0xFF808080)
            return img

    preview._receive(_FakeFrame(640, 480, valid=False))
    assert preview.actual_resolution is None

    preview._receive(_FakeFrame(800, 600, valid=True))
    assert preview.actual_resolution == (800, 600)
    taken = preview.take_latest()
    assert taken is not None
    assert taken[1].mean == pytest.approx(128.0)

    preview.close()
    preview._receive(_FakeFrame(1280, 720, valid=True))
    assert preview.actual_resolution == (800, 600)

    for bad in [(0, 480), (640, -1), (640, True), (640,), (640.0, 480)]:
        with pytest.raises(ValueError):
            CameraPreview(device, resolution=bad)
