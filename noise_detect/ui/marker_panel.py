from __future__ import annotations

from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from noise_detect.defects.cal import parse_cal, save_cal
from noise_detect.defects.project import MarkerProject, load_project, save_project
from noise_detect.ui.marker_canvas import MarkerCanvas


class MarkerPanel(QWidget):
    frozen = Signal()
    recapture_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.project: MarkerProject | None = None
        self.project_path: Path | None = None
        self.source_kind = 'usb'
        self.source_identity: str | None = None
        self._preview: np.ndarray | None = None
        self._previewing = True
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
        tools = QHBoxLayout()
        self.type_combo = QComboBox()
        self.type_combo.addItem('亮点 (1)', 1)
        self.type_combo.addItem('暗点 (0)', 0)
        self.mode_combo = QComboBox()
        for label, mode in [('点选', 'point'), ('画线', 'line'), ('精确删除', 'delete'), ('平移', 'pan')]:
            self.mode_combo.addItem(label, mode)
        self.undo_button = QPushButton('撤销')
        self.redo_button = QPushButton('重做')
        fit_button = QPushButton('适应窗口')
        actual_button = QPushButton('1:1')
        self.visible_check = QCheckBox('显示标记')
        self.visible_check.setChecked(True)
        for widget in (self.type_combo, self.mode_combo, self.undo_button, self.redo_button, fit_button, actual_button, self.visible_check):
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

    def _tool_changed(self):
        self.canvas.mark_type = self.type_combo.currentData()
        self.canvas.mode = self.mode_combo.currentData()
        self.canvas.marks_visible = self.visible_check.isChecked()
        self.canvas.viewport().update()

    def begin_preview(self) -> bool:
        if not self.confirm_discard():
            return False
        self._previewing = True
        self._preview = None
        self.freeze_button.setEnabled(False)
        self.stack.setCurrentWidget(self.preview_label)
        return True

    def set_preview(self, frame: np.ndarray) -> None:
        if not self._previewing:
            return
        self._preview = frame
        height, width = frame.shape[:2]
        self.freeze_button.setEnabled(frame.dtype == np.uint8 and frame.shape == (1080, 1920, 3))
        image = QImage(frame.data, width, height, frame.strides[0], QImage.Format.Format_RGB888)
        self.preview_label.setPixmap(QPixmap.fromImage(image).scaled(
            self.preview_label.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        ))
        self.status_label.setText(f'当前 {width}×{height}；只允许抓取实际 1920×1080 帧。')

    def clear_preview(self) -> None:
        self._preview = None
        self.freeze_button.setEnabled(False)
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
        self.canvas.set_project(self.project)
        self.stack.setCurrentWidget(self.canvas)
        self.canvas.fit_image()
        self.update_status()

    def update_status(self) -> None:
        available = self.project is not None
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
