"""Embedded multi-dataset analysis, interactive candidate review, and NPZ export."""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from noise_detect.defects import flatfield as ff
from .flatfield_replay_dialog import ReplayDialog
from .flatfield_scan_dialog import BackgroundJob, KINDS
from .marker_canvas import ScanCanvas
from .theme import configure_group_box, set_button_role, set_label_role, set_widget_property


def discover_datasets(directory: Path) -> list[Path]:
    """Discover capture-manifest directories or plain image directories."""
    return ff.discover_datasets(directory)


class DatasetAnalysisWidget(QWidget):
    """Analyze arbitrary image folders or capture datasets and export/forward an NPZ."""

    asset_ready_for_deploy = Signal(object, str)
    busy_changed = Signal(bool)

    def __init__(self, parent=None, *, output_root: Path = Path('output')):
        super().__init__(parent)
        self.output_root = Path(output_root)
        self.job: BackgroundJob | None = None
        self.result: ff.ScanResult | None = None
        self.reference_rgb: np.ndarray | None = None
        self._dataset_paths: list[Path] = []
        self._dataset_infos: dict[Path, ff.DatasetInfo] = {}
        self._region_counts: dict[tuple[int, int], int] = {}
        self._region_modes: dict[tuple[int, int], str] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 6, 0, 0)
        root.setSpacing(8)

        dataset_group = QGroupBox('1. 选择数据集（支持普通图片目录或采集目录，不限亮度档数与设备来源）')
        dataset_layout = QVBoxLayout(dataset_group)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        self.add_button = QPushButton('添加目录…')
        self.add_button.setToolTip('选择单组图片目录、平场采集目录，或包含多组子目录的父目录（支持 BMP/PNG/JPG/TIF）')
        self.add_button.clicked.connect(self.browse)
        self.remove_button = QPushButton('移除所选')
        self.remove_button.clicked.connect(self.remove_selected)
        self.clear_button = QPushButton('清空')
        set_button_role(self.clear_button, 'subtle')
        self.clear_button.clicked.connect(self.clear_datasets)
        toolbar.addWidget(self.add_button)
        toolbar.addWidget(self.remove_button)
        toolbar.addWidget(self.clear_button)
        toolbar.addStretch(1)
        toolbar.addWidget(QLabel('每组抽样：'))
        self.sample_spin = QSpinBox()
        self.sample_spin.setRange(ff._MIN_FRAMES, ff._MAX_FRAMES)
        self.sample_spin.setValue(24)
        self.sample_spin.setSuffix(' 帧')
        self.sample_spin.setToolTip('每组等距抽取用于统计中位数与帧间噪声的最大帧数（5~64 帧）')
        toolbar.addWidget(self.sample_spin)
        self.run_button = QPushButton('开始分析')
        set_button_role(self.run_button, 'primary')
        self.run_button.clicked.connect(self._toggle_analysis)
        toolbar.addWidget(self.run_button)
        dataset_layout.addLayout(toolbar)

        self.dataset_table = QTableWidget(0, 5)
        self.dataset_table.setObjectName('datasetList')
        self.dataset_table.setHorizontalHeaderLabels(['数据集', '帧数', '尺寸', '类型', '完整路径'])
        self.dataset_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.dataset_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.dataset_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.dataset_table.setAlternatingRowColors(True)
        self.dataset_table.verticalHeader().setVisible(False)
        header = self.dataset_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.dataset_table.setMinimumHeight(96)
        self.dataset_table.setMaximumHeight(138)
        self.dataset_table.itemSelectionChanged.connect(self._update_controls)
        dataset_layout.addWidget(self.dataset_table)
        configure_group_box(dataset_group)
        root.addWidget(dataset_group)

        review_group = QFrame()
        set_widget_property(review_group, 'role', 'panelCard')
        review_layout = QVBoxLayout(review_group)
        review_layout.setContentsMargins(10, 8, 10, 8)
        review_layout.setSpacing(6)
        review_title = QLabel('2. 候选复核与 NPZ 导出')
        set_label_role(review_title, 'sectionTitle')
        review_layout.addWidget(review_title)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        left_pane = QWidget()
        left_layout = QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(4)
        self.canvas = ScanCanvas()
        self.canvas.setMinimumHeight(200)
        left_layout.addWidget(self.canvas, 1)
        canvas_bar = QHBoxLayout()
        canvas_bar.setSpacing(6)
        self.fit_button = QPushButton('适应画面')
        set_button_role(self.fit_button, 'subtle')
        self.fit_button.clicked.connect(self.canvas.fit_image)
        self.actual_button = QPushButton('1:1 像素')
        set_button_role(self.actual_button, 'subtle')
        self.actual_button.clicked.connect(self.canvas.actual_size)
        self.canvas_hint = QLabel('滚轮缩放 · 拖拽平移 · 点击候选可定位列表')
        set_label_role(self.canvas_hint, 'muted')
        canvas_bar.addWidget(self.fit_button)
        canvas_bar.addWidget(self.actual_button)
        canvas_bar.addWidget(self.canvas_hint, 1)
        left_layout.addLayout(canvas_bar)
        splitter.addWidget(left_pane)

        right_pane = QWidget()
        right_layout = QVBoxLayout(right_pane)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(4)
        select_bar = QHBoxLayout()
        select_bar.setSpacing(6)
        self.select_all_button = QPushButton('全选')
        set_button_role(self.select_all_button, 'subtle')
        self.select_all_button.clicked.connect(lambda: self._set_all_checked(True))
        self.unselect_all_button = QPushButton('取消全选')
        set_button_role(self.unselect_all_button, 'subtle')
        self.unselect_all_button.clicked.connect(lambda: self._set_all_checked(False))
        self.selected_count_label = QLabel('未分析')
        set_label_role(self.selected_count_label, 'muted')
        select_bar.addWidget(self.select_all_button)
        select_bar.addWidget(self.unselect_all_button)
        select_bar.addWidget(self.selected_count_label, 1)
        right_layout.addLayout(select_bar)

        self.items = QListWidget()
        self.items.setObjectName('datasetFindings')
        self.items.currentRowChanged.connect(self._on_row_changed)
        self.canvas.candidate_clicked.connect(self.items.setCurrentRow)
        self.items.itemChanged.connect(self._selection_changed)
        right_layout.addWidget(self.items, 1)

        self.detail_label = QLabel('选中候选后可在此查看中心/背景灰度及检出依据。')
        self.detail_label.setWordWrap(True)
        set_label_role(self.detail_label, 'muted')
        right_layout.addWidget(self.detail_label)
        splitter.addWidget(right_pane)
        splitter.setSizes([640, 320])
        review_layout.addWidget(splitter, 1)

        self.status = QLabel('请添加 1 个或多个包含图像的数据集目录后点击「开始分析」。')
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        review_layout.addWidget(self.status)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.preview_button = QPushButton('效果对照预览…')
        self.preview_button.clicked.connect(self.preview_effect)
        self.save_button = QPushButton('保存为 NPZ…')
        set_button_role(self.save_button, 'primary')
        self.save_button.clicked.connect(self.save_npz)
        self.forward_button = QPushButton('下一步：转换 / 上传 →')
        set_button_role(self.forward_button, 'success')
        self.forward_button.clicked.connect(self.forward_to_deploy)
        actions.addStretch(1)
        actions.addWidget(self.preview_button)
        actions.addWidget(self.save_button)
        actions.addWidget(self.forward_button)
        review_layout.addLayout(actions)
        root.addWidget(review_group, 1)

        self._update_controls()

    def set_output_root(self, root: Path) -> None:
        self.output_root = Path(root)

    def dataset_paths(self) -> list[Path]:
        return list(self._dataset_paths)

    def is_busy(self) -> bool:
        return self.job is not None

    def cancel_if_running(self) -> bool:
        if self.job is None:
            return True
        self.job.cancelled = True
        self.job.requestInterruption()
        self.status.setText('正在取消分析任务，请稍候……')
        return False

    def add_paths(self, paths) -> tuple[int, list[str]]:
        if self.job is not None:
            return 0, ['分析进行中，不能修改数据集列表。']
        added = 0
        errors: list[str] = []
        existing = set(self._dataset_paths)
        for raw in paths:
            try:
                resolved = Path(raw).resolve(strict=True)
            except OSError as exc:
                errors.append(f'{raw}：{exc}')
                continue
            if resolved in existing:
                continue
            try:
                info = ff.inspect_dataset(resolved)
            except (OSError, ValueError) as exc:
                errors.append(f'{resolved.name}：{exc}')
                continue
            self._dataset_paths.append(resolved)
            self._dataset_infos[resolved] = info
            existing.add(resolved)
            added += 1
        if added:
            self._rebuild_dataset_table()
            self._invalidate_result()
        elif errors:
            self.status.setText('部分目录未添加：' + '；'.join(errors[:3]))
        self._update_controls()
        return added, errors

    def browse(self) -> None:
        if self.job is not None:
            return
        start = str(self.output_root.resolve()) if self.output_root.exists() else str(Path.cwd())
        directory = QFileDialog.getExistingDirectory(self, '选择图片目录、采集目录或输出根目录', start)
        if not directory:
            return
        try:
            candidates = discover_datasets(Path(directory))
        except (OSError, ValueError) as exc:
            self.status.setText(f'无法读取目录：{exc}')
            return
        if not candidates:
            self.status.setText('所选目录下未找到可用图像数据集（需包含 BMP/PNG/JPG/TIF 图像或 capture.json）。')
            return
        added, errors = self.add_paths(candidates)
        if added and errors:
            self.status.setText(f'已添加 {added} 个数据集，另有 {len(errors)} 个目录跳过：{errors[0]}')
        elif not added and errors:
            self.status.setText('未能添加数据集：' + '；'.join(errors[:2]))
        elif added == 0:
            self.status.setText('所选数据集已在列表中，未重复添加。')

    def remove_selected(self) -> None:
        if self.job is not None:
            return
        rows = sorted({idx.row() for idx in self.dataset_table.selectedIndexes()}, reverse=True)
        if not rows:
            return
        for row in rows:
            path = self._dataset_paths.pop(row)
            self._dataset_infos.pop(path, None)
        self._rebuild_dataset_table()
        self._invalidate_result()
        self._update_controls()

    def clear_datasets(self) -> None:
        if self.job is not None or not self._dataset_paths:
            return
        self._dataset_paths.clear()
        self._dataset_infos.clear()
        self._rebuild_dataset_table()
        self._invalidate_result()
        self._update_controls()

    def _rebuild_dataset_table(self) -> None:
        self.dataset_table.setRowCount(len(self._dataset_paths))
        for row, path in enumerate(self._dataset_paths):
            info = self._dataset_infos[path]
            kind_text = '采集目录' if info.has_manifest and not info.manifest_error else (
                '采集目录(未完整)' if info.has_manifest else '普通图片目录'
            )
            values = (
                path.name,
                str(info.frame_count),
                f'{info.width}×{info.height}',
                kind_text,
                str(path),
            )
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip(str(path))
                self.dataset_table.setItem(row, col, item)

    def _invalidate_result(self) -> None:
        self.result = None
        self.reference_rgb = None
        self._region_counts.clear()
        self._region_modes.clear()
        self.items.blockSignals(True)
        self.items.clear()
        self.items.blockSignals(False)
        self.canvas.scene().clear()
        self.detail_label.setText('选中候选后可在此查看中心/背景灰度及检出依据。')
        self.selected_count_label.setText('未分析')
        count = len(self._dataset_paths)
        if count:
            self.status.setText(f'已加入 {count} 个数据集。点击「开始分析」自动按实测亮度排序并识别异常像素。')
        else:
            self.status.setText('请添加 1 个或多个包含图像的数据集目录后点击「开始分析」。')

    def _toggle_analysis(self) -> None:
        if self.job is not None:
            self.cancel_if_running()
            self._update_controls()
            return
        self.run_analysis()

    def run_analysis(self) -> None:
        if self.job is not None or not self._dataset_paths:
            return
        paths = list(self._dataset_paths)
        sample_count = self.sample_spin.value()
        self._invalidate_result()
        self.status.setText('正在抽样并联合分析所选数据集……')

        def work(cancel):
            result, ordered, levels = ff.scan_datasets(
                paths,
                geometry_confirmed=True,
                allow_mixed_sources=True,
                sample_count=sample_count,
                cancel=cancel,
            )
            rgb = ff.load_reference_frame(ordered[len(ordered) // 2])
            if rgb.shape[:2] != (result.asset.height, result.asset.width):
                raise ValueError('参考画面尺寸与分析结果不符，请检查目录中的图像文件。')
            return result, levels, rgb

        self.job = BackgroundJob(work, self)
        self.job.finished.connect(self._completed)
        self.busy_changed.emit(True)
        self._update_controls()
        self.job.start()

    def _completed(self) -> None:
        job = self.job
        self.job = None
        try:
            if job.error or job.cancelled:
                self.status.setText(job.error or '分析已取消，未生成结果。')
                return
            result, levels, rgb = job.result
            self.result = result
            self.reference_rgb = rgb
            self._region_counts.clear()
            self._region_modes.clear()
            if len(result.asset.region):
                width = result.asset.width
                interp = result.asset.interpolate
                if interp is None:
                    unique_ids, counts = np.unique(result.asset.region, return_counts=True)
                    for rid, cnt in zip(unique_ids, counts):
                        ry, rx = divmod(int(rid), width)
                        self._region_counts[(rx, ry)] = int(cnt)
                        self._region_modes[(rx, ry)] = '仿射'
                else:
                    region_ids = result.asset.region
                    unique_ids = np.unique(region_ids)
                    for rid in unique_ids:
                        mask = region_ids == rid
                        cnt = int(np.count_nonzero(mask))
                        interp_cnt = int(np.count_nonzero(interp[mask]))
                        ry, rx = divmod(int(rid), width)
                        self._region_counts[(rx, ry)] = cnt
                        if interp_cnt == 0:
                            self._region_modes[(rx, ry)] = '仿射'
                        elif interp_cnt == cnt:
                            self._region_modes[(rx, ry)] = '插值'
                        else:
                            self._region_modes[(rx, ry)] = '仿射+插值'

            self.canvas.set_result(rgb, result, exact_points=True)
            self.items.blockSignals(True)
            for c in result.candidates:
                px_count = self._region_counts.get((c.x, c.y), 0)
                mode = self._region_modes.get((c.x, c.y), '')
                suffix = f' · {px_count} px [{mode}]' if px_count else ''
                item = QListWidgetItem(f'{KINDS[c.kind]}  ({c.x}, {c.y}){suffix}')
                evidence = '、'.join(f'{center:.0f}/{bg:.0f}' for center, bg in zip(c.centers, c.backgrounds))
                item.setToolTip(f'{c.reason}\n各组中心灰度/估计背景：{evidence}')
                if px_count > 0:
                    item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(Qt.CheckState.Checked if c.kind != 'review' else Qt.CheckState.Unchecked)
                else:
                    item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.items.addItem(item)
            self.items.blockSignals(False)
            if self.items.count() > 0:
                self.items.setCurrentRow(0)
            self._selection_changed()

            summary = ('、'.join(f'{v:.0f}' for v in levels) if len(levels) <= 8
                       else f'{levels[0]:.0f}–{levels[-1]:.0f}')
            exportable_count = len(self._region_counts)
            counts_text = f'检出 {len(result.candidates)} 个候选，其中 {exportable_count} 项可导出校正规则（共 {len(result.asset.x)} 像素）。'
            self.status.setToolTip('\n'.join(result.warnings))
            notes = ' '.join(result.warnings[:2]) + ('（其余提示见悬停详情）' if len(result.warnings) > 2 else '')
            self.status.setText(f'已分析 {len(self._dataset_paths)} 组，实测灰度：{summary}。{counts_text}'
                                + (f' {notes}' if notes else ''))
        finally:
            job.deleteLater()
            self.busy_changed.emit(False)
            self._update_controls()

    def _on_row_changed(self, row: int) -> None:
        self.canvas.highlight(row)
        if self.result and 0 <= row < len(self.result.candidates):
            c = self.result.candidates[row]
            levels = ' · '.join(f'{f:.1f}/{b:.1f}' for f, b in zip(c.centers, c.backgrounds))
            self.detail_label.setText(f'({c.x}, {c.y}) {KINDS[c.kind]} · 置信度 {c.confidence:.2f} · 中心/背景：{levels} · {c.reason}')
        else:
            self.detail_label.setText('选中候选后可在此查看中心/背景灰度及检出依据。')

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.items.blockSignals(True)
        for i in range(self.items.count()):
            item = self.items.item(i)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(state)
        self.items.blockSignals(False)
        self._selection_changed()

    def centers(self) -> list[tuple[int, int]]:
        if self.result is None:
            return []
        return [
            (self.result.candidates[i].x, self.result.candidates[i].y)
            for i in range(self.items.count())
            if (self.items.item(i).flags() & Qt.ItemFlag.ItemIsUserCheckable)
            and self.items.item(i).checkState() == Qt.CheckState.Checked
        ]

    def selected_asset(self) -> ff.FlatfieldAsset | None:
        chosen = self.centers()
        if self.result is None or not chosen:
            return None
        return ff.select_soft(self.result.asset, chosen)

    def _selection_changed(self, *_args) -> None:
        if self.result is None:
            self.selected_count_label.setText('未分析')
        else:
            checkable = sum(
                1 for i in range(self.items.count())
                if self.items.item(i).flags() & Qt.ItemFlag.ItemIsUserCheckable
            )
            chosen = self.centers()
            pixel_total = sum(self._region_counts.get(pt, 0) for pt in chosen)
            self.selected_count_label.setText(f'已选 {len(chosen)} / {checkable} 项 · {pixel_total} 像素')
        self._update_controls()

    def _update_controls(self) -> None:
        busy = self.job is not None
        has_datasets = bool(self._dataset_paths)
        has_selection = bool(self.dataset_table.selectedIndexes())
        asset = self.selected_asset() if not busy else None
        has_asset = asset is not None and len(asset.x) > 0

        self.add_button.setEnabled(not busy)
        self.remove_button.setEnabled(not busy and has_selection)
        self.clear_button.setEnabled(not busy and has_datasets)
        self.sample_spin.setEnabled(not busy)
        self.dataset_table.setEnabled(not busy)

        self.run_button.setEnabled(busy or has_datasets)
        self.run_button.setText('取消分析' if busy else '开始分析')
        set_button_role(self.run_button, 'danger' if busy else 'primary')

        has_canvas = self.result is not None and not busy
        self.fit_button.setEnabled(has_canvas)
        self.actual_button.setEnabled(has_canvas)
        checkable_exists = any(
            bool(self.items.item(i).flags() & Qt.ItemFlag.ItemIsUserCheckable)
            for i in range(self.items.count())
        )
        self.select_all_button.setEnabled(not busy and checkable_exists)
        self.unselect_all_button.setEnabled(not busy and checkable_exists)
        self.preview_button.setEnabled(has_asset)
        self.save_button.setEnabled(has_asset)
        self.forward_button.setEnabled(has_asset)

    def preview_effect(self) -> None:
        asset = self.selected_asset()
        if asset is None:
            return
        dialog = ReplayDialog(self, asset, (), strict=False, initial_rgb=self.reference_rgb)
        dialog.exec()
        dialog.deleteLater()

    def save_npz(self) -> Path | None:
        asset = self.selected_asset()
        if asset is None:
            return None
        default_path = str(self.output_root / 'flatfield.npz')
        name, _ = QFileDialog.getSaveFileName(self, '保存校正包 NPZ', default_path, '校正包 (*.npz)')
        if not name:
            return None
        path = Path(name)
        if path.suffix.lower() != '.npz':
            path = path.with_suffix('.npz')
        try:
            if path.is_symlink():
                raise ValueError('不能写入符号链接文件。')
            ff.save_asset(path, asset)
            self.status.setText(f'已保存 {len(asset.x)} 个校正像素到 {path}。可直接点击「下一步：转换 / 上传 →」。')
            return path
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, '保存 NPZ 失败', str(exc))
            self.status.setText(f'保存失败：{exc}')
            return None

    def forward_to_deploy(self) -> None:
        asset = self.selected_asset()
        if asset is None:
            return
        label = f'本次分析结果（{len(asset.x)} 像素 · {asset.width}×{asset.height}）'
        self.asset_ready_for_deploy.emit(asset, label)
