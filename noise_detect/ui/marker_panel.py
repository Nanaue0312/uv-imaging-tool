from __future__ import annotations

import json
import re
import time
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np
from PySide6.QtCore import Qt, Signal, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QGroupBox, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QSizePolicy, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from noise_detect.defects.cal import parse_cal, save_cal
from noise_detect.defects.frame_capture import FrameCapture, read_frame
from noise_detect.defects import flatfield as ff, scan_files
from noise_detect.defects.marking import MarkerProject, ScanRecord
from noise_detect.defects.storage import atomic_write
from noise_detect.ui.flatfield_scan_dialog import NATIVE_TEXT, ScanDialog
from noise_detect.ui.flatfield_replay_dialog import ReplayDialog, validate_replay_asset
from noise_detect.ui.marker_canvas import MarkerCanvas
from noise_detect.ui.theme import (
    apply_theme,
    configure_group_box,
    set_button_role,
    set_label_role,
    style_video_placeholder,
)


def prepare_table_export(path: Path, suffix: str) -> Path | None:
    """Reject accidental image/blob replacement and preserve a previous external table."""
    if (path.suffix.lower() != suffix or path.is_symlink()
            or re.fullmatch(r'flatfield-[0-9a-f]{64}\.npz', path.name)):
        raise ValueError(f'请选择独立的 {suffix} 输出文件，不要覆盖输入图像或工程资源。')
    if path.exists():
        backup = path.with_name(f'{path.name}.{uuid4().hex[:12]}.bak')
        atomic_write(backup, path.read_bytes())
        return backup
    return None


