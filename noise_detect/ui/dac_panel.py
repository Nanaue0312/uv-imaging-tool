"""Manual DAC calibration page; native controls are serialized off the UI thread."""
from __future__ import annotations

import time
import hashlib
from pathlib import Path

from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QComboBox,
    QSpinBox, QSlider, QTableWidget, QTableWidgetItem, QHeaderView, QFileDialog,
    QMessageBox, QAbstractItemView, QSizePolicy, QFrame, QGroupBox,
)
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure

from noise_detect.dac.calibration import CalibrationProject, NODE_X
from noise_detect.dac.devices import discover_devices, match_device, SetpointConnection
from noise_detect.dac.preview import CameraPreview
from noise_detect.dac.session import ManualSession, SessionStartError
from noise_detect.dac.mode import NORMAL, mode
from noise_detect.defects.storage import atomic_write
from noise_detect.ui.theme import (
    apply_theme,
    chinese_font_properties,
    configure_group_box,
    set_button_role,
    set_label_role,
    set_widget_property,
    style_video_placeholder,
)


class ControlJob(QThread):
    def __init__(self, action, parent):
        super().__init__(parent)
        self.action = action
        self.result = self.error = None

    def run(self):
        try:
            self.result = self.action()
        except Exception as error:
            self.error = str(error)


