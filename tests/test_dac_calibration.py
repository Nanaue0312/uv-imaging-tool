import io
import json
import struct
import zipfile

import pytest

from noise_detect.dac.calibration import CalibrationProject, ManualPoint, NODE_X


def point(x, y):
    return ManualPoint(x, y, 120.0, 119.5, '2026-01-01T00:00:00+00:00')


def test_complete_manual_points_export_exact_firmware_lut():
    project = CalibrationProject('target-serial', 'reference-serial')
    for x in NODE_X:
        project.record(point(x, x))
    with zipfile.ZipFile(io.BytesIO(project.export_bundle())) as archive:
        payload = archive.read('curve.bin')
        assert len(payload) == 8192
        assert struct.unpack('<4096H', payload) == tuple(range(4096))
        doc = json.loads(archive.read('curve.json'))
        assert doc['device_applied'] is False
        assert doc['fit']['all_inputs_verified'] is False
        assert len(doc['manual_points']) == 17
        assert len(archive.read('curve.csv').decode().splitlines()) == 4097


def test_project_round_trip_preserves_partial_points_and_rejects_other_devices(tmp_path):
    project = CalibrationProject('target-serial', 'reference-serial')
    project.record(point(0, 32))
    path = tmp_path / 'partial.json'
    project.save(path)
    restored = CalibrationProject.load(path)
    assert restored.points == project.points
    restored.require_devices('target-serial', 'reference-serial')
    with pytest.raises(ValueError, match='身份'):
        restored.require_devices('different-target', 'reference-serial')
    with pytest.raises(ValueError, match='17'):
        restored.export_bundle()


class Device:
    def __init__(self, identity, value):
        self.identity, self.value = identity, value
        self.writes = []
        self.fail_value = None
        self.mode = 0
        self.mode_writes = []

    def read_mode(self):
        return self.mode

    def write_mode(self, value):
        self.mode_writes.append(value)
        self.mode = value

    def read_setpoint(self):
        return self.value

    def write_setpoint(self, value):
        self.writes.append(value)
        if value == self.fail_value:
            raise OSError('device disconnected')
        self.value = value


def test_manual_session_waits_for_fresh_frames_records_and_restores(tmp_path):
    from noise_detect.dac.session import ManualSession, BrightnessSample
    target, reference = Device('target', 700), Device('reference', 900)
    project = CalibrationProject('target', 'reference')
    now = [10.0]
    session = ManualSession(project, target, reference, confirmed=True, clock=lambda: now[0])
    assert target.writes == reference.writes == []
    session.select(256)
    session.adjust(300)
    assert reference.value == 256
    with pytest.raises(ValueError, match='稳定'):
        session.record(BrightnessSample(120, 10.1), BrightnessSample(119, 10.1))
    now[0] = 10.6
    session.record(BrightnessSample(120, 10.55), BrightnessSample(119, 10.55))
    assert project.points[0].y == 300
    assert session.stop() == ()
    assert (target.value, reference.value) == (700, 900)
    counts = len(target.writes), len(reference.writes)
    assert session.stop() == ()
    assert (len(target.writes), len(reference.writes)) == counts
    with pytest.raises(RuntimeError):
        session.adjust(301)
    project.save(tmp_path / 'session.json')
    saved = json.loads((tmp_path / 'session.json').read_text())
    assert saved['sessions'][0]['restore_errors'] == []
    assert saved['sessions'][0]['original_target'] == 700
    loaded = CalibrationProject.load(tmp_path / 'session.json')
    assert loaded.sessions == project.sessions


def test_lut_rounding_last_short_segment_plateaus_and_nonzero_endpoints():
    project = CalibrationProject('target', 'reference')
    ys = [10] + [11] * 15 + [20]
    for x, y in zip(NODE_X, ys):
        project.record(point(x, y))
    lut = project.lut()
    assert lut[0] == 10
    assert lut[127] == 10
    assert lut[128] == 11  # exactly half, round up
    assert lut[3840] == 11
    assert lut[4094] == 20
    assert lut[4095] == 20
    assert [lut[x] for x in NODE_X] == ys
    project.record(point(256, 9))
    with pytest.raises(ValueError, match='下降冲突'):
        project.export_bundle()
    assert project.points[1].y == 9  # never silently repair measured points


@pytest.mark.parametrize('bad', [True, -1, 4096, 1.0, '1'])
def test_bad_output_codes_rejected(bad):
    with pytest.raises(ValueError):
        point(0, bad)


