"""PC-only replay of reviewed soft spots on independent, lossless RGB captures."""
from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import cv2
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QCheckBox, QFileDialog, QGraphicsView, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from noise_detect.defects import flatfield as ff
from noise_detect.defects.frame_capture import read_frame
from noise_detect.defects.storage import atomic_write
from noise_detect.ui.flatfield_scan_dialog import JobDialog
from noise_detect.ui.marker_canvas import MarkerCanvas


def read_independent(path, asset, fitted_dirs, manifest_cache=None):
    path = Path(path)
    if path.is_symlink() or path.suffix.lower() not in ('.bmp', '.png'):
        raise ValueError('请选择无损 BMP / PNG 原始帧，不要使用符号链接。')
    if path.resolve().parent in fitted_dirs:
        raise ValueError('请选择未参与拟合的独立验证帧。')
    manifest = path.parent / 'capture.json'
    if manifest.is_symlink():
        raise ValueError('无效的独立帧集清单。')
    if manifest.exists():
        if manifest_cache is None:
            manifest_cache = {}
        if manifest not in manifest_cache:
            meta = json.loads(manifest.read_text(encoding='utf-8'))
            if (not isinstance(meta, dict) or meta.get('source_identity') != asset.source_identity
                    or meta.get('source_kind') != asset.source_kind or not isinstance(meta.get('frames'), list)):
                raise ValueError(f'独立帧设备或清单不匹配：{path.name}')
            manifest_cache[manifest] = {f['file'] for f in meta['frames']
                                        if isinstance(f, dict) and isinstance(f.get('file'), str)}
        if path.name not in manifest_cache[manifest]:
            raise ValueError(f'所选文件不在独立帧集清单中：{path.name}')
    return read_frame(path)


def batch_replay(paths, asset, fitted_dirs, destination, cancel):
    """Publish lossless copies only into a fresh directory. Never overwrite inputs."""
    destination.mkdir(exist_ok=False)
    count = 0
    manifests = {}
    for i, path in enumerate(paths):
        if cancel():
            break
        rgb = read_independent(path, asset, fitted_dirs, manifests)
        corrected = ff.apply_asset(rgb, asset, source_identity=asset.source_identity)
        ok, image = cv2.imencode('.png', cv2.cvtColor(corrected, cv2.COLOR_RGB2BGR))
        if not ok:
            raise OSError('校正输出编码失败。')
        if cancel():
            break
        atomic_write(destination / f'{i + 1:06d}-{path.stem}.png', image.tobytes())
        count += 1
    return count


def validate_replay_asset(asset: ff.FlatfieldAsset) -> None:
    if (asset.domain != 'decoded-full' or not asset.source_identity or not len(asset.x)
            or (asset.width, asset.height) != (1920, 1080) or not asset.geometry_confirmed):
        raise ValueError('此入口仅支持来源及原生几何已确认、非空、RGB 解码域的 1080p 区域校正包。')