class DacPanel(QWidget):
    state_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.catalog = []
        self.connections = []
        self.previews = []
        self.samples = {}
        self.project = None
        self.session = None
        self.job = None
        self.dirty = False
        self.fault = False
        self.path = None
        self.chart_font = chinese_font_properties()
        if self.styleSheet() == "":
            apply_theme(self)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 8, 0, 0)
        root.setSpacing(8)

        top_group = QGroupBox("双相机接口与标定工程")
        top_card_layout = QVBoxLayout(top_group)

        sources = QHBoxLayout()
        sources.setSpacing(6)
        self.reference_combo = QComboBox()
        self.reference_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.reference_combo.setMinimumContentsLength(18)
        self.reference_combo.setToolTip(
            '选择提供画面亮度基准的参考设备（不可与顶部所选目标 USB 设备为同一台物理设备）'
        )
        self.scan_button = QPushButton('检测 DAC 控制接口')
        set_button_role(self.scan_button, "primary")
        self.scan_button.setToolTip(
            '只读检测支持 dac-mode-v1 协议的 USB 控制接口，不会改动设备当前参数或模式'
        )
        source_tag = QLabel('目标设备：顶部所选 USB 设备  |  参考设备：')
        set_label_role(source_tag, "statusNeutral")
        sources.addWidget(source_tag)
        sources.addWidget(self.reference_combo, 1)
        sources.addWidget(self.scan_button)
        top_card_layout.addLayout(sources)

        files = QHBoxLayout()
        files.setSpacing(6)
        project_tag = QLabel('标定工程：')
        set_label_role(project_tag, "statusNeutral")
        self.new_button = QPushButton('新建工程')
        self.new_button.setToolTip('开始新的双相机人工亮度标定工程')
        self.load_button = QPushButton('打开工程')
        self.load_button.setToolTip(
            '加载标定工程 JSON；仅当两台设备身份（含序列号）严格匹配时允许续标，否则只读查看或导出'
        )
        self.save_button = QPushButton('保存工程')
        self.save_button.setToolTip(
            '保存已记录标定点、设备身份、模式会话证据和恢复状态（不会向相机上传 LUT）'
        )
        self.export_button = QPushButton('导出 LUT ZIP')
        set_button_role(self.export_button, "primary")
        self.export_button.setToolTip(
            '17 个节点齐全且单调不减后，以整数四舍五入插值生成 4096 点完整映射表（curve.bin/csv/json）并导出 ZIP；导出后需另行手工部署到相机'
        )
        files.addWidget(project_tag)
        for button in (self.new_button, self.load_button, self.save_button, self.export_button):
            files.addWidget(button)
        files.addStretch(1)
        top_card_layout.addLayout(files)
        configure_group_box(top_group)
        root.addWidget(top_group)

        body = QHBoxLayout()
        body.setSpacing(10)

        images_card = QFrame()
        set_widget_property(images_card, "role", "panelCard")
        images = QVBoxLayout(images_card)
        images.setContentsMargins(10, 10, 10, 10)
        images.setSpacing(6)
        self.image_labels = []
        for title, tip in (
            ('参考设备画面（基准）', '提供画面亮度基准的参考设备实时预览'),
            ('目标设备画面（待标定）', '待建立设定值到 DAC 输出码传递曲线的目标设备实时预览'),
        ):
            heading = QLabel(title)
            set_label_role(heading, "statusNeutral")
            heading.setToolTip(tip)
            images.addWidget(heading)
            label = QLabel('未连接')
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setMinimumSize(240, 110)
            label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            style_video_placeholder(label)
            images.addWidget(label, 1)
            self.image_labels.append(label)
        self.brightness_label = QLabel('整幅平均灰度：参考 —  |  目标 —  |  差值 —')
        set_label_role(self.brightness_label, "metricValue")
        self.brightness_label.setToolTip('实时计算两路预览画面的整幅平均灰度及其差值（目标 − 参考）')
        images.addWidget(self.brightness_label)
        body.addWidget(images_card, 3)

        controls = QVBoxLayout()
        controls.setSpacing(8)
        control_group = QGroupBox("人工亮度标定控制")
        control_card_layout = QVBoxLayout(control_group)

        start_row = QHBoxLayout()
        start_row.setSpacing(6)
        self.begin_button = QPushButton('开始 / 继续人工标定')
        set_button_role(self.begin_button, "success")
        self.begin_button.setToolTip(
            '备份两台原输入与模式，仅将目标设备切入临时恒等映射（y=x）模式；原曲线文件不变'
        )
        self.cancel_button = QPushButton('取消并恢复')
        set_button_role(self.cancel_button, "danger")
        self.cancel_button.setToolTip('停止人工标定，并分别恢复两台设备的原输入与映射模式')
        self.recover_mode_button = QPushButton('恢复正常模式')
        self.recover_mode_button.setToolTip(
            '若检测到异常中断遗留的临时线性模式，手动将两台设备切回正常映射（保留当前输入）'
        )
        start_row.addWidget(self.begin_button, 1)
        start_row.addWidget(self.cancel_button, 1)
        start_row.addWidget(self.recover_mode_button, 1)
        control_card_layout.addLayout(start_row)

        adjust_row = QHBoxLayout()
        adjust_row.setSpacing(6)
        self.point_combo = QComboBox()
        for x in NODE_X:
            self.point_combo.addItem(str(x), x)
        self.point_combo.setMinimumWidth(84)
        self.point_combo.setToolTip(
            '选择固定设定值节点 x（0–4095，17 个节点），作为两台设备共同的逻辑输入基准'
        )
        self.target_spin = QSpinBox()
        self.target_spin.setRange(0, 4095)
        self.target_spin.setMinimumWidth(92)
        self.target_spin.setToolTip(
            '目标设备的实际 DAC 输出码 y（0–4095，非相对调整量）；调节后须点击“应用目标输入”写入设备'
        )
        self.apply_button = QPushButton('应用目标输入')
        set_button_role(self.apply_button, "primary")
        self.apply_button.setMinimumWidth(112)
        self.apply_button.setToolTip('将当前目标输出码 y 写入目标设备并开始稳定等待计时')
        adjust_row.addWidget(QLabel('设定值 x：'))
        adjust_row.addWidget(self.point_combo, 1)
        adjust_row.addWidget(QLabel('目标输出码 y：'))
        adjust_row.addWidget(self.target_spin, 1)
        adjust_row.addWidget(self.apply_button)
        control_card_layout.addLayout(adjust_row)

        self.target_slider = QSlider(Qt.Orientation.Horizontal)
        self.target_slider.setRange(0, 4095)
        self.target_slider.setToolTip('拖动调节目标输出码 y；点击“应用目标输入”后才实际写入设备')
        self.target_slider.valueChanged.connect(self.target_spin.setValue)
        self.target_spin.valueChanged.connect(self.target_slider.setValue)
        control_card_layout.addWidget(self.target_slider)

        measure_row = QHBoxLayout()
        measure_row.setSpacing(6)
        self.settle_spin = QSpinBox()
        self.settle_spin.setRange(0, 30000)
        self.settle_spin.setValue(500)
        self.settle_spin.setSuffix(' ms')
        self.settle_spin.setMinimumWidth(96)
        self.settle_spin.setToolTip('写入设定值或输出码后的稳定等待时长，确保画面反映最新硬件状态')
        self.record_button = QPushButton('记录 / 覆盖此点')
        self.record_button.setMinimumWidth(112)
        self.record_button.setToolTip(
            '需目标输出码已应用回读一致、稳定等待完成且两路均为 2 秒内新画面时才可记录'
        )
        self.finish_button = QPushButton('完成并恢复')
        set_button_role(self.finish_button, "success")
        self.finish_button.setMinimumWidth(112)
        self.finish_button.setToolTip(
            '验证 17 个节点齐全且传递曲线单调不减，随后恢复两台设备原始输入与模式'
        )
        measure_row.addWidget(QLabel('稳定等待：'))
        measure_row.addWidget(self.settle_spin, 1)
        measure_row.addWidget(self.record_button)
        measure_row.addWidget(self.finish_button)
        control_card_layout.addLayout(measure_row)
        configure_group_box(control_group)
        controls.addWidget(control_group)

        data_card = QFrame()
        set_widget_property(data_card, "role", "panelCard")
        data_layout = QVBoxLayout(data_card)
        data_layout.setContentsMargins(10, 8, 10, 8)
        data_layout.setSpacing(6)

        self.table = QTableWidget(17, 4)
        self.table.setHorizontalHeaderLabels(['设定值 x', '目标输出码 y', '参考亮度', '目标亮度'])
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(24)
        for row, x in enumerate(NODE_X):
            item = QTableWidgetItem(str(x))
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 0, item)
        self.table.setMinimumHeight(124)
        data_layout.addWidget(self.table, 3)

        plot_title = QLabel('传递曲线预览（非设备活动 LUT 读回；虚线为 y=x 恒等映射参考）')
        set_label_role(plot_title, "muted")
        data_layout.addWidget(plot_title)
        self.figure = Figure(figsize=(4, 2.0), tight_layout=True)
        self.plot = FigureCanvasQTAgg(self.figure)
        self.plot.setMinimumHeight(112)
        self.plot.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        data_layout.addWidget(self.plot, 2)
        controls.addWidget(data_card, 1)
        body.addLayout(controls, 4)
        root.addLayout(body, 1)

        self.status = QLabel('仅支持双 USB；请先“检测 DAC 控制接口”，再选定目标和参考设备并点击顶部“打开设备”。')
        set_label_role(self.status, "infoBanner")
        self.status.setToolTip(
            '导出的 LUT ZIP 不会自动部署到相机；17 点之间采用整数四舍五入插值；无唯一序列号的设备不可跨连接续标。'
        )
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.scan_button.clicked.connect(self.scan)
        self.begin_button.clicked.connect(self.begin)
        self.recover_mode_button.clicked.connect(self.recover_modes)
        self.cancel_button.clicked.connect(self.cancel)
        self.finish_button.clicked.connect(self.finish)
        self.apply_button.clicked.connect(self.adjust)
        self.target_spin.valueChanged.connect(lambda _: self.refresh())
        self.record_button.clicked.connect(self.record)
        self.point_combo.activated.connect(self.select_point)
        self.table.cellClicked.connect(lambda row, column: self.choose_row(row))
        self.new_button.clicked.connect(self.new_project)
        self.load_button.clicked.connect(self.load_project)
        self.save_button.clicked.connect(self.save_project)
        self.export_button.clicked.connect(self.export)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.setInterval(50)
        self.media_devices = QMediaDevices(self)
        self.media_devices.videoInputsChanged.connect(self.check_devices)
        self.set_cameras([])
        self.render_project()
        self.refresh()

    @property
    def active(self):
        return self.session is not None and self.session.active

    @property
    def connected(self):
        return bool(self.previews)

    @property
    def busy(self):
        return self.job is not None

    def set_cameras(self, cameras):
        if self.connected or self.active or self.busy:
            return
        selected = self.reference_combo.currentData()
        selected_id = bytes(selected.id()) if selected is not None else None
        self.reference_combo.clear()
        self.reference_combo.addItem('请选择参考设备', None)
        for camera in cameras:
            identity = bytes(camera.id()).decode()
            self.reference_combo.addItem(f'{camera.description()} [{hashlib.sha256(identity.encode()).hexdigest()[:8]}]', camera)
            self.reference_combo.setItemData(self.reference_combo.count() - 1, identity, Qt.ItemDataRole.ToolTipRole)
            if bytes(camera.id()) == selected_id:
                self.reference_combo.setCurrentIndex(self.reference_combo.count() - 1)

    def _run(self, action, done=None):
        if self.busy:
            return
        previous_session, was_active = self.session, self.active
        self.job = ControlJob(action, self)
        def complete():
            job, self.job = self.job, None
            if job.error:
                self.status.setText(job.error)
                if (self.session is not None and not self.session.active
                        and (was_active or self.session is not previous_session)):
                    self.fault = True
                    self._show_restore(self.session.stop())
                    self.status.setText(job.error + '；' + self.status.text())
                    self._close_streams()
            elif done:
                done(job.result)
            job.deleteLater()
            if self.fault and self.active:
                self.cancel()
            self.refresh()
        self.job.finished.connect(complete)
        self.job.start()
        self.refresh()

    def scan(self):
        if self.active or self.connected or self.busy:
            return
        self.catalog = []
        self.status.setText('只读检测 DAC 控制接口……')
        def done(devices):
            self.catalog = devices
            self.status.setText(f'发现 {len(devices)} 个 DAC 模式接口；需支持 dac-mode-v1 的固件，旧固件请升级。')
        self._run(discover_devices, done)

    def open_target(self, camera):
        if self.connected or self.busy or self.active:
            return
        reference = self.reference_combo.currentData()
        if reference is None or camera is None:
            raise ValueError('请选择顶部目标 USB 设备和本页参考设备')
        if bytes(camera.id()) == bytes(reference.id()):
            raise ValueError('目标与参考不能为同一设备')
        target_info = match_device(bytes(camera.id()).decode(), self.catalog)
        reference_info = match_device(bytes(reference.id()).decode(), self.catalog)
        if (target_info.endpoint == reference_info.endpoint
                or target_info.attachment == reference_info.attachment
                or (target_info.serial_identity is not None
                    and target_info.serial_identity == reference_info.serial_identity)):
            raise ValueError('两路设备身份重复或关联到同一USB设备，不能安全开始标定')
        self.connections = [SetpointConnection(target_info), SetpointConnection(reference_info)]
        self.fault = False
        self.samples.clear()
        self._opened_at = time.monotonic()
        try:
            for device in (reference, camera):
                preview = CameraPreview(device, self)
                preview.failed.connect(self.connection_lost)
                self.previews.append(preview)
                preview.start()
                if self.fault:
                    raise RuntimeError('画面打开失败，请检查设备后重新检测')
        except Exception:
            self._close_streams()
            raise
        self.timer.start()
        self.status.setText('正在打开两路画面；开始时将查询模式并将目标临时切为线性，不修改曲线文件。')
        self.refresh()

    def poll(self):
        for i, preview in enumerate(self.previews):
            packet = preview.take_latest()
            if packet is not None:
                image, sample = packet
                self.samples[i] = sample
                self.image_labels[i].setPixmap(QPixmap.fromImage(image).scaled(
                    self.image_labels[i].size(), Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation))
        if self.connected:
            now = time.monotonic()
            if ((len(self.samples) < 2 and now - self._opened_at > 5)
                    or (self.active and any(now - s.captured_at > 2 for s in self.samples.values()))):
                self.connection_lost('超过等待时间未收到两路新画面')
                return
            fresh = self.fresh_samples()
            if fresh:
                reference, target = self.samples[0].mean, self.samples[1].mean
                self.brightness_label.setText(
                    f'整幅平均灰度：参考 {reference:.3f}  |  目标 {target:.3f}  |  差值 {target-reference:+.3f}'
                )
            else:
                self.brightness_label.setText('整幅平均灰度：等待两路新画面 / 画面已过期（禁止记录）')
        self.record_button.setEnabled(self.can_record())

    def can_record(self):
        return (self.active and not self.busy and not self.fault and self.fresh_samples()
                and self.target_spin.value() == self.session.y)

    def fresh_samples(self):
        now = time.monotonic()
        return (len(self.samples) == 2 and all(0 <= now - s.captured_at <= 2 for s in self.samples.values())
                and (not self.active or all(s.captured_at >= self.session.ready_at for s in self.samples.values())))

    def recover_modes(self):
        if self.busy or self.active or not self.connections:
            return
        if QMessageBox.question(self, '恢复正常模式',
                '将两台设备切回正常映射，保留当前输入，不修改曲线文件。输出亮度可能改变。是否继续？'
                ) != QMessageBox.StandardButton.Yes:
            return
        def action():
            errors = []
            for label, device in zip(('目标', '参考'), self.connections):
                try:
                    device.write_mode(NORMAL)
                    if mode(device.read_mode()) != NORMAL:
                        raise ValueError('模式读回不一致')
                except Exception as error:
                    errors.append(f'{label}模式恢复失败：{error}')
            if errors:
                raise RuntimeError('；'.join(errors))
        self._run(action, lambda _: self.status.setText(
            '两台正常模式已读回确认；输入保持不变，未修改曲线文件。'))

    def begin(self):
        if self.busy or self.active or not self.connected or self.fault:
            return
        if not self.fresh_samples():
            self.status.setText('需要两路新画面才能开始')
            return
        target, reference = self.connections
        if self.project is not None:
            try:
                self.project.require_devices(target.identity, reference.identity)
            except ValueError as error:
                QMessageBox.warning(self, '不能续标', str(error))
                return
        answer = QMessageBox.question(self, '标定前提确认',
            '程序将查询两台模式，仅将目标临时切为线性 y=x；不删除或覆盖曲线文件。\n'
            '请确认两台曝光/增益固定、场景稳定，且没有其他程序控制相机；续标条件须一致。\n'
            '完成或取消时恢复输入与模式。强制退出可能遗留线性模式；不上传LUT。是否开始？')
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self.project is None:
            self.project = CalibrationProject(target.identity, reference.identity)
        self.dirty = True
        settle = self.settle_spin.value() / 1000
        x = self.point_combo.currentData()
        def action():
            try:
                self.session = ManualSession(self.project, target, reference, confirmed=True, settle_seconds=settle)
            except SessionStartError as error:
                self.session = error.session
                raise
            if self.fault:
                self.session.stop()
                raise RuntimeError('画面已断开，开始操作取消')
            self.session.select(x)
        self._run(action, lambda _: self._selected())

    def _selected(self):
        if self.active:
            self.target_spin.setValue(self.session.y)
            self.status.setText('已验证：目标线性 / 参考正常。手动调整目标输入，等待新画面后记录。')

    def choose_row(self, row):
        if self.busy:
            return
        self.point_combo.setCurrentIndex(row)
        if self.active:
            self.select_point()

    def select_point(self, *_):
        if not self.active or self.busy or self.fault:
            return
        x = self.point_combo.currentData()
        self._run(lambda: self.session.select(x), lambda _: self._selected())

    def adjust(self):
        if not self.active or self.busy or self.fault:
            return
        y = self.target_spin.value()
        self._run(lambda: self.session.adjust(y), lambda _: self._selected())

    def record(self):
        if not self.can_record():
            return
        reference, target = self.samples[0], self.samples[1]
        self._run(lambda: self.session.record(reference, target), lambda _: self._recorded())

    def _recorded(self):
        self.dirty = True
        self.status.setText(f'已记录 {len(self.project.points)}/17；可返回任意点覆盖，下降点需人工修正。')
        self.render_project()

    def _show_restore(self, errors):
        self.dirty = True
        if errors:
            self.fault = True
            self.status.setText('输入或模式恢复失败；设备状态未知，请检查连接并恢复正常模式。')
            QMessageBox.warning(self, '输入或模式恢复失败', '\n'.join(errors))
        else:
            self.status.setText('标定停止；两台原输入与模式已读回确认。请保存工程或导出有效LUT。')

    def cancel(self):
        if self.busy or not self.active:
            return
        def done(errors):
            self._show_restore(errors)
            if self.fault:
                self._close_streams()
        self._run(self.session.stop, done)

    def finish(self):
        if not self.active or self.busy:
            return
        try:
            self.project.lut()
        except ValueError as error:
            QMessageBox.warning(self, '尚不能完成', str(error))
            return
        self.cancel()

    def connection_lost(self, text):
        self.catalog = []
        self.fault = True
        self.status.setText('画面连接失败/断开：' + text)
        self._close_streams()
        if not self.busy and self.active:
            self.cancel()
        self.refresh()

    def check_devices(self):
        if self.connected:
            ids = {bytes(d.id()).decode() for d in QMediaDevices.videoInputs()}
            if any(p.device_id not in ids for p in self.previews):
                self.connection_lost('设备已移除')

    def _close_streams(self):
        self.catalog = []
        self.timer.stop()
        previews, self.previews = self.previews, []
        for preview in previews:
            preview.close()
            preview.deleteLater()
        self.samples.clear()
        for label in self.image_labels:
            label.clear()
            label.setText('未连接')
        self.brightness_label.setText('整幅平均灰度：参考 —  |  目标 —  |  差值 —')

    def close_connection(self):
        if self.active or self.busy:
            return False
        self._close_streams()
        for connection in self.connections:
            connection.close()
        self.connections.clear()
        # Routing-only identities are invalid after disconnect, even within
        # this process: re-detect before reconnecting a potentially replaced unit.
        self.catalog = []
        self.refresh()
        return True

    def confirm_close(self):
        if self.busy:
            QMessageBox.information(self, '正在控制设备', '请等待当前操作和输入、模式恢复完成，再关闭。')
            return False
        if self.active:
            if QMessageBox.question(self, '结束标定', '取消标定并恢复两台原输入与模式？完成后请再次关闭。') == QMessageBox.StandardButton.Yes:
                self.cancel()
            return False
        return self.confirm_discard()

    def confirm_discard(self):
        if not self.dirty:
            return True
        answer = QMessageBox.question(self, '未保存标定工程', '是否保存当前工程？',
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Save:
            return self.save_project()
        return answer == QMessageBox.StandardButton.Discard

    def new_project(self):
        if self.active or self.busy or not self.confirm_discard():
            return
        self.project = self.path = None
        self.dirty = False
        self.render_project()
        self.refresh()

    def load_project(self):
        if self.active or self.busy or not self.confirm_discard():
            return
        path, _ = QFileDialog.getOpenFileName(self, '打开标定工程', '', 'JSON (*.json)')
        if not path:
            return
        try:
            project = CalibrationProject.load(Path(path))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '打开失败', str(error))
            return
        self.project, self.path, self.dirty = project, Path(path), False
        self.status.setText('已加载历史点；续标需匹配原设备并重新确认条件，旧点不等于本次验证。')
        self.render_project()
        self.refresh()

    def save_project(self):
        if self.project is None or self.busy:
            return False
        path, _ = QFileDialog.getSaveFileName(self, '保存标定工程', str(self.path or 'dac-project.json'), 'JSON (*.json)')
        if not path:
            return False
        try:
            self.project.save(Path(path))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '保存失败', str(error))
            return False
        self.path, self.dirty = Path(path), False
        return True

    def export(self):
        if self.project is None or self.active or self.busy:
            return
        try:
            data = self.project.export_bundle()
            path, _ = QFileDialog.getSaveFileName(self, '导出 LUT（不会上传设备）', 'dac-lut.zip', 'ZIP (*.zip)')
            if path:
                atomic_write(Path(path), data)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '导出失败', str(error))

    def render_project(self):
        points = {p.x: p for p in self.project.points} if self.project else {}
        for row, x in enumerate(NODE_X):
            p = points.get(x)
            values = (
                (str(p.y), f'{p.reference_mean:.3f}', f'{p.target_mean:.3f}')
                if p else ('', '', '')
            )
            for column, value in enumerate(values, 1):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, column, item)
        self.figure.clear()
        ax = self.figure.add_subplot(111)
        ax.set(xlim=(0, 4095), ylim=(0, 4095))
        ax.set_xlabel('设定值 x', fontproperties=self.chart_font)
        ax.set_ylabel('输出码 y', fontproperties=self.chart_font)
        ax.grid(True, alpha=0.25)
        ax.plot([0, 4095], [0, 4095], '--', color='#94a3b8', linewidth=0.9)
        if points:
            ax.scatter(list(points), [p.y for p in points.values()], s=18, color='#2563eb', zorder=3)
            try:
                ax.plot(range(4096), self.project.lut(), color='#2563eb', linewidth=1.3)
            except ValueError:
                pass
        self.plot.draw_idle()

    def refresh(self):
        idle = not self.active and not self.busy
        self.reference_combo.setEnabled(idle and not self.connected)
        self.scan_button.setEnabled(idle and not self.connected)
        self.begin_button.setEnabled(idle and self.connected and not self.fault)
        self.recover_mode_button.setEnabled(idle and bool(self.connections))
        self.cancel_button.setEnabled(self.active and not self.busy)
        self.finish_button.setEnabled(self.active and not self.busy)
        for widget in (self.point_combo, self.target_spin, self.target_slider, self.apply_button):
            widget.setEnabled(self.active and not self.busy and not self.fault)
        self.settle_spin.setEnabled(idle)
        self.table.setEnabled(not self.busy)
        self.new_button.setEnabled(idle)
        self.load_button.setEnabled(idle)
        self.save_button.setEnabled(self.project is not None and not self.busy)
        self.export_button.setEnabled(self.project is not None and idle)
        self.record_button.setEnabled(self.can_record())
        self.state_changed.emit()