def test_failed_partial_write_restores_both_and_prevents_continuation():
    from noise_detect.dac.session import ManualSession
    target, reference = Device('target', 700), Device('reference', 900)
    target.fail_value = 256
    project = CalibrationProject('target', 'reference')
    session = ManualSession(project, target, reference, confirmed=True)
    with pytest.raises(OSError):
        session.select(256)
    assert (target.value, reference.value) == (700, 900)
    assert session.active is False
    assert project.points == ()
    with pytest.raises(RuntimeError):
        session.select(512)


def test_restoration_failure_does_not_skip_other_device_or_claim_success():
    from noise_detect.dac.session import ManualSession
    target, reference = Device('target', 700), Device('reference', 900)
    project = CalibrationProject('target', 'reference')
    session = ManualSession(project, target, reference, confirmed=True)
    session.select(256)
    reference.fail_value = 900
    errors = session.stop()
    assert len(errors) == 1 and '参考' in errors[0]
    assert target.value == 700
    assert project.sessions[0]['restore_errors'] == list(errors)


def test_confirmation_and_identity_gate_before_any_writes():
    from noise_detect.dac.session import ManualSession
    target, reference = Device('target', 700), Device('reference', 900)
    project = CalibrationProject('target', 'reference')
    with pytest.raises(ValueError, match='确认'):
        ManualSession(project, target, reference, confirmed=False)
    with pytest.raises(ValueError, match='身份'):
        ManualSession(CalibrationProject('another', 'reference'), target, reference, confirmed=True)
    assert target.writes == reference.writes == []


@pytest.mark.parametrize('stamp', [9, 10.49, 11, float('nan')])
def test_old_pre_settle_future_or_invalid_samples_cannot_be_recorded(stamp):
    from noise_detect.dac.session import ManualSession, BrightnessSample
    target, reference = Device('target', 700), Device('reference', 900)
    project = CalibrationProject('target', 'reference')
    now = [10.0]
    session = ManualSession(project, target, reference, confirmed=True, clock=lambda: now[0])
    session.select(0)
    now[0] = 10.6
    with pytest.raises(ValueError):
        session.record(BrightnessSample(120, stamp), BrightnessSample(120, 10.55))
    assert project.points == ()
    session.stop()


def test_corrupt_project_rejected_without_replacing_existing_file(tmp_path):
    project = CalibrationProject('target', 'reference')
    project.record(point(0, 10))
    path = tmp_path / 'project.json'
    project.save(path)
    doc = json.loads(path.read_text())
    doc['points'].append(doc['points'][0])
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match='重复'):
        CalibrationProject.load(path)


def test_atomic_save_failure_preserves_last_project(tmp_path, monkeypatch):
    project = CalibrationProject('target', 'reference')
    project.record(point(0, 10))
    path = tmp_path / 'project.json'
    project.save(path)
    previous = path.read_bytes()
    project.record(point(256, 20))
    def fail_replace(*args):
        raise OSError('disk failure')
    monkeypatch.setattr('os.replace', fail_replace)
    with pytest.raises(OSError, match='disk failure'):
        project.save(path)
    assert path.read_bytes() == previous
    assert len(list(tmp_path.iterdir())) == 1


def test_unfinished_saved_session_is_not_reported_as_restored(tmp_path):
    from noise_detect.dac.session import ManualSession
    target, reference = Device('target', 700), Device('reference', 900)
    project = CalibrationProject('target', 'reference')
    session = ManualSession(project, target, reference, confirmed=True)
    session.select(256)
    path = tmp_path / 'in_progress.json'
    project.save(path)
    loaded = CalibrationProject.load(path)
    assert loaded.sessions[0]['restore_errors'] is None
    assert loaded.sessions[0]['stopped_utc'] is None
    session.stop()


def test_expired_previews_are_rejected_even_after_settling():
    from noise_detect.dac.session import ManualSession, BrightnessSample
    target, reference = Device('target', 700), Device('reference', 900)
    project = CalibrationProject('target', 'reference')
    now = [10.0]
    session = ManualSession(project, target, reference, confirmed=True, clock=lambda: now[0])
    session.select(0)
    now[0] = 13.0
    with pytest.raises(ValueError, match='过期'):
        session.record(BrightnessSample(120, 10.6), BrightnessSample(120, 12.9))
    assert project.points == ()
    session.stop()


def test_readback_mismatch_stops_and_restores_instead_of_recording():
    from noise_detect.dac.session import ManualSession, BrightnessSample
    target, reference = Device('target', 700), Device('reference', 900)
    project = CalibrationProject('target', 'reference')
    session = ManualSession(project, target, reference, confirmed=True)
    session.select(256)
    target.value = 500  # outside writer changed device
    with pytest.raises(ValueError, match='读回'):
        session.record(BrightnessSample(120, 0), BrightnessSample(120, 0))
    assert project.points == ()
    assert session.active is False
    assert (target.value, reference.value) == (700, 900)
