"""Embedded multi-dataset analysis, interactive candidate review, and NPZ export."""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PySide6.QtCore import QEvent, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from noise_detect.config import MODULE_IMAGE_CALIB, default_output_directory
from noise_detect.defects import flatfield as ff
from .flatfield_replay_dialog import ReplayDialog
from .flatfield_scan_dialog import BackgroundJob, KINDS
from .marker_canvas import ScanCanvas
from .theme import set_button_role, set_label_role, set_widget_property


def discover_datasets(directory: Path) -> list[Path]:
    """Discover capture-manifest directories or plain image directories."""
    return ff.discover_datasets(directory)


class DatasetAnalysisWidget(QWidget):
    """Analyze arbitrary image folders or capture datasets and export/forward an NPZ."""

    asset_ready_for_deploy = Signal(object, str)
    busy_changed = Signal(bool)
    state_changed = Signal()

    def __init__(self, parent=None, *, output_root: Path | None = None):
        super().__init__(parent)
        self.output_root = Path(output_root) if output_root is not None else default_output_directory() / MODULE_IMAGE_CALIB
        self.job: BackgroundJob | None = None
        self.result: ff.ScanResult | None = None
        self.reference_rgb: np.ndarray | None = None
        self._dataset_paths: list[Path] = []
        self._dataset_infos: dict[Path, ff.DatasetInfo] = {}
        self._dataset_levels: dict[Path, float] = {}
        self._region_counts: dict[tuple[int, int], int] = {}
        self._region_modes: dict[tuple[int, int], str] = {}
        self._corrected_cache: tuple[tuple[tuple[int, int], ...], np.ndarray] | None = None
        self._datasets_collapsed = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 0)
        root.setSpacing(8)

        # Card 1: Collapsible Dataset Selection
        dataset_card = QFrame()
        set_widget_property(dataset_card, 'role', 'panelCard')
        dataset_layout = QVBoxLayout(dataset_card)
        dataset_layout.setContentsMargins(10, 8, 10, 8)
        dataset_layout.setSpacing(6)

        header_row = QHBoxLayout()
        header_row.setSpacing(8)
        ds_title = QLabel('数据集列表')
        set_label_role(ds_title, 'sectionTitle')
        self.dataset_summary_label = QLabel('未添加数据集（支持点击添加或直接拖拽文件夹）')
        set_label_role(self.dataset_summary_label, 'muted')
        self.toggle_dataset_btn = QPushButton('收起')
        set_button_role(self.toggle_dataset_btn, 'subtle')
        self.toggle_dataset_btn.setToolTip('展开或收起数据集列表，为下方复核画布留出更多空间')
        self.toggle_dataset_btn.clicked.connect(self._toggle_datasets_collapsed)
        header_row.addWidget(ds_title)
        header_row.addWidget(self.dataset_summary_label, 1)
        header_row.addWidget(self.toggle_dataset_btn)
        header_row.addWidget(QLabel('每组抽样：'))
        self.sample_spin = QSpinBox()
        self.sample_spin.setRange(ff._MIN_FRAMES, ff._MAX_FRAMES)
        self.sample_spin.setValue(24)
        self.sample_spin.setSuffix(' 帧')
        self.sample_spin.setToolTip('每组等距抽取用于统计中位数与帧间噪声的最大帧数（5~64 帧）')
        header_row.addWidget(self.sample_spin)
        self.run_button = QPushButton('开始分析')
        set_button_role(self.run_button, 'primary')
        self.run_button.clicked.connect(self._toggle_analysis)
        header_row.addWidget(self.run_button)
        dataset_layout.addLayout(header_row)

        self.dataset_body = QWidget()
        body_layout = QVBoxLayout(self.dataset_body)
        body_layout.setContentsMargins(0, 2, 0, 0)
        body_layout.setSpacing(6)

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
        drag_hint = QLabel('支持将图片目录或采集目录直接拖入下方列表（双击行可打开目录）')
        set_label_role(drag_hint, 'muted')
        toolbar.addWidget(self.add_button)
        toolbar.addWidget(self.remove_button)
        toolbar.addWidget(self.clear_button)
        toolbar.addSpacing(6)
        toolbar.addWidget(drag_hint, 1)
        body_layout.addLayout(toolbar)

        self.dataset_table = QTableWidget(0, 6)
        self.dataset_table.setObjectName('datasetList')
        self.dataset_table.setHorizontalHeaderLabels(['数据集', '帧数', '尺寸', '类型', '实测灰度', '完整路径'])
        self.dataset_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.dataset_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.dataset_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.dataset_table.setAlternatingRowColors(True)
        self.dataset_table.verticalHeader().setVisible(False)
        self.dataset_table.setAcceptDrops(True)
        self.dataset_table.viewport().setAcceptDrops(True)
        self.dataset_table.installEventFilter(self)
        self.dataset_table.viewport().installEventFilter(self)
        self.dataset_table.cellDoubleClicked.connect(self._open_dataset_row)
        header = self.dataset_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.dataset_table.setMinimumHeight(92)
        self.dataset_table.setMaximumHeight(138)
        self.dataset_table.itemSelectionChanged.connect(self._update_controls)
        body_layout.addWidget(self.dataset_table)
        dataset_layout.addWidget(self.dataset_body)
        root.addWidget(dataset_card)

        # Card 2: Interactive Review & NPZ Export
        review_group = QFrame()
        set_widget_property(review_group, 'role', 'panelCard')
        review_layout = QVBoxLayout(review_group)
        review_layout.setContentsMargins(10, 8, 10, 8)
        review_layout.setSpacing(6)

        review_header = QHBoxLayout()
        review_header.setSpacing(10)
        review_title = QLabel('候选复核与效果对照')
        set_label_role(review_title, 'sectionTitle')
        legend_label = QLabel(
            '<span style="color:#ef4444;">●</span> 亮异常 &nbsp; '
            '<span style="color:#06b6d4;">●</span> 暗异常 &nbsp; '
            '<span style="color:#22c55e;">●</span> 软斑区域 &nbsp; '
            '<span style="color:#f59e0b;">●</span> 待复核'
        )
        legend_label.setTextFormat(Qt.TextFormat.RichText)
        set_label_role(legend_label, 'muted')
        self.analysis_progress = QProgressBar()
        self.analysis_progress.setRange(0, 0)
        self.analysis_progress.setFixedWidth(180)
        self.analysis_progress.setFormat('正在抽样分析…')
        self.analysis_progress.setVisible(False)
        review_header.addWidget(review_title)
        review_header.addWidget(legend_label)
        review_header.addStretch(1)
        review_header.addWidget(self.analysis_progress)
        review_layout.addLayout(review_header)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left_pane = QWidget()
        left_layout = QVBoxLayout(left_pane)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(4)
        self.canvas = ScanCanvas()
        self.canvas.setMinimumHeight(220)
        self.canvas.zoom_changed.connect(self._on_canvas_zoom_changed)
        left_layout.addWidget(self.canvas, 1)

        canvas_bar = QHBoxLayout()
        canvas_bar.setSpacing(4)
        self.view_mode_group = QButtonGroup(self)
        self.view_mode_group.setExclusive(True)
        self.view_overlay_btn = QPushButton('标注叠加')
        self.view_original_btn = QPushButton('原图')
        self.view_corrected_btn = QPushButton('校正后效果')
        for idx, (btn, mode) in enumerate((
            (self.view_overlay_btn, 'overlay'),
            (self.view_original_btn, 'original'),
            (self.view_corrected_btn, 'corrected'),
        )):
            btn.setCheckable(True)
            set_button_role(btn, 'segment')
            self.view_mode_group.addButton(btn, idx)
            btn.clicked.connect(lambda _checked=False, m=mode: self._set_canvas_view_mode(m))
            canvas_bar.addWidget(btn)
        self.view_overlay_btn.setChecked(True)

        canvas_bar.addSpacing(8)
        self.zoom_out_btn = QPushButton('−')
        self.zoom_out_btn.setFixedWidth(30)
        set_button_role(self.zoom_out_btn, 'subtle')
        set_widget_property(self.zoom_out_btn, 'compact', 'true')
        self.zoom_out_btn.clicked.connect(lambda: self.canvas.zoom_by(0.8))
        self.zoom_label = QLabel('100%')
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_label.setMinimumWidth(44)
        set_label_role(self.zoom_label, 'muted')
        self.zoom_in_btn = QPushButton('+')
        self.zoom_in_btn.setFixedWidth(30)
        set_button_role(self.zoom_in_btn, 'subtle')
        set_widget_property(self.zoom_in_btn, 'compact', 'true')
        self.zoom_in_btn.clicked.connect(lambda: self.canvas.zoom_by(1.25))
        self.fit_button = QPushButton('适应画面')
        set_button_role(self.fit_button, 'subtle')
        self.fit_button.clicked.connect(self.canvas.fit_image)
        self.actual_button = QPushButton('1:1')
        set_button_role(self.actual_button, 'subtle')
        self.actual_button.clicked.connect(self.canvas.actual_size)
        self.auto_focus_check = QCheckBox('选中自动放大')
        self.auto_focus_check.setChecked(False)
        self.auto_focus_check.setToolTip('在右侧列表选中候选时，画布自动居中并放大定位到该异常位置')

        canvas_bar.addWidget(self.zoom_out_btn)
        canvas_bar.addWidget(self.zoom_label)
        canvas_bar.addWidget(self.zoom_in_btn)
        canvas_bar.addWidget(self.fit_button)
        canvas_bar.addWidget(self.actual_button)
        canvas_bar.addSpacing(6)
        canvas_bar.addWidget(self.auto_focus_check)
        canvas_bar.addStretch(1)
        left_layout.addLayout(canvas_bar)
        splitter.addWidget(left_pane)

        right_pane = QWidget()
        right_layout = QVBoxLayout(right_pane)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(5)

        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(6)
        self.kind_filter_combo = QComboBox()
        self.kind_filter_combo.addItem('全部类型', None)
        self.kind_filter_combo.addItem('亮异常', 'bright')
        self.kind_filter_combo.addItem('暗异常', 'dark')
        self.kind_filter_combo.addItem('软斑区域', 'soft')
        self.kind_filter_combo.addItem('待复核', 'review')
        self.kind_filter_combo.currentIndexChanged.connect(self._apply_kind_filter)
        self.select_recommended_btn = QPushButton('仅选推荐')
        set_button_role(self.select_recommended_btn, 'subtle')
        self.select_recommended_btn.setToolTip('仅勾选自动判定的异常像素/区域，取消勾选「待复核」项')
        self.select_recommended_btn.clicked.connect(self._select_recommended)
        filter_bar.addWidget(self.kind_filter_combo, 1)
        filter_bar.addWidget(self.select_recommended_btn)
        right_layout.addLayout(filter_bar)

        select_bar = QHBoxLayout()
        select_bar.setSpacing(6)
        self.select_all_button = QPushButton('全选')
        set_button_role(self.select_all_button, 'subtle')
        self.select_all_button.clicked.connect(lambda: self._set_all_checked(True))
        self.unselect_all_button = QPushButton('全不选')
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
        self.items.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.canvas.candidate_clicked.connect(self._on_canvas_candidate_clicked)
        self.items.itemChanged.connect(self._selection_changed)
        right_layout.addWidget(self.items, 1)

        detail_card = QFrame()
        set_widget_property(detail_card, 'role', 'infoCard')
        detail_layout = QVBoxLayout(detail_card)
        detail_layout.setContentsMargins(8, 6, 8, 6)
        self.detail_label = QLabel('选中候选后可在此查看中心/背景灰度及检出依据（双击列表项放大查看）。')
        self.detail_label.setWordWrap(True)
        set_label_role(self.detail_label, 'muted')
        detail_layout.addWidget(self.detail_label)
        right_layout.addWidget(detail_card)

        splitter.addWidget(right_pane)
        splitter.setSizes([680, 340])
        review_layout.addWidget(splitter, 1)

        self.warning_banner = QLabel()
        self.warning_banner.setWordWrap(True)
        set_label_role(self.warning_banner, 'warningBanner')
        self.warning_banner.setVisible(False)
        review_layout.addWidget(self.warning_banner)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.status = QLabel('请添加 1 个或多个包含图像的数据集目录后点击「开始分析」。')
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.preview_button = QPushButton('独立图对照 / 批处理…')
        set_button_role(self.preview_button, 'subtle')
        self.preview_button.clicked.connect(self.preview_effect)
        self.save_button = QPushButton('保存为 NPZ…')
        self.save_button.clicked.connect(self.save_npz)
        self.forward_button = QPushButton('下一步：转换与上传 →')
        set_button_role(self.forward_button, 'primary')
        self.forward_button.clicked.connect(self.forward_to_deploy)
        actions.addWidget(self.status, 1)
        actions.addWidget(self.preview_button)
        actions.addWidget(self.save_button)
        actions.addWidget(self.forward_button)
        review_layout.addLayout(actions)
        root.addWidget(review_group, 1)

        self._update_controls()

    def eventFilter(self, watched, event) -> bool:
        if watched in (self.dataset_table, self.dataset_table.viewport()):
            if event.type() in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
                mime = event.mimeData()
                if mime is not None and mime.hasUrls() and any(u.isLocalFile() for u in mime.urls()):
                    event.acceptProposedAction()
                    return True
            elif event.type() == QEvent.Type.Drop:
                mime = event.mimeData()
                if mime is not None and mime.hasUrls():
                    self._handle_dropped_urls(mime.urls())
                    event.acceptProposedAction()
                    return True
        return super().eventFilter(watched, event)

    def _handle_dropped_urls(self, urls) -> None:
        if self.job is not None:
            return
        candidates: list[Path] = []
        for url in urls:
            if not url.isLocalFile():
                continue
            local = Path(url.toLocalFile())
            if local.is_dir():
                try:
                    found = discover_datasets(local)
                except (OSError, ValueError):
                    found = []
                candidates.extend(found or [local])
        if not candidates:
            self.status.setText('未识别到有效文件夹；请拖入包含图像或采集清单的目录。')
            return
        added, errors = self.add_paths(candidates)
        if added and errors:
            self.status.setText(f'已拖入添加 {added} 个数据集，另有 {len(errors)} 个跳过：{errors[0]}')
        elif not added and errors:
            self.status.setText('未能添加拖入目录：' + '；'.join(errors[:2]))

    def _open_dataset_row(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._dataset_paths):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._dataset_paths[row])))

    def _toggle_datasets_collapsed(self) -> None:
        self._set_datasets_collapsed(not self._datasets_collapsed)

    def _set_datasets_collapsed(self, collapsed: bool) -> None:
        self._datasets_collapsed = collapsed
        self.dataset_body.setVisible(not collapsed)
        self.toggle_dataset_btn.setText('展开管理' if collapsed else '收起')
        self._update_dataset_summary()

    def _update_dataset_summary(self) -> None:
        count = len(self._dataset_paths)
        if not count:
            self.dataset_summary_label.setText('未添加数据集（支持点击添加或直接拖拽文件夹）')
            return
        levels = [self._dataset_levels[p] for p in self._dataset_paths if p in self._dataset_levels]
        if levels:
            lv_text = (' / '.join(f'{v:.0f}' for v in sorted(levels)) if len(levels) <= 6
                       else f'{min(levels):.0f}–{max(levels):.0f}')
            self.dataset_summary_label.setText(f'已加载 {count} 组 · 实测灰度 {lv_text}')
        else:
            total_frames = sum(self._dataset_infos[p].frame_count for p in self._dataset_paths if p in self._dataset_infos)
            self.dataset_summary_label.setText(f'已加载 {count} 组 · 共 {total_frames} 帧（待分析）')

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
            self._dataset_levels.clear()
            self._rebuild_dataset_table()
            self._invalidate_result()
            self._set_datasets_collapsed(False)
        elif errors:
            self.status.setText('部分目录未添加：' + '；'.join(errors[:3]))
        self._update_controls()
        self.state_changed.emit()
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

    def remove_path(self, path: Path) -> bool:
        if self.job is not None:
            return False
        resolved = Path(path).resolve()
        if resolved not in self._dataset_paths:
            return False
        self._dataset_paths.remove(resolved)
        self._dataset_infos.pop(resolved, None)
        self._dataset_levels.pop(resolved, None)
        self._rebuild_dataset_table()
        self._invalidate_result()
        if not self._dataset_paths:
            self._set_datasets_collapsed(False)
        self._update_controls()
        self.state_changed.emit()
        return True

    def remove_selected(self) -> None:
        if self.job is not None:
            return
        rows = sorted({idx.row() for idx in self.dataset_table.selectedIndexes()}, reverse=True)
        if not rows:
            return
        for row in rows:
            path = self._dataset_paths.pop(row)
            self._dataset_infos.pop(path, None)
            self._dataset_levels.pop(path, None)
        self._rebuild_dataset_table()
        self._invalidate_result()
        if not self._dataset_paths:
            self._set_datasets_collapsed(False)
        self._update_controls()
        self.state_changed.emit()

    def clear_datasets(self) -> None:
        if self.job is not None or not self._dataset_paths:
            return
        self._dataset_paths.clear()
        self._dataset_infos.clear()
        self._dataset_levels.clear()
        self._rebuild_dataset_table()
        self._invalidate_result()
        self._set_datasets_collapsed(False)
        self._update_controls()
        self.state_changed.emit()

    def _rebuild_dataset_table(self) -> None:
        self.dataset_table.setRowCount(len(self._dataset_paths))
        for row, path in enumerate(self._dataset_paths):
            info = self._dataset_infos[path]
            kind_text = '采集目录' if info.has_manifest and not info.manifest_error else (
                '采集目录(未完整)' if info.has_manifest else '普通图片目录'
            )
            level = self._dataset_levels.get(path)
            level_text = f'{level:.1f}' if level is not None else '—'
            values = (
                path.name,
                str(info.frame_count),
                f'{info.width}×{info.height}',
                kind_text,
                level_text,
                str(path),
            )
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip(str(path))
                self.dataset_table.setItem(row, col, item)
        self._update_dataset_summary()

    def _invalidate_result(self) -> None:
        self.result = None
        self.reference_rgb = None
        self._corrected_cache = None
        self._region_counts.clear()
        self._region_modes.clear()
        self.items.blockSignals(True)
        self.items.clear()
        self.items.blockSignals(False)
        self.canvas.clear_view()
        self.view_overlay_btn.setChecked(True)
        self.warning_banner.setVisible(False)
        self.warning_banner.clear()
        self.detail_label.setText('选中候选后可在此查看中心/背景灰度及检出依据（双击列表项放大查看）。')
        self.selected_count_label.setText('未分析')
        count = len(self._dataset_paths)
        if count:
            self.status.setText(f'已加入 {count} 个数据集。点击「开始分析」自动按实测亮度排序并识别异常像素。')
        else:
            self.status.setText('请添加 1 个或多个包含图像的数据集目录后点击「开始分析」。')
        self._update_dataset_summary()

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
        self._dataset_levels.clear()
        self._rebuild_dataset_table()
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
            return result, ordered, levels, rgb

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
            result, ordered, levels, rgb = job.result
            self.result = result
            self.reference_rgb = rgb
            self._corrected_cache = None
            self._dataset_levels = {Path(p).resolve(): float(lv) for p, lv in zip(ordered, levels)}
            self._rebuild_dataset_table()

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

            if result.warnings:
                self.warning_banner.setText('提示：' + '；'.join(result.warnings))
                self.warning_banner.setVisible(True)
            else:
                self.warning_banner.setVisible(False)

            self.view_overlay_btn.setChecked(True)
            self.items.blockSignals(True)
            self.kind_filter_combo.blockSignals(True)
            self.kind_filter_combo.setCurrentIndex(0)
            self.kind_filter_combo.blockSignals(False)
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
                self._set_datasets_collapsed(True)
            self.canvas.set_result(rgb, result, exact_points=True)
            self._selection_changed()
            if self.items.count() > 0:
                self.items.setCurrentRow(0)

            summary = ('、'.join(f'{v:.0f}' for v in levels) if len(levels) <= 8
                       else f'{levels[0]:.0f}–{levels[-1]:.0f}')
            exportable_count = len(self._region_counts)
            self.status.setText(
                f'已分析 {len(self._dataset_paths)} 组（实测灰度 {summary}）：'
                f'检出 {len(result.candidates)} 个候选，其中 {exportable_count} 项可导出规则（共 {len(result.asset.x)} 像素）。'
            )
        finally:
            job.deleteLater()
            self.busy_changed.emit(False)
            self._update_controls()
            self.state_changed.emit()

    def _on_canvas_zoom_changed(self, zoom: float) -> None:
        self.zoom_label.setText(f'{round(zoom * 100)}%')

    def _set_canvas_view_mode(self, mode: str) -> None:
        if self.result is None or self.reference_rgb is None:
            return
        if mode == 'corrected':
            asset = self.selected_asset()
            if asset is None or not len(asset.x):
                self.view_overlay_btn.setChecked(True)
                self.canvas.set_view_mode('overlay')
                return
            key = tuple(self.centers())
            if self._corrected_cache is None or self._corrected_cache[0] != key:
                corrected = ff.apply_asset(self.reference_rgb, asset, domain=asset.domain)
                self._corrected_cache = (key, np.ascontiguousarray(corrected))
            self.canvas.set_view_mode('corrected', self._corrected_cache[1])
        else:
            self.canvas.set_view_mode(mode)

    def _apply_kind_filter(self) -> None:
        if self.result is None:
            return
        target_kind = self.kind_filter_combo.currentData()
        for i, c in enumerate(self.result.candidates):
            self.items.item(i).setHidden(target_kind is not None and c.kind != target_kind)

    def _on_canvas_candidate_clicked(self, index: int) -> None:
        if self.result is None or not (0 <= index < self.items.count()):
            return
        item = self.items.item(index)
        if item.isHidden():
            self.kind_filter_combo.setCurrentIndex(0)
        self.items.setCurrentRow(index)

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        row = self.items.row(item)
        if 0 <= row < self.items.count():
            self.canvas.focus_candidate(row, min_scale=6.0)

    def _on_row_changed(self, row: int) -> None:
        if self.result and 0 <= row < len(self.result.candidates):
            if self.auto_focus_check.isChecked():
                self.canvas.focus_candidate(row, min_scale=4.0)
            else:
                self.canvas.highlight(row)
            c = self.result.candidates[row]
            levels = ' · '.join(f'{f:.1f}/{b:.1f}' for f, b in zip(c.centers, c.backgrounds))
            self.detail_label.setText(f'({c.x}, {c.y}) {KINDS[c.kind]} · 置信度 {c.confidence:.2f} · 中心/背景：{levels} · {c.reason}')
        else:
            self.detail_label.setText('选中候选后可在此查看中心/背景灰度及检出依据（双击列表项放大查看）。')

    def _select_recommended(self) -> None:
        if self.result is None:
            return
        self.items.blockSignals(True)
        for i, c in enumerate(self.result.candidates):
            item = self.items.item(i)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(Qt.CheckState.Checked if c.kind != 'review' else Qt.CheckState.Unchecked)
        self.items.blockSignals(False)
        self._selection_changed()

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.items.blockSignals(True)
        for i in range(self.items.count()):
            item = self.items.item(i)
            if item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                item.setCheckState(state)
        self.items.blockSignals(False)
        self._selection_changed()

    def _checked_indices(self) -> set[int]:
        return {
            i
            for i in range(self.items.count())
            if (self.items.item(i).flags() & Qt.ItemFlag.ItemIsUserCheckable)
            and self.items.item(i).checkState() == Qt.CheckState.Checked
        }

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
        self._corrected_cache = None
        if self.result is None:
            self.selected_count_label.setText('未分析')
        else:
            checked = self._checked_indices()
            self.canvas.set_checked_indices(checked)
            checkable = sum(
                1 for i in range(self.items.count())
                if self.items.item(i).flags() & Qt.ItemFlag.ItemIsUserCheckable
            )
            chosen = self.centers()
            pixel_total = sum(self._region_counts.get(pt, 0) for pt in chosen)
            self.selected_count_label.setText(f'已选 {len(chosen)} / {checkable} 项 · {pixel_total} 像素')
            if self.view_corrected_btn.isChecked():
                self._set_canvas_view_mode('corrected')
        self._update_controls()
        self.state_changed.emit()

    def _update_controls(self) -> None:
        busy = self.job is not None
        has_datasets = bool(self._dataset_paths)
        has_selection = bool(self.dataset_table.selectedIndexes())
        asset = self.selected_asset() if not busy else None
        has_asset = asset is not None and len(asset.x) > 0

        self.analysis_progress.setVisible(busy)
        self.toggle_dataset_btn.setEnabled(not busy)
        self.add_button.setEnabled(not busy)
        self.remove_button.setEnabled(not busy and has_selection)
        self.clear_button.setEnabled(not busy and has_datasets)
        self.sample_spin.setEnabled(not busy)
        self.dataset_table.setEnabled(not busy)

        self.run_button.setEnabled(busy or has_datasets)
        self.run_button.setText('取消分析' if busy else '开始分析')
        set_button_role(self.run_button, 'danger' if busy else 'primary')

        has_canvas = self.result is not None and not busy
        self.view_overlay_btn.setEnabled(has_canvas)
        self.view_original_btn.setEnabled(has_canvas)
        self.view_corrected_btn.setEnabled(has_canvas and has_asset)
        self.zoom_out_btn.setEnabled(has_canvas)
        self.zoom_in_btn.setEnabled(has_canvas)
        self.fit_button.setEnabled(has_canvas)
        self.actual_button.setEnabled(has_canvas)
        self.auto_focus_check.setEnabled(has_canvas)
        self.kind_filter_combo.setEnabled(has_canvas)

        checkable_exists = any(
            bool(self.items.item(i).flags() & Qt.ItemFlag.ItemIsUserCheckable)
            for i in range(self.items.count())
        )
        self.select_recommended_btn.setEnabled(not busy and checkable_exists)
        self.select_all_button.setEnabled(not busy and checkable_exists)
        self.unselect_all_button.setEnabled(not busy and checkable_exists)
        self.preview_button.setEnabled(has_asset)
        self.save_button.setEnabled(has_asset)
        self.forward_button.setEnabled(has_asset)

    def status_badge_text(self) -> tuple[str, bool]:
        """Return (short_badge, is_done) for the stepper bar."""
        if self.job is not None:
            return '分析中…', False
        if self.result is not None:
            chosen = self.centers()
            if chosen:
                pixel_total = sum(self._region_counts.get(pt, 0) for pt in chosen)
                return f'已选 {len(chosen)} 项 · {pixel_total} px', True
            return '已分析 · 未勾选', False
        if self._dataset_paths:
            return f'{len(self._dataset_paths)} 组待分析', False
        return '未开始', False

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
        try:
            self.output_root.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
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
            self.status.setText(f'已保存 {len(asset.x)} 个校正像素到 {path}。可直接点击「下一步：转换与上传 →」。')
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
