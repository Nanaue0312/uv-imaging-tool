"""Offline scan and explicit review. Nothing in this module contacts a camera."""
from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np
from PySide6.QtCore import Qt, QThread
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from noise_detect.defects import flatfield as ff
from noise_detect.defects.marking import MarkerProject, ScanRecord
from noise_detect.defects.storage import atomic_write
from noise_detect.ui.marker_canvas import ScanCanvas

NATIVE_TEXT = ('已核对非对称边角靶：同一设备和模式，原生全幅 1920×1080，1:1、binning=1，无旋转、镜像、裁剪、缩放、黑边或界面叠字。')
KINDS = {'bright': '异常像素（亮）', 'dark': '异常像素（暗）', 'soft': '固定异常区域', 'review': '排除 / 待复核'}


def reference_frame(directory):
    # The worker validates capture.json first. Check the name again before reading:
    # a manifest may have changed since the scan, and not every input is native RGB.
    manifest = directory / 'capture.json'
    if manifest.is_symlink():
        raise ValueError('无效的帧集清单。')
    name = json.loads(manifest.read_text(encoding='utf-8'))['frames'][0]['file']
    if not isinstance(name, str) or not re.fullmatch(r'[\w.-]+\.(?:bmp|png)', name, re.I):
        raise ValueError('参考帧文件名无效。')
    path = directory / name
    if path.is_symlink():
        raise ValueError('参考帧不能是符号链接。')
    image = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None or image.dtype != np.uint8:
        raise ValueError('参考帧必须为 8-bit 图像。')
    return cv2.cvtColor(image, cv2.COLOR_GRAY2RGB if image.ndim == 2 else cv2.COLOR_BGR2RGB)


class BackgroundJob(QThread):
    """Result is inspected only after finished; cancellation never publishes a partial scan."""
    def __init__(self, work, parent):
        super().__init__(parent)
        self.work = work
        self.result = None
        self.error = None
        self.cancelled = False

    def run(self):
        try:
            self.result = self.work(self.isInterruptionRequested)
        except Exception as error:
            self.error = str(error) or type(error).__name__


class JobDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.job = None

    def start_job(self, work, done):
        if self.job is not None:
            return
        self.job = BackgroundJob(work, self)
        self._on_result = done
        self.job.finished.connect(self._finish_job)
        self.job.start()

    def _finish_job(self):
        job = self.job
        self.job = None
        try:
            self._on_result(job)
        finally:
            job.deleteLater()

    def reject(self):
        if self.job is not None:
            self.job.cancelled = True
            self.job.requestInterruption()
            self.status.setText('正在取消，请等待后台任务结束……')
        else:
            super().reject()

    def closeEvent(self, event):
        if self.job is not None:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)


def merge_review(project, result, rgb, directories, selected):
    """Validate selections before the only document mutation; conflicts leave it intact."""
    if not result.deployable or rgb.shape != (1080, 1920, 3) or not result.source_identity:
        raise ValueError('仅供预览，不能将结果合并到当前标记。')
    if project is None:
        project = MarkerProject(rgb, source_kind=result.asset.source_kind, source_identity=result.source_identity)
    if (project.source_kind, project.source_identity) != (result.asset.source_kind, result.source_identity):
        raise ValueError('当前参考画面与帧集来自不同设备；请勿合并。')
    hard, soft = {}, []
    for i in selected:
        c = result.candidates[i]
        if c.kind in ('bright', 'dark'):
            hard[c.x, c.y] = int(c.kind == 'bright')
        elif c.kind == 'soft':
            soft.append((c.x, c.y))
        else:
            raise ValueError('排除项不能合并。')
    if not hard and not soft:
        raise ValueError('请勾选要保留的异常像素或区域。')
    data = None
    if soft:
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / 'flatfield.npz'
            ff.save_asset(path, ff.select_soft(result.asset, soft))
            data = path.read_bytes()
    dirs = tuple(str(p) for p in directories)
    previous = project.scan
    if not soft and previous and previous.asset:
        record = ScanRecord(dirs, previous.asset, soft_export=previous.soft_export,
                            asset_directories=previous.asset_directories or previous.directories)
    else:
        record = ScanRecord(dirs, data, asset_directories=dirs if soft else None)
    project.document.import_marks(hard, merge=True)
    project.native_confirmed = True
    project.scan = record
    return project


