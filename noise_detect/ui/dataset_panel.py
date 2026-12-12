"""Acquisition and flat-field calibration workbench: capture, arbitrary dataset analysis, NPZ->BIN & ADB deploy."""
from __future__ import annotations

from pathlib import Path
import time
from uuid import uuid4

import numpy as np
from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from noise_detect.config import MODULE_IMAGE_CALIB, default_output_directory
from noise_detect.defects.frame_capture import FrameCapture
from noise_detect.defects.scan_files import new_task
from noise_detect.recording.file_naming import sanitize_device_name
from .calibration_deploy import CalibrationDeployWidget
from .dataset_analysis import DatasetAnalysisWidget
from .theme import (
    CONTROL_HEIGHT,
    set_button_role,
    set_label_role,
    set_widget_property,
    style_video_placeholder,
)


_PRESET_STATES = ('暗场', '低亮', '中亮', '高亮')


class DatasetPanel(QWidget):
    capture_changed = Signal(object)
    reload_preview_feedback = Signal(str)
    workflow_step_changed = Signal(int)

    def __init__(self, parent=None, *, output_root=None, adb=None):
        super().__init__(parent)
        self.output_root = Path(output_root) if output_root is not None else (default_output_directory() / MODULE_IMAGE_CALIB)
        self.frame_capture = self._origin = self._directory = None
        self.source_kind, self.source_identity, self.device_name = 'usb', None, '相机'
        self.datasets: list[Path] = []
        self._captured_records: list[tuple[Path, int]] = []
        self._native = False
        self._last_preview_size: tuple[int, int] | None = None
        self._last_luma_ts = 0.0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 6, 0, 0)
        outer.setSpacing(8)

        # Top Workflow Stepper Bar
        stepper_bar = QFrame()
        set_widget_property(stepper_bar, 'role', 'stepperBar')
        stepper_layout = QHBoxLayout(stepper_bar)
        stepper_layout.setContentsMargins(8, 6, 8, 6)
        stepper_layout.setSpacing(6)

        self.step_buttons: list[QPushButton] = []
        step_tips = (
            '连接顶部 1920×1080 设备并按时长采集无损 BMP 帧集',
            '导入任意图片目录或采集目录，联合分析异常像素并导出或传递 NPZ',
            '将 NPZ 自动转换为板端 .bin 并通过 ADB 上传、重启视频服务生效',
        )
        for idx, tip in enumerate(step_tips):
            if idx > 0:
                arrow = QLabel('›')
                set_label_role(arrow, 'muted')
                arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
                stepper_layout.addWidget(arrow)
            btn = QPushButton()
            btn.setToolTip(tip)
            set_button_role(btn, 'stepTab')
            btn.clicked.connect(lambda _checked=False, step=idx: self.workflow_tabs.setCurrentIndex(step))
            self.step_buttons.append(btn)
            stepper_layout.addWidget(btn, 1)
        outer.addWidget(stepper_bar)

        self.workflow_tabs = QStackedWidget()
        self.workflow_tabs.setObjectName('calibrationWorkflowTabs')

        # Sub-page 1: Lossless Frame Capture
        capture_page = QWidget()
        layout = QVBoxLayout(capture_page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        ctrl_card = QFrame()
        set_widget_property(ctrl_card, 'role', 'panelCard')
        ctrl_layout = QVBoxLayout(ctrl_card)
        ctrl_layout.setContentsMargins(10, 8, 10, 8)
        ctrl_layout.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(QLabel('采集时长'))
        self.duration_spin = QSpinBox()
        self.duration_spin.setRange(1, 600)
        self.duration_spin.setValue(10)
        self.duration_spin.setSuffix(' 秒')
        row.addWidget(self.duration_spin)

        row.addSpacing(4)
        row.addWidget(QLabel('采集状态'))
        self.capture_name = QLineEdit()
        self.capture_name.setMaxLength(48)
        self.capture_name.setMinimumWidth(140)
        self.capture_name.setPlaceholderText('选填，如：低亮度_增益4')
        self.capture_name.setToolTip('写入本组帧集的目录名；留空则自动命名。')
        row.addWidget(self.capture_name, 1)

        self.preset_buttons: list[QPushButton] = []
        for preset in _PRESET_STATES:
            chip = QPushButton(preset)
            set_button_role(chip, 'chip')
            chip.setToolTip(f'快捷填入采集状态「{preset}」')
            chip.clicked.connect(lambda _checked=False, text=preset: self.capture_name.setText(text))
            self.preset_buttons.append(chip)
            row.addWidget(chip)

        row.addSpacing(4)
        self.capture_button = QPushButton('开始采集')
        set_button_role(self.capture_button, 'primary')
        self.capture_button.clicked.connect(self.toggle_capture)
        row.addWidget(self.capture_button)

        self.goto_analysis_button = QPushButton('下一步：分析数据集 →')
        set_button_role(self.goto_analysis_button, 'subtle')
        self.goto_analysis_button.clicked.connect(lambda: self.workflow_tabs.setCurrentIndex(1))
        row.addWidget(self.goto_analysis_button)
        ctrl_layout.addLayout(row)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        meta_row.addWidget(QLabel('保存目录：'))
        self.output_dir_label = QLabel()
        set_label_role(self.output_dir_label, 'pathBadge')
        self.output_dir_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.output_dir_label.setFixedHeight(CONTROL_HEIGHT)
        self.output_dir_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.open_output_dir_button = QPushButton('打开目录')
        set_button_role(self.open_output_dir_button, 'subtle')
        self.open_output_dir_button.setToolTip('在系统文件管理器中打开当前采集保存目录')
        self.open_output_dir_button.clicked.connect(self._open_output_dir)
        self.resolution_badge = QLabel('分辨率：未连接')
        set_label_role(self.resolution_badge, 'statusNeutral')
        self.luma_badge = QLabel('画面均值：—')
        set_label_role(self.luma_badge, 'muted')
        meta_row.addWidget(self.output_dir_label, 1)
        meta_row.addWidget(self.open_output_dir_button)
        meta_row.addSpacing(8)
        meta_row.addWidget(self.resolution_badge)
        meta_row.addSpacing(8)
        meta_row.addWidget(self.luma_badge)
        ctrl_layout.addLayout(meta_row)
        layout.addWidget(ctrl_card)

        self.capture_warning_banner = QLabel(
            '当前画面非 1920×1080，仅支持预览；请在顶部「视频分辨率」切换为 1920×1080 后重新打开设备。'
        )
        self.capture_warning_banner.setWordWrap(True)
        set_label_role(self.capture_warning_banner, 'warningBanner')
        self.capture_warning_banner.setVisible(False)
        layout.addWidget(self.capture_warning_banner)

        self.preview_label = QLabel('打开顶部设备即可预览并采集；已有本地图片或采集目录可直接点击上方「2. 数据集分析与 NPZ」。')
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        style_video_placeholder(self.preview_label)
        self.preview_label.setMinimumSize(400, 220)
        self.preview_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        layout.addWidget(self.preview_label, 1)

        self.capture_progress = QProgressBar()
        self.capture_progress.setRange(0, 1000)
        self.capture_progress.setValue(0)
        self.capture_progress.setVisible(False)
        layout.addWidget(self.capture_progress)

        bottom_card = QFrame()
        set_widget_property(bottom_card, 'role', 'panelCard')
        bottom_layout = QVBoxLayout(bottom_card)
        bottom_layout.setContentsMargins(10, 8, 10, 8)
        bottom_layout.setSpacing(6)
        self.status = QLabel('固定曝光和增益，每调稳一个亮度点一次采集。每组单独保存并自动加入分析列表，不会覆盖。')
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bottom_layout.addWidget(self.status)

        self.captured_strip = QWidget()
        strip_row = QHBoxLayout(self.captured_strip)
        strip_row.setContentsMargins(0, 0, 0, 0)
        strip_row.setSpacing(6)
        strip_title = QLabel('本轮已采：')
        set_label_role(strip_title, 'muted')
        strip_row.addWidget(strip_title)
        self._chips_layout = QHBoxLayout()
        self._chips_layout.setContentsMargins(0, 0, 0, 0)
        self._chips_layout.setSpacing(6)
        strip_row.addLayout(self._chips_layout)
        strip_row.addStretch(1)
        self.captured_strip.setVisible(False)
        bottom_layout.addWidget(self.captured_strip)
        layout.addWidget(bottom_card)

        # Sub-page 2: Arbitrary Dataset Analysis & NPZ Export
        self.analysis_widget = DatasetAnalysisWidget(self, output_root=self.output_root)
        self.analysis_widget.asset_ready_for_deploy.connect(self._on_asset_ready_for_deploy)
        self.analysis_widget.state_changed.connect(self._sync_from_analysis)

        # Sub-page 3: NPZ Conversion (.bin) & ADB Upload
        self.deploy_widget = CalibrationDeployWidget(
            self,
            output_root=self.output_root,
            adb=adb,
            preview_hooks_provider=lambda: getattr(self, 'reload_preview_hooks', None),
            preview_feedback=self.reload_preview_feedback,
        )
        self.deploy_widget.state_changed.connect(self._update_stepper)
        self.deploy_widget.return_to_preview_requested.connect(lambda: self.workflow_tabs.setCurrentIndex(0))

        self.workflow_tabs.addWidget(capture_page)
        self.workflow_tabs.addWidget(self.analysis_widget)
        self.workflow_tabs.addWidget(self.deploy_widget)
        self.workflow_tabs.currentChanged.connect(self._on_subtab_changed)
        outer.addWidget(self.workflow_tabs, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.progress)
        self._refresh_output_dir_label()
        self.controls()

    def _refresh_output_dir_label(self) -> None:
        target = self._directory if self._directory is not None else self.output_root
        self.output_dir_label.setText(str(target))
        self.output_dir_label.setToolTip(str(target))

    def _open_output_dir(self) -> None:
        target = self._directory if (self._directory is not None and self._directory.exists()) else self.output_root
        target.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve())))

    def _update_stepper(self) -> None:
        current = self.workflow_tabs.currentIndex()
        cap_count = len(self.datasets)
        cap_badge = ('采集中…' if self.frame_capture is not None
                     else (f'已采 {cap_count} 组' if cap_count else '待采集'))
        cap_done = cap_count > 0 and self.frame_capture is None

        ana_badge, ana_done = self.analysis_widget.status_badge_text()
        dep_badge, dep_done = self.deploy_widget.status_badge_text()

        specs = (
            ('1. 画面采集', cap_badge, cap_done),
            ('2. 数据集分析与 NPZ', ana_badge, ana_done),
            ('3. 转换、上传与重启', dep_badge, dep_done),
        )
        for idx, (btn, (title, badge, done)) in enumerate(zip(self.step_buttons, specs)):
            btn.setText(f'{title} · {badge}')
            set_widget_property(btn, 'stepActive', 'true' if idx == current else 'false')
            set_widget_property(btn, 'stepDone', 'true' if done else 'false')

    def _sync_from_analysis(self) -> None:
        analysis_set = set(self.analysis_widget.dataset_paths())
        kept = [(p, cnt) for p, cnt in self._captured_records if p.resolve() in analysis_set]
        if len(kept) != len(self._captured_records):
            self._captured_records = kept
            self.datasets = [p for p, _ in kept]
            self._rebuild_captured_strip()
        self.controls()

    def _rebuild_captured_strip(self) -> None:
        while self._chips_layout.count():
            item = self._chips_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        busy = self.frame_capture is not None or self.analysis_widget.is_busy()
        for path, count in self._captured_records:
            chip = QPushButton(f'{path.name} ({count}帧) ×')
            set_button_role(chip, 'chip')
            chip.setEnabled(not busy)
            chip.setToolTip(f'点击将此组从分析列表移除：{path}')
            chip.clicked.connect(lambda _checked=False, p=path: self._remove_captured_chip(p))
            self._chips_layout.addWidget(chip)
        self.captured_strip.setVisible(bool(self._captured_records))

    def _remove_captured_chip(self, path: Path) -> None:
        if self.frame_capture is not None or self.analysis_widget.is_busy():
            return
        self._captured_records = [(p, cnt) for p, cnt in self._captured_records if p != path]
        self.datasets = [p for p, _ in self._captured_records]
        self.analysis_widget.remove_path(path)
        self._rebuild_captured_strip()
        self.controls()

    def controls(self):
        busy = self.frame_capture is not None
        self.capture_name.setEnabled(not busy)
        for chip in self.preset_buttons:
            chip.setEnabled(not busy)
        self.capture_button.setEnabled(busy or self._native)
        self.capture_button.setText('停止采集' if busy else '开始采集')
        set_button_role(self.capture_button, 'danger' if busy else 'primary')
        self.duration_spin.setEnabled(not busy)
        self.goto_analysis_button.setEnabled(not busy)
        self.capture_progress.setVisible(busy)
        count = len(self.analysis_widget.dataset_paths())
        self.goto_analysis_button.setText(f'下一步：分析数据集 ({count}) →' if count else '下一步：分析数据集 →')
        set_button_role(self.goto_analysis_button, 'success' if count else 'subtle')
        self._update_stepper()

    def set_output_root(self, root):
        if self.frame_capture is not None:
            raise ValueError('采集写入中，不能更改输出目录。')
        root = Path(root)
        if root != self.output_root:
            self.output_root = root
            self._directory = None
            self._refresh_output_dir_label()
        self.analysis_widget.set_output_root(root)
        self.deploy_widget.set_output_root(root)

    def set_source(self, kind, identity, device_name, *, mode=None):
        origin = kind, identity, device_name, mode
        if origin != self._origin:
            if self.frame_capture is not None:
                raise ValueError('正在采集，不能切换设备。')
            self._origin = origin
            self.source_kind, self.source_identity, self.device_name = kind, identity, device_name
            self._directory = None
            self.datasets.clear()
            self._captured_records.clear()
            self._rebuild_captured_strip()
            self._refresh_output_dir_label()
            self.clear_preview()

    def begin_preview(self):
        return self.frame_capture is None

    def set_preview(self, frame, *, captured_at=None):
        h, w = frame.shape[:2]
        self._native = frame.dtype == np.uint8 and frame.shape == (1080, 1920, 3)
        image = QImage(frame.data, w, h, frame.strides[0], QImage.Format.Format_RGB888)
        self.preview_label.setPixmap(
            QPixmap.fromImage(image).scaled(self.preview_label.size(), Qt.AspectRatioMode.KeepAspectRatio)
        )
        if self._last_preview_size != (w, h):
            self._last_preview_size = (w, h)
            if self._native:
                self.resolution_badge.setText('分辨率：1920×1080 ✓')
                set_label_role(self.resolution_badge, 'statusSuccess')
                self.capture_warning_banner.setVisible(False)
            else:
                self.resolution_badge.setText(f'分辨率：{w}×{h}（非 1080p）')
                set_label_role(self.resolution_badge, 'statusWarning')
                self.capture_warning_banner.setVisible(True)
        now = time.monotonic()
        if now - self._last_luma_ts >= 0.2:
            self._last_luma_ts = now
            mean_y = float(frame[::8, ::8].mean())
            self.luma_badge.setText(f'画面均值：Y≈{mean_y:.0f}')
        self.capture_button.setToolTip('按时长保存一组无损帧' if self._native else '采集需要原生 1920×1080 RGB 画面')
        if self.frame_capture is None:
            self.controls()

    def clear_preview(self):
        self._native = False
        self._last_preview_size = None
        if self.frame_capture is not None:
            self.frame_capture.finish(error='视频源中断；本组不纳入分析。')
        self.resolution_badge.setText('分辨率：未连接')
        set_label_role(self.resolution_badge, 'statusNeutral')
        self.luma_badge.setText('画面均值：—')
        self.capture_warning_banner.setVisible(False)
        self.preview_label.setText('打开顶部设备即可预览并采集；已有本地图片或采集目录可直接点击上方「2. 数据集分析与 NPZ」。')
        self.controls()

    def toggle_capture(self):
        if self.frame_capture is not None:
            self.stop_capture()
            return
        try:
            state = self.capture_name.text().strip()
            label = sanitize_device_name(state)
            if state and not label:
                raise ValueError('采集状态不能只包含空格或路径符号；也可以留空以自动命名。')
            prefix = f'capture-{label}' if label else 'capture'
            if self._directory is None:
                self._directory = new_task(self.output_root, self.device_name)
                self._refresh_output_dir_label()
            self.start_capture(self._directory / f'{prefix}-{uuid4().hex[:12]}')
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, '无法采集', str(exc))

    def start_capture(self, directory):
        if self.frame_capture is not None or not self._native:
            return
        cap = FrameCapture(directory, self.duration_spin.value(),
                           source_kind=self.source_kind, source_identity=self.source_identity)
        self.frame_capture = cap
        cap.finished.connect(self.completed)
        self.capture_changed.emit(cap)
        cap.start()
        self.timer.start()
        self.controls()
        self.progress()

    def stop_capture(self):
        if self.frame_capture is not None:
            self.frame_capture.finish()
            self.capture_button.setEnabled(False)

    def progress(self):
        cap = self.frame_capture
        if cap is not None:
            elapsed = min(cap.duration, time.monotonic() - cap.started_at)
            saved = cap.stats()['saved_frames']
            ratio = int(min(1000, max(0, round((elapsed / max(cap.duration, 0.1)) * 1000))))
            self.capture_progress.setValue(ratio)
            self.capture_progress.setFormat(f'正在采集 {elapsed:.1f} / {cap.duration} 秒 · 已保存 {saved} 帧')
            self.status.setText(f'正在采集 {elapsed:.1f} / {cap.duration} 秒 · 已保存 {saved} 帧')

    def completed(self):
        cap, self.frame_capture = self.frame_capture, None
        self.timer.stop()
        self.capture_changed.emit(None)
        if not cap.error and len(cap.frames) >= 5:
            resolved = cap.directory.resolve()
            self.datasets.append(resolved)
            self._captured_records.append((resolved, len(cap.frames)))
            self.analysis_widget.add_paths([resolved])
            self._rebuild_captured_strip()
            self.status.setText(f'已采集 {len(self.datasets)} 组，本组 {len(cap.frames)} 帧，已自动加入分析列表：{cap.directory}')
        else:
            extra = '；可在「数据集分析与 NPZ」中手动添加该目录。' if len(cap.frames) >= 5 else ''
            self.status.setText(f'{cap.error or "帧数不足 5 张"}，未自动加入分析。文件保留在 {cap.directory}{extra}')
        self.controls()
        cap.deleteLater()

    def _on_asset_ready_for_deploy(self, asset, label: str) -> None:
        self.deploy_widget.load_asset_object(asset, label)
        self.workflow_tabs.setCurrentIndex(2)

    def _on_subtab_changed(self, index: int) -> None:
        if index == 2:
            self.deploy_widget.ensure_devices_loaded()
        self._update_stepper()
        self.workflow_step_changed.emit(index)

    def confirm_discard(self):
        if self.frame_capture is not None:
            QMessageBox.information(self, '正在采集', '请等待本组保存完成，或先停止采集。')
            return False
        if self.analysis_widget.is_busy():
            QMessageBox.information(self, '正在分析', '请等待数据集分析完成或先点击「取消分析」。')
            return False
        if self.deploy_widget.is_busy():
            QMessageBox.information(self, '正在执行设备操作', '请等待 ADB 扫描、上传或服务重载完成。')
            return False
        return True