class ReplayDialog(JobDialog):
    def __init__(self, parent, asset=None, fitted_dirs=()):
        super().__init__(parent)
        self.setWindowTitle('PC 区域校正包预览与批处理（不改原图，不部署）')
        self.resize(880, 610)
        self.asset = None
        self.frames = None
        self.fitted_dirs = set()
        root = QVBoxLayout(self)
        row = QHBoxLayout()
        self.open_button = QPushButton('打开外部 flatfield.npz…')
        self.open_button.clicked.connect(self.open_asset)
        row.addWidget(self.open_button)
        self.asset_label = QLabel('尚未选择区域校正包')
        row.addWidget(self.asset_label, 1)
        root.addLayout(row)
        self.confirm = QCheckBox('已核对独立帧来自上述设备、相同原生几何与 RGB 解码值域（非拟合用帧）')
        root.addWidget(self.confirm)
        self.canvas = MarkerCanvas()
        self.canvas.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        root.addWidget(self.canvas, 1)
        self.status = QLabel('仅在选中的异常区域补偿亮度或插值；不模拟板端 5×5 坏点修复。')
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        actions = QHBoxLayout()
        self.preview_button = QPushButton('打开独立帧预览…')
        self.preview_button.clicked.connect(self.preview)
        self.toggle = QCheckBox('显示校正后（取消勾选对照原图）')
        self.toggle.setChecked(True)
        self.toggle.toggled.connect(self.render)
        self.batch_button = QPushButton('批量输出到新目录…')
        self.batch_button.clicked.connect(self.batch)
        close = QPushButton('关闭 / 取消任务'); close.clicked.connect(self.reject)
        for w in (self.preview_button, self.toggle, self.batch_button, close):
            actions.addWidget(w)
        root.addLayout(actions)
        self.confirm.toggled.connect(self.update_controls)
        if asset is not None:
            try:
                self.set_asset(asset, fitted_dirs)
            except ValueError as error:
                self.status.setText(str(error))
        self.update_controls()

    def set_asset(self, asset, fitted_dirs):
        validate_replay_asset(asset)
        self.asset = asset
        # Fitting paths were resolved at scan time; no need to access them here.
        self.fitted_dirs = {Path(d) for d in fitted_dirs}
        self.asset_label.setText(f'{asset.source_identity} · {asset.width}×{asset.height} · {asset.domain} · {len(asset.x)} 像素')
        self.confirm.setChecked(False)
        self.frames = None
        self.canvas.scene().clear()
        self.update_controls()

    def update_controls(self):
        ready = self.asset is not None and self.confirm.isChecked() and self.job is None
        self.open_button.setEnabled(self.job is None)
        self.confirm.setEnabled(self.asset is not None and self.job is None)
        self.preview_button.setEnabled(ready)
        self.batch_button.setEnabled(ready)
        self.toggle.setEnabled(self.frames is not None)

    def open_asset(self):
        name, _ = QFileDialog.getOpenFileName(self, '选择 PC 区域校正包', '', '区域校正包 (*.npz)')
        if name:
            try:
                self.set_asset(ff.load_asset(Path(name)), ())
            except (OSError, ValueError) as error:
                self.status.setText(str(error))

    def preview(self):
        name, _ = QFileDialog.getOpenFileName(self, '选择独立帧', '', '原始无损帧 (*.bmp *.png)')
        if not name:
            return
        try:
            original = read_independent(Path(name), self.asset, self.fitted_dirs)
            corrected = ff.apply_asset(original, self.asset, source_identity=self.asset.source_identity)
            self.frames = original, corrected
            self.render()
            self.canvas.fit_image()
            self.status.setText(f'{name} · 滚轮缩放；切换原图/校正图时保持视野。')
            self.update_controls()
        except (OSError, ValueError, cv2.error) as error:
            self.status.setText(str(error))

    def render(self):
        if self.frames is not None:
            rgb = self.frames[int(self.toggle.isChecked())]
            h, w = rgb.shape[:2]
            pix = QPixmap.fromImage(QImage(rgb.data, w, h, rgb.strides[0], QImage.Format.Format_RGB888).copy())
            scene = self.canvas.scene()
            if scene.items():
                scene.items()[0].setPixmap(pix)
            else:
                scene.addPixmap(pix)
                self.canvas.setSceneRect(0, 0, w, h)

    def batch(self):
        files, _ = QFileDialog.getOpenFileNames(self, '选择独立帧（可多选）', '', '原始无损帧 (*.bmp *.png)')
        if not files:
            return
        parent = QFileDialog.getExistingDirectory(self, '选择输出父目录（将创建独立子目录）')
        if not parent:
            return
        dest = Path(parent) / f'corrected-{uuid4().hex[:12]}'
        paths = tuple(map(Path, files))
        asset, fitted = self.asset, self.fitted_dirs
        self.status.setText(f'正在输出到 {dest}，不会覆盖原图。')
        def finished(job):
            status = ('失败：' + job.error if job.error else
                      ('已取消' if job.cancelled else '完成') + f'：{job.result} 张')
            self.status.setText(f'{status}。已生成的副本保留在 {dest}')
            self.update_controls()
        self.start_job(lambda cancel: batch_replay(paths, asset, fitted, dest, cancel), finished)
        self.update_controls()
