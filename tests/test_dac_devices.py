import json
import subprocess
from types import SimpleNamespace

import pytest

from noise_detect.dac.devices import (
    DeviceDescriptor, SetpointConnection, discover_devices, match_device, request, video_key,
)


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
