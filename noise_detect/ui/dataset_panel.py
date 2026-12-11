"""Acquisition and flat-field calibration workbench: capture, arbitrary dataset analysis, NPZ->BIN & ADB deploy."""
from __future__ import annotations

from pathlib import Path
import time
from uuid import uuid4

import numpy as np
from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from noise_detect.defects.frame_capture import FrameCapture
from noise_detect.defects.scan_files import new_task
from noise_detect.recording.file_naming import sanitize_device_name
from .calibration_deploy import CalibrationDeployWidget
from .dataset_analysis import DatasetAnalysisWidget
from .theme import set_button_role, style_video_placeholder


class DatasetPanel(QWidget):
    capture_changed = Signal(object)
    reload_preview_feedback = Signal(str)

    def __init__(self, parent=None, *, output_root=Path('output'), adb=None):
        super().__init__(parent)
        self.output_root = Path(output_root)
        self.frame_capture = self._origin = self._directory = None
        self.source_kind, self.source_identity, self.device_name = 'usb', None, '相机'
        self.datasets: list[Path] = []
        self._native = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 6, 0, 0)
        outer.setSpacing(6)

        self.workflow_tabs = QTabWidget()
        self.workflow_tabs.setObjectName('calibrationWorkflowTabs')

        # Sub-tab 1: Lossless Frame Capture
        capture_page = QWidget()
        layout = QVBoxLayout(capture_page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(QLabel('采集时长'))
        self.duration_spin = QSpinBox()
        self.duration_spin.setRange(1, 600)
        self.duration_spin.setValue(10)
        self.duration_spin.setSuffix(' 秒')
        row.addWidget(self.duration_spin)
        row.addWidget(QLabel('采集状态'))
        self.capture_name = QLineEdit()
        self.capture_name.setMaxLength(48)
        self.capture_name.setPlaceholderText('选填，如：低亮度_增益4')
        self.capture_name.setToolTip('写入本组帧集的目录名；留空则自动命名。')
        row.addWidget(self.capture_name)
        self.capture_button = QPushButton('采集')
        set_button_role(self.capture_button, 'primary')
        self.capture_button.clicked.connect(self.toggle_capture)
        row.addWidget(self.capture_button)
        self.goto_analysis_button = QPushButton('前往数据集分析 →')
        set_button_role(self.goto_analysis_button, 'subtle')
        self.goto_analysis_button.clicked.connect(lambda: self.workflow_tabs.setCurrentIndex(1))
        row.addWidget(self.goto_analysis_button)
        row.addStretch()
        layout.addLayout(row)

        self.preview_label = QLabel('打开顶部设备即可预览；已有图片或采集目录可直接切到「数据集分析与 NPZ」。')
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        style_video_placeholder(self.preview_label)
        self.preview_label.setMinimumSize(400, 220)
        self.preview_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        layout.addWidget(self.preview_label, 1)

        self.status = QLabel('固定曝光和增益，每调稳一个亮度点一次采集。每组单独保存并自动加入分析列表，不会覆盖。')
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)

        # Sub-tab 2: Arbitrary Dataset Analysis & NPZ Export
        self.analysis_widget = DatasetAnalysisWidget(self, output_root=self.output_root)
        self.analysis_widget.asset_ready_for_deploy.connect(self._on_asset_ready_for_deploy)

        # Sub-tab 3: NPZ Conversion (.bin) & ADB Upload
        self.deploy_widget = CalibrationDeployWidget(
            self,
            output_root=self.output_root,
            adb=adb,
            preview_hooks_provider=lambda: getattr(self, 'reload_preview_hooks', None),
            preview_feedback=self.reload_preview_feedback,
        )

        self.workflow_tabs.addTab(capture_page, '1. 画面采集')
        self.workflow_tabs.setTabToolTip(0, '连接顶部 1920×1080 设备并按时长采集无损 BMP 帧集')
        self.workflow_tabs.addTab(self.analysis_widget, '2. 数据集分析与 NPZ')
        self.workflow_tabs.setTabToolTip(1, '导入任意图片目录或采集目录，联合分析异常像素并导出或传递 NPZ')
        self.workflow_tabs.addTab(self.deploy_widget, '3. NPZ 转换与上传')
        self.workflow_tabs.setTabToolTip(2, '将 NPZ 转换为板端 .bin 区域表文件，或通过 ADB 直接上传设备并可选重载服务')
        self.workflow_tabs.currentChanged.connect(self._on_subtab_changed)
        outer.addWidget(self.workflow_tabs, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.progress)
        self.controls()

    def controls(self):
        busy = self.frame_capture is not None
        self.capture_name.setEnabled(not busy)
        self.capture_button.setEnabled(busy or self._native)
        self.capture_button.setText('停止采集' if busy else '采集')
        self.duration_spin.setEnabled(not busy)
        self.goto_analysis_button.setEnabled(not busy)
        count = len(self.analysis_widget.dataset_paths())
        self.goto_analysis_button.setText(f'前往数据集分析 ({count}) →' if count else '前往数据集分析 →')

    def set_output_root(self, root):
        if self.frame_capture is not None:
            raise ValueError('采集写入中，不能更改输出目录。')
        root = Path(root)
        if root != self.output_root:
            self.output_root = root
            self._directory = None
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
        self.capture_button.setToolTip('按时长保存一组无损帧' if self._native else '采集需要原生 1920×1080 RGB 画面')
        if self.frame_capture is None:
            self.controls()

    def clear_preview(self):
        self._native = False
        if self.frame_capture is not None:
            self.frame_capture.finish(error='视频源中断；本组不纳入分析。')
        self.preview_label.setText('打开顶部设备即可预览；已有图片或采集目录可直接切到「数据集分析与 NPZ」。')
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
            self.status.setText(f'正在采集 {elapsed:.1f} / {cap.duration} 秒 · 已保存 {saved} 帧')

    def completed(self):
        cap, self.frame_capture = self.frame_capture, None
        self.timer.stop()
        self.capture_changed.emit(None)
        if not cap.error and len(cap.frames) >= 5:
            self.datasets.append(cap.directory)
            self.analysis_widget.add_paths([cap.directory])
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
