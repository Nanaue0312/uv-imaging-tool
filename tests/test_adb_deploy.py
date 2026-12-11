"""No adb executable or device is used by these tests."""
from pathlib import Path, PurePosixPath
from subprocess import CompletedProcess

import pytest

from noise_detect.defects.adb_deploy import Adb, DeployError, Device, DIRECTORY, RELOAD_NOTE, TARGET


PAYLOAD = b'BAD_PIXELS_V1 1920 1080 2\n0 1079 0\n1919 3 1\n'
OLD = b'original bytes, including CRLF\r\n'
MARKS = {(1919, 3): 1, (0, 1079): 0}
BOARD = Device('board-2', 'model:UVT02 transport_id:3')
CONFIRM = dict(source_identity='uvc-path-7', confirmed_serial='board-2', native_geometry_confirmed=True)


class FakeAdb:
    """Simulate shell-v1 (remote failures may exit zero), sync, and device inventory."""
    def __init__(self, target=TARGET):
        self.target = target
        self.inventory = ('board-1 device model:UVT02 transport_id:2\n'
                          'board-2 device model:UVT02 transport_id:3\n'
                          'other offline\nunauth unauthorized\n')
        self.files = {TARGET: OLD}
        self.fault = None
        self.calls = []

    def __call__(self, args, **kwargs):
        target = self.target
        directory = str(PurePosixPath(target).parent)
        self.calls.append(args)
        assert args[0] == 'adb'
        words = args[1:]
        if words != ['devices', '-l']:
            assert words[:2] == ['-s', BOARD.serial]
            words = words[2:]
        out, code = '', 0
        if words == ['devices', '-l']:
            out = 'List of devices attached\n' + self.inventory
        elif words[0] == 'push':
            _, local, remote = words
            assert PurePosixPath(remote).parent.as_posix() == directory and remote.endswith('.tmp')
            assert remote in self.files and self.files[remote] == b''
            self.files[remote] = Path(local).read_bytes()
            if self.fault == 'drop':
                self.inventory = 'board-1 device\nboard-2 offline\n'
        elif words[0] == 'pull':
            _, remote, local = words
            content = self.files[remote]
            if self.fault == ('bad-final' if remote == target else 'bad-stage'):
                content += b'corruption'
            Path(local).write_bytes(content)
        else:
            assert words[0] == 'shell'
            command = words[1]
            tokens = command.split()
            if command.startswith('if [ -L'):
                out = 'file' if target in self.files else 'absent'
            else:
                assert tokens[-3:] == ['&&', 'echo', 'DEPLOY_OK']
                out = 'DEPLOY_OK'
                if ' && mkdir -p ' in command:
                    assert command == f'[ ! -L {directory} ] && mkdir -p {directory} && echo DEPLOY_OK'
                elif command.startswith('set -C;'):
                    if self.fault == 'readonly':
                        out = 'Read-only file system'
                    else:
                        self.files[tokens[4]] = b''
                elif command.startswith('cp -p'):
                    assert tokens[2] == target and tokens[3].endswith('.bak')
                    assert tokens[4:9] == ['&&', 'cmp', '-s', target, tokens[3]]
                    if self.fault == 'backup':
                        out = 'No space left'
                    else:
                        self.files[tokens[3]] = self.files[target]
                elif command.startswith('chmod 644'):
                    assert tokens[2] in self.files
                elif ' && mv -f ' in command:
                    src, dest = tokens[-5:-3]
                    assert src.endswith('.tmp') and dest == target
                    self.files[dest] = self.files.pop(src)
                    if self.fault == 'lost-ack':
                        out, code = 'device offline', 1
                elif command.startswith('rm -f'):
                    assert tokens[2].endswith('.tmp') and tokens[2] != target
                    self.files.pop(tokens[2], None)
                else:
                    pytest.fail(f'unexpected device operation: {command}')
        return CompletedProcess(args, code, out.encode(), b'')


def test_explicit_discovery_and_serial_pinned_publish_with_backup():
    fake = FakeAdb()
    client = Adb(fake)
    assert client.devices() == [Device('board-1', 'model:UVT02 transport_id:2'), BOARD]
    result = client.deploy(MARKS, BOARD, **CONFIRM)
    assert fake.files == {TARGET: PAYLOAD, result.backup: OLD}
    assert result.serial == BOARD.serial and result.backup.startswith(DIRECTORY + '/')
    assert f'adb -s {BOARD.serial} shell mv -f {result.backup} {TARGET}' in result.recovery()
    assert '待重新加载' in RELOAD_NOTE
    assert [call[3] for call in fake.calls[1:]] == [
        'devices', 'shell', 'shell', 'shell', 'push', 'shell', 'pull', 'devices', 'shell', 'pull']
    stages = [next(c[-1] for c in fake.calls if 'push' in c)]
    again = client.deploy(MARKS, BOARD, **CONFIRM)
    assert result.backup != again.backup
    assert stages[0] != [c[-1] for c in fake.calls if 'push' in c][-1]


