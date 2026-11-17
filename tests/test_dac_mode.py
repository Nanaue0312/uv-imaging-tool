"""Mode contract and recovery tests; no camera or firmware is required."""
import json
from types import SimpleNamespace

import pytest

from noise_detect.dac.calibration import CalibrationProject
from noise_detect.dac.devices import DeviceDescriptor, SetpointConnection
from noise_detect.dac.mode import (
    NORMAL, CALIBRATION_LINEAR, MODE_PROTOCOL, MODE_SELECTOR, decode_mode, encode_mode, mode,
)
from noise_detect.dac.session import ManualSession, SessionStartError, BrightnessSample
from noise_detect.dac.worker import execute


class Device:
    def __init__(self, identity, value):
        self.identity, self.value = identity, value
        self.current_mode = NORMAL
        self.events = []
        self.fail_input = None
        self.fail_mode = None
        self.lost_reply = False
        self.ignore_mode_write = False

    def read_mode(self):
        return self.current_mode

    def write_mode(self, value):
        self.events.append(('mode', value))
        if value == self.fail_mode:
            raise OSError('mode disconnected')
        if not self.ignore_mode_write:
            self.current_mode = value
        if self.lost_reply and value == CALIBRATION_LINEAR:
            raise TimeoutError('mode applied but response lost')

    def read_setpoint(self):
        return self.value

    def write_setpoint(self, value):
        self.events.append(('input', value))
        if value == self.fail_input:
            raise OSError('input disconnected')
        self.value = value


def setup():
    target, reference = Device('target', 700), Device('reference', 900)
    return CalibrationProject('target', 'reference'), target, reference


@pytest.mark.parametrize('value', [True, False, -1, 2, 256, '1', None, 1.0])
def test_invalid_modes_rejected(value):
    with pytest.raises(ValueError):
        mode(value)
    with pytest.raises(ValueError):
        encode_mode(value)


@pytest.mark.parametrize('payload', [b'', b'\x00\x00', bytes(34), b'\x02'])
def test_mode_decoder_rejects_legacy_or_malformed_response(payload):
    with pytest.raises(ValueError):
        decode_mode(payload)


def test_wire_contract_uses_new_selector_and_exactly_one_byte():
    assert MODE_SELECTOR == 0x0D
    assert decode_mode(encode_mode(NORMAL)) == NORMAL
    assert encode_mode(CALIBRATION_LINEAR) == b'\x01'


def test_two_successive_sessions_only_switch_target_and_restore_before_mode(tmp_path):
    project, target, reference = setup()
    for _ in range(2):
        session = ManualSession(project, target, reference, confirmed=True)
        assert (target.current_mode, reference.current_mode) == (CALIBRATION_LINEAR, NORMAL)
        session.select(256)
        session.adjust(333)
        assert session.stop() == ()
        assert (target.value, reference.value) == (700, 900)
        assert target.current_mode == reference.current_mode == NORMAL
        assert target.events[-2:] == [('input', 700), ('mode', NORMAL)]
        assert not any(kind == 'mode' for kind, _ in reference.events)
        events = list(target.events)
        session.stop()
        assert target.events == events
    project.save(tmp_path / 'mode.json')
    doc = json.loads((tmp_path / 'mode.json').read_text())
    assert doc['version'] == 2
    restored = CalibrationProject.load(tmp_path / 'mode.json')
    assert restored.sessions == project.sessions
    assert all(entry['target_linear_verified'] for entry in restored.sessions)
    assert all(set(entry['restore_results'].values()) == {'verified'} for entry in restored.sessions)


@pytest.mark.parametrize('which', ['target', 'reference'])
def test_residual_mode_blocks_without_any_write(which):
    project, target, reference = setup()
    (target if which == 'target' else reference).current_mode = CALIBRATION_LINEAR
    with pytest.raises(ValueError, match='残留'):
        ManualSession(project, target, reference, confirmed=True)
    assert target.events == reference.events == []
    assert project.sessions == []


def test_backup_failure_never_writes(monkeypatch):
    project, target, reference = setup()
    def fail():
        raise OSError('read failed')
    monkeypatch.setattr(reference, 'read_setpoint', fail)
    with pytest.raises(OSError):
        ManualSession(project, target, reference, confirmed=True)
    assert target.events == reference.events == []


@pytest.mark.parametrize('failure', ['lost_reply', 'ignore_mode_write'])
def test_partial_start_failure_exposes_recovery_evidence(failure):
    project, target, reference = setup()
    setattr(target, failure, True)
    with pytest.raises(SessionStartError) as caught:
        ManualSession(project, target, reference, confirmed=True)
    session = caught.value.session
    assert not session.active
    assert target.current_mode == NORMAL
    assert project.sessions[0]['target_linear_verified'] is False
    assert project.sessions[0]['restore_errors'] == []
    assert session.stop() == ()


