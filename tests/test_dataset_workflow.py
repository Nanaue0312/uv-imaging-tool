"""Acquisition, arbitrary dataset analysis, NPZ->BIN conversion, and ADB upload tests."""
import json
import re
import time

import cv2
import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from noise_detect.defects.adb_deploy import Device, REGION_TARGET, Receipt
from noise_detect.defects.flatfield import (
    FlatfieldAsset,
    apply_asset,
    discover_datasets,
    inspect_dataset,
    load_asset,
    save_asset,
    scan_datasets,
    summarize_asset,
)
from noise_detect.defects.region_table import compile_region_table, export_region_bin, parse_region_table
from noise_detect.ui.dataset_panel import DatasetPanel
from noise_detect.ui.flatfield_replay_dialog import ReplayDialog
from test_flatfield import make_capture


class _FakeAdb:
    def __init__(self, devices=None):
        self.inventory = list(devices or [])
        self.discoveries = 0
        self.npz_uploads = []
        self.bin_uploads = []
        self.reloads = []
        self.reload_supported = True

    def devices(self):
        self.discoveries += 1
        return list(self.inventory)

    def deploy_npz(self, asset, device, *, board_y_domain='decoded-full'):
        self.npz_uploads.append((asset, device, board_y_domain))
        return Receipt(device.serial, f'{REGION_TARGET}.bak', REGION_TARGET, 'a' * 64)

    def deploy_region_binary(self, payload, device):
        info = parse_region_table(payload)
        self.bin_uploads.append((info, device))
        return Receipt(device.serial, None, REGION_TARGET, 'b' * 64)

    def check_reload(self, device, receipt):
        if not self.reload_supported:
            raise ValueError('旧固件不支持分服务重载')

    def reload_camera(self, device, receipt):
        self.reloads.append((device, receipt))


def _wait_until(predicate, timeout=15.0):
    app = QApplication.instance() or QApplication([])
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert predicate()


def _make_plain_images(directory, brightness, *, count=5, size=(64, 48), ext='.png', defect=(47, 9, 235)):
    directory.mkdir(parents=True, exist_ok=True)
    w, h = size
    for i in range(count):
        img = np.full((h, w, 3), brightness, np.uint8)
        if defect is not None:
            dx, dy, val = defect
            img[dy, dx] = val
        ok, buf = cv2.imencode(ext, img)
        assert ok
        (directory / f'img_{i + 1:03d}{ext}').write_bytes(buf.tobytes())
    return directory