def test_no_previous_file_returns_distinct_recovery_instructions():
    fake = FakeAdb()
    del fake.files[TARGET]
    result = Adb(fake).deploy(MARKS, BOARD, **CONFIRM)
    assert fake.files == {TARGET: PAYLOAD} and result.backup is None
    assert f'adb -s {BOARD.serial} shell rm -f {TARGET}' in result.recovery()


@pytest.mark.parametrize('fault', ['readonly', 'backup', 'bad-stage', 'drop'])
def test_precommit_failure_never_changes_original(fault):
    fake = FakeAdb()
    fake.fault = fault
    with pytest.raises(DeployError, match='未替换目标表'):
        Adb(fake).deploy(MARKS, BOARD, **CONFIRM)
    assert not any(' && mv -f ' in call[-1] for call in fake.calls)
    assert fake.files[TARGET] == OLD and not any(p.endswith('.tmp') for p in fake.files)
    if fault in ('readonly', 'backup'):
        assert not any('push' in call for call in fake.calls)


@pytest.mark.parametrize('fault', ['bad-final', 'lost-ack'])
def test_uncertain_commit_reports_recovery_not_success(fault):
    fake = FakeAdb()
    fake.fault = fault
    with pytest.raises(DeployError, match='替换结果未确认') as error:
        Adb(fake).deploy(MARKS, BOARD, **CONFIRM)
    backup, = [path for path in fake.files if path.endswith('.bak')]
    assert backup in str(error.value) and fake.files[backup] == OLD
    assert '已部署' not in str(error.value)


@pytest.mark.parametrize('marks', [{}, {(1920, 0): 0}, {(0, -1): 1}, {(0, 0): 2}])
def test_invalid_or_empty_table_stops_before_device_access(marks):
    fake = FakeAdb()
    with pytest.raises(ValueError):
        Adb(fake).deploy(marks, BOARD, **CONFIRM)
    assert not fake.calls


@pytest.mark.parametrize('change', [dict(confirmed_serial='board-1'), dict(source_identity=' '),
                                    dict(native_geometry_confirmed=False)])
def test_requires_identity_confirmation_and_native_geometry(change):
    fake = FakeAdb()
    with pytest.raises(DeployError):
        Adb(fake).deploy(MARKS, BOARD, **(CONFIRM | change))
    assert not fake.calls


@pytest.mark.parametrize('inventory', ['board-2 unauthorized\n', 'board-1 device\n',
                                       'board-2 device model:UVT02 transport_id:4\n',
                                       'board-2 device\nboard-2 device\n'])
def test_missing_reconnected_or_ambiguous_target_stops_before_device_access(inventory):
    fake = FakeAdb()
    fake.inventory = inventory
    with pytest.raises(DeployError):
        Adb(fake).deploy(MARKS, BOARD, **CONFIRM)
    assert len(fake.calls) == 1 and fake.calls[0][-2:] == ['devices', '-l']


def test_exact_capture_serial_cannot_be_redirected_to_other_online_board():
    fake = FakeAdb()
    with pytest.raises(DeployError, match='另一台'):
        Adb(fake).deploy(MARKS, BOARD, **(CONFIRM | dict(source_identity='board-1')))
    assert len(fake.calls) == 1 and fake.calls[0][-2:] == ['devices', '-l']


@pytest.mark.parametrize('fault', [None, 'bad-stage', 'bad-final', 'lost-ack', 'drop'])
def test_regions_publish_one_file_without_changing_cal(fault):
    from test_region_table import sample_asset
    from noise_detect.defects.adb_deploy import REGION_TARGET
    from noise_detect.defects.region_table import compile_region_table

    fake = FakeAdb(REGION_TARGET)
    fake.files[REGION_TARGET] = b'previous region table'
    fake.fault = fault
    asset = sample_asset(sparse=True)
    confirmation = CONFIRM | dict(board_y_domain='y-limited')
    if fault:
        with pytest.raises(DeployError) as error:
            Adb(fake).deploy_regions(asset, {}, BOARD, **confirmation)
        if fault in ('bad-stage', 'drop'):
            assert fake.files[REGION_TARGET] == b'previous region table'
        else:
            assert REGION_TARGET in str(error.value) and '替换结果未确认' in str(error.value)
    else:
        receipt = Adb(fake).deploy_regions(asset, {}, BOARD, **confirmation)
        assert fake.files[REGION_TARGET] == compile_region_table(asset, {}, **confirmation)
        assert fake.files[receipt.backup] == b'previous region table'
        assert receipt.target == REGION_TARGET and receipt.recovery().endswith(REGION_TARGET)
    assert fake.files[TARGET] == OLD
    assert not any(TARGET in ' '.join(call) for call in fake.calls)
    assert sum('push' in call for call in fake.calls) == 1


