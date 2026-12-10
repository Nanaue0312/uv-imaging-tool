"""Camera-only maintenance. No adb server, camera or device filesystem used."""
import hashlib
import os
import subprocess
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest
from PySide6.QtWidgets import QWidget

from noise_detect.defects import adb_deploy as adb
from noise_detect.ui.adb_deploy_dialog import DeployDialog
from noise_detect.ui.main_window import MainWindow, VideoDevice, VideoSource
from test_adb_deploy_dialog import app, FakeClient, wait_for_task

DEVICE = adb.Device('board-1', 'model:test transport_id:21')
DIGEST = hashlib.sha256(b'reviewed').hexdigest()
RECEIPT = adb.Receipt(DEVICE.serial, None, adb.TARGET, DIGEST)


@pytest.mark.parametrize('device,receipt', [
    (replace(DEVICE, details='model:test'), RECEIPT),
    (DEVICE, replace(RECEIPT, serial='other')),
    (DEVICE, replace(RECEIPT, sha256='')),
    (DEVICE, replace(RECEIPT, target='/somewhere/else')),
])
def test_invalid_receipt_or_missing_transport_never_restarts(device, receipt):
    def forbidden(*a, **kw):
        pytest.fail('no device command permitted')
    with pytest.raises(adb.DeployError):
        adb.Adb(forbidden).reload_camera(device, receipt)


def test_reconnect_same_serial_blocks_restart():
    calls = []
    def run(args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, b'List of devices attached\nboard-1 device model:test transport_id:22\n', b'')
    with pytest.raises(adb.DeployError, match='连接已变化'):
        adb.Adb(run).reload_camera(DEVICE, RECEIPT)
    assert calls == [['adb', '-s', DEVICE.serial, 'devices', '-l']]


@pytest.mark.skipif(os.name != 'posix', reason='exercise the target POSIX shell')
def test_real_shell_guard_and_optional_restart_in_isolated_tree(tmp_path):
    def file(path, text, executable=False):
        p = tmp_path / path.lstrip('/')
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        if executable:
            p.chmod(0o755)
        return p
    target = file(adb.TARGET, 'reviewed')
    control = file('/sys/kernel/config/usb_gadget/rockchip/functions/uvc.gs1/independent_control', '1\n')
    file('/sys/kernel/config/usb_gadget/rockchip/strings/0x409/serialnumber', DEVICE.serial)
    file('/etc/init.d/S20uvcgadget', '#!/bin/sh\nexit 90\n', True)
    file('/oem/usr/bin/adb-service', '#!/bin/sh\n[ "$1" = status ]\n', True)
    file('/bin/pidof', '#!/bin/sh\n[ "$1" = rk_mpi_uvc ] && wc -l <calls\n', True)
    file('/etc/init.d/S21appinit', '#!/bin/sh\n[ "$1" = restart ] || exit 1\necho restarted >>calls\n', True)
    file('/tmp/uvc_app_ready', '')
    def run(args, **kw):
        if args[1:3] == ['-s', DEVICE.serial]:
            assert args[3:] == ['devices', '-l']
            return subprocess.CompletedProcess(args, 0, f'List of devices attached\n{DEVICE.serial} device {DEVICE.details}\n'.encode(), b'')
        assert args[:4] == ['adb', '-t', '21', 'shell']
        script = args[4]
        for prefix in ('/sys/', '/tmp/uvc_app_ready', '/oem/', '/userdata/', '/etc/'):
            script = script.replace(prefix, f'.{prefix}')
        result = subprocess.run(['/bin/sh', '-c', script], cwd=tmp_path, capture_output=True,
                                env=dict(os.environ, PATH=f'{tmp_path}/bin:/usr/bin:/bin'))
        return subprocess.CompletedProcess(args, 0, result.stdout, result.stderr)  # shell v1
    client = adb.Adb(run)
    client.check_reload(DEVICE, RECEIPT)
    calls = tmp_path / 'calls'
    assert not calls.exists()
    target.write_text('other')
    with pytest.raises(adb.DeployError, match='校验'):
        client.reload_camera(DEVICE, RECEIPT)
    target.write_text('reviewed')
    control.write_text('0')
    with pytest.raises(adb.DeployError, match='分服务'):
        client.reload_camera(DEVICE, RECEIPT)
    control.write_text('1')
    region = file(adb.REGION_TARGET, 'reviewed')
    with pytest.raises(adb.DeployError, match='合并'):
        client.reload_camera(DEVICE, RECEIPT)
    assert not calls.exists()
    client.reload_camera(DEVICE, replace(RECEIPT, target=adb.REGION_TARGET))
    region.unlink()
    client.reload_camera(DEVICE, RECEIPT)
    assert calls.read_text().splitlines() == ['restarted', 'restarted']