def test_capture_state_names_each_saved_dataset_and_adds_to_analysis(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    panel = DatasetPanel(output_root=tmp_path)
    panel.set_preview(np.zeros((1080, 1920, 3), np.uint8))
    warnings = []
    monkeypatch.setattr('noise_detect.ui.dataset_panel.QMessageBox.warning',
                        lambda parent, title, message: warnings.append(message))
    panel.capture_name.setText('../')
    panel.capture_button.click()
    assert warnings and not list(tmp_path.iterdir())

    directories = []
    for state in ('  ', '低亮度/增益4', '低亮度/增益4'):
        panel.capture_name.setText(state)
        panel.capture_button.click()
        cap = panel.frame_capture
        assert not panel.capture_name.isEnabled()
        directories.append(cap.directory)
        panel.capture_button.click()
        assert cap.wait(5000)
        app.processEvents()
        assert panel.capture_name.isEnabled() and (cap.directory / 'capture.json').is_file()

    task, = tmp_path.iterdir()
    assert all(d.parent == task for d in directories) and len(set(directories)) == 3
    assert re.fullmatch(r'capture-[0-9a-f]{12}', directories[0].name)
    assert all(re.fullmatch(r'capture-低亮度_增益4-[0-9a-f]{12}', d.name) for d in directories[1:])
    assert panel.analysis_widget.dataset_paths() == []  # early stopped captures are not auto-added
    panel.close()


def test_discover_and_analyze_arbitrary_image_directories(tmp_path):
    plain_a = _make_plain_images(tmp_path / '组A', 15, ext='.png', defect=(15, 20, 220))
    plain_b = _make_plain_images(tmp_path / 'nested' / '组B', 110, ext='.tif', defect=(15, 20, 220))
    plain_jpg = _make_plain_images(tmp_path / '组JPG', 85, ext='.jpg', defect=(15, 20, 240))
    cap_c = make_capture(tmp_path / '采集C', 200)
    # Stopped-early capture manifest with enough valid BMPs should still be discoverable & analyzable
    stopped = _make_plain_images(tmp_path / '提前停止', 140, ext='.bmp', defect=(15, 20, 220))
    (stopped / 'capture.json').write_text(json.dumps({'version': 1, 'error': 'stopped', 'frames': []}))
    noise_dir = tmp_path / '噪声监测'
    noise_dir.mkdir()
    (noise_dir / 'session.json').write_text('{}')

    found = discover_datasets(tmp_path)
    assert set(found) == {
        plain_a.resolve(), plain_b.resolve(), plain_jpg.resolve(), cap_c.resolve(), stopped.resolve()
    }
    info_a = inspect_dataset(plain_a)
    assert info_a.frame_count == 5 and (info_a.width, info_a.height) == (64, 48) and not info_a.has_manifest
    info_jpg = inspect_dataset(plain_jpg)
    assert info_jpg.frame_count == 5 and (info_jpg.width, info_jpg.height) == (64, 48)

    # Mixed plain image folders (PNG + TIF + capture BMP) can be analyzed together
    result, ordered, levels = scan_datasets([plain_a, plain_b, cap_c])
    assert levels == (15.0, 110.0, 200.0)
    assert ordered[0] == plain_a.resolve()
    assert any((c.x, c.y) == (15, 20) for c in result.candidates)
    assert any((c.x, c.y) == (47, 9) for c in result.candidates)
    assert (15, 20) in set(zip(result.asset.x, result.asset.y))

    # JPG image folder can also be analyzed directly
    jpg_res, _, _ = scan_datasets([plain_jpg])
    assert jpg_res.candidates and len(jpg_res.asset.x) > 0

    # Pure dark frame (bg=0) alone still yields bright defect candidate and exportable pixels
    pure_dark = _make_plain_images(tmp_path / '纯黑暗场', 0, ext='.png', defect=(15, 20, 220))
    dark_only, _, _ = scan_datasets([pure_dark])
    assert any((c.x, c.y, c.kind) == (15, 20, 'bright') for c in dark_only.candidates)
    assert (15, 20) in set(zip(dark_only.asset.x, dark_only.asset.y))

    # Mismatched resolution rejected with clear message
    wrong_size = _make_plain_images(tmp_path / 'wrong', 80, size=(80, 60), defect=None)
    with pytest.raises(ValueError, match='尺寸不一致'):
        scan_datasets([plain_a, wrong_size])


def test_browse_nested_and_plain_folders_in_analysis_widget(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    img_dir = _make_plain_images(tmp_path / '任意目录' / '暗场', 30)
    (tmp_path / '任务A').mkdir()
    cap_dir = make_capture(tmp_path / '任务A' / 'capture-中', 120)
    noise_dir = tmp_path / '噪声监测'
    noise_dir.mkdir()
    (noise_dir / 'session.json').write_text('{}')

    panel = DatasetPanel(output_root=tmp_path)
    widget = panel.analysis_widget

    for choice, expected in [(noise_dir, 0), (img_dir, 1), (tmp_path, 2)]:
        monkeypatch.setattr(
            'noise_detect.ui.dataset_analysis.QFileDialog.getExistingDirectory',
            lambda *args, chosen=choice: str(chosen),
        )
        widget.browse()
        assert widget.dataset_table.rowCount() == expected
        assert widget.run_button.isEnabled() == (expected > 0)

    widget.dataset_table.selectRow(0)
    widget.remove_selected()
    assert widget.dataset_table.rowCount() == 1
    widget.clear_datasets()
    assert widget.dataset_table.rowCount() == 0
    assert not widget.run_button.isEnabled()
    panel.close()


def test_end_to_end_workbench_analysis_npz_bin_conversion_and_adb_upload(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    fake_adb = _FakeAdb([Device('board-1080', 'usb:1 transport_id:4')])
    panel = DatasetPanel(output_root=tmp_path, adb=fake_adb)
    assert panel.workflow_tabs.count() == 3

    # Create two arbitrary 1080p plain-image folders (no capture.json, different levels)
    g1 = _make_plain_images(tmp_path / '暗场', 0, size=(1920, 1080), defect=(36, 30, 245))
    g2 = _make_plain_images(tmp_path / '中灰', 90, size=(1920, 1080), defect=(36, 30, 245))
    panel.analysis_widget.add_paths([g1, g2])
    assert panel.analysis_widget.run_button.isEnabled()

    # Run analysis directly without any prerequisite checkbox
    panel.analysis_widget.run_button.click()
    _wait_until(lambda: not panel.analysis_widget.is_busy() and panel.analysis_widget.result is not None)

    aw = panel.analysis_widget
    assert aw.items.count() == 1
    assert aw.items.item(0).checkState() == Qt.CheckState.Checked
    assert aw.save_button.isEnabled() and aw.forward_button.isEnabled()

    # Non-strict ReplayDialog immediately previews reference image
    replay = ReplayDialog(panel, aw.selected_asset(), (), strict=False, initial_rgb=aw.reference_rgb)
    assert replay.frames is not None and replay.preview_button.isEnabled()
    replay.close()

    # Save NPZ
    npz_path = tmp_path / 'custom.npz'
    monkeypatch.setattr('noise_detect.ui.dataset_analysis.QFileDialog.getSaveFileName',
                        lambda *args: (str(npz_path), ''))
    assert aw.save_npz() == npz_path
    loaded = load_asset(npz_path)
    summary = summarize_asset(loaded)
    assert summary.board_compatible and summary.pixel_count == 1 and summary.interpolate_count == 1
    assert compile_region_table(loaded, {}, source_identity=None, confirmed_serial='board-1080',
                                native_geometry_confirmed=True, board_y_domain='decoded-full',
                                strict_source=False).startswith(b'UVCRGN1\0')

    # Forward directly to sub-tab 3 ("NPZ 转换与上传")
    aw.forward_button.click()
    assert panel.workflow_tabs.currentIndex() == 2
    dw = panel.deploy_widget
    _wait_until(lambda: not dw.is_busy() and dw.device_combo.count() == 1)
    assert fake_adb.discoveries == 1
    assert dw.device_combo.currentIndex() == 0
    assert dw.target_serial_edit.text() == 'board-1080'
    assert dw.domain_combo.currentData() == 'decoded-full'
    assert dw.export_bin_button.isEnabled() and dw.upload_button.isEnabled()

    # Export .bin locally and verify with parse_region_table
    bin_path = tmp_path / 'regions_1920x1080.bin'
    monkeypatch.setattr('noise_detect.ui.calibration_deploy.QFileDialog.getSaveFileName',
                        lambda *args: (str(bin_path), ''))
    dw.domain_combo.setCurrentIndex(1)  # y-limited
    assert dw.export_bin() == bin_path
    info = parse_region_table(bin_path.read_bytes())
    assert info.serial == 'board-1080' and info.board_y_domain == 'y-limited' and info.entry_count == 1

    # Upload NPZ directly via ADB (no manual serial typing)
    dw.upload_button.click()
    _wait_until(lambda: not dw.is_busy())
    assert len(fake_adb.npz_uploads) == 1
    assert fake_adb.npz_uploads[0][1].serial == 'board-1080'
    assert fake_adb.npz_uploads[0][2] == 'y-limited'
    assert not dw.reload_button.isHidden() and dw.reload_button.isEnabled()

    # Reload camera service via preview hooks
    hook_calls = []
    panel.reload_preview_hooks = (
        lambda ident: hook_calls.append(('prepare', ident)) or 'tok',
        lambda tok: hook_calls.append(('restore', tok)) or ' 已请求恢复预览。',
        lambda: hook_calls.append(('end',)),
    )
    dw.reload_button.click()
    _wait_until(lambda: not dw.is_busy())
    assert len(fake_adb.reloads) == 1
    assert hook_calls == [('prepare', None), ('restore', 'tok'), ('end',)]

    # Load exported .bin file back and upload it directly
    dw.load_file(bin_path)
    assert dw.target_serial_edit.isReadOnly()
    assert not dw.export_bin_button.isEnabled()
    assert dw.upload_button.isEnabled()
    dw.upload_button.click()
    _wait_until(lambda: not dw.is_busy())
    assert len(fake_adb.bin_uploads) == 1
    assert fake_adb.bin_uploads[0][0].serial == 'board-1080'

    # Mismatched device serial blocks .bin upload
    fake_adb.inventory = [Device('other-board', 'transport_id:9')]
    dw.refresh_devices()
    _wait_until(lambda: not dw.is_busy())
    assert not dw.upload_button.isEnabled()

    # Uncheck all findings disables save & forward
    aw.unselect_all_button.click()
    assert not aw.save_button.isEnabled() and not aw.forward_button.isEnabled()
    panel.close()


def test_single_level_large_patch_uses_affine_and_uploads_to_board(tmp_path):
    app = QApplication.instance() or QApplication([])
    folder = tmp_path / '单档大斑'
    folder.mkdir()
    y, x = np.indices((1080, 1920))
    base = np.full((1080, 1920), 120.0, dtype=np.float32)
    mask = (np.abs(x - 1011) <= 80) & (np.abs(y - 394) <= 60)
    base[mask] = 75.0
    frame_rgb = np.repeat(base.astype(np.uint8)[..., None], 3, axis=2)
    ok, encoded = cv2.imencode('.png', frame_rgb)
    assert ok
    raw = encoded.tobytes()
    for i in range(5):
        (folder / f'img_{i}.png').write_bytes(raw)

    result, _, levels = scan_datasets([folder])
    assert levels == (120.0,)
    assert len(result.asset.x) > 10000
    assert result.asset.interpolate is None or not result.asset.interpolate.any()

    corrected = apply_asset(frame_rgb, result.asset)
    assert np.mean(np.abs(corrected[mask, 0].astype(float) - 120.0)) < 3.0
    dark_check = apply_asset(np.zeros((1080, 1920, 3), np.uint8), result.asset)
    assert int(dark_check.max()) == 0

    fake_adb = _FakeAdb([Device('edcdf48473124638', 'transport_id:1')])
    panel = DatasetPanel(output_root=tmp_path, adb=fake_adb)
    panel.analysis_widget.add_paths([folder])
    panel.analysis_widget.run_button.click()
    _wait_until(lambda: not panel.analysis_widget.is_busy() and panel.analysis_widget.result is not None)
    assert '[仿射]' in panel.analysis_widget.items.item(0).text()

    panel.analysis_widget.forward_button.click()
    dw = panel.deploy_widget
    _wait_until(lambda: not dw.is_busy() and dw.device_combo.count() == 1)
    assert dw.upload_button.isEnabled() and dw.export_bin_button.isEnabled()
    bin_path = tmp_path / 'single_level.bin'
    blob, info = export_region_bin(dw._asset, bin_path, target_serial='edcdf48473124638')
    assert info.entry_count == len(result.asset.x) and info.interpolate_count == 0
    dw.upload_button.click()
    _wait_until(lambda: not dw.is_busy())
    assert len(fake_adb.npz_uploads) == 1
    panel.close()


def test_two_level_large_patch_fits_affine_and_compiles(tmp_path):
    y, x = np.indices((1080, 1920))
    patch = (np.abs(x - 900) <= 50) & (np.abs(y - 500) <= 50)
    dirs = []
    for name, bg in (('低', 45.0), ('高', 160.0)):
        d = tmp_path / name
        d.mkdir()
        img = np.full((1080, 1920), bg, dtype=np.float32)
        img[patch] = bg * 0.65
        ok, buf = cv2.imencode('.png', img.astype(np.uint8))
        assert ok
        raw = buf.tobytes()
        for i in range(5):
            (d / f'f_{i}.png').write_bytes(raw)
        dirs.append(d)

    result, _, levels = scan_datasets(dirs)
    assert levels == (45.0, 160.0)
    assert len(result.asset.x) > 8000
    assert result.asset.interpolate is None or not result.asset.interpolate.any()
    blob = compile_region_table(
        result.asset,
        {},
        source_identity=None,
        confirmed_serial='cam-2lvl',
        native_geometry_confirmed=True,
        board_y_domain='decoded-full',
        strict_source=False,
    )
    info = parse_region_table(blob)
    assert info.entry_count == len(result.asset.x) and info.interpolate_count == 0


def test_deploy_widget_warns_early_when_npz_lacks_board_donor(tmp_path):
    app = QApplication.instance() or QApplication([])
    yy, xx = np.mgrid[100:140, 100:140].astype(np.int32).reshape(2, -1)
    bad_asset = FlatfieldAsset(
        1920, 1080, 'decoded-full', None, None, False,
        xx, yy, np.ones(xx.size, np.float32), np.zeros(xx.size, np.float32),
        np.full(xx.size, 120 * 1920 + 120, np.int32), np.ones(xx.size, dtype=bool),
    )
    npz_path = tmp_path / 'oversized_interp.npz'
    save_asset(npz_path, bad_asset)

    fake_adb = _FakeAdb([Device('board-1', 'transport_id:1')])
    panel = DatasetPanel(output_root=tmp_path, adb=fake_adb)
    dw = panel.deploy_widget
    dw.refresh_devices()
    _wait_until(lambda: not dw.is_busy())
    dw.load_file(npz_path)
    assert '16 像素内没有板端可用背景样本' in dw.summary_label.text()
    assert not dw.export_bin_button.isEnabled() and not dw.upload_button.isEnabled()
    panel.close()


def test_single_level_diffuse_halo_eliminates_contour_ring(tmp_path):
    folder = tmp_path / '单档柔边暗斑'
    folder.mkdir()
    y, x = np.indices((1080, 1920), dtype=np.float32)
    clean = 135.0 + 0.02 * (x - 960.0) - 0.015 * (y - 540.0)
    r_big = np.hypot((x - 960.0) / 85.0, (y - 540.0) / 70.0)
    loss_big = np.clip((1.28 - r_big) / 0.45, 0.0, 1.0) * 55.0
    r_small = np.hypot((x - 1160.0) / 10.0, (y - 540.0) / 10.0)
    loss_small = np.clip((1.35 - r_small) / 0.65, 0.0, 1.0) * 28.0
    total_loss = loss_big + loss_small

    rng = np.random.default_rng(7)
    for i in range(6):
        img = np.rint(clean - total_loss + rng.normal(0.0, 0.9, clean.shape)).clip(0, 255).astype(np.uint8)
        ok, buf = cv2.imencode('.png', img)
        assert ok
        (folder / f'img_{i}.png').write_bytes(buf.tobytes())

    result, _, _ = scan_datasets([folder])
    assert len(result.candidates) == 2
    assert result.asset.interpolate is None or not result.asset.interpolate.any()

    test_img = np.rint(clean - total_loss).clip(0, 255).astype(np.uint8)
    corrected = apply_asset(test_img, result.asset).astype(float)
    err = np.abs(corrected - clean)
    core_mask = loss_big >= 12.0
    halo_ring_mask = (loss_big >= 3.0) & (loss_big < 12.0)
    assert err[core_mask].mean() < 2.0
    assert err[halo_ring_mask].mean() < 2.5

    mask_big = np.zeros(clean.shape, np.uint8)
    rid_big = max(result.candidates, key=lambda c: np.count_nonzero(result.asset.region == c.y * 1920 + c.x))
    sel_big = result.asset.region == rid_big.y * 1920 + rid_big.x
    mask_big[result.asset.y[sel_big], result.asset.x[sel_big]] = 1
    in_rim = (mask_big == 1) & (cv2.erode(mask_big, np.ones((5, 5), np.uint8)) == 0)
    out_rim = (mask_big == 0) & (cv2.dilate(mask_big, np.ones((5, 5), np.uint8)) == 1)
    assert abs(float(corrected[in_rim].mean()) - float(corrected[out_rim].mean())) < 1.0

    blob = compile_region_table(
        result.asset,
        {},
        source_identity=None,
        confirmed_serial='cam-halo',
        native_geometry_confirmed=True,
        board_y_domain='decoded-full',
        strict_source=False,
    )
    info = parse_region_table(blob)
    assert info.entry_count == len(result.asset.x) and info.interpolate_count == 0


def test_stepper_badges_capture_presets_and_main_window_pu_visibility(tmp_path, monkeypatch):
    from noise_detect.config import AppConfig
    import noise_detect.ui.main_window as mw_mod

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=tmp_path))
    monkeypatch.setattr(mw_mod, 'probe_video_devices', lambda: [])
    monkeypatch.setattr('noise_detect.ui.main_window.QMediaDevices.videoInputs', lambda: [])

    window = mw_mod.MainWindow()
    try:
        window.show()
        window.tabs.setCurrentIndex(1)
        app.processEvents()
        panel = window.marker_panel
        assert not window.usb_scroll.isHidden()

        # Non-1080p preview triggers warning banner; 1080p clears it and updates luma badge
        panel.set_preview(np.zeros((720, 1280, 3), np.uint8))
        assert not panel.capture_warning_banner.isHidden()
        assert not panel.capture_button.isEnabled()

        panel.set_preview(np.full((1080, 1920, 3), 64, np.uint8))
        assert panel.capture_warning_banner.isHidden()
        assert panel.capture_button.isEnabled()
        assert '1920×1080' in panel.resolution_badge.text()

        # Preset chip fills capture_name
        panel.preset_buttons[1].click()
        assert panel.capture_name.text() == '低亮'

        # Stepper navigation switches pages and hides PU sidebar on Steps 2 & 3
        panel.deploy_widget._devices_loaded_once = True
        panel.step_buttons[1].click()
        app.processEvents()
        assert panel.workflow_tabs.currentIndex() == 1
        assert window.usb_scroll.isHidden()

        panel.step_buttons[2].click()
        app.processEvents()
        assert panel.workflow_tabs.currentIndex() == 2
        assert window.usb_scroll.isHidden()

        panel.step_buttons[0].click()
        app.processEvents()
        assert panel.workflow_tabs.currentIndex() == 0
        assert not window.usb_scroll.isHidden()
    finally:
        window.close()


def test_analysis_collapse_filtering_inplace_replay_and_deploy_pipeline_ux(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    fake_adb = _FakeAdb([Device('board-ux', 'usb:1 transport_id:5')])
    panel = DatasetPanel(output_root=tmp_path, adb=fake_adb)
    panel.show()
    app.processEvents()

    g1 = _make_plain_images(tmp_path / '暗场', 10, size=(1920, 1080), defect=(36, 30, 245))
    g2 = _make_plain_images(tmp_path / '中灰', 100, size=(1920, 1080), defect=(36, 30, 245))
    aw = panel.analysis_widget
    aw.add_paths([g1, g2])
    assert not aw.dataset_body.isHidden()

    aw.run_button.click()
    _wait_until(lambda: not aw.is_busy() and aw.result is not None)
    assert aw.dataset_body.isHidden()  # auto-collapsed after analysis
    assert '实测灰度' in aw.dataset_summary_label.text()

    # In-place corrected view toggle works without opening modal
    aw.view_corrected_btn.click()
    assert aw.canvas._view_mode == 'corrected'
    aw.view_overlay_btn.click()
    assert aw.canvas._view_mode == 'overlay'

    # Kind filter hides non-matching items without shifting candidate indices
    dark_idx = aw.kind_filter_combo.findData('dark')
    aw.kind_filter_combo.setCurrentIndex(dark_idx)
    assert aw.items.item(0).isHidden()
    aw.kind_filter_combo.setCurrentIndex(0)
    assert not aw.items.item(0).isHidden()

    # Unchecking item updates canvas checked indices
    aw.unselect_all_button.click()
    assert aw.canvas._checked_indices == set()
    aw.select_recommended_btn.click()
    assert aw.canvas._checked_indices == {0}

    # Forward to deploy step: reload button visible but disabled before upload
    aw.forward_button.click()
    dw = panel.deploy_widget
    _wait_until(lambda: not dw.is_busy() and dw.device_combo.count() == 1)
    assert not dw.reload_button.isHidden()
    assert not dw.reload_button.isEnabled()
    assert dw.save_npz_copy_button.isEnabled()

    # Save NPZ copy directly from Step 3
    copy_path = tmp_path / 'step3_copy.npz'
    monkeypatch.setattr('noise_detect.ui.calibration_deploy.QFileDialog.getSaveFileName',
                        lambda *args: (str(copy_path), ''))
    assert dw.save_npz_copy() == copy_path
    assert copy_path.is_file()

    # Upload & check_reload -> receipt card shown, reload enabled
    dw.upload_button.click()
    _wait_until(lambda: not dw.is_busy())
    assert not dw.receipt_card.isHidden()
    assert dw.reload_button.isEnabled()

    # Reload completes -> verify_preview_button returns user to Step 1
    dw.reload_button.click()
    _wait_until(lambda: not dw.is_busy())
    assert not dw.verify_preview_button.isHidden()
    dw.verify_preview_button.click()
    assert panel.workflow_tabs.currentIndex() == 0

    # Blocker banner explains .bin serial mismatch
    bin_path = tmp_path / 'mismatch.bin'
    export_region_bin(dw._asset, bin_path, target_serial='other-serial')
    dw.load_file(bin_path)
    assert not dw.blocker_banner.isHidden()
    assert 'other-serial' in dw.blocker_banner.text()

    # Removing a dataset path cleanly removes it and invalidates stale results
    assert aw.remove_path(g1)
    assert len(aw.dataset_paths()) == 1
    assert aw.result is None
    panel.close()


def test_analysis_defaults_to_fit_to_view_and_modules_use_separate_directories(tmp_path, monkeypatch):
    from noise_detect.config import AppConfig
    import noise_detect.ui.main_window as mw_mod

    app = QApplication.instance() or QApplication([])
    root_a = tmp_path / 'root_a'
    root_b = tmp_path / 'root_b'
    monkeypatch.setattr(AppConfig, 'load', lambda: AppConfig(output_directory=root_a))
    monkeypatch.setattr(mw_mod, 'probe_video_devices', lambda: [])
    monkeypatch.setattr('noise_detect.ui.main_window.QMediaDevices.videoInputs', lambda: [])

    window = mw_mod.MainWindow()
    try:
        window.resize(1280, 760)
        window.show()
        app.processEvents()

        # Verify each of the 3 modules points to its own subdirectory
        assert window.output_path_label.text() == str(root_a / 'noise-detect')
        assert window.marker_panel.output_root == root_a / 'image-calib'
        assert window.marker_panel.analysis_widget.output_root == root_a / 'image-calib'
        assert window.marker_panel.deploy_widget.output_root == root_a / 'image-calib'
        assert window.dac_panel.output_root == root_a / 'dac-calib'

        # Changing root directory propagates to all 3 modules
        monkeypatch.setattr('noise_detect.ui.main_window.QFileDialog.getExistingDirectory',
                            lambda *args: str(root_b))
        monkeypatch.setattr(AppConfig, 'save', lambda self: None)
        window.output_button.click()
        assert window.output_path_label.text() == str(root_b / 'noise-detect')
        assert window.marker_panel.output_root == root_b / 'image-calib'
        assert window.dac_panel.output_root == root_b / 'dac-calib'

        # Candidate review defaults to fit-to-view (auto_focus_check unchecked, zoom < 1.0 for 1080p)
        window.tabs.setCurrentIndex(1)
        window.marker_panel.workflow_tabs.setCurrentIndex(1)
        app.processEvents()

        aw = window.marker_panel.analysis_widget
        assert not aw.auto_focus_check.isChecked()
        g1 = _make_plain_images(tmp_path / 'img_a', 20, size=(1920, 1080), defect=(400, 300, 245))
        aw.add_paths([g1])
        aw.run_button.click()
        _wait_until(lambda: not aw.is_busy() and aw.result is not None)
        app.processEvents()
        assert aw.canvas.current_zoom() < 1.0

        # Layout changes after loading must still show the whole image.
        aw.canvas.setFixedSize(480, 280)
        app.processEvents()
        fitted = aw.canvas.current_zoom()
        image_rect = aw.canvas.mapFromScene(aw.canvas.sceneRect()).boundingRect()
        assert aw.canvas.viewport().rect().contains(image_rect)
        aw.fit_button.click()
        assert fitted == pytest.approx(aw.canvas.current_zoom())

        aw.actual_button.click()
        aw.canvas.setFixedSize(640, 400)
        app.processEvents()
        assert aw.canvas.current_zoom() == 1.0
        aw.canvas.set_result(aw.reference_rgb, aw.result, exact_points=True)
        app.processEvents()
        assert fitted < aw.canvas.current_zoom() < 1.0
    finally:
        window.close()
