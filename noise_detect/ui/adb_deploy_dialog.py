"""Review and explicitly confirm a single calibration transaction."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from io import BytesIO
from pathlib import Path

from PySide6.QtCore import QThread, Qt, Slot
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

from noise_detect.defects.adb_deploy import (Adb, DeployError, Device, Receipt, REGION_RELOAD_NOTE,
                                             REGION_TARGET, RELOAD_NOTE, TARGET)
from noise_detect.defects.cal import serialize_cal
from noise_detect.defects.document import Point, validate_marks
from noise_detect.defects.flatfield import load_asset
from noise_detect.defects.region_table import MAX_ENTRIES, validate_region_source


class _Task(QThread):
    def __init__(self, parent, action: Callable):
        super().__init__(parent)
        self.action = action
        self.result = None
        self.error = ''

    def run(self):
        try:
            self.result = self.action()
        except (DeployError, OSError, ValueError) as exc:
            self.error = str(exc)


class DeployDialog(QDialog):
    def __init__(self, parent: QWidget | None, marks: Mapping[Point, int], source_identity: str | None,
                 *, reviewed_npz: bytes | Path | None = None, adb: Adb | None = None):
        super().__init__(parent)
        self.setWindowTitle('通过 ADB 部署校正表')
        self.resize(650, 580)
        self._adb = adb if adb is not None else Adb()
        self._marks = dict(marks)
        self._project_identity = source_identity
        self._identity = source_identity
        self._asset = None
        self._task = None
        self._ready = False
        self._preview_hooks = getattr(parent, 'reload_preview_hooks', None)
        self._receipt = self._published_device = self._preview_token = None
        self._reload_stage = None
        self._preview_feedback = getattr(parent, 'reload_preview_feedback', None)
        if self._preview_feedback is not None:
            self._preview_feedback.connect(self._frame_feedback)
            self.finished.connect(self._disconnect_feedback)
        layout = QVBoxLayout(self)
        self.source = QLabel()
        self.source.setTextFormat(Qt.TextFormat.PlainText)
        self.source.setWordWrap(True)
        self.source.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.source)
        self.choose = QPushButton('选择已审阅的区域 NPZ 文件…')
        layout.addWidget(self.choose)
        self.explanation = QLabel()
        self.explanation.setWordWrap(True)
        layout.addWidget(self.explanation)
        devices = QHBoxLayout()
        self.devices = QComboBox()
        self.devices.setPlaceholderText('请选择采集时使用的设备')
        devices.addWidget(self.devices, 1)
        self.refresh = QPushButton('刷新设备')
        devices.addWidget(self.refresh)
        layout.addLayout(devices)
        layout.addWidget(QLabel('核实所选 USB 设备与采集来源为同一台相机后，输入其 ADB 序列号：'))
        self.serial = QLineEdit()
        layout.addWidget(self.serial)
        self.geometry = QCheckBox('我已核实原生 1920×1080 全幅 1:1、binning=1，\n'
                                  '无 ROI、缩放、裁切、旋转、镜像、黑边或 UI/诊断叠加。')
        layout.addWidget(self.geometry)
        self.domain = QComboBox()
        self.domain.setPlaceholderText('须确认实际板端 Y 域；不确定时不要部署')
        self.domain.addItem('已核实：板端 Y 等同 decoded-full（0..255）', 'decoded-full')
        self.domain.addItem('已核实：板端 Y 为 limited（16..235）', 'y-limited')
        self.domain.setCurrentIndex(-1)
        layout.addWidget(self.domain)
        self.review = QCheckBox('我已复核本次校正包，确认包含这台相机需要保留的异常像素。')
        layout.addWidget(self.review)
        self.status = QPlainTextEdit()
        self.status.setReadOnly(True)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.deploy = QPushButton('确认备份并替换设备校正表')
        self.reload_button = QPushButton('现在加载（中断视频）')
        self.reload_button.setAutoDefault(False)
        self.reload_button.hide()
        self.reload_button.clicked.connect(self._reload)
        buttons.addWidget(self.reload_button)
        self.close_button = QPushButton('关闭')
        for button in (self.choose, self.refresh, self.deploy, self.close_button):
            button.setAutoDefault(False)
        buttons.addWidget(self.deploy)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)
        self.devices.currentIndexChanged.connect(self._selection_changed)
        self.serial.textChanged.connect(self._update)
        self.geometry.toggled.connect(self._update)
        self.domain.currentIndexChanged.connect(self._update)
        self.review.toggled.connect(self._update)
        self.choose.clicked.connect(self._choose_file)
        self.refresh.clicked.connect(self._discover)
        self.deploy.clicked.connect(self._deploy)
        self.close_button.clicked.connect(self.reject)
        self._set_source(BytesIO(reviewed_npz) if isinstance(reviewed_npz, bytes) else reviewed_npz,
                         str(reviewed_npz) if isinstance(reviewed_npz, Path) else '当前复核结果')

    def _choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择已审阅的区域包', '', '区域包 (*.npz)')
        if path:
            self._set_source(path, path)

    def _set_source(self, npz, label):
        self._ready = False
        self._asset = None
        self._identity = self._project_identity
        self.devices.clear()
        self._selection_changed()
        regions = npz is not None
        self.domain.setVisible(regions)
        self.review.setVisible(regions)
        self.explanation.setText(
            '新固件优先使用本次校正包；已选的孤立点和成片区域均可保存在同一个 NPZ 中。'
            '本次只部署合并表，不修改旧 CAL；旧固件不会读取区域表。' if regions else
            '无区域包时只替换旧 CAL（同目录备份）。已有活动区域表的新固件会忽略 CAL。'
            '增量扫描请先合并旧点。亦可选择已审阅的区域 NPZ。')
        self.source.setText(f'来源：{self._identity or "未选择"} · 已选硬点 {len(self._marks)} 个')
        try:
            validate_marks(self._marks)
            if regions:
                asset = load_asset(npz, max_entries=MAX_ENTRIES)
                # Only a file-only deployment (no project marks) may use the file's identity alone.
                if not self._marks and self._project_identity is None:
                    self._identity = asset.source_identity
                validate_region_source(asset, self._identity)
                self._asset = asset
                self.source.setText(f'来源：{self._identity}\n区域包：{label} · {len(asset.x)} 个区域像素'
                                    f'（{asset.domain}）+ {len(self._marks)} 个已选硬点 → {REGION_TARGET}')
            else:
                if not self._marks:
                    raise ValueError('请选择已审阅的区域 NPZ，或关闭并先导入要保留的硬点。')
                serialize_cal(self._marks)
                if not isinstance(self._identity, str) or not self._identity.strip():
                    raise ValueError('来源标识未知；无法核对采集设备，不允许部署。')
                self.source.setText(f'采集来源：{self._identity}\n本次替换：{len(self._marks)} 个硬坏点 → {TARGET}')
        except (ValueError, OSError) as exc:
            self.status.setPlainText(str(exc))
            self._update()
            return
        self._ready = True
        self._discover()

    def _selection_changed(self):
        self.serial.clear()
        self.geometry.setChecked(False)
        self.domain.setCurrentIndex(-1)
        self.review.setChecked(False)
        self._update()

    def _update(self):
        device = self.devices.currentData()
        idle = self._task is None
        selected = self._ready and isinstance(device, Device) and idle
        if self._receipt is not None:
            self.reload_button.setVisible(self._reload_stage == 'ready')
            self.reload_button.setEnabled(idle and self._reload_stage == 'ready')
            self.close_button.setEnabled(idle)
            self.close_button.setText('稍后加载，关闭' if self._reload_stage == 'ready' else '关闭')
            self.deploy.hide()
            for control in (self.choose, self.refresh, self.devices, self.serial, self.geometry, self.domain, self.review):
                control.setEnabled(False)
            self.deploy.setEnabled(False)
            return
        self.choose.setEnabled(idle)
        self.refresh.setEnabled(self._ready and idle)
        self.devices.setEnabled(idle and self.devices.count() > 0)
        self.serial.setEnabled(selected)
        self.geometry.setEnabled(selected)
        self.domain.setEnabled(selected)
        self.review.setEnabled(selected)
        region_ok = self._asset is None or (self.domain.currentData() is not None and self.review.isChecked())
        self.deploy.setEnabled(selected and region_ok and self.serial.text() == device.serial and self.geometry.isChecked())
        self.close_button.setEnabled(idle)

    def _start(self, action, status):
        self.status.setPlainText(status)
        self._task = _Task(self, action)
        self._task.finished.connect(self._finished)
        self._update()
        self._task.start()

    def _discover(self):
        self.devices.clear()
        self._start(self._adb.devices, '正在列出在线设备……')

    def _deploy(self):
        if not self.deploy.isEnabled():
            return
        device = self.devices.currentData()
        confirmation = dict(source_identity=self._identity, confirmed_serial=self.serial.text(),
                            native_geometry_confirmed=self.geometry.isChecked())
        if self._asset is not None:
            confirmation['board_y_domain'] = self.domain.currentData()
            action = lambda: self._adb.deploy_regions(self._asset, self._marks, device, **confirmation)
        else:
            action = lambda: self._adb.deploy(self._marks, device, **confirmation)
        self._start(action, '正在检查可写性、备份、上传和回读；请保持连接……')

    @Slot(int)
    def _disconnect_feedback(self, _result):
        if self._preview_feedback is not None:
            self._preview_feedback.disconnect(self._frame_feedback)
            self._preview_feedback = None

    @Slot(str)
    def _frame_feedback(self, message):
        if self._reload_stage == 'done':
            self.status.appendPlainText(message)

    def _published_status(self, message):
        return f'设备：{self._receipt.serial}\n已部署并回读校验：{self._receipt.target}\n{message}\n\n{self._receipt.recovery()}'

    def _reload(self):
        if self._reload_stage != 'ready' or self._task is not None:
            return
        try:
            self._preview_token = self._preview_hooks[0](self._identity)
        except (ValueError, RuntimeError, OSError) as exc:
            self.status.setPlainText(self._published_status(f'未重启，待重新加载：{exc}'))
            return
        self._reload_stage = 'restarting'
        self._start(lambda: self._adb.reload_camera(self._published_device, self._receipt),
                    self._published_status('正在重新核对连接和表文件，仅重启视频应用……'))

    @Slot()
    def _finished(self):
        task = self._task
        self._task = None
        if self._reload_stage == 'checking':
            self._reload_stage = 'unavailable' if task.error else 'ready'
            note = task.error or '可现在加载或稍后关闭。现在加载会中断 UVC 和 RTSP 视频，不重启 USB 或 ADB。'
            self.status.setPlainText(self._published_status('待重新加载，未重启。' + note))
        elif self._reload_stage == 'restarting':
            self._reload_stage = 'done'
            if task.error:
                note = '重载未确认：' + task.error + ' 不会重复上传、回滚或重启，请核实后手动打开预览。'
            else:
                note = '视频应用已重新启动，尚未验证实际校正帧。'
                if self._preview_token is not None:
                    try:
                        note += self._preview_hooks[1](self._preview_token)
                    except (ValueError, RuntimeError, OSError) as exc:
                        note += f' 未恢复预览：{exc}'
                if self._receipt.target == REGION_TARGET:
                    note += ' 请核对本次启动日志中的 region calibration: applied … before VENC 和独立画面。'
            self._preview_hooks[2]()
            self._preview_token = None
            self.status.setPlainText(self._published_status(note))
        elif task.error:
            self.devices.clear()  # A retry requires fresh selection and confirmation.
            self.status.setPlainText(task.error)
        elif isinstance(task.result, Receipt):
            self._published_device = self.devices.currentData()
            self._receipt = task.result
            self.devices.clear()
            note = REGION_RELOAD_NOTE if task.result.target == REGION_TARGET else RELOAD_NOTE
            self.status.setPlainText(self._published_status(note))
            if self._preview_hooks is not None:
                self._reload_stage = 'checking'
                self._start(lambda: self._adb.check_reload(self._published_device, self._receipt),
                            self._published_status('未重启。正在只读核对视频服务和表文件……'))
        elif isinstance(task.result, list):
            for device in task.result:
                self.devices.addItem(f'{device.serial}  {device.details}', device)
            self.devices.setCurrentIndex(-1)  # Even one device is not implicitly selected.
            self.status.setPlainText('请选择并核对设备；不能确认来源或几何时请关闭。' if task.result
                                     else '未发现在线且已授权的设备；检查连接后刷新。')
        else:
            self.devices.clear()
            self.status.setPlainText('未收到有效结果，请核对设备状态。')
        self._update()
        task.deleteLater()

    def reject(self):
        if self._task is None:
            super().reject()

    def closeEvent(self, event):
        if self._task is not None:
            event.ignore()
        else:
            super().closeEvent(event)


def open_deploy_dialog(parent, marks, source_identity, reviewed_npz=None):
    kwargs = {} if reviewed_npz is None else {'reviewed_npz': reviewed_npz}
    return DeployDialog(parent, marks, source_identity, **kwargs).exec()