def test_first_region_publish_keeps_cal_and_reports_region_only_rollback():
    from test_region_table import sample_asset
    from noise_detect.defects.adb_deploy import REGION_TARGET
    fake = FakeAdb(REGION_TARGET)
    receipt = Adb(fake).deploy_regions(sample_asset(), MARKS, BOARD, **CONFIRM, board_y_domain='decoded-full')
    assert fake.files[TARGET] == OLD and fake.files[REGION_TARGET].startswith(b'UVCRGN1\0')
    assert receipt.backup is None and receipt.recovery().endswith(f'rm -f {REGION_TARGET}')


def test_deploy_npz_and_region_binary_streamlined():
    from dataclasses import replace
    from test_region_table import sample_asset
    from noise_detect.defects.adb_deploy import REGION_TARGET
    from noise_detect.defects.region_table import compile_region_table

    fake = FakeAdb(REGION_TARGET)
    arbitrary = replace(sample_asset(sparse=True), source_kind=None, source_identity=None, geometry_confirmed=False)
    receipt = Adb(fake).deploy_npz(arbitrary, BOARD, board_y_domain='y-limited')
    assert receipt.target == REGION_TARGET
    assert fake.files[REGION_TARGET].startswith(b'UVCRGN1\0')

    wrong_serial_blob = compile_region_table(
        arbitrary, {}, source_identity=None, confirmed_serial='board-1',
        native_geometry_confirmed=True, board_y_domain='decoded-full', strict_source=False,
    )
    with pytest.raises(DeployError, match='不一致'):
        Adb(fake).deploy_region_binary(wrong_serial_blob, BOARD)

    matching_blob = compile_region_table(
        arbitrary, {}, source_identity=None, confirmed_serial=BOARD.serial,
        native_geometry_confirmed=True, board_y_domain='decoded-full', strict_source=False,
    )
    receipt2 = Adb(fake).deploy_region_binary(matching_blob, BOARD)
    assert receipt2.backup is not None and fake.files[REGION_TARGET] == matching_blob


def test_region_mismatches_stop_before_remote_io():
    from test_region_table import sample_asset
    fake = FakeAdb()
    for mismatch in (dict(confirmed_serial='board-1'), dict(source_identity='another'),
                     dict(native_geometry_confirmed=False), dict(board_y_domain='auto')):
        with pytest.raises((ValueError, DeployError)):
            Adb(fake).deploy_regions(sample_asset(), MARKS, BOARD,
                                     **(CONFIRM | dict(board_y_domain='decoded-full') | mismatch))
    assert not fake.calls


def test_shell_transaction_and_manual_restore_in_fake_filesystem(tmp_path, monkeypatch):
    import os
    import subprocess
    from noise_detect.defects import adb_deploy
    from noise_detect.defects.cal import parse_cal

    if os.name != 'posix':
        pytest.skip('the target shell is POSIX; the portable fake runs on all hosts')
    # Only relative names in an isolated fake device directory; never invoke adb.
    monkeypatch.setattr(adb_deploy, 'DIRECTORY', '.')
    monkeypatch.setattr(adb_deploy, 'TARGET', './bad_pixels_1920x1080.cal')
    target = tmp_path / 'bad_pixels_1920x1080.cal'
    target.write_bytes(b'BAD_PIXELS_V1 1920 1080 1\r\n7 8 0\r\n')
    original = target.read_bytes()
    loaded = parse_cal(target.read_text()).marks

    def run(args, **kwargs):
        assert args[:3] == ['adb', '-s', BOARD.serial]
        operation = args[3]
        if operation == 'devices':
            out = f'List of devices attached\n{BOARD.serial} device {BOARD.details}\n'.encode()
        elif operation == 'shell':
            # Preserve the legacy daemon's lack of a remote exit status.
            out = subprocess.run(['/bin/sh', '-c', args[4]], cwd=tmp_path, capture_output=True).stdout
        elif operation == 'pull':
            Path(args[5]).write_bytes((tmp_path / args[4]).read_bytes())
            out = b''
        else:
            assert operation == 'push'
            (tmp_path / args[5]).write_bytes(Path(args[4]).read_bytes())
            out = b''
        return CompletedProcess(args, 0, out, b'')

    receipt = Adb(run).deploy(MARKS, BOARD, **CONFIRM)
    assert loaded == {(7, 8): 0}  # File publication didn't alter existing process state.
    assert parse_cal(target.read_text()).marks == MARKS  # A fresh reader sees the new table.
    instruction = receipt.recovery().splitlines()[-1].split()
    assert instruction[:4] == ['adb', '-s', BOARD.serial, 'shell']
    subprocess.run(instruction[4:], cwd=tmp_path, check=True)
    assert target.read_bytes() == original and parse_cal(target.read_text()).marks == loaded
