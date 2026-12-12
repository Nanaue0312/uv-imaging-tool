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

from noise_detect.camera.resolutions import camera_device_resolutions
from noise_detect.config import MODULE_DAC_CALIB, default_output_directory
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

    def __init__(self, parent=None, *, output_root: Path | None = None):
        super().__init__(parent)
        self.output_root = Path(output_root) if output_root is not None else (default_output_directory() / MODULE_DAC_CALIB)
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
        self._reference_resolution_selections: dict[str, tuple[int, int] | None] = {}
        self._reference_resolution_error = ''
        self._actual_resolutions: dict[int, tuple[int, int]] = {}
        self.chart_font = chinese_font_properties()
        if self.styleSheet() == "":
            apply_theme(self)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 8, 0, 0)
        root.setSpacing(8)

        top_group = QGroupBox("双相机配置与标定工程")
        top_card_layout = QVBoxLayout(top_group)

        sources = QHBoxLayout()
        sources.setSpacing(6)
        self.reference_combo = QComboBox()
        self.reference_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.reference_combo.setMinimumContentsLength(18)
        self.reference_combo.setToolTip(
            '选择提供画面亮度基准的参考设备（不可与顶部所选目标设备为同一台物理设备）'
        )
        self.scan_button = QPushButton('检测 DAC 控制接口')
        set_button_role(self.scan_button, "primary")
        self.scan_button.setToolTip(
            '以只读方式检测支持 dac-mode-v1 协议的 USB 控制接口，不会更改设备当前参数或工作模式'
        )
        source_tag = QLabel('参考设备：')
        set_label_role(source_tag, "statusNeutral")
        sources.addWidget(source_tag)
        sources.addWidget(self.reference_combo, 1)
        sources.addWidget(self.scan_button)
        top_card_layout.addLayout(sources)

        ref_res_row = QHBoxLayout()
        ref_res_row.setSpacing(6)
        ref_res_tag = QLabel('视频分辨率：')
        set_label_role(ref_res_tag, "statusNeutral")
        self.reference_resolution_combo = QComboBox()
        self.reference_resolution_combo.addItem('设备默认', None)
        self.reference_resolution_combo.setMinimumWidth(120)
        self.reference_resolution_combo.setToolTip(
            '仅列出当前参考设备声明支持的预览分辨率；须在打开设备前设定。'
        )
        self.reference_resolution_status = QLabel()
        set_label_role(self.reference_resolution_status, "muted")
        self.reference_resolution_status.setWordWrap(True)
        ref_res_row.addWidget(ref_res_tag)
        ref_res_row.addWidget(self.reference_resolution_combo)
        ref_res_row.addWidget(self.reference_resolution_status, 1)
        top_card_layout.addLayout(ref_res_row)

        files = QHBoxLayout()
        files.setSpacing(6)
        project_tag = QLabel('标定工程：')
        set_label_role(project_tag, "statusNeutral")
        self.new_button = QPushButton('新建工程')
        self.new_button.setToolTip('新建双相机人工亮度标定工程')
        self.load_button = QPushButton('打开工程')
        self.load_button.setToolTip(
            '加载标定工程文件（JSON）；仅当两台设备身份（含序列号）严格匹配时方可继续标定，否则仅支持只读查看或导出'
        )
        self.save_button = QPushButton('保存工程')
        self.save_button.setToolTip(
            '保存已记录的标定点、设备身份、模式会话记录及恢复状态（不会向相机写入完整映射表）'
        )
        self.export_button = QPushButton('导出 LUT (ZIP)')
        set_button_role(self.export_button, "primary")
        self.export_button.setToolTip(
            '当 17 个设定值节点齐全且传递曲线单调不减时，以整数四舍五入插值生成 4096 点完整映射表（LUT，含 curve.bin/csv/json）并导出为 ZIP 压缩包；导出后需另行部署至相机'
        )
        files.addWidget(project_tag)
        for button in (self.new_button, self.load_button, self.save_button, self.export_button):
            files.addWidget(button)
        files.addSpacing(6)
        self.output_dir_label = QLabel()
        set_label_role(self.output_dir_label, "muted")
        self._refresh_output_dir_label()
        files.addWidget(self.output_dir_label, 1)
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
        self.preview_resolution_labels = []
        for title, tip in (
            ('参考设备实时画面（亮度基准）', '提供画面亮度基准的参考设备实时预览画面'),
            ('目标设备实时画面（待标定）', '待建立设定值至 DAC 输出码传递曲线的目标设备实时预览画面'),
        ):
            header_row = QHBoxLayout()
            header_row.setSpacing(6)
            heading = QLabel(title)
            set_label_role(heading, "statusNeutral")
            heading.setToolTip(tip)
            res_label = QLabel('分辨率：未连接')
            set_label_role(res_label, "muted")
            res_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            header_row.addWidget(heading)
            header_row.addWidget(res_label, 1)
            images.addLayout(header_row)
            label = QLabel('未连接')
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setMinimumSize(240, 110)
            label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            style_video_placeholder(label)
            images.addWidget(label, 1)
            self.image_labels.append(label)
            self.preview_resolution_labels.append(res_label)
        self.brightness_label = QLabel('整幅平均灰度：参考 —  |  目标 —  |  差值 —')
        set_label_role(self.brightness_label, "metricValue")
        self.brightness_label.setToolTip('实时统计两路预览画面的整幅平均灰度及其差值（目标设备 − 参考设备）')
        images.addWidget(self.brightness_label)
        body.addWidget(images_card, 3)

        controls = QVBoxLayout()
        controls.setSpacing(8)
        control_group = QGroupBox("人工亮度标定控制")
        control_card_layout = QVBoxLayout(control_group)

        start_row = QHBoxLayout()
        start_row.setSpacing(6)
        self.begin_button = QPushButton('开始 / 继续标定')
        set_button_role(self.begin_button, "success")
        self.begin_button.setToolTip(
            '备份两台设备的原始设定值与映射模式，仅将目标设备临时切换为恒等映射（y = x）；不会修改设备原有曲线文件'
        )
        self.cancel_button = QPushButton('取消并恢复')
        set_button_role(self.cancel_button, "danger")
        self.cancel_button.setToolTip('中止本次人工亮度标定，并将两台设备恢复至原始输入与映射模式')
        self.recover_mode_button = QPushButton('恢复正常模式')
        self.recover_mode_button.setToolTip(
            '若设备因异常中断遗留临时线性模式，可手动将两台设备恢复为正常映射模式（保留当前输入值）'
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
            '选择待标定的固定设定值节点 x（0–4095，共 17 个节点），作为双设备共同的逻辑输入坐标'
        )
        self.target_spin = QSpinBox()
        self.target_spin.setRange(0, 4095)
        self.target_spin.setMinimumWidth(92)
        self.target_spin.setToolTip(
            '设置实际作用于目标设备 DAC 的输出码 y（0–4095，非相对调整量）；调节后须点击“应用输出码”写入设备'
        )
        self.apply_button = QPushButton('应用输出码')
        set_button_role(self.apply_button, "primary")
        self.apply_button.setMinimumWidth(112)
        self.apply_button.setToolTip('将当前输出码 y 写入目标设备，并开始稳定等待计时')
        adjust_row.addWidget(QLabel('设定值 x：'))
        adjust_row.addWidget(self.point_combo, 1)
        adjust_row.addWidget(QLabel('输出码 y：'))
        adjust_row.addWidget(self.target_spin, 1)
        adjust_row.addWidget(self.apply_button)
        control_card_layout.addLayout(adjust_row)

        self.target_slider = QSlider(Qt.Orientation.Horizontal)
        self.target_slider.setRange(0, 4095)
        self.target_slider.setToolTip('拖动滑块调节目标设备的输出码 y；需点击“应用输出码”后方可写入设备')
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
        self.settle_spin.setToolTip('写入设定值或输出码后的稳定等待时长，以确保采样画面充分反映硬件最新状态')
        self.record_button = QPushButton('记录 / 更新标定点')
        self.record_button.setMinimumWidth(112)
        self.record_button.setToolTip(
            '仅当输出码已成功写入且回读一致、稳定等待完成，且两路均具备 2 秒内的有效新画面时，方可记录当前标定点'
        )
        self.finish_button = QPushButton('完成并恢复')
        set_button_role(self.finish_button, "success")
        self.finish_button.setMinimumWidth(112)
        self.finish_button.setToolTip(
            '校验 17 个设定值节点齐全且传递曲线单调不减后，恢复两台设备的原始输入与映射模式'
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
        self.table.setHorizontalHeaderLabels(['设定值 x', '输出码 y', '参考亮度', '目标亮度'])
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

        plot_title = QLabel('传递曲线预览（根据已记录标定点插值绘制，非设备活动 LUT 读回；虚线为 y = x 恒等映射参考）')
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

        self.status = QLabel('人工亮度标定仅支持双 USB 设备：请先点击“检测 DAC 控制接口”，随后在顶部与本页分别选定目标设备与参考设备，并点击顶部“打开设备”。')
        set_label_role(self.status, "infoBanner")
        self.status.setToolTip(
            '说明：导出的完整映射表（LUT）压缩包不会自动部署至相机；相邻标定点间采用整数四舍五入插值；缺乏唯一序列号的设备不支持跨连接继续标定。'
        )
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.reference_combo.currentIndexChanged.connect(self._reference_camera_changed)
        self.reference_resolution_combo.currentIndexChanged.connect(self._reference_resolution_selected)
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

    @staticmethod
    def _camera_key(camera) -> str:
        return bytes(camera.id()).decode('utf-8', errors='replace')

    def set_cameras(self, cameras):
        if self.connected or self.active or self.busy:
            return
        selected = self.reference_combo.currentData()
        selected_id = bytes(selected.id()) if selected is not None else None
        blocked = self.reference_combo.blockSignals(True)
        self.reference_combo.clear()
        self.reference_combo.addItem('请选择参考设备', None)
        for camera in cameras:
            identity = self._camera_key(camera)
            self.reference_combo.addItem(f'{camera.description()} [{hashlib.sha256(identity.encode()).hexdigest()[:8]}]', camera)
            self.reference_combo.setItemData(self.reference_combo.count() - 1, identity, Qt.ItemDataRole.ToolTipRole)
            if bytes(camera.id()) == selected_id:
                self.reference_combo.setCurrentIndex(self.reference_combo.count() - 1)
        self.reference_combo.blockSignals(blocked)
        self._refresh_reference_resolutions()
        self.refresh()

    def _reference_camera_changed(self, *_):
        self._refresh_reference_resolutions()
        self.refresh()

    def _refresh_reference_resolutions(self) -> None:
        camera = self.reference_combo.currentData()
        key = self._camera_key(camera) if camera is not None else None
        choice = self._reference_resolution_selections.get(key) if key is not None else None
        blocked = self.reference_resolution_combo.blockSignals(True)
        self.reference_resolution_combo.clear()
        self.reference_resolution_combo.addItem('设备默认', None)
        self._reference_resolution_error = ''
        if camera is not None:
            try:
                for size in camera_device_resolutions(camera):
                    self.reference_resolution_combo.addItem(f'{size[0]} × {size[1]}', size)
            except ValueError as error:
                self._reference_resolution_error = str(error)
        index = next(
            (i for i in range(self.reference_resolution_combo.count())
             if self.reference_resolution_combo.itemData(i) == choice),
            0,
        )
        self.reference_resolution_combo.setCurrentIndex(index)
        self.reference_resolution_combo.blockSignals(blocked)
        if key is not None and index == 0 and choice is not None:
            self._reference_resolution_selections[key] = None

    def _reference_resolution_selected(self, *_):
        camera = self.reference_combo.currentData()
        if camera is not None:
            self._reference_resolution_selections[self._camera_key(camera)] = (
                self.reference_resolution_combo.currentData()
            )
        self._update_resolution_displays()

    def _format_preview_resolution_status(self, index: int) -> tuple[str, str]:
        if not self.connected or index >= len(self.previews):
            return '分辨率：未连接', 'muted'
        preview = self.previews[index]
        requested = getattr(preview, 'requested_resolution', None)
        selected = getattr(preview, 'selected_resolution', None)
        matched = getattr(preview, 'resolution_matched', True)
        actual = self._actual_resolutions.get(index) or getattr(preview, 'actual_resolution', None)
        if actual is not None:
            w, h = actual
            if requested is not None and (not matched or actual != requested):
                return f'实际：{w} × {h}（未采用所选 {requested[0]} × {requested[1]}）', 'statusWarning'
            if requested is not None:
                return f'实际：{w} × {h}（已匹配所选）', 'statusSuccess'
            return f'实际：{w} × {h}（设备默认）', 'statusSuccess'
        if requested is not None and not matched:
            fallback = f'，已回退 {selected[0]} × {selected[1]}' if selected else ''
            return f'请求 {requested[0]} × {requested[1]} 未匹配{fallback}', 'statusWarning'
        if requested is not None:
            return f'已请求：{requested[0]} × {requested[1]}（等待画面）', 'muted'
        if selected is not None:
            return f'预设：{selected[0]} × {selected[1]}（设备默认，等待画面）', 'muted'
        return '设备默认（等待画面）', 'muted'

    def _update_resolution_displays(self) -> None:
        for index, label in enumerate(self.preview_resolution_labels):
            text, role = self._format_preview_resolution_status(index)
            label.setText(text)
            set_label_role(label, role)
        if self.connected and self.previews:
            preview = self.previews[0]
            requested = getattr(preview, 'requested_resolution', None)
            selected = getattr(preview, 'selected_resolution', None)
            matched = getattr(preview, 'resolution_matched', True)
            actual = self._actual_resolutions.get(0) or getattr(preview, 'actual_resolution', None)
            if actual is not None:
                w, h = actual
                if requested is not None and (not matched or actual != requested):
                    text = f'当前实际：{w} × {h}；设备未采用所选 {requested[0]} × {requested[1]}，请改选或检查设备。'
                    role = 'statusWarning'
                elif requested is not None:
                    text = f'当前实际：{w} × {h}（已采用所选分辨率）；关闭设备后可更改。'
                    role = 'statusSuccess'
                else:
                    text = f'当前实际：{w} × {h}（设备默认）；关闭设备后可更改。'
                    role = 'statusSuccess'
            elif requested is not None and not matched:
                fallback = f'（已回退至 {selected[0]} × {selected[1]}）' if selected else ''
                text = f'设备未声明所选 {requested[0]} × {requested[1]}{fallback}，等待首帧画面；关闭设备后可更改。'
                role = 'statusWarning'
            elif requested is not None:
                text = f'已请求 {requested[0]} × {requested[1]}，正在等待首帧画面；关闭设备后可更改。'
                role = 'muted'
            else:
                text = '正在使用设备默认预览格式，等待首帧画面；关闭设备后可更改。'
                role = 'muted'
        elif self.active or self.busy:
            text = '设备控制操作进行中，暂不可更改参考设备分辨率。'
            role = 'muted'
        elif self.reference_combo.currentData() is None:
            text = '请先选择参考设备；打开设备前可预设预览分辨率。'
            role = 'muted'
        elif self._reference_resolution_error:
            text = self._reference_resolution_error
            role = 'statusWarning'
        else:
            text = '请在打开设备前选择参考设备预览分辨率（默认由程序自动选取适用格式）。'
            role = 'muted'
        self.reference_resolution_status.setText(text)
        set_label_role(self.reference_resolution_status, role)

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
        self.status.setText('正在以只读方式检测 DAC 控制接口……')
        def done(devices):
            self.catalog = devices
            self.status.setText(
                f'已检测到 {len(devices)} 个 DAC 控制接口（设备固件需支持 dac-mode-v1 协议，旧版本固件请先升级）。'
            )
        self._run(discover_devices, done)

    def open_target(self, camera, target_resolution: tuple[int, int] | None = None):
        if self.connected or self.busy or self.active:
            return
        reference = self.reference_combo.currentData()
        if reference is None or camera is None:
            raise ValueError('请先在顶部选择目标 USB 设备，并在本页选择参考设备。')
        if bytes(camera.id()) == bytes(reference.id()):
            raise ValueError('目标设备与参考设备不可为同一台相机。')
        target_info = match_device(bytes(camera.id()).decode(), self.catalog)
        reference_info = match_device(bytes(reference.id()).decode(), self.catalog)
        if (target_info.endpoint == reference_info.endpoint
                or target_info.attachment == reference_info.attachment
                or (target_info.serial_identity is not None
                    and target_info.serial_identity == reference_info.serial_identity)):
            raise ValueError('所选两路设备身份重复或关联至同一 USB 物理设备，无法安全开展标定。')
        reference_resolution = self.reference_resolution_combo.currentData()
        self.connections = [SetpointConnection(target_info), SetpointConnection(reference_info)]
        self.fault = False
        self.samples.clear()
        self._actual_resolutions.clear()
        self._opened_at = time.monotonic()
        try:
            for device, resolution in ((reference, reference_resolution), (camera, target_resolution)):
                preview = CameraPreview(device, self, resolution=resolution)
                preview.failed.connect(self.connection_lost)
                self.previews.append(preview)
                preview.start()
                if self.fault:
                    raise RuntimeError('视频预览打开失败，请检查设备连接后重新检测接口。')
        except Exception:
            self._close_streams()
            for connection in self.connections:
                connection.close()
            self.connections.clear()
            raise
        self.timer.start()
        mismatches = [
            name for name, preview in zip(('参考设备', '目标设备'), self.previews)
            if getattr(preview, 'requested_resolution', None) is not None
            and not getattr(preview, 'resolution_matched', True)
        ]
        if mismatches:
            self.status.setText(
                f'正在建立双路画面预览（{"、".join(mismatches)}未匹配到所选分辨率，已回退至默认预览格式）；'
                '开始标定时将查询设备模式并仅将目标设备临时切换为恒等映射，不会修改曲线文件。'
            )
        else:
            self.status.setText(
                '正在建立双路画面预览；开始标定时将查询设备模式并仅将目标设备临时切换为恒等映射，不会修改曲线文件。'
            )
        self.refresh()

    def poll(self):
        resolution_updated = False
        for i, preview in enumerate(self.previews):
            packet = preview.take_latest()
            if packet is not None:
                image, sample = packet
                self.samples[i] = sample
                actual = getattr(preview, 'actual_resolution', None)
                if actual is None and not image.isNull():
                    actual = (image.width(), image.height())
                if actual is not None and self._actual_resolutions.get(i) != actual:
                    self._actual_resolutions[i] = actual
                    resolution_updated = True
                self.image_labels[i].setPixmap(QPixmap.fromImage(image).scaled(
                    self.image_labels[i].size(), Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation))
        if resolution_updated:
            self._update_resolution_displays()
        if self.connected:
            now = time.monotonic()
            if ((len(self.samples) < 2 and now - self._opened_at > 5)
                    or (self.active and any(now - s.captured_at > 2 for s in self.samples.values()))):
                self.connection_lost('超时未接收到两路有效视频画面。')
                return
            fresh = self.fresh_samples()
            if fresh:
                reference, target = self.samples[0].mean, self.samples[1].mean
                self.brightness_label.setText(
                    f'整幅平均灰度：参考 {reference:.3f}  |  目标 {target:.3f}  |  差值 {target-reference:+.3f}'
                )
            else:
                self.brightness_label.setText('整幅平均灰度：正在等待两路有效画面（画面过期时禁止记录）')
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
        if QMessageBox.question(
                self,
                '恢复正常模式',
                '即将把两台设备切换回正常映射模式，保留当前输入值，不修改设备曲线文件（切换后画面输出亮度可能发生变化）。是否确认继续？',
                ) != QMessageBox.StandardButton.Yes:
            return
        def action():
            errors = []
            for label, device in zip(('目标', '参考'), self.connections):
                try:
                    device.write_mode(NORMAL)
                    if mode(device.read_mode()) != NORMAL:
                        raise ValueError('模式回读校验不一致')
                except Exception as error:
                    errors.append(f'{label}设备模式恢复失败：{error}')
            if errors:
                raise RuntimeError('；'.join(errors))
        self._run(action, lambda _: self.status.setText(
            '两台设备已恢复正常映射模式并完成回读确认；当前输入保持不变，未修改曲线文件。'))

    def begin(self):
        if self.busy or self.active or not self.connected or self.fault:
            return
        if not self.fresh_samples():
            self.status.setText('需先获取两路有效的实时画面，方可开始标定。')
            return
        target, reference = self.connections
        if self.project is not None:
            try:
                self.project.require_devices(target.identity, reference.identity)
            except ValueError as error:
                QMessageBox.warning(self, '无法继续标定', str(error))
                return
        answer = QMessageBox.question(
            self,
            '标定前确认',
            '程序将查询两台设备的当前模式，并仅将目标设备临时切换为恒等映射（y = x），不会删除或覆盖设备内的曲线文件。\n'
            '请确认两台相机的曝光与增益已固定、测试场景保持稳定，且无其他程序占用相机控制权（继续标定须保持相同条件）。\n'
            '标定完成或取消后将自动恢复原始输入与模式；异常强退可能遗留临时线性模式。本流程不会向相机上传 LUT。是否确认开始？',
        )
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
                raise RuntimeError('设备画面已断开，已取消开始标定操作。')
            self.session.select(x)
        self._run(action, lambda _: self._selected())

    def _selected(self):
        if self.active:
            self.target_spin.setValue(self.session.y)
            self.status.setText(
                '模式校验通过（目标设备：恒等映射 / 参考设备：正常模式）。请调节目标设备输出码，待稳定并获取新画面后记录标定点。'
            )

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
        self.status.setText(
            f'已记录 {len(self.project.points)} / 17 个标定点；可随时切回任意设定值节点重新标定，若存在下降点（违反单调不减）须进行人工修正。'
        )
        self.render_project()

    def _show_restore(self, errors):
        self.dirty = True
        if errors:
            self.fault = True
            self.status.setText('原始输入或映射模式恢复失败，设备当前状态未知；请检查设备连接并手动执行“恢复正常模式”。')
            QMessageBox.warning(self, '恢复设备状态失败', '\n'.join(errors))
        else:
            self.status.setText('标定已结束，两台设备的原始输入与映射模式均已完成回读确认；请及时保存标定工程或导出完整映射表（LUT）。')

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
            QMessageBox.warning(self, '尚未满足完成条件', str(error))
            return
        self.cancel()

    def connection_lost(self, text):
        self.catalog = []
        self.fault = True
        self.status.setText('视频预览连接异常或已断开：' + text)
        self._close_streams()
        if not self.busy and self.active:
            self.cancel()
        self.refresh()

    def check_devices(self):
        if self.connected:
            ids = {bytes(d.id()).decode() for d in QMediaDevices.videoInputs()}
            if any(p.device_id not in ids for p in self.previews):
                self.connection_lost('设备已断开或移除')

    def _close_streams(self):
        self.catalog = []
        self.timer.stop()
        previews, self.previews = self.previews, []
        for preview in previews:
            preview.close()
            preview.deleteLater()
        self.samples.clear()
        self._actual_resolutions.clear()
        for label in self.image_labels:
            label.clear()
            label.setText('未连接')
        self.brightness_label.setText('整幅平均灰度：参考 —  |  目标 —  |  差值 —')
        self._update_resolution_displays()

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
            QMessageBox.information(self, '设备操作进行中', '请等待当前设备控制及状态恢复操作完成后，再关闭窗口。')
            return False
        if self.active:
            if QMessageBox.question(
                self,
                '确认结束标定',
                '当前正在进行人工亮度标定，是否立即取消并恢复两台设备的原始输入与映射模式？（待恢复完成后请再次关闭窗口）',
            ) == QMessageBox.StandardButton.Yes:
                self.cancel()
            return False
        return self.confirm_discard()

    def confirm_discard(self):
        if not self.dirty:
            return True
        answer = QMessageBox.question(self, '未保存标定工程', '当前标定工程存在未保存的更改，是否在关闭前保存？',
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

    def set_output_root(self, root: Path) -> None:
        self.output_root = Path(root)
        self._refresh_output_dir_label()

    def _refresh_output_dir_label(self) -> None:
        self.output_dir_label.setText(f'保存目录：{self.output_root}')
        self.output_dir_label.setToolTip(f'DAC 工程与 LUT 压缩包默认保存目录：{self.output_root}')

    def load_project(self):
        if self.active or self.busy or not self.confirm_discard():
            return
        start = str(self.output_root) if self.output_root.exists() else (
            str(self.output_root.parent) if self.output_root.parent.exists() else ''
        )
        path, _ = QFileDialog.getOpenFileName(self, '打开标定工程', start, 'JSON 文件 (*.json)')
        if not path:
            return
        try:
            project = CalibrationProject.load(Path(path))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, '打开工程失败', str(error))
            return
        self.project, self.path, self.dirty = project, Path(path), False
        self.status.setText('已加载历史标定工程；继续标定须匹配原设备身份并重新确认实验条件，历史数据不代表本次实测验证结果。')
        self.render_project()
        self.refresh()

    def save_project(self):
        if self.project is None or self.busy:
            return False
        try:
            self.output_root.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        default_path = str(self.path or (self.output_root / 'dac-project.json'))
        path, _ = QFileDialog.getSaveFileName(self, '保存标定工程', default_path, 'JSON 文件 (*.json)')
        if not path:
            return False
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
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
            try:
                self.output_root.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            default_path = str(self.output_root / 'dac-lut.zip')
            path, _ = QFileDialog.getSaveFileName(self, '导出完整映射表（不会上传至设备）', default_path, 'ZIP 压缩包 (*.zip)')
            if path:
                Path(path).parent.mkdir(parents=True, exist_ok=True)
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
        self.reference_resolution_combo.setEnabled(
            idle and not self.connected
            and self.reference_combo.currentData() is not None
            and not self._reference_resolution_error
            and self.reference_resolution_combo.count() > 1
        )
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
        self._update_resolution_displays()
        self.state_changed.emit()
