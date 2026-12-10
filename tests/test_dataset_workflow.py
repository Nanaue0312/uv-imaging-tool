"""Default acquisition page and multi-recording analysis, without hardware."""
import json
import time

import cv2
import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPushButton, QSpinBox

from noise_detect.defects.flatfield import scan_datasets, load_asset
from noise_detect.defects.region_table import compile_region_table
from noise_detect.ui.dataset_panel import DatasetPanel
from noise_detect.ui.dataset_analysis import DatasetAnalysis
from test_flatfield import make_capture


def test_all_datasets_sorted_not_just_first_three(tmp_path):
    paths = [make_capture(tmp_path/str(i), v) for i,v in enumerate([211,44,105,106,152])]
    result, ordered, levels = scan_datasets(paths)
    assert levels == (44,105,106,152,211) and ordered[0] == paths[1]
    assert result.candidates[0].centers == (235,)*5
    assert list(zip(result.asset.x,result.asset.y,result.asset.interpolate)) == [(47,9,True)]
    assert not result.deployable  # non-native geometry
    with pytest.raises(ValueError): scan_datasets(paths[:2])
    with pytest.raises(ValueError): scan_datasets([*paths, paths[0]])
    p = paths[-1]/'capture.json'; d=json.loads(p.read_text()); d['source_identity']='wrong'; p.write_text(json.dumps(d))
    with pytest.raises(ValueError, match='设备'): scan_datasets(paths)


def test_insufficient_brightness_is_preview_only(tmp_path):
    result, _, _ = scan_datasets([make_capture(tmp_path/str(i), v) for i,v in enumerate([42,42,200,200])])
    assert result.warnings and not result.deployable and not result.asset.x.size


def test_one_isolated_point_saves_and_compiles_from_result_dialog(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    panel = DatasetPanel(output_root=tmp_path)
    assert [w.text() for w in panel.findChildren(QPushButton)] == ['采集','多数据集分析…']
    assert len(panel.findChildren(QSpinBox)) == 1 and panel.scan_button.isEnabled()
    assert not panel.capture_button.isEnabled()
    for n,level in enumerate((160,30,96)):
        directory = tmp_path / f'capture-{n}'; directory.mkdir()
        image = np.full((1080,1920), level, np.uint8); image[30,36] = 245
        png = cv2.imencode('.png',image)[1].tobytes(); frames=[]
        for i in range(5):
            name=f'frame-{i}.png'; (directory/name).write_bytes(png); frames.append(dict(sequence=i,file=name))
        (directory/'capture.json').write_text(json.dumps(dict(version=1,source_kind='usb',source_identity='A',error=None,frames=frames)))
        panel.datasets.append(directory)
    dlg = DatasetAnalysis(panel); dlg.geometry.setChecked(True)
    dlg.run_button.click()
    deadline = time.monotonic() + 20
    while dlg.job is not None and time.monotonic() < deadline:
        app.processEvents(); time.sleep(.01)
    assert dlg.job is None and dlg.result is not None, dlg.status.text()
    assert dlg.result.deployable and len(dlg.result.candidates)==1
    assert dlg.save.isEnabled() and not dlg.deploy.isEnabled()
    path=tmp_path/'asset.npz'
    monkeypatch.setattr('noise_detect.ui.dataset_analysis.QFileDialog.getSaveFileName',lambda *args:(str(path),''))
    dlg.save_npz(); asset=load_asset(path)
    assert list(zip(asset.x,asset.y,asset.interpolate))==[(36,30,True)]
    assert compile_region_table(asset,{},source_identity='A',confirmed_serial='A',native_geometry_confirmed=True,board_y_domain='decoded-full').startswith(b'UVCRGN1')
    assert dlg.deploy.isEnabled()
    dlg.items.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert not dlg.deploy.isEnabled() and not dlg.save.isEnabled()
    dlg.close(); panel.close()