def test_partial_start_and_recovery_failure_is_not_hidden():
    project, target, reference = setup()
    target.lost_reply = True
    target.fail_mode = NORMAL
    with pytest.raises(SessionStartError, match='目标模式恢复失败') as caught:
        ManualSession(project, target, reference, confirmed=True)
    assert caught.value.session.evidence['restore_results']['target_mode'] == 'unknown'
    assert target.current_mode == CALIBRATION_LINEAR


def test_input_restore_failure_still_exits_linear_mode_and_restores_other_camera():
    project, target, reference = setup()
    session = ManualSession(project, target, reference, confirmed=True)
    session.select(256)
    target.fail_input = 700
    errors = session.stop()
    assert len(errors) == 1 and '目标输入' in errors[0]
    assert target.current_mode == NORMAL
    assert reference.value == 900
    assert session.evidence['restore_results']['target_input'] == 'unknown'
    assert session.evidence['restore_results']['target_mode'] == 'verified'


@pytest.mark.parametrize('operation', ['select', 'adjust', 'record'])
@pytest.mark.parametrize('which', ['target', 'reference'])
def test_external_mode_change_stops_before_new_measurement(operation, which):
    project, target, reference = setup()
    session = ManualSession(project, target, reference, confirmed=True)
    session.select(256)
    (target if which == 'target' else reference).current_mode = (
        NORMAL if which == 'target' else CALIBRATION_LINEAR)
    with pytest.raises(ValueError, match='模式变化'):
        if operation == 'select':
            session.select(512)
        elif operation == 'adjust':
            session.adjust(300)
        else:
            session.record(BrightnessSample(120, 0), BrightnessSample(120, 0))
    assert not session.active
    assert project.points == ()
    assert target.current_mode == reference.current_mode == NORMAL


def test_mode_ipc_uses_validated_values_and_identity_check(monkeypatch):
    descriptor = DeviceDescriptor('endpoint', 'camera', 'video', 'serial', 'attachment')
    state = {'mode': NORMAL, 'closed': 0}
    def set_mode(value):
        state['mode'] = value
    def close():
        state['closed'] += 1
    device = SimpleNamespace(get_mode=lambda: state['mode'], set_mode=set_mode, close=close)
    monkeypatch.setattr('noise_detect.dac.worker.backend', lambda: SimpleNamespace(open_device=lambda _: device))
    monkeypatch.setattr('noise_detect.dac.worker.describe', lambda *_: dict(descriptor.fingerprint(), label=''))
    monkeypatch.setattr('noise_detect.dac.devices.request', execute)
    connection = SetpointConnection(descriptor)
    assert connection.read_mode() == NORMAL
    connection.write_mode(CALIBRATION_LINEAR)
    assert connection.read_mode() == CALIBRATION_LINEAR
    with pytest.raises(ValueError):
        connection.write_mode(True)
    with pytest.raises(ValueError):
        execute({'operation': 'write_mode', 'device': descriptor.fingerprint(), 'value': 2})
    changed = dict(descriptor.fingerprint(), attachment='replaced')
    with pytest.raises(RuntimeError, match='身份'):
        execute({'operation': 'write_mode', 'device': changed, 'value': NORMAL})
    assert state['mode'] == CALIBRATION_LINEAR
    connection.close()
    with pytest.raises(RuntimeError, match='关闭'):
        connection.read_mode()


def test_legacy_project_loads_but_new_session_never_reuses_manual_confirmation(tmp_path):
    project, target, reference = setup()
    path = tmp_path / 'legacy.json'
    project.save(path)
    doc = json.loads(path.read_text())
    doc['version'] = 1
    doc['sessions'] = [dict(original_target=700, original_reference=900,
                            identity_confirmed=True, started_utc='2026-01-01T00:00:00+00:00',
                            stopped_utc=None, restore_errors=None)]
    path.write_text(json.dumps(doc))
    restored = CalibrationProject.load(path)
    target.current_mode = CALIBRATION_LINEAR
    with pytest.raises(ValueError, match='残留'):
        ManualSession(restored, target, reference, confirmed=True)
    assert len(restored.sessions) == 1


def test_corrupt_mode_evidence_rejected(tmp_path):
    project, target, reference = setup()
    session = ManualSession(project, target, reference, confirmed=True)
    session.stop()
    path = tmp_path / 'mode.json'
    project.save(path)
    doc = json.loads(path.read_text())
    assert doc['sessions'][0]['mode_protocol'] == MODE_PROTOCOL
    doc['sessions'][0]['original_target_mode'] = True
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        CalibrationProject.load(path)
