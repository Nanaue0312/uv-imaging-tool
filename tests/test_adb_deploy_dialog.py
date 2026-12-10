import time

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from noise_detect.defects.adb_deploy import Device, Receipt
from noise_detect.ui import adb_deploy_dialog as ui


class FakeClient:
    def __init__(self, devices):
        self.inventory = devices
        self.discoveries = 0
        self.deployments = []

    def devices(self):
        self.discoveries += 1
        return self.inventory

    def deploy(self, marks, device, **confirmation):
        self.deployments.append((marks, device, confirmation))
        return Receipt(device.serial, '/oem/usr/share/.original.bak')


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


def wait_for_task(dialog):
    deadline = time.monotonic() + 5
    while dialog._task is not None and time.monotonic() < deadline:
        QTest.qWait(10)
    assert dialog._task is None


@pytest.mark.parametrize('count', [1, 2])
def test_selection_reconfirmation_and_honest_result(app, count):
    devices = [Device(f'board-{n}', f'transport_id:{n + 1}') for n in range(count)]
    fake = FakeClient(devices)
    marks = {(1, 2): 0}
    dialog = ui.DeployDialog(None, marks, 'usb-path-7', adb=fake)
    marks.clear()  # The reviewed table is snapshotted before asynchronous work.
    wait_for_task(dialog)
    assert dialog.devices.currentIndex() == -1
    assert not dialog.deploy.isEnabled()
    dialog.devices.setCurrentIndex(0)
    dialog.serial.setText(devices[0].serial)
    assert not dialog.deploy.isEnabled()
    dialog.geometry.setChecked(True)
    assert dialog.deploy.isEnabled()
    if count > 1:
        dialog.devices.setCurrentIndex(1)
    else:
        dialog.refresh.click()
        wait_for_task(dialog)
        dialog.devices.setCurrentIndex(0)
    assert not dialog.serial.text() and not dialog.geometry.isChecked() and not dialog.deploy.isEnabled()
    dialog.geometry.setChecked(True)
    dialog.serial.setText('another-board')
    assert not dialog.deploy.isEnabled()
    dialog.serial.setText(devices[-1].serial)
    assert dialog.deploy.isEnabled() and not fake.deployments
    dialog.deploy.click()
    wait_for_task(dialog)
    assert fake.deployments == [({(1, 2): 0}, devices[-1], dict(source_identity='usb-path-7',
                                confirmed_serial=devices[-1].serial, native_geometry_confirmed=True))]
    text = dialog.status.toPlainText()
    assert '待重新加载' in text and '未重启' in text and '.original.bak' in text
    assert not dialog.deploy.isEnabled()
    dialog.close()


@pytest.mark.parametrize(('marks', 'source'), [({}, 'board'), ({(2, 4): 1}, None), ({(2000, 3): 0}, 'board')])
def test_invalid_context_never_even_enumerates(app, marks, source):
    fake = FakeClient([])
    dialog = ui.DeployDialog(None, marks, source, adb=fake)
    assert not dialog.deploy.isEnabled() and not dialog.refresh.isEnabled()
    assert not fake.discoveries and not fake.deployments and dialog.status.toPlainText()
    dialog.close()


@pytest.mark.parametrize('external', [False, True])
def test_region_only_dialog_requires_device_domain_and_review(app, tmp_path, monkeypatch, external):
    from test_region_table import sample_asset
    from noise_detect.defects.adb_deploy import REGION_TARGET
    from noise_detect.defects.flatfield import save_asset

    path = tmp_path / 'reviewed.npz'
    save_asset(path, sample_asset(sparse=True))
    board = Device('board-2', 'transport_id:2')
    fake = FakeClient([board])
    def deploy_regions(asset, marks, device, **confirmation):
        fake.deployments.append((marks, device, confirmation))
        return Receipt(device.serial, None, REGION_TARGET)
    fake.deploy_regions = deploy_regions
    dialog = ui.DeployDialog(None, {}, None if external else 'uvc-path-7', adb=fake,
                             reviewed_npz=None if external else path.read_bytes())
    if external:
        assert fake.discoveries == 0
        monkeypatch.setattr(ui.QFileDialog, 'getOpenFileName', lambda *a: (str(path), ''))
        dialog.choose.click()
    wait_for_task(dialog)
    assert REGION_TARGET in dialog.source.text() and '旧固件' in dialog.explanation.text()
    assert dialog.devices.currentIndex() == -1 and not dialog.deploy.isEnabled()
    dialog.devices.setCurrentIndex(0)
    dialog.serial.setText(board.serial)
    dialog.geometry.setChecked(True)
    dialog.review.setChecked(True)
    assert dialog.domain.currentIndex() == -1 and not dialog.deploy.isEnabled()
    dialog.domain.setCurrentIndex(1)
    dialog.review.setChecked(False)
    assert not dialog.deploy.isEnabled()
    dialog.review.setChecked(True)
    dialog.deploy.click()
    wait_for_task(dialog)
    assert fake.deployments == [({}, board, dict(source_identity='uvc-path-7', confirmed_serial='board-2',
                                native_geometry_confirmed=True, board_y_domain='y-limited'))]
    assert '旧固件' in dialog.status.toPlainText() and REGION_TARGET in dialog.status.toPlainText()
    assert dialog.domain.currentIndex() == -1 and not dialog.review.isChecked()
    dialog.close()


def test_region_mismatch_never_falls_back_to_hard_table(app, tmp_path):
    from test_region_table import sample_asset
    from noise_detect.defects.flatfield import save_asset
    path = tmp_path / 'other.npz'
    save_asset(path, sample_asset())
    fake = FakeClient([])
    dialog = ui.DeployDialog(None, {(1,2): 1}, 'different-camera', reviewed_npz=path.read_bytes(), adb=fake)
    assert not dialog.deploy.isEnabled() and not dialog.refresh.isEnabled() and fake.discoveries == 0
    assert 'USB' in dialog.status.toPlainText()
    dialog.close()


def test_public_entry_point_calls_modal_dialog_with_caller_arguments(monkeypatch):
    calls = []

    class Dialog:
        def __init__(self, *args):
            calls.append(args)

        def exec(self):
            calls.append('exec')
            return 0

    monkeypatch.setattr(ui, 'DeployDialog', Dialog)
    parent, marks = object(), {(3, 4): 1}
    assert ui.open_deploy_dialog(parent, marks, 'camera') == 0
    assert calls == [(parent, marks, 'camera'), 'exec']