@pytest.mark.parametrize('mode', ['later', 'ok', 'busy', 'disconnect', 'legacy'])
def test_dialog_keeps_receipt_and_requires_separate_click(app, mode):
    actions = []
    fake = FakeClient([DEVICE])
    def check(device, receipt):
        assert device == DEVICE and receipt.serial == DEVICE.serial
        actions.append('probe')
        if mode == 'legacy':
            raise adb.DeployError('不支持')
    def restart(*args):
        actions.append('restart')
        if mode == 'disconnect':
            raise adb.DeployError('回执丢失')
    fake.check_reload, fake.reload_camera = check, restart
    parent = QWidget()
    def prepare(identity):
        assert identity == 'usb1'
        actions.append('prepare')
        if mode == 'busy':
            raise ValueError('采集中')
        return 'previous preview'
    parent.reload_preview_hooks = (prepare, lambda token: actions.append('restore') or '等待首帧。',
                                   lambda: actions.append('finish'))
    d = DeployDialog(parent, {(0,0): 0}, 'usb1', adb=fake)
    wait_for_task(d)
    d.devices.setCurrentIndex(0)
    d.serial.setText(DEVICE.serial)
    d.geometry.setChecked(True)
    d.deploy.click()
    wait_for_task(d)
    assert actions == ['probe'] and '.original.bak' in d.status.toPlainText()
    if mode == 'legacy':
        assert d.reload_button.isHidden()
    elif mode != 'later':
        d.reload_button.click()
        wait_for_task(d)
        if mode == 'busy':
            assert actions == ['probe', 'prepare']
        elif mode == 'disconnect':
            assert actions == ['probe', 'prepare', 'restart', 'finish'] and '重载未确认' in d.status.toPlainText()
        else:
            assert actions == ['probe', 'prepare', 'restart', 'restore', 'finish'] and '等待首帧' in d.status.toPlainText()
    assert len(fake.deployments) == 1 and '.original.bak' in d.status.toPlainText()
    d.close()


def test_preview_handoff_only_reopens_verified_identity_and_mode(monkeypatch):
    source = VideoSource.usb(2, 'camera', device_unique_id='usb1')
    win = NS(_active_tab=1, _closing_window=False, _recording_stopping=False, session=None,
             analysis_worker=None, recorder=None, marker_panel=NS(frame_capture=None, _verify_after=None, verification_frames=None),
             dac_panel=NS(active=False, connected=False, busy=False), worker=NS(isRunning=lambda:True),
             resolution=(1920,1080), active_source=source, _selected_source=lambda:source)
    win._close_camera = lambda: setattr(win, 'worker', None)
    with pytest.raises(ValueError):
        MainWindow._prepare_reload_preview(win, 'other')
    win.marker_panel.frame_capture = object()
    with pytest.raises(ValueError):
        MainWindow._prepare_reload_preview(win, 'usb1')
    win.marker_panel.frame_capture = None
    token = MainWindow._prepare_reload_preview(win, 'usb1')
    assert win.worker is None and token == (source, (1920,1080))
    inventory = [VideoDevice(2, 'camera', 'other')]
    monkeypatch.setattr('noise_detect.ui.main_window.probe_video_devices', lambda:inventory)
    with pytest.raises(ValueError):
        MainWindow._restore_reload_preview(win, token)
    inventory[:] = [VideoDevice(2, 'camera', 'usb1')]
    calls = []
    win._start_capture_worker = lambda src, settings, resolution: calls.append((src, resolution))
    assert '等待首帧' in MainWindow._restore_reload_preview(win, token)
    assert calls == [token]
    # A frozen/offline task never causes a new preview to be opened.
    assert MainWindow._prepare_reload_preview(win, 'usb1') is None


@pytest.mark.parametrize('actual,expected_ok', [((1920, 1080), True), ((1280, 720), False)])
def test_preview_result_requires_correct_first_frame(actual, expected_ok):
    messages, frames, closed = [], [], []
    image = NS(shape=(actual[1], actual[0], 3))
    win = NS(_active_tab=1, _last_dac_target_resolution=None, recorder=None, analysis_worker=None,
             worker=NS(take_latest=lambda:NS(plain_frame=image, captured_at=1.0)), resolution=actual,
             _reload_expected=(1920,1080), _close_camera=lambda:closed.append(True),
             marker_panel=NS(reload_preview_feedback=NS(emit=messages.append),
                             set_preview=lambda frame, **kw:frames.append(frame)),
             statusBar=lambda:NS(showMessage=lambda msg:None))
    MainWindow._poll_preview(win)
    assert bool(frames) == expected_ok and bool(closed) != expected_ok
    assert len(messages) == 1 and ('视频恢复' in messages[0]) == expected_ok
    assert win._reload_expected is None