class ScanDialog(JobDialog):
    def __init__(self, parent, project):
        super().__init__(parent)
        self.project = project
        self.result = None
        self.rgb = None
        self.directories = ()
        self.setWindowTitle('三档平场扫描与复核（离线，不部署）')
        self.resize(1050, 740)
        root = QVBoxLayout(self)
        info = QLabel('可使用本次任务采集的低、中、高三档均匀场，或选择已有帧集。三档须固定曝光、增益及 ISP，每档稳定后记录约 24 个不同帧，不叠加 OSD、诊断标记或既有修复。扫描后，勾选并保留需要校正的区域即可生成 NPZ；只保留硬点不会生成区域包。')
        info.setWordWrap(True)
        root.addWidget(info)
        self.inputs = QWidget()
        fields = QVBoxLayout(self.inputs)
        self.paths = []
        for i, name in enumerate(('低', '中', '高')):
            row = QHBoxLayout()
            field = QLineEdit(project.scan.directories[i] if project and project.scan else '')
            self.paths.append(field)
            browse = QPushButton('选择帧集…')
            browse.clicked.connect(lambda checked=False, f=field: self.browse(f))
            row.addWidget(QLabel(name + '亮度')); row.addWidget(field); row.addWidget(browse)
            fields.addLayout(row)
        self.geometry = QCheckBox('确认原生几何和采集条件（不确定时保持未勾选，仅预览）')
        fields.addWidget(self.geometry)
        geometry_text = QLabel(NATIVE_TEXT + ' 当前参考画面也必须与三组帧对齐。')
        geometry_text.setWordWrap(True)
        fields.addWidget(geometry_text)
        self.scan_button = QPushButton('开始后台扫描')
        self.scan_button.clicked.connect(self.scan)
        fields.addWidget(self.scan_button)
        root.addWidget(self.inputs)
        self.status = QLabel('扫描结果是独立叠层，未经复核不会改动已有标记。')
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.canvas = ScanCanvas()
        split.addWidget(self.canvas)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['保留', '原帧 x, y', '分类', '置信度'])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.currentCellChanged.connect(self.describe)
        self.canvas.candidate_clicked.connect(self.table.selectRow)
        split.addWidget(self.table)
        split.setSizes([610, 400])
        root.addWidget(split, 1)
        self.detail = QLabel('点击叠层中心或表格行查看三档中心 / 背景。硬点方框为板端实际 5×5 足迹，绿色轮廓为 PC 校正区域。')
        self.detail.setWordWrap(True)
        root.addWidget(self.detail)
        actions = QHBoxLayout()
        self.all_button = QPushButton('勾选所有可用项')
        self.all_button.clicked.connect(self.check_all)
        self.csv_button = QPushButton('导出复核坐标 CSV…')
        self.csv_button.clicked.connect(self.export_csv)
        self.merge_button = QPushButton('保留选中异常')
        self.merge_button.clicked.connect(self.merge)
        self.close_button = QPushButton('关闭 / 取消任务')
        self.close_button.clicked.connect(self.reject)
        for b in (self.all_button, self.csv_button, self.merge_button):
            b.setEnabled(False); actions.addWidget(b)
        actions.addWidget(self.close_button)
        root.addLayout(actions)

    def browse(self, field):
        path = QFileDialog.getExistingDirectory(self, '选择包含 capture.json 的目录', field.text())
        if path:
            field.setText(path)

    def scan(self):
        if any(not field.text().strip() for field in self.paths):
            self.status.setText('请先选择三组帧集。')
            return
        directories = tuple(Path(f.text()).resolve() for f in self.paths)
        self.directories = directories
        native = self.geometry.isChecked()
        self.inputs.setEnabled(False)
        self.status.setText('正在等距抽样、计算时间噪声及异常区域…… 可取消。')
        def work(cancel):
            result = ff.scan_capture_dirs(directories, geometry_confirmed=native, cancel=cancel)
            rgb = reference_frame(directories[1])
            if rgb.shape[:2] != (result.asset.height, result.asset.width):
                raise ValueError('参考帧与扫描结果尺寸不匹配。')
            return result, rgb
        self.start_job(work, self.finished_scan)

    def finished_scan(self, job):
        if job.error or job.cancelled:
            self.status.setText(job.error or '已取消；标记未改动。')
            self.inputs.setEnabled(True)
            return
        self.result, self.rgb = job.result
        result = self.result
        self.canvas.set_result(self.rgb, result)
        allowed = result.deployable and (self.project is None or (
            self.project.source_kind == result.asset.source_kind and self.project.source_identity == result.source_identity))
        self.status.setText(f'{len(result.candidates)} 个候选。' + ' '.join(result.warnings)
                            + (' 勾选复核通过的项。' if allowed else ' 仅限复核：采集质量、原生几何或参考画面来源不匹配。'))
        self.table.setRowCount(len(result.candidates))
        for i, c in enumerate(result.candidates):
            check = QTableWidgetItem()
            if allowed and c.kind != 'review':
                check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
                check.setCheckState(Qt.CheckState.Unchecked)
            else:
                check.setFlags(Qt.ItemFlag.ItemIsSelectable)
            self.table.setItem(i, 0, check)
            for col, val in enumerate((f'{c.x}, {c.y}', KINDS[c.kind], f'{c.confidence:.2f}'), 1):
                self.table.setItem(i, col, QTableWidgetItem(val))
        self.table.resizeColumnsToContents()
        self.csv_button.setEnabled(True)
        self.merge_button.setEnabled(allowed)
        self.all_button.setEnabled(allowed)
        if self.table.rowCount():
            self.table.selectRow(0)

    def describe(self, row, *_):
        if self.result and 0 <= row < len(self.result.candidates):
            c = self.result.candidates[row]
            self.canvas.highlight(row)
            levels = ' · '.join(f'{name} {f:.1f}/{b:.1f}' for name, f, b in zip('低中高', c.centers, c.backgrounds))
            self.detail.setText(f'({c.x}, {c.y}) {KINDS[c.kind]} · 中心/背景：{levels} · {c.reason}')

    def check_all(self):
        for i in range(self.table.rowCount()):
            item = self.table.item(i, 0)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Checked)

    def export_csv(self):
        name, _ = QFileDialog.getSaveFileName(self, '复核报告（原图坐标，不是板端校正表）', 'scan-review.csv', '*.csv')
        if not name:
            return
        try:
            if Path(name).suffix.lower() != '.csv' or Path(name).is_symlink():
                raise ValueError('请选择独立的 CSV 路径，不要覆盖原图或清单。')
            out = io.StringIO(newline='')
            writer = csv.writer(out)
            writer.writerow(['input_x', 'input_y', 'class', 'confidence', 'reason', 'F_low', 'F_mid', 'F_high', 'B_low', 'B_mid', 'B_high', 'selected'])
            for i, c in enumerate(self.result.candidates):
                writer.writerow([c.x, c.y, c.kind, c.confidence, c.reason, *c.centers, *c.backgrounds,
                                 self.table.item(i, 0).checkState() == Qt.CheckState.Checked])
            atomic_write(Path(name), out.getvalue().encode('utf-8-sig'))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '导出失败', str(error))

    def merge(self):
        selected = [i for i in range(self.table.rowCount()) if self.table.item(i, 0).checkState() == Qt.CheckState.Checked]
        replacing_soft = any(self.result.candidates[i].kind == 'soft' for i in selected)
        if replacing_soft and self.project and self.project.scan and self.project.scan.asset and QMessageBox.question(
            self, '使用本次复核结果？', '硬点会增量合并（可一次撤销）；区域校正包和帧集关联将被本次选项替换，已有外部文件不变。继续？',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.project = merge_review(self.project, self.result, self.rgb, self.directories, selected)
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, '无法合并', str(error))
            return
        self.accept()
