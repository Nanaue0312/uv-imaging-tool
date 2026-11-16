from __future__ import annotations

import json
import re
import time
from pathlib import Path
from uuid import uuid4

import numpy as np
from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from noise_detect.defects.cal import parse_cal, save_cal
from noise_detect.defects.frame_capture import FrameCapture, read_frame
from noise_detect.defects.project import MarkerProject, load_project, save_project
from noise_detect.ui.marker_canvas import MarkerCanvas


class MarkerPanel(QWidget):
    frozen = Signal()
    recapture_requested = Signal()
    capture_changed = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.project: MarkerProject | None = None
        self.project_path: Path | None = None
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
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)
        capture = QHBoxLayout()
        self.freeze_button = QPushButton('抓取 1080p 单帧')
        self.freeze_button.setEnabled(False)
        self.recapture_button = QPushButton('重新采集')
        self.save_button = QPushButton('保存工程')
        self.load_button = QPushButton('加载工程')
        self.import_button = QPushButton('导入 .cal')
        self.export_button = QPushButton('导出 .cal')
        for button in (self.freeze_button, self.recapture_button, self.save_button, self.load_button, self.import_button, self.export_button):
            capture.addWidget(button)
        root.addLayout(capture)
        batch = QHBoxLayout()
        self.duration_spin = QSpinBox()
        self.duration_spin.setRange(1, 600)
        self.duration_spin.setValue(10)
        self.duration_spin.setSuffix(' 秒')
        self.capture_button = QPushButton('连续抓帧')
        self.capture_button.setEnabled(False)
        self.stop_capture_button = QPushButton('提前停止')
        self.stop_capture_button.setEnabled(False)
        self.open_capture_button = QPushButton('打开帧集')
        self.capture_status = QLabel('全帧无损 BMP；1080p 30 FPS 约 178 MiB/秒，请预留磁盘空间。')
        self.capture_status.setWordWrap(True)
        for widget in (QLabel('采集时长'), self.duration_spin, self.capture_button,
                       self.stop_capture_button, self.open_capture_button):
            batch.addWidget(widget)
        batch.addStretch()
        root.addLayout(batch)
        root.addWidget(self.capture_status)
        gallery = QHBoxLayout()
        self.frame_combo = QComboBox()
        self.frame_combo.setMinimumContentsLength(20)
        self.frame_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.previous_frame_button = QPushButton('上一张')
        self.next_frame_button = QPushButton('下一张')
        gallery.addWidget(QLabel('参考图片（共用标记）'))
        gallery.addWidget(self.frame_combo, 1)
        gallery.addWidget(self.previous_frame_button)
        gallery.addWidget(self.next_frame_button)
        root.addLayout(gallery)
        tools = QHBoxLayout()
        self.type_combo = QComboBox()
        self.type_combo.addItem('亮点 (1)', 1)
        self.type_combo.addItem('暗点 (0)', 0)
        self.mode_combo = QComboBox()
        for label, mode in [('点选', 'point'), ('涂抹', 'brush'), ('画线', 'line'), ('精确删除', 'delete'), ('平移', 'pan')]:
            self.mode_combo.addItem(label, mode)
        self.brush_spin = QSpinBox()
        self.brush_spin.setRange(0, 30)
        self.brush_spin.setValue(3)
        self.brush_spin.setPrefix('半径 ')
        self.brush_spin.setSuffix(' px')
        self.undo_button = QPushButton('撤销')
        self.redo_button = QPushButton('重做')
        fit_button = QPushButton('适应窗口')
        actual_button = QPushButton('1:1')
        self.visible_check = QCheckBox('显示标记')
        self.visible_check.setChecked(True)
        for widget in (self.type_combo, self.mode_combo, self.brush_spin, self.undo_button, self.redo_button, fit_button, actual_button, self.visible_check):
            tools.addWidget(widget)
        root.addLayout(tools)
        self.stack = QStackedWidget()
        self.preview_label = QLabel('打开 USB / RTSP 视频源，然后抓取一帧 1920×1080 画面。')
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumSize(480, 260)
        self.canvas = MarkerCanvas()
        self.stack.addWidget(self.preview_label)
        self.stack.addWidget(self.canvas)
        root.addWidget(self.stack, 1)
        self.status_label = QLabel('仅导出 1080p 画面坐标；不会转换为其他分辨率。')
        self.pixel_label = QLabel('滚轮缩放 · 中键平移 · Shift+点击精确删除')
        root.addWidget(self.status_label)
        root.addWidget(self.pixel_label)
        self.capture_button.clicked.connect(self.start_capture_interactive)
        self.stop_capture_button.clicked.connect(self.stop_capture)
        self.open_capture_button.clicked.connect(self.open_capture_interactive)
        self.frame_combo.currentIndexChanged.connect(self.select_frame)
        self.previous_frame_button.clicked.connect(lambda: self.frame_combo.setCurrentIndex(max(0, self.frame_combo.currentIndex() - 1)))
        self.next_frame_button.clicked.connect(lambda: self.frame_combo.setCurrentIndex(min(self.frame_combo.count() - 1, self.frame_combo.currentIndex() + 1)))
        self.brush_spin.valueChanged.connect(self._tool_changed)
        self.freeze_button.clicked.connect(self.freeze)
        self.recapture_button.clicked.connect(self.recapture_requested)
        self.save_button.clicked.connect(self.save_interactive)
        self.load_button.clicked.connect(self.load_interactive)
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

    def _clear_gallery(self) -> None:
        self.frame_combo.blockSignals(True)
        self.frame_combo.clear()
        self.frame_combo.blockSignals(False)
        self._frame_paths = []
        self._selected_frame = -1

    def start_capture_interactive(self) -> None:
        if not self.capture_button.isEnabled() or not self.confirm_discard():
            return
        selected = QFileDialog.getExistingDirectory(self, '选择帧集保存位置（会创建独立子目录）')
        if not selected:
            return
        try:
            self.start_capture(Path(selected) / f'capture-{uuid4().hex[:12]}')
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '无法采集', str(error))

    def start_capture(self, directory: Path) -> None:
        if self.frame_capture is not None or not self.capture_button.isEnabled():
            return
        capture = FrameCapture(directory, self.duration_spin.value(),
                               source_kind=self.source_kind, source_identity=self.source_identity)
        self._clear_gallery()
        self.frame_capture = capture
        self.freeze_button.setEnabled(False)
        self.capture_button.setEnabled(False)
        self.stop_capture_button.setEnabled(True)
        self.duration_spin.setEnabled(False)
        self.load_button.setEnabled(False)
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
            self.capture_status.setText('正在保存已接受的图片，请稍候……')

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
        self.load_button.setEnabled(True)
        self.open_capture_button.setEnabled(True)
        self.capture_status.setText(
            f'{capture.error or "采集完成"} · {len(capture.frames)} 张 · {capture.directory}'
        )
        if capture.frames:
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
        self.project = project
        self.project_path = None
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
            QMessageBox.warning(self, '图片加载失败', str(error))
            return
        # Keep the exact document (including undo/redo) when changing the reference image.
        replacement.document = self.project.document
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
        self._previewing = True
        self._preview = None
        self.freeze_button.setEnabled(False)
        self.capture_button.setEnabled(False)
        self.stack.setCurrentWidget(self.preview_label)
        return True

    def set_preview(self, frame: np.ndarray) -> None:
        if not self._previewing:
            return
        self._preview = frame
        height, width = frame.shape[:2]
        valid = frame.dtype == np.uint8 and frame.shape == (1080, 1920, 3)
        self.freeze_button.setEnabled(valid and self.frame_capture is None)
        self.capture_button.setEnabled(valid and self.frame_capture is None)
        image = QImage(frame.data, width, height, frame.strides[0], QImage.Format.Format_RGB888)
        self.preview_label.setPixmap(QPixmap.fromImage(image).scaled(
            self.preview_label.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        ))
        self.status_label.setText(f'当前 {width}×{height}；只允许抓取实际 1920×1080 帧。')

    def clear_preview(self) -> None:
        self._preview = None
        self.freeze_button.setEnabled(False)
        self.capture_button.setEnabled(False)
        if self.frame_capture is not None:
            self.frame_capture.finish(error='视频源已关闭；采集提前结束。')
        if self._previewing:
            self.preview_label.setText('视频源已关闭；请重新打开设备。')

    def freeze(self) -> None:
        if self._preview is None or not self.freeze_button.isEnabled():
            return
        self.project = MarkerProject(self._preview, source_kind=self.source_kind,
                                     source_identity=self.source_identity)
        self.project_path = None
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
        available = self.project is not None and self.frame_capture is None
        for widget in (self.save_button, self.import_button, self.export_button, self.undo_button, self.redo_button):
            widget.setEnabled(available)
        if available:
            marks = self.project.document.marks
            bright = sum(kind == 1 for kind in marks.values())
            self.status_label.setText(
                f'1920×1080 · {len(marks)} 点（亮 {bright} / 暗 {len(marks) - bright}）'
                + (' · 未保存工程' if self.project.dirty else ' · 工程已保存')
            )

    def edit_history(self, redo: bool) -> None:
        if self.project is not None:
            (self.project.document.redo if redo else self.project.document.undo)()
            self.canvas.refresh_marks()

    def save_to(self, path: Path) -> None:
        if self.project is None:
            raise ValueError('请先抓取画面。')
        save_project(path, self.project)
        self.project_path = path
        self.update_status()

    def load_from(self, path: Path) -> None:
        project = load_project(path)
        self._clear_gallery()
        self.project = project
        self.project_path = path
        self._show_project()
        self.frozen.emit()

    def save_interactive(self) -> bool:
        if self.project is None:
            return False
        path = self.project_path
        if path is None:
            selected = QFileDialog.getExistingDirectory(self, '选择工程保存目录（建议独立目录）')
            if not selected:
                return False
            path = Path(selected)
            if (path / 'project.json').exists() and QMessageBox.question(
                self, '覆盖工程', '该目录已有工程，确认替换？'
            ) != QMessageBox.StandardButton.Yes:
                return False
        try:
            self.save_to(path)
            return True
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '保存失败', str(error))
            return False

    def confirm_discard(self) -> bool:
        if self.frame_capture is not None:
            QMessageBox.information(self, '采集进行中', '请先停止连续抓帧，并等待图片保存完成。')
            return False
        if self.project is None or not self.project.dirty:
            return True
        answer = QMessageBox.question(
            self, '未保存工程', '当前标记工程尚未保存。是否保存后继续？',
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Save:
            return self.save_interactive()
        return answer == QMessageBox.StandardButton.Discard

    def load_interactive(self):
        if not self.confirm_discard():
            return
        selected = QFileDialog.getExistingDirectory(self, '选择标记工程目录')
        if not selected:
            return
        try:
            self.load_from(Path(selected))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '加载失败', str(error))

    def import_interactive(self):
        if self.project is None:
            return
        selected, _ = QFileDialog.getOpenFileName(self, '导入 1080p 校正表', '', '校正表 (*.cal)')
        if not selected:
            return
        try:
            parsed = parse_cal(Path(selected).read_text(encoding='utf-8'))
            if parsed.duplicates and QMessageBox.question(
                self, '重复坐标', f'发现 {parsed.duplicates} 条完全重复记录，是否去重后继续？'
            ) != QMessageBox.StandardButton.Yes:
                return
            box = QMessageBox(self)
            box.setWindowTitle('导入方式')
            box.setText('替换当前标记，还是合并？合并遇到类型冲突会拒绝整批导入。')
            replace = box.addButton('替换', QMessageBox.ButtonRole.AcceptRole)
            merge = box.addButton('合并', QMessageBox.ButtonRole.ActionRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.exec()
            if box.clickedButton() not in (replace, merge):
                return
            self.project.document.import_marks(parsed.marks, merge=box.clickedButton() == merge)
            self.canvas.refresh_marks()
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '导入失败', str(error))

    def export_interactive(self):
        if self.project is None:
            return
        selected, _ = QFileDialog.getSaveFileName(self, '导出 1080p 校正表', 'bad_pixels_1920x1080.cal', '校正表 (*.cal)')
        if not selected:
            return
        try:
            save_cal(Path(selected), self.project.document.marks)
            self.status_label.setText('校正表已导出；工程保存状态未改变。')
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '导出失败', str(error))