class MarkerPanel(QWidget):
    frozen = Signal()
    recapture_requested = Signal()
    capture_changed = Signal(object)
    reload_preview_feedback = Signal(str)

    output_requested = Signal()
    LEVELS = {'low': '低', 'mid': '中', 'high': '高'}

    def __init__(self, parent=None, *, output_root: Path = Path('output')):
        super().__init__(parent)
        self.project: MarkerProject | None = None
        self._exported_marks = {}
        self.output_root = Path(output_root)
        self.device_name = '相机'
        self.task_directory: Path | None = None
        self._task_origin = None
        self.level_paths: dict[str, Path] = {}
        self._capture_level: str | None = None
        self.current_asset: ff.FlatfieldAsset | None = None
        self.current_asset_path: Path | None = None
        self._current_bytes: bytes | None = None
        self._fitted_dirs = ()
        self._verification_confirmed = False
        self._verify_after: float | None = None
        self.verification_path: Path | None = None
        self.verification_frames: tuple[np.ndarray, np.ndarray] | None = None
        self.source_kind = 'usb'
        self.source_identity: str | None = None
        self._preview: np.ndarray | None = None
        self._previewing = True
        self.frame_capture: FrameCapture | None = None
        self._frame_paths: list[Path] = []
        self._selected_frame = -1
        self.capture_timer = QTimer(self)
        self.capture_timer.setInterval(100)
        self.capture_timer.timeout.connect(self._capture_progress)
        if self.styleSheet() == "":
            apply_theme(self)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 8, 0, 0)
        root.setSpacing(8)

        source_group = QGroupBox("画面采集与校正")
        source_card_layout = QVBoxLayout(source_group)

        capture_row = QHBoxLayout()
        capture_row.setSpacing(6)
        capture_tag = QLabel("画面采集：")
        set_label_role(capture_tag, "statusNeutral")
        self.freeze_button = QPushButton('抓取单帧（手工标记）')
        self.freeze_button.setToolTip(
            '抓取当前 1920×1080 实时帧作为参考画面并自动释放视频源，随后可开展人工缺陷标记（非 1920×1080 分辨率仅支持预览）'
        )
        self.freeze_button.setEnabled(False)
        self.recapture_button = QPushButton('重新采集')
        self.recapture_button.setToolTip('重新打开顶部选定的视频源以获取新的实时画面')
        self.duration_spin = QSpinBox()
        self.duration_spin.setRange(1, 600)
        self.duration_spin.setValue(10)
        self.duration_spin.setSuffix(' 秒')
        self.duration_spin.setMinimumWidth(84)
        self.duration_spin.setToolTip('连续抓帧持续时间（1–600 秒）；将按帧到达顺序无损保存为 BMP 图像')
        self.capture_button = QPushButton('连续抓帧')
        self.capture_button.setToolTip(
            '在指定时长内无抽帧保存所有到达的 1920×1080 原始帧，生成无损 BMP 帧集'
        )
        self.capture_button.setEnabled(False)
        self.stop_capture_button = QPushButton('停止抓帧')
        set_button_role(self.stop_capture_button, "danger")
        self.stop_capture_button.setToolTip('提前结束连续抓帧并等待队列中的图像写入完成')
        self.stop_capture_button.setEnabled(False)
        self.open_capture_button = QPushButton('打开帧集')
        self.open_capture_button.setToolTip(
            '加载已采集的帧集目录（含 capture.json），切换参考图像时共用同一套缺陷标记'
        )
        for widget in (
            capture_tag,
            self.freeze_button,
            self.recapture_button,
            self.capture_button,
            self.open_capture_button,
        ):
            capture_row.addWidget(widget)
        capture_row.addStretch(1)

        project_row = QHBoxLayout()
        project_row.setSpacing(6)
        project_tag = QLabel("硬点校正表：")
        set_label_role(project_tag, "statusNeutral")
        self.import_button = QPushButton('导入 .cal')
        self.import_button.setToolTip(
            '导入 1920×1080 缺陷校正表（BAD_PIXELS_V1），支持替换或合并当前缺陷标记'
        )
        self.export_button = QPushButton('导出 .cal')
        self.export_button.setToolTip(
            '导出非空硬点中心至 BAD_PIXELS_V1 文件。不上传，区域掩膜不进入此表。'
        )
        self.capture_status = QLabel('连续抓帧仅支持 1920×1080 无损 BMP 帧集；30 FPS 约占 178 MiB/s，请预留充足磁盘空间。')
        set_label_role(self.capture_status, "muted")
        self.capture_status.setWordWrap(True)
        for widget in (
            project_tag,
            self.import_button,
            self.export_button,
        ):
            project_row.addWidget(widget)
        self.deploy_button = QPushButton('通过 ADB 部署校正表…')
        project_row.addWidget(self.deploy_button)
        self.deploy_button.clicked.connect(self.deploy_interactive)
        project_row.addStretch(1)

        task_row = QHBoxLayout()
        self.output_button = QPushButton('选择输出目录…')
        self.output_button.clicked.connect(self.output_requested)
        self.new_task_button = QPushButton('新建扫描任务')
        self.new_task_button.clicked.connect(self.start_new_task)
        self.open_task_button = QPushButton('打开任务目录')
        self.open_task_button.clicked.connect(self.open_task_directory)
        self.task_label = QLabel()
        self.task_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.task_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        for button in (self.output_button, self.new_task_button, self.open_task_button):
            task_row.addWidget(button)
        task_row.addWidget(self.task_label, 1)
        source_card_layout.addLayout(task_row)

        levels_row = QHBoxLayout()
        levels_row.addWidget(QLabel('均匀屏采集：'))
        self.level_buttons = {}
        self.level_labels = {}
        for level, text in self.LEVELS.items():
            button = QPushButton(f'采集{text}亮度')
            button.clicked.connect(lambda checked=False, key=level: self.start_level_capture(key))
            label = QLabel('未采集')
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self.level_buttons[level] = button
            self.level_labels[level] = label
            levels_row.addWidget(button)
            levels_row.addWidget(label, 1)
        levels_row.addWidget(QLabel('时长：'))
        levels_row.addWidget(self.duration_spin)
        levels_row.addWidget(self.stop_capture_button)
        source_card_layout.addLayout(levels_row)
        scan_row = QHBoxLayout()
        scan_row.addWidget(QLabel('平场标定：'))
        self.scan_button = QPushButton('扫描低 / 中 / 高帧集…')
        self.asset_button = QPushButton('选择外部 NPZ…')
        self.verify_button = QPushButton('抓取独立验证帧')
        set_button_role(self.scan_button, 'primary')
        set_button_role(self.verify_button, 'primary')
        self.replay_button = QPushButton('离线预览 / 批处理…')
        for button, slot in ((self.scan_button, self.scan_interactive), (self.asset_button, self.choose_external_asset),
                             (self.verify_button, self.request_verification), (self.replay_button, self.replay_interactive)):
            button.clicked.connect(slot)
            scan_row.addWidget(button)
        scan_row.addStretch(1)
        source_card_layout.addLayout(scan_row)
        self.verification_tools = QWidget()
        self.verification_tools.hide()
        compare_row = QHBoxLayout(self.verification_tools)
        compare_row.setContentsMargins(0, 0, 0, 0)
        self.verification_toggle = QCheckBox('显示校正图（取消勾选查看原图）')
        self.verification_toggle.toggled.connect(self.render_verification)
        self.save_corrected_button = QPushButton('另存校正结果')
        self.save_corrected_button.clicked.connect(self.save_corrected_result)
        self.continue_button = QPushButton('继续实时预览')
        self.continue_button.clicked.connect(self.continue_preview)
        for widget in (self.verification_toggle, self.save_corrected_button, self.continue_button):
            compare_row.addWidget(widget)
        compare_row.addStretch(1)
        source_card_layout.addWidget(self.verification_tools)
        source_card_layout.addWidget(self.capture_status)
        configure_group_box(source_group)
        root.addWidget(source_group)

        self.manual_toggle = QCheckBox('人工标记、离线帧集与校正表部署')
        root.addWidget(self.manual_toggle)
        tools_group = QGroupBox('人工标记工具')
        self.manual_toggle.toggled.connect(tools_group.setVisible)
        tools_group.hide()
        tools_card_layout = QVBoxLayout(tools_group)
        tools_card_layout.addLayout(capture_row)
        tools_card_layout.addLayout(project_row)

        gallery = QHBoxLayout()
        gallery.setSpacing(6)
        self.frame_combo = QComboBox()
        self.frame_combo.setMinimumContentsLength(20)
        self.frame_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.frame_combo.setToolTip('切换帧集中的参考图像；所有图像共用同一套缺陷标记及撤销历史')
        self.previous_frame_button = QPushButton('上一张')
        self.previous_frame_button.setMinimumWidth(72)
        self.previous_frame_button.setToolTip('切换至帧集中的上一张参考图像')
        self.next_frame_button = QPushButton('下一张')
        self.next_frame_button.setMinimumWidth(72)
        self.next_frame_button.setToolTip('切换至帧集中的下一张参考图像')
        gallery_label = QLabel('参考图像（共用标记）：')
        set_label_role(gallery_label, "statusNeutral")
        gallery.addWidget(gallery_label)
        gallery.addWidget(self.frame_combo, 1)
        gallery.addWidget(self.previous_frame_button)
        gallery.addWidget(self.next_frame_button)
        tools_card_layout.addLayout(gallery)

        tools = QHBoxLayout()
        tools.setSpacing(6)
        self.type_combo = QComboBox()
        self.type_combo.addItem('亮点 (1)', 1)
        self.type_combo.addItem('暗点 (0)', 0)
        self.type_combo.setMinimumWidth(92)
        self.type_combo.setToolTip(
            '选择缺陷标记类型：亮点 (1) 在画布中以红色标识，暗点 (0) 以青色标识'
        )
        self.mode_combo = QComboBox()
        for label, mode in [('点选', 'point'), ('涂抹', 'brush'), ('画线', 'line'), ('精确删除', 'delete'), ('平移视图', 'pan')]:
            self.mode_combo.addItem(label, mode)
        self.mode_combo.setMinimumWidth(96)
        self.mode_combo.setToolTip(
            '选择画布交互模式：点选单像素 / 涂抹区域 / 两点画线 / 精确删除单点 / 平移视图（任意模式下均支持中键拖拽平移、滚轮缩放及 Shift+左键精确删除）'
        )
        self.brush_spin = QSpinBox()
        self.brush_spin.setRange(0, 30)
        self.brush_spin.setValue(3)
        self.brush_spin.setPrefix('半径 ')
        self.brush_spin.setSuffix(' px')
        self.brush_spin.setMinimumWidth(104)
        self.brush_spin.setToolTip('涂抹模式画笔半径（0–30 原图像素，0 表示单像素）；单次拖拽可整体撤销')
        self.undo_button = QPushButton('撤销')
        self.undo_button.setMinimumWidth(64)
        self.undo_button.setToolTip('撤销上一步人工缺陷标记或导入操作')
        self.redo_button = QPushButton('重做')
        self.redo_button.setMinimumWidth(64)
        self.redo_button.setToolTip('恢复已撤销的缺陷标记操作')
        fit_button = QPushButton('适应窗口')
        fit_button.setMinimumWidth(78)
        fit_button.setToolTip('将参考画面完整缩放以适应当前视口')
        actual_button = QPushButton('1:1 原图')
        actual_button.setMinimumWidth(78)
        actual_button.setToolTip('按 100% 原始像素比例显示参考画面')
        self.visible_check = QCheckBox('显示标记')
        self.visible_check.setChecked(True)
        self.visible_check.setToolTip('控制画布中是否叠加显示已标记的亮点与暗点')
        tool_tag = QLabel('标记工具：')
        set_label_role(tool_tag, "statusNeutral")
        for widget in (
            tool_tag,
            self.type_combo,
            self.mode_combo,
            self.brush_spin,
            self.undo_button,
            self.redo_button,
            fit_button,
            actual_button,
            self.visible_check,
        ):
            tools.addWidget(widget)
        tools.addStretch(1)
        tools_card_layout.addLayout(tools)
        configure_group_box(tools_group)
        root.addWidget(tools_group)

        self.stack = QStackedWidget()
        self.preview_label = QLabel(
            '请在顶部选择 USB / RTSP 视频源并点击“打开设备”以预览实时画面；\n'
            '如需“抓取单帧”或“连续抓帧”，须输出 1920×1080 画面（选“设备默认”时将优先请求 1920×1080）。\n'
            '也可点击“打开帧集”离线标记，或选择三组已有帧集进行扫描。'
        )
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumSize(480, 260)
        self.preview_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        style_video_placeholder(self.preview_label)
        self.canvas = MarkerCanvas()
        self.stack.addWidget(self.preview_label)
        self.stack.addWidget(self.canvas)
        root.addWidget(self.stack, 1)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.status_label = QLabel(
            '采集低、中、高三档 → 扫描复核 → 抓取独立验证帧。原图保存在本轮任务的 verify 目录。'
        )
        set_label_role(self.status_label, "statusNeutral")
        self.pixel_label = QLabel('操作：滚轮缩放 · 中键平移 · Shift+左键精确删除')
        set_label_role(self.pixel_label, "metricValue")
        self.status_label.setWordWrap(True)
        footer.addWidget(self.status_label, 1)
        tools_card_layout.addWidget(self.pixel_label)
        root.addLayout(footer)
        self.capture_button.clicked.connect(self.start_capture_interactive)
        self.stop_capture_button.clicked.connect(self.stop_capture)
        self.open_capture_button.clicked.connect(self.open_capture_interactive)
        self.frame_combo.currentIndexChanged.connect(self.select_frame)
        self.previous_frame_button.clicked.connect(lambda: self.frame_combo.setCurrentIndex(max(0, self.frame_combo.currentIndex() - 1)))
        self.next_frame_button.clicked.connect(lambda: self.frame_combo.setCurrentIndex(min(self.frame_combo.count() - 1, self.frame_combo.currentIndex() + 1)))
        self.brush_spin.valueChanged.connect(self._tool_changed)
        self.freeze_button.clicked.connect(self.freeze)
        self.recapture_button.clicked.connect(self.recapture_requested)
        self.import_button.clicked.connect(self.import_interactive)
        self.export_button.clicked.connect(self.export_interactive)
        self.undo_button.clicked.connect(lambda: self.edit_history(False))
        self.redo_button.clicked.connect(lambda: self.edit_history(True))
        fit_button.clicked.connect(self.canvas.fit_image)
        actual_button.clicked.connect(self.canvas.actual_size)
        self.type_combo.currentIndexChanged.connect(self._tool_changed)
        self.mode_combo.currentIndexChanged.connect(self._tool_changed)
        self.visible_check.toggled.connect(self._tool_changed)
        self.canvas.hovered.connect(self.pixel_label.setText)
        self.canvas.changed.connect(self.update_status)
        self.update_status()

    def _clear_verification(self) -> None:
        self._verify_after = None
        self.verification_path = None
        self.verification_frames = None
        self.verification_tools.hide()
        self.stack.setCurrentWidget(self.preview_label if self._previewing else self.canvas)

    def _reset_task(self) -> None:
        self.task_directory = None
        self._task_origin = None
        self.level_paths.clear()
        self.current_asset_path = self.current_asset = self._current_bytes = None
        self._fitted_dirs = ()
        self._verification_confirmed = False
        self._clear_verification()
        if self.project is not None:
            self.project.scan = None
        self.capture_status.setText('尚未生成当前区域校正包。')
        self.update_status()

    def set_output_root(self, root: Path) -> None:
        root = Path(root)
        if root != self.output_root:
            if self.frame_capture is not None:
                raise ValueError('请等待采集写入结束后更改输出目录。')
            self.output_root = root
            self._reset_task()

    def set_source(self, kind: str, identity: str | None, device_name: str, *, mode=None) -> None:
        key = (kind, identity, device_name, mode)
        if key != getattr(self, '_source_key', None):
            if self.frame_capture is not None:
                raise ValueError('请等待采集写入结束后切换来源。')
            # A locally selected NPZ can precede the first selection of its USB
            # camera. Keep that run only, never a previous live acquisition.
            attach_external = (self._preview is None and not self.source_identity and not self.level_paths
                               and self.current_asset is not None and self._task_origin == (kind, identity))
            self._preview = None
            self.source_kind, self.source_identity, self.device_name = kind, identity, device_name
            self._source_key = key
            if attach_external:
                self._verification_confirmed = False
                self._clear_verification()
                self.update_status()
            else:
                self._reset_task()

    def _ensure_task(self, origin, name: str) -> Path:
        if self.task_directory is None or self._task_origin != origin:
            directory = scan_files.new_task(self.output_root, name)
            self._reset_task()
            self.task_directory = directory
            self._task_origin = origin
            self.update_status()
        return self.task_directory

    def start_new_task(self) -> None:
        if not self.confirm_discard():
            return
        try:
            directory = scan_files.new_task(self.output_root, self.device_name)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '无法新建任务', str(error))
            return
        self._reset_task()
        self.task_directory = directory
        self._task_origin = (self.source_kind, self.source_identity)
        self._clear_gallery()
        self.project = None
        self._exported_marks = {}
        self._previewing = True
        self.stack.setCurrentWidget(self.preview_label)
        self.update_status()

    def open_task_directory(self) -> None:
        if self.task_directory and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.task_directory.resolve()))):
            QMessageBox.warning(self, '无法打开任务目录', str(self.task_directory))

    def start_level_capture(self, level: str) -> None:
        if not self.level_buttons[level].isEnabled():
            return
        try:
            task = self._ensure_task((self.source_kind, self.source_identity), self.device_name)
            directory = task / level
            index = 1
            while directory.exists():
                index += 1
                directory = task / f'{level}-{index:03d}'
            self.start_capture(directory, level=level)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '无法开始采集', str(error))

    def _clear_gallery(self) -> None:
        self.frame_combo.blockSignals(True)
        self.frame_combo.clear()
        self.frame_combo.blockSignals(False)
        self._frame_paths = []
        self._selected_frame = -1

    def start_capture_interactive(self) -> None:
        if not self.capture_button.isEnabled() or not self.confirm_discard():
            return
        selected = QFileDialog.getExistingDirectory(self, '选择帧集保存目录（将自动新建子目录）')
        if not selected:
            return
        try:
            self.start_capture(Path(selected) / f'capture-{uuid4().hex[:12]}')
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '无法开始采集', str(error))

    def start_capture(self, directory: Path, *, level: str | None = None) -> None:
        if self.frame_capture is not None or not self._live_ready():
            return
        capture = FrameCapture(directory, self.duration_spin.value(),
                               source_kind=self.source_kind, source_identity=self.source_identity)
        self._capture_level = level
        if level is None:
            self._clear_gallery()
        self.frame_capture = capture
        self.freeze_button.setEnabled(False)
        self.capture_button.setEnabled(False)
        self.stop_capture_button.setEnabled(True)
        self.duration_spin.setEnabled(False)
        self.open_capture_button.setEnabled(False)
        capture.finished.connect(self._capture_finished)
        self.capture_changed.emit(capture)
        capture.start()
        self.capture_timer.start()
        self.update_status()

    def stop_capture(self) -> None:
        if self.frame_capture is not None:
            self.frame_capture.finish()
            self.stop_capture_button.setEnabled(False)
            self.capture_status.setText('正在完成队列中图像的写入，请稍候……')

    @staticmethod
    def _capture_metrics(capture: FrameCapture) -> str:
        stats = capture.stats()
        return (f'已接收 {stats["accepted_frames"]} / 已保存 {stats["saved_frames"]} 张'
                f' · 排队 {stats["pending_frames"]}/{stats["queue_capacity"]}'
                f' · {stats["capture_fps"]:.1f} FPS'
                f' · 平均编码 {stats["mean_encode_ms"]:.1f} ms'
                f' / 写入 {stats["mean_write_ms"]:.1f} ms（系统缓存）')

    def _capture_progress(self) -> None:
        capture = self.frame_capture
        if capture is not None:
            elapsed = min(capture.duration, time.monotonic() - capture.started_at)
            self.capture_status.setText(
                f'采集 {elapsed:.1f}/{capture.duration:g} 秒 · {self._capture_metrics(capture)}\n{capture.directory}'
            )

    def _capture_finished(self) -> None:
        capture = self.frame_capture
        if capture is None:
            return
        self.capture_timer.stop()
        self.frame_capture = None
        self.capture_changed.emit(None)
        self.stop_capture_button.setEnabled(False)
        self.duration_spin.setEnabled(True)
        self.open_capture_button.setEnabled(True)
        level, self._capture_level = self._capture_level, None
        if level is not None:
            if capture.frames and not capture.error:
                self.level_paths[level] = capture.directory
        elif capture.frames:
            try:
                self.open_capture(capture.directory)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, '打开帧集失败', str(error))
        else:
            valid = (self._preview is not None and self._preview.dtype == np.uint8
                     and self._preview.shape == (1080, 1920, 3))
            self.capture_button.setEnabled(valid)
            self.freeze_button.setEnabled(valid)
        self.capture_status.setText(
            f'{capture.error or "采集完成"} · {self._capture_metrics(capture)}\n{capture.directory}'
        )
        self.update_status()
        capture.deleteLater()

    def open_capture_interactive(self) -> None:
        if not self.confirm_discard():
            return
        selected = QFileDialog.getExistingDirectory(self, '选择包含 capture.json 的帧集目录')
        if not selected:
            return
        try:
            self.open_capture(Path(selected))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '打开帧集失败', str(error))

    def open_capture(self, directory: Path) -> None:
        try:
            payload = json.loads((directory / 'capture.json').read_text(encoding='utf-8'))
            if payload['version'] != 1 or not isinstance(payload['frames'], list) or not payload['frames']:
                raise ValueError('帧集为空或版本不支持。')
            paths = []
            for entry in payload['frames']:
                name = entry['file']
                if not isinstance(name, str) or not re.fullmatch(r'frame-[0-9]{6,}\.bmp', name):
                    raise ValueError('帧集文件名无效。')
                path = directory / name
                if path.is_symlink():
                    raise ValueError('帧集图片不能是符号链接。')
                paths.append(path)
            project = MarkerProject(read_frame(paths[0]), source_kind=payload['source_kind'],
                                    source_identity=payload.get('source_identity'))
        except (KeyError, TypeError) as error:
            raise ValueError('帧集清单格式无效。') from error
        self._clear_gallery()
        self._frame_paths = paths
        self._reset_task()
        self.project = project
        self._exported_marks = {}
        self.frame_combo.blockSignals(True)
        for index, entry in enumerate(payload['frames']):
            self.frame_combo.addItem(f'{index + 1}/{len(paths)} · {entry["file"]}')
        self.frame_combo.setCurrentIndex(0)
        self.frame_combo.blockSignals(False)
        self._selected_frame = 0
        self._show_project()
        self.capture_status.setText(f'{payload.get("error") or "帧集"} · {len(paths)} 张 · {directory}')
        self.frozen.emit()

    def select_frame(self, index: int) -> None:
        if not 0 <= index < len(self._frame_paths) or index == self._selected_frame or self.project is None:
            return
        try:
            replacement = MarkerProject(read_frame(self._frame_paths[index]),
                                        source_kind=self.project.source_kind,
                                        source_identity=self.project.source_identity)
        except (OSError, ValueError) as error:
            self.frame_combo.blockSignals(True)
            self.frame_combo.setCurrentIndex(self._selected_frame)
            self.frame_combo.blockSignals(False)
            QMessageBox.warning(self, '图像加载失败', str(error))
            return
        # Keep the exact document (including undo/redo) when changing the reference image.
        replacement.document = self.project.document
        replacement.scan = self.project.scan
        replacement.native_confirmed = self.project.native_confirmed
        self.project = replacement
        self._selected_frame = index
        transform = self.canvas.transform()
        center = self.canvas.mapToScene(self.canvas.viewport().rect().center())
        self.canvas.set_project(self.project)
        self.canvas.setTransform(transform)
        self.canvas.centerOn(center)
        self.update_status()

    def _tool_changed(self):
        self.canvas.mark_type = self.type_combo.currentData()
        self.canvas.mode = self.mode_combo.currentData()
        self.canvas.brush_radius = self.brush_spin.value()
        self.canvas.marks_visible = self.visible_check.isChecked()
        self.canvas.viewport().update()

    def begin_preview(self) -> bool:
        if not self.confirm_discard():
            return False
        self._clear_gallery()
        self.project = None
        self._exported_marks = {}
        self._previewing = True
        self._preview = None
        self._clear_verification()
        self.stack.setCurrentWidget(self.preview_label)
        self.update_status()
        return True

    def _live_ready(self) -> bool:
        return (self._preview is not None and self._preview.dtype == np.uint8
                and self._preview.shape == (1080, 1920, 3))

    def _render_rgb(self, frame: np.ndarray) -> None:
        height, width = frame.shape[:2]
        image = QImage(frame.data, width, height, frame.strides[0], QImage.Format.Format_RGB888)
        self.preview_label.setPixmap(QPixmap.fromImage(image).scaled(
            self.preview_label.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        ))

    def set_preview(self, frame: np.ndarray, *, captured_at: float | None = None) -> None:
        was_ready = self._live_ready()
        self._preview = frame
        valid = self._live_ready()
        if valid != was_ready:
            self._verification_confirmed = False
            if not valid and self.verification_frames is not None:
                self._clear_verification()
                self.capture_status.setText('实时画面几何已改变，验证对照已结束。')
            self.update_status()
        if self._verify_after is not None and (captured_at if captured_at is not None else time.monotonic()) > self._verify_after:
            self._complete_verification(frame)
        if self.verification_frames is not None or not self._previewing:
            return
        height, width = frame.shape[:2]
        self._render_rgb(frame)
        self.status_label.setText(
            f'当前预览：{width} × {height}'
            + ('（符合 1920 × 1080，可执行抓帧与缺陷标记）'
               if valid
               else '（仅支持预览；抓取单帧与连续抓帧须为实际 1920 × 1080 画面）')
        )
        set_label_role(self.status_label, "statusSuccess" if valid else "statusWarning")

    def clear_preview(self) -> None:
        self._preview = None
        self._verification_confirmed = False
        if self._verify_after is not None or self.verification_frames is not None:
            self.capture_status.setText('设备已断开，实时验证已结束。')
        self.freeze_button.setEnabled(False)
        self.capture_button.setEnabled(False)
        if self.frame_capture is not None:
            self.frame_capture.finish(error='视频源已关闭，连续抓帧已提前终止。')
        self._clear_verification()
        if self._previewing:
            self.preview_label.setText('视频源已关闭，请重新打开设备。')
        self.update_status()

    def freeze(self) -> None:
        if self._preview is None or not self.freeze_button.isEnabled() or not self.confirm_discard():
            return
        self.project = MarkerProject(self._preview, source_kind=self.source_kind,
                                     source_identity=self.source_identity)
        self._exported_marks = {}
        self._show_project()
        self.frozen.emit()

    def _show_project(self) -> None:
        self._previewing = False
        self._preview = None
        self.freeze_button.setEnabled(False)
        self.capture_button.setEnabled(False)
        self.canvas.set_project(self.project)
        self.stack.setCurrentWidget(self.canvas)
        self.canvas.fit_image()
        self.update_status()

    def update_status(self) -> None:
        idle = self.frame_capture is None and self._verify_after is None and self.verification_frames is None
        available = self.project is not None and idle
        live = self._live_ready() and idle
        self.freeze_button.setEnabled(live)
        self.capture_button.setEnabled(live)
        self.open_capture_button.setEnabled(idle)
        for level, button in self.level_buttons.items():
            button.setEnabled(live)
            path = self.level_paths.get(level)
            self.level_labels[level].setText(path.name if path else '未采集')
            self.level_labels[level].setToolTip(str(path) if path else '尚无完整帧集')
        location = (f'任务：{self.task_directory}' if self.task_directory else f'输出根目录：{self.output_root}')
        self.task_label.setText(location)
        self.task_label.setToolTip(location)
        self.open_task_button.setEnabled(self.task_directory is not None)
        for button in (self.output_button, self.new_task_button, self.scan_button, self.replay_button, self.asset_button):
            button.setEnabled(idle)
        self.verify_button.setEnabled(self._live_ready() and self.current_asset is not None
                                      and self.frame_capture is None and self._verify_after is None)
        self.verify_button.setText('抓取下一张验证帧' if self.verification_frames is not None else '抓取独立验证帧')
        self.verify_button.setToolTip(str(self.current_asset_path or '先生成或选择 PC 区域校正包'))
        native_source = bool(available and self.project.source_kind == 'usb' and self.project.source_identity)
        self.deploy_button.setEnabled(idle and (native_source or self.project is None))
        self.export_button.setEnabled(bool(available and self.project.document.marks))
        for widget in (self.import_button, self.undo_button, self.redo_button):
            widget.setEnabled(available and not self._previewing)
        self.verification_tools.setVisible(self.verification_frames is not None)
        if available and not self._previewing:
            marks = self.project.document.marks
            bright = sum(kind == 1 for kind in marks.values())
            self.status_label.setText(
                f'1920 × 1080 · 已标记 {len(marks)} 处（亮点 {bright} / 暗点 {len(marks) - bright}）'
                + (' · 硬点未导出' if self.has_unexported_marks() else '')
            )
            set_label_role(self.status_label, 'statusWarning' if self.has_unexported_marks() else 'statusSuccess')

    def edit_history(self, redo: bool) -> None:
        if self.project is not None:
            (self.project.document.redo if redo else self.project.document.undo)()
            self.canvas.refresh_marks()

    def has_unexported_marks(self) -> bool:
        return bool(self.project and self.project.document.marks != self._exported_marks)

    def confirm_discard(self) -> bool:
        if self.frame_capture is not None:
            QMessageBox.information(self, '采集进行中', '请先停止连续抓帧，并等待图像写入完成。')
            return False
        if not self.has_unexported_marks():
            return True
        answer = QMessageBox.question(
            self, '硬点未导出', '当前硬点与最近导出的 .cal 不同。仍要继续吗？取消后可先导出 .cal。',
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return answer == QMessageBox.StandardButton.Discard

    def import_interactive(self):
        if self.project is None:
            return
        selected, _ = QFileDialog.getOpenFileName(self, '导入缺陷校正表（1920×1080）', '', '缺陷校正表 (*.cal)')
        if not selected:
            return
        try:
            parsed = parse_cal(Path(selected).read_text(encoding='utf-8'))
            if parsed.duplicates and QMessageBox.question(
                self, '重复坐标', f'检测到 {parsed.duplicates} 条完全重复的坐标记录，是否去重后继续导入？'
            ) != QMessageBox.StandardButton.Yes:
                return
            box = QMessageBox(self)
            box.setWindowTitle('导入方式')
            box.setText('请选择导入方式：替换当前全部缺陷标记，或与当前标记合并（若同一坐标存在类型冲突，将拒绝本次合并）。')
            replace = box.addButton('替换全部', QMessageBox.ButtonRole.AcceptRole)
            merge = box.addButton('合并导入', QMessageBox.ButtonRole.ActionRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            if box.clickedButton() not in (replace, merge):
                return
            self.project.document.import_marks(parsed.marks, merge=box.clickedButton() == merge)
            self.canvas.refresh_marks()
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '导入失败', str(error))

    def scan_interactive(self):
        if not self.scan_button.isEnabled():
            return
        current = self.project
        previous = current.scan if current else None
        dialog = ScanDialog(self, current)
        if all(key in self.level_paths for key in self.LEVELS):
            for field, key in zip(dialog.paths, self.LEVELS):
                field.setText(str(self.level_paths[key]))
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            reviewed = dialog.project
            if reviewed is None or reviewed.scan is None:
                return
            record: ScanRecord = reviewed.scan
            origin = reviewed.source_kind, reviewed.source_identity
            if self._preview is not None and origin != (self.source_kind, self.source_identity):
                raise ValueError('帧集与当前视频源设备不匹配，未采用本次结果。')
            if current is None:
                self._clear_gallery()
                self._exported_marks = {}
            self.project = reviewed
            # Hard-only merges deliberately retain the old bytes object. Such a
            # merge is not a new soft fit, even when it used the same directories.
            if record.asset is not None and (previous is None or record.asset is not previous.asset):
                try:
                    name = self.device_name if self._preview is not None else reviewed.source_identity or '离线帧集'
                    self._publish_run(record.asset, record.asset_directories or record.directories, origin, name)
                    reviewed.scan = replace(record, soft_export=str(self.current_asset_path))
                except (OSError, ValueError):
                    reviewed.scan = previous
                    raise
                self.capture_status.setText(f'新区域包已保存：{self.current_asset_path}')
            else:
                if self._task_origin is not None and self._task_origin != origin:
                    self._reset_task()
                    reviewed.scan = record
                self.capture_status.setText('本次仅保留硬点，未生成新的区域校正包。')
            self._show_review()
        except (OSError, ValueError) as error:
            if self.project is not None:
                self._show_review()
            QMessageBox.warning(self, '扫描结果未发布', str(error))
        finally:
            dialog.deleteLater()

    def _show_review(self):
        # Keep receiving original frames for the next independent verification;
        # the editable reference itself stays frozen and the camera stays open.
        self._previewing = False
        self.canvas.set_project(self.project)
        self.stack.setCurrentWidget(self.canvas)
        self.canvas.fit_image()
        self.update_status()

    def _publish_run(self, data, fitted_dirs, origin, name):
        task = self.task_directory if self._task_origin == origin else None
        if task is None:
            task = scan_files.new_task(self.output_root, name)
        path, asset = scan_files.new_run(task, data)
        validate_replay_asset(asset)
        if (asset.source_kind, asset.source_identity) != origin:
            raise ValueError('区域校正包来源与当前任务不匹配。')
        if task != self.task_directory:
            self._reset_task()
            self.task_directory, self._task_origin = task, origin
        self._verification_confirmed = False
        self._clear_verification()
        self.current_asset_path, self.current_asset = path, asset
        self._current_bytes = data
        self._fitted_dirs = tuple(fitted_dirs)
        self.update_status()

    def load_external_asset(self, path: Path):
        path = Path(path)
        asset = ff.load_asset(path)
        validate_replay_asset(asset)
        origin = asset.source_kind, asset.source_identity
        if self._preview is not None and origin != (self.source_kind, self.source_identity):
            raise ValueError('区域校正包与实时设备不匹配。')
        if self.project and origin != (self.project.source_kind, self.project.source_identity):
            raise ValueError('区域校正包与当前标记来源不匹配。')
        name = self.device_name if self._preview is not None else asset.source_identity
        self._publish_run(path.read_bytes(), (), origin, name)
        self.capture_status.setText(f'已选择外部包：{path} · 本次验证使用 {self.current_asset_path}')

    def choose_external_asset(self):
        name, _ = QFileDialog.getOpenFileName(self, '选择 PC 区域校正包', '', '区域校正包 (*.npz)')
        if name:
            try:
                self.load_external_asset(Path(name))
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, '无法使用区域包', str(error))

    def _check_verification(self):
        asset = self.current_asset
        if asset is None or self.current_asset_path is None:
            raise ValueError('请先生成或选择 PC 区域校正包。')
        if (not self._live_ready() or self.source_kind != 'usb' or not self.source_identity
                or (self.source_kind, self.source_identity) != (asset.source_kind, asset.source_identity)):
            raise ValueError('验证需要同一可识别 USB 设备的原生 1920×1080 RGB 实时画面。')

    def request_verification(self):
        if self.frame_capture is not None or self._verify_after is not None:
            return
        try:
            self._check_verification()
            if not self._verification_confirmed and QMessageBox.question(self, '确认独立验证帧', f'当前 USB 设备：{self.source_identity}\n{NATIVE_TEXT}\n'
                                    '已移除拟合用画面，并确认当前 RGB 解码条件相同？',
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            self._check_verification()  # The source may have closed during the confirmation.
            self._verification_confirmed = True
            self._clear_verification()
            self._verify_after = time.monotonic()
            self.capture_status.setText('等待请求之后到达的下一张原始帧……')
            self.update_status()
        except ValueError as error:
            QMessageBox.warning(self, '无法验证', str(error))

    def _complete_verification(self, frame):
        self._verify_after = None
        self.verification_path = None
        try:
            self._check_verification()
            original = frame.copy()
            path = scan_files.save_verification(self.current_asset_path.parent, original)
            self.verification_path = path
            corrected = ff.apply_asset(original, self.current_asset, source_identity=self.source_identity)
            self.verification_frames = original, corrected
            self.stack.setCurrentWidget(self.preview_label)
            self.verification_toggle.setChecked(False)
            self.render_verification()
            self.capture_status.setText(f'独立原图已保存：{path} · 设备仍连接。')
        except (OSError, ValueError, RuntimeError, cv2.error) as error:
            note = f'原图已保留：{self.verification_path}。' if self.verification_path else '未保存原图。'
            self.capture_status.setText(f'独立帧验证失败：{error} · {note}可重新抓取。')
            QMessageBox.warning(self, '独立帧验证失败', f'{error}\n{note}')
        self.update_status()

    def render_verification(self):
        if self.verification_frames is not None:
            self._render_rgb(self.verification_frames[int(self.verification_toggle.isChecked())])

    def save_corrected_result(self):
        if self.verification_frames is not None and self.verification_path is not None:
            try:
                path = scan_files.save_corrected(self.verification_path, self.verification_frames[1])
                self.capture_status.setText(f'校正副本已保存：{path} · 原图未修改。')
                return path
            except (ValueError, OSError, cv2.error) as error:
                QMessageBox.warning(self, '校正副本保存失败', str(error))

    def continue_preview(self):
        self._previewing = True
        self._clear_verification()
        if self._preview is not None:
            self.set_preview(self._preview)
        self.update_status()

    def replay_interactive(self):
        dialog = ReplayDialog(self, self.current_asset, self._fitted_dirs)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def confirm_native(self, *, local_export=False):
        project = self.project
        if not project or not project.document.marks:
            QMessageBox.warning(self, '无法导出 / 部署', '需要已冻结的参考帧和非空的硬坏点表。')
            return False
        if project.source_kind != 'usb' or not project.source_identity:
            if local_export and not project.scan:
                return QMessageBox.question(
                    self, '仅导出本地人工表', '未知设备或 RTSP 来源不能验证设备，不可通过本工具部署。\n'
                    + NATIVE_TEXT + '\n仅在能人工确认时继续将手工标记另存为本地 V1 表；截图、几何未知时请取消。',
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
                ) == QMessageBox.StandardButton.Yes
            QMessageBox.warning(self, '仅限预览', '需要可识别的原生 USB 采集设备；未知来源或截图不能生成可部署表。')
            return False
        if not project.native_confirmed:
            answer = QMessageBox.question(self, '确认原始像素坐标', f'设备：{project.source_identity}\n{NATIVE_TEXT}\n是否确认？不确定请选“否”。',
                                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return False
            project.native_confirmed = True
            self.update_status()
        return True

    def deploy_interactive(self):
        from noise_detect.ui.adb_deploy_dialog import open_deploy_dialog
        if not self.deploy_button.isEnabled():
            return
        marks = self.project.document.marks if self.project else {}
        identity = (self.project.source_identity if self.project else
                    self.current_asset.source_identity if self.current_asset else None)
        if marks and not self.confirm_native():
            return
        if self._current_bytes is None:
            open_deploy_dialog(self, marks, identity)
        elif self.current_asset.source_identity == identity:
            open_deploy_dialog(self, marks, identity, self._current_bytes)

    def export_interactive(self):
        if not self.confirm_native(local_export=True):
            return
        selected, _ = QFileDialog.getSaveFileName(self, '导出缺陷校正表（1920×1080）', 'bad_pixels_1920x1080.cal', '缺陷校正表 (*.cal)')
        if not selected:
            return
        try:
            backup = prepare_table_export(Path(selected), '.cal')
            save_cal(Path(selected), self.project.document.marks)
            self._exported_marks = self.project.document.marks.copy()
            if self.project.scan:
                self.project.scan = replace(self.project.scan, cal_export=str(Path(selected).resolve()))
            self.update_status()
            self.capture_status.setText(f'硬坏点表已导出：{selected}；未部署。' + (f' · 原表备份：{backup}' if backup else ''))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '导出失败', str(error))
