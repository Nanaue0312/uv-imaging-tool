"""Select independent recordings, review automatic detections and save one NPZ."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QPushButton, QSplitter, QVBoxLayout, QWidget)

from noise_detect.defects import flatfield as ff
from .adb_deploy_dialog import open_deploy_dialog
from .flatfield_scan_dialog import JobDialog, KINDS, NATIVE_TEXT, reference_frame
from .marker_canvas import ScanCanvas


def discover_datasets(directory: Path) -> list[Path]:
    """Accept a frame set, its task directory, or the output root."""
    if (directory / 'capture.json').is_file():
        return [directory]
    paths = []
    for child in directory.iterdir():
        if not child.is_dir() or child.is_symlink():
            continue
        if (child / 'capture.json').is_file():
            paths.append(child)
        else:
            paths.extend(p.parent for p in child.glob('*/capture.json') if p.is_file())
    return sorted(paths)


class DatasetAnalysis(JobDialog):
    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.result = self.saved = None
        self.setWindowTitle('多数据集分析')
        self.resize(940, 700)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('选择同一台相机的平场数据集。无需按顺序命名，分析时会按实测亮度排序。'))
        self.input = QWidget()
        inputs = QVBoxLayout(self.input)
        self.dirs = QListWidget()
        self.dirs.setObjectName('datasetList')
        self.dirs.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.dirs.setTextElideMode(Qt.TextElideMode.ElideLeft)
        self.dirs.setMaximumHeight(110)
        inputs.addWidget(self.dirs)
        row = QHBoxLayout()
        for label, action in (('添加数据集或采集目录…', self.browse), ('移除所选', self.remove)):
            b = QPushButton(label); b.clicked.connect(action); row.addWidget(b)
        self.geometry = QCheckBox('已确认原生几何及固定采集条件（否则仅预览）')
        self.geometry.setToolTip(NATIVE_TEXT + ' 固定曝光、增益和 ISP，只改变照明。')
        self.geometry.toggled.connect(self.invalidate)
        row.addWidget(self.geometry)
        self.run_button = QPushButton('开始分析'); self.run_button.clicked.connect(self.run_analysis)
        row.addWidget(self.run_button); inputs.addLayout(row); layout.addWidget(self.input)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.canvas = ScanCanvas(); self.items = QListWidget()
        self.items.setObjectName('datasetFindings')
        split.addWidget(self.canvas); split.addWidget(self.items); split.setSizes([650, 270]); layout.addWidget(split, 1)
        self.items.currentRowChanged.connect(self.canvas.highlight)
        self.canvas.candidate_clicked.connect(self.items.setCurrentRow)
        self.items.itemChanged.connect(self.selection_changed)
        self.status = QLabel('至少需要低、中、高三个不同亮度；可加入同机重复采集的数据集。')
        self.status.setWordWrap(True); self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        self.save = QPushButton('保存选中异常为 NPZ…'); self.save.clicked.connect(self.save_npz)
        self.external = QPushButton('打开已有 NPZ 部署…'); self.external.clicked.connect(self.deploy_external)
        self.replay = QPushButton('验证已保存的结果…'); self.replay.clicked.connect(self.replay_saved)
        self.deploy = QPushButton('部署已保存的结果…'); self.deploy.clicked.connect(self.deploy_saved)
        close = QPushButton('关闭'); close.clicked.connect(self.reject)
        for button in (self.save, self.replay, self.deploy, self.external, close): row.addWidget(button)
        layout.addLayout(row)
        self.add_paths(panel.datasets)
        self.invalidate()

    def add_paths(self, paths):
        existing = {self.dirs.item(i).text() for i in range(self.dirs.count())}
        for path in paths:
            text = str(Path(path).resolve())
            if text not in existing:
                self.dirs.addItem(text); existing.add(text)
        self.invalidate()

    def browse(self):
        directory = QFileDialog.getExistingDirectory(
            self, '选择帧集目录、任务目录或输出根目录', str(self.panel.output_root.resolve()))
        if not directory:
            return
        try:
            paths = discover_datasets(Path(directory))
        except OSError as exc:
            self.status.setText(f'无法读取目录：{exc}')
            return
        if paths:
            self.add_paths(paths)
        else:
            self.status.setText('未找到平场帧集（capture.json）。请选择「画面采集与校正」的帧集、任务或输出根目录；噪声监测记录不能用于此分析。')

    def remove(self):
        selected = self.dirs.selectedItems()
        if selected:
            for item in selected:
                self.dirs.takeItem(self.dirs.row(item))
            self.invalidate()

    def invalidate(self):
        self.result = self.saved = None
        self.items.clear(); self.canvas.hide()
        self.save.setEnabled(False); self.deploy.setEnabled(False); self.replay.setVisible(False)
        self.run_button.setEnabled(3 <= self.dirs.count() <= 12)
        self.status.setText(f'已选 {self.dirs.count()} 组。请选择 3–12 组，至少覆盖低、中、高三个亮度。')

    def run_analysis(self):
        paths = [Path(self.dirs.item(i).text()) for i in range(self.dirs.count())]
        native = self.geometry.isChecked()
        self.invalidate(); self.input.setEnabled(False); self.external.setEnabled(False)
        self.status.setText('正在抽样并联合分析所有选中数据集……')
        def analyze(cancel):
            result, ordered, levels = ff.scan_datasets(paths, geometry_confirmed=native, cancel=cancel)
            rgb = reference_frame(ordered[len(ordered)//2])
            if rgb.shape[:2] != (result.asset.height, result.asset.width):
                raise ValueError('参考帧尺寸与分析结果不符，请检查采集文件是否已改变。')
            return result, levels, rgb
        self.start_job(analyze, self.completed)

    def completed(self, job):
        self.input.setEnabled(True); self.external.setEnabled(True)
        if job.error or job.cancelled:
            self.status.setText(job.error or '已取消，未生成校正包。'); return
        result, levels, rgb = job.result
        self.result = result
        self.canvas.show(); self.canvas.set_result(rgb, result, exact_points=True)
        self.items.blockSignals(True)
        for c in result.candidates:
            item = QListWidgetItem(f'{KINDS[c.kind]}  ({c.x}, {c.y})')
            item.setToolTip(c.reason)
            if c.kind != 'review' and result.deployable:
                item.setCheckState(Qt.CheckState.Checked)
            else:
                item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
            self.items.addItem(item)
        self.items.blockSignals(False)
        self.selection_changed()
        summary = '、'.join(f'{v:.0f}' for v in levels)
        self.status.setText(f'分析了 {len(levels)} 组，实测灰度：{summary}。发现 {len(result.candidates)} 项。'
                            + (' '.join(result.warnings) or ' 可取消误检；仅勾选的像素会写入 NPZ。'))

    def centers(self):
        return [(c.x, c.y) for i, c in enumerate(self.result.candidates)
                if self.items.item(i).checkState() == Qt.CheckState.Checked] if self.result else []

    def selection_changed(self):
        self.saved = None; self.deploy.setEnabled(False); self.replay.setVisible(False)
        self.save.setEnabled(bool(self.result and self.result.deployable and self.centers()))

    def save_npz(self):
        name, _ = QFileDialog.getSaveFileName(self, '保存复核后的校正包', str(self.panel.output_root/'flatfield.npz'), '校正包 (*.npz)')
        if not name: return
        try:
            path = Path(name)
            if path.suffix.lower() != '.npz' or path.is_symlink(): raise ValueError('请选择 .npz 文件。')
            asset = ff.select_soft(self.result.asset, self.centers())
            ff.save_asset(path, asset)
            self.saved = path.read_bytes()
            self.status.setText(f'已保存 {len(asset.x)} 个校正像素：{path}。尚未部署。'); self.deploy.setEnabled(True); self.replay.show()
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))

    def replay_saved(self):
        if self.saved:
            from .flatfield_replay_dialog import ReplayDialog
            paths = [Path(self.dirs.item(i).text()) for i in range(self.dirs.count())]
            dialog = ReplayDialog(self, ff.select_soft(self.result.asset, self.centers()), paths)
            dialog.exec(); dialog.deleteLater()

    def deploy_saved(self):
        if self.saved:
            open_deploy_dialog(self.panel, {}, self.result.source_identity, self.saved)

    def deploy_external(self):
        name, _ = QFileDialog.getOpenFileName(self, '选择已复核的 NPZ', '', '校正包 (*.npz)')
        if name:
            open_deploy_dialog(self.panel, {}, None, Path(name))
