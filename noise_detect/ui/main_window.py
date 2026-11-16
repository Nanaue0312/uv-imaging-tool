from __future__ import annotations

import ctypes
import hashlib
import math
import sys
from pathlib import Path
if sys.platform == "win32":
    from ctypes import wintypes

import numpy as np  # type: ignore[import-not-found]
from PySide6.QtCore import QTimer, Qt, Slot  # type: ignore[import-not-found]
from PySide6.QtGui import (  # type: ignore[import-not-found]
    QCloseEvent,
    QImage,
    QPixmap,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (  # type: ignore[import-not-found]
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QSpinBox,
    QTabWidget,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from noise_detect.camera.accelerated_capture import DecodeInfo
from noise_detect.camera.capture_worker import (
    CaptureWorker,
    VideoDevice,
    VideoSource,
    probe_video_devices,
)
from noise_detect.camera.resolutions import _identity, supported_resolutions
from noise_detect.camera.video_analysis_worker import (
    VideoAnalysisProgress,
    VideoAnalysisWorker,
)
from noise_detect.config import AppConfig
from noise_detect.models import DetectionSettings, UsbPuControlSettings
from noise_detect.recording.result_loader import (  # type: ignore[import-not-found]
    load_recording,
)
from noise_detect.recording.session import RecordingSession
from noise_detect.recording.background import BackgroundRecorder
from noise_detect.ui.marker_panel import MarkerPanel
from noise_detect.ui.dac_panel import DacPanel
from PySide6.QtMultimedia import QCameraDevice, QMediaDevices
from noise_detect.ui.results_dialog import ResultsDialog  # type: ignore[import-not-found]


USB_PU_CONTROL_UI_SPECS = (
    ("brightness", "亮度"), ("contrast", "对比度"),
    ("saturation", "饱和度"), ("hue", "色调"),
    ("sharpness", "锐度"), ("gamma", "Gamma"), ("gain", "增益"),
    ("backlight_compensation", "背光补偿"),
    ("white_balance_temperature", "白平衡色温"),
)


if sys.platform == "win32":
    class _DEV_BROADCAST_DEVICEINTERFACE_W(ctypes.Structure):
        _fields_ = [
            ("dbcc_size", wintypes.DWORD),
            ("dbcc_devicetype", wintypes.DWORD),
            ("dbcc_reserved", wintypes.DWORD),
            ("dbcc_classguid", ctypes.c_byte * 16),
            ("dbcc_name", wintypes.WCHAR * 1),
        ]


class _RefreshingComboBox(QComboBox):
    def __init__(self, before_popup=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._before_popup = before_popup

    def showPopup(self) -> None:
        if self._before_popup is not None:
            self._before_popup()
        super().showPopup()


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("UV Image工具集")
        self._active_tab = 0
        self._cached_video_devices = []
        self._cached_dac_cameras = []
        self._video_devices_stale = False
        self._device_selections = {}
        self._usb_resolution_selections: dict[str, tuple[int, int] | None] = {}
        self._usb_resolution_error = ''
        self.resize(1180, 650)

        self.config = AppConfig.load()
        self.worker: CaptureWorker | None = None
        self.analysis_worker: VideoAnalysisWorker | None = None
        self.active_source: VideoSource | None = None
        self.session: RecordingSession | None = None
        self.recorder: BackgroundRecorder | None = None
        self._recording_stopping = False
        self._closing_window = False
        self._display_detection = None
        self._display_arrays = None
        self.resolution: tuple[int, int] | None = None
        self.source_fps = 0.0
        self._fps_samples: list[float] = []
        self.last_results_path: Path | None = None
        self.usb_pu_control_checks: dict[str, QCheckBox] = {}
        self.usb_pu_control_spins: dict[str, QDoubleSpinBox] = {}
        self._updating_usb_pu_controls = False

        self._build_ui()
        self._apply_settings(self.config.detection)
        self.export_spot_coordinates_check.setChecked(
            self.config.export_spot_coordinates
        )
        self._reset_usb_pu_capabilities()
        self._apply_usb_pu_controls(self.config.usb_pu_controls)
        self.output_path_label.setText(str(self.config.output_directory))
        self._connect_signals()
        self.dac_panel.state_changed.connect(self._update_controls)
        self._hotplug_followups: list[int] = []
        self._device_notification_handle: int | None = None
        self.device_hotplug_timer = QTimer(self)
        self.device_hotplug_timer.setSingleShot(True)
        self.device_hotplug_timer.setInterval(250)
        self.device_hotplug_timer.timeout.connect(self._run_hotplug_refresh)
        self.media_devices = QMediaDevices(self)
        self.media_devices.videoInputsChanged.connect(
            self._schedule_device_hotplug_refresh
        )
        self._refresh_devices()
        self._update_controls()

        self.elapsed_timer = QTimer(self)
        self.elapsed_timer.setInterval(50)
        self.elapsed_timer.timeout.connect(self._update_elapsed_time)

        self.usb_pu_apply_timer = QTimer(self)
        self.usb_pu_apply_timer.setSingleShot(True)
        self.usb_pu_apply_timer.setInterval(200)
        self.usb_pu_apply_timer.timeout.connect(self._send_usb_pu_controls)
        self.preview_timer = QTimer(self)
        self.preview_timer.setInterval(33)
        self.preview_timer.timeout.connect(self._poll_preview)
        self.preview_timer.start()

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        device_group = QGroupBox("视频源连接")
        device_rows = QVBoxLayout(device_group)
        device_layout = QHBoxLayout()
        device_rows.addLayout(device_layout)
        self.source_combo = QComboBox()
        self.source_combo.addItem("USB 视频设备", "usb")
        self.source_combo.addItem("RTSP 流", "rtsp")
        self.usb_source_label = QLabel("USB 设备：")
        self.device_combo = _RefreshingComboBox(self._refresh_devices)
        self.refresh_button = QPushButton("刷新设备")
        self.rtsp_url_edit = QLineEdit()
        self.rtsp_url_edit.setPlaceholderText("rtsp://服务器地址/流路径")
        self.rtsp_url_edit.setVisible(False)
        self.open_button = QPushButton("打开设备")
        self.close_button = QPushButton("关闭设备")
        self.output_button = QPushButton("选择输出目录")
        self.output_path_label = QLabel()
        self.output_path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.start_button = QPushButton("开始记录")
        self.stop_button = QPushButton("停止记录")
        self.view_results_button = QPushButton("加载记录")
        self.view_results_button.setToolTip(
            "加载保存的 session.json 或 spot_counts.csv 并重新显示折线图"
        )
        device_layout.addWidget(QLabel("来源："))
        device_layout.addWidget(self.source_combo)
        device_layout.addWidget(self.usb_source_label)
        device_layout.addWidget(self.device_combo, 1)
        device_layout.addWidget(self.refresh_button)
        device_layout.addWidget(self.rtsp_url_edit, 1)
        device_layout.addWidget(self.open_button)
        device_layout.addWidget(self.close_button)
        self.usb_resolution_panel = QWidget()
        resolution_layout = QHBoxLayout(self.usb_resolution_panel)
        resolution_layout.setContentsMargins(0, 0, 0, 0)
        self.usb_resolution_panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.usb_resolution_combo = QComboBox()
        self.usb_resolution_combo.addItem('设备默认', None)
        self.usb_resolution_combo.setToolTip('仅列出当前设备声明支持的尺寸；驱动实际返回的画面尺寸以状态为准。')
        self.usb_resolution_status = QLabel()
        self.usb_resolution_status.setWordWrap(True)
        resolution_layout.addWidget(QLabel('USB 分辨率（监测）：'))
        resolution_layout.addWidget(self.usb_resolution_combo)
        resolution_layout.addWidget(self.usb_resolution_status, 1)
        device_rows.addWidget(self.usb_resolution_panel)
        root.addWidget(device_group)

        recording_group = QGroupBox("监测记录")
        recording_layout = QHBoxLayout(recording_group)
        recording_layout.addWidget(self.output_button)
        recording_layout.addWidget(self.output_path_label, 1)
        recording_layout.addWidget(self.start_button)
        recording_layout.addWidget(self.stop_button)
        recording_layout.addWidget(self.view_results_button)

        analysis_group = QGroupBox("视频文件分析")
        analysis_layout = QHBoxLayout(analysis_group)
        self.analyze_video_button = QPushButton("选择视频并分析")
        self.analyze_video_button.setToolTip(
            "使用当前检测参数逐帧分析视频，自动保存 CSV、带框图片和会话记录"
        )
        self.cancel_analysis_button = QPushButton("停止分析并保存")
        self.analysis_progress = QProgressBar()
        self.analysis_progress.setRange(0, 100)
        self.analysis_progress.setValue(0)
        self.analysis_file_label = QLabel("未选择视频")
        analysis_layout.addWidget(self.analyze_video_button)
        analysis_layout.addWidget(self.cancel_analysis_button)
        analysis_layout.addWidget(self.analysis_file_label, 1)
        analysis_layout.addWidget(self.analysis_progress, 1)
        monitor = QWidget()
        monitor_layout = QVBoxLayout(monitor)
        monitor_layout.setContentsMargins(6, 6, 6, 6)
        monitor_layout.setSpacing(6)
        monitor_layout.addWidget(recording_group)
        monitor_layout.addWidget(analysis_group)

        content_layout = QHBoxLayout()
        self.video_label = QLabel("请打开 USB 相机或采集卡")
        self.video_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video_label.setMinimumSize(480, 260)
        self.video_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.video_label.setStyleSheet(
            "QLabel { background: #111827; color: #d1d5db; border: 1px solid #374151; }"
        )
        content_layout.addWidget(self.video_label, 8)

        side_layout = QVBoxLayout()
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(8)
        status_group = QGroupBox("运行状态")
        status_form = QFormLayout(status_group)
        self.device_status_label = QLabel("未连接")
        self.record_status_label = QLabel("未记录")
        self.elapsed_label = QLabel("00:00:00.000")
        self.frame_label = QLabel("0")
        self.spot_count_label = QLabel("0")
        self.fps_label = QLabel("0.0")
        status_form.addRow("设备状态：", self.device_status_label)
        status_form.addRow("记录状态：", self.record_status_label)
        status_form.addRow("记录时长：", self.elapsed_label)
        status_form.addRow("记录帧数：", self.frame_label)
        status_form.addRow("当前光斑数：", self.spot_count_label)
        status_form.addRow("处理帧率：", self.fps_label)
        side_layout.addWidget(status_group)

        settings_group = QGroupBox("检测参数")
        settings_form = QFormLayout(settings_group)
        self.threshold_spin = self._make_spin(0, 255)
        self.min_area_spin = self._make_spin(1, 10_000_000)
        self.max_area_spin = self._make_spin(1, 10_000_000)
        self.blur_spin = self._make_spin(1, 31, step=2)
        self.morph_spin = self._make_spin(1, 31, step=2)
        settings_form.addRow("白色阈值：", self.threshold_spin)
        settings_form.addRow("最小光斑面积：", self.min_area_spin)
        settings_form.addRow("最大光斑面积：", self.max_area_spin)
        settings_form.addRow("模糊核大小：", self.blur_spin)
        settings_form.addRow("形态学核大小：", self.morph_spin)
        self.show_marker_boxes_check = QCheckBox("显示")
        self.show_marker_boxes_check.setChecked(True)
        self.show_marker_boxes_check.setToolTip(
            "关闭后隐藏实时预览中的检测框和编号，保存的逐帧画面也不显示标记框"
        )
        settings_form.addRow("画面标记框：", self.show_marker_boxes_check)
        self.export_spot_coordinates_check = QCheckBox("输出到 CSV")
        self.export_spot_coordinates_check.setToolTip(
            "开启后在 CSV 的 spot_coordinates 字段写入每帧光斑中心坐标，格式为 JSON 数组 [[x, y], ...]"
        )
        settings_form.addRow("光斑坐标：", self.export_spot_coordinates_check)
        settings_buttons = QHBoxLayout()
        self.save_settings_button = QPushButton("保存参数")
        self.reset_settings_button = QPushButton("恢复默认")
        settings_buttons.addWidget(self.save_settings_button)
        settings_buttons.addWidget(self.reset_settings_button)
        settings_form.addRow(settings_buttons)
        side_layout.addWidget(settings_group)

        self.usb_pu_controls_group = QGroupBox("USB 相机 PU 控制")
        self.usb_pu_controls_group.setToolTip(
            "仅 USB 相机可用；打开设备时只读取，不自动写入保存的 PU 参数。"
            "手动调整后才应用，是否生效取决于相机和驱动支持。"
        )
        usb_pu_form = QFormLayout(self.usb_pu_controls_group)
        for key, label in USB_PU_CONTROL_UI_SPECS:
            apply_check = QCheckBox("应用")
            value_spin = self._make_control_spin(0, 0, 1, 0)
            row = QHBoxLayout()
            row.addWidget(apply_check)
            row.addWidget(value_spin, 1)
            usb_pu_form.addRow(f"{label}：", row)
            self.usb_pu_control_checks[key] = apply_check
            self.usb_pu_control_spins[key] = value_spin
        usb_pu_buttons = QHBoxLayout()
        self.refresh_usb_pu_button = QPushButton("读取当前")
        self.clear_usb_pu_button = QPushButton("清空应用")
        usb_pu_buttons.addWidget(self.refresh_usb_pu_button)
        usb_pu_buttons.addWidget(self.clear_usb_pu_button)
        usb_pu_form.addRow(usb_pu_buttons)
        self.usb_pu_status_label = QLabel()
        self.usb_pu_status_label.setWordWrap(True)
        usb_pu_form.addRow(self.usb_pu_status_label)
        side_layout.addStretch(1)
        side_panel = QWidget()
        side_panel.setLayout(side_layout)
        side_scroll = QScrollArea()
        side_scroll.setWidget(side_panel)
        side_scroll.setWidgetResizable(True)
        side_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        side_scroll.setMinimumWidth(300)
        content_layout.addWidget(side_scroll, 2)
        monitor_layout.addLayout(content_layout, 1)
        self.tabs = QTabWidget()
        self.tabs.addTab(monitor, "噪声监测")
        self.marker_panel = MarkerPanel()
        self.tabs.addTab(self.marker_panel, "画面缺陷标记")
        self.dac_panel = DacPanel()
        self.tabs.addTab(self.dac_panel, "DAC 曲线标定")
        shared = QHBoxLayout()
        shared.addWidget(self.tabs, 1)
        usb_scroll = QScrollArea()
        self.usb_scroll = usb_scroll
        usb_scroll.setWidgetResizable(True)
        usb_panel = QWidget()
        usb_layout = QVBoxLayout(usb_panel)
        usb_layout.setContentsMargins(0, 0, 0, 0)
        usb_layout.setSpacing(0)
        usb_layout.addWidget(self.usb_pu_controls_group)
        usb_layout.addStretch(1)
        usb_scroll.setWidget(usb_panel)
        usb_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        usb_scroll.setMaximumWidth(300)
        shared.addWidget(usb_scroll)
        root.addLayout(shared, 1)
        self.decode_status_label = QLabel("解码状态：未知（OpenCV 后端不提供活动硬解证据）")
        root.addWidget(self.decode_status_label)
        self.setMinimumSize(760, 0)

        # Controls keep their natural height. Extra vertical space belongs to
        # the video/canvas or the bottom of a sidebar, not above form rows.
        for group in (device_group, recording_group, analysis_group, status_group, settings_group,
                      self.usb_pu_controls_group):
            group.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            group.layout().setContentsMargins(8, 6, 8, 8)
            group.layout().setSpacing(6)
        for form in (status_form, settings_form, usb_pu_form):
            form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            form.setVerticalSpacing(6)
            form.setHorizontalSpacing(8)

        self.setCentralWidget(central)
        self.statusBar().showMessage("就绪")

    @staticmethod
    def _make_spin(minimum: int, maximum: int, step: int = 1) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setSingleStep(step)
        return spin

    @staticmethod
    def _make_control_spin(
        minimum: float,
        maximum: float,
        step: float,
        decimals: int,
    ) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(minimum, maximum)
        spin.setSingleStep(step)
        spin.setDecimals(decimals)
        spin.setKeyboardTracking(False)
        return spin

    def _connect_signals(self) -> None:
        self.tabs.currentChanged.connect(self._tab_changed)
        self.marker_panel.frozen.connect(self._close_camera)
        self.marker_panel.recapture_requested.connect(self._open_camera)
        self.marker_panel.capture_changed.connect(self._set_marker_capture)
        self.source_combo.currentIndexChanged.connect(self._source_changed)
        self.rtsp_url_edit.textChanged.connect(self._update_controls)
        self.device_combo.currentIndexChanged.connect(self._refresh_usb_resolutions)
        self.usb_resolution_combo.currentIndexChanged.connect(self._usb_resolution_selected)
        self.refresh_button.clicked.connect(self._refresh_devices)
        self.open_button.clicked.connect(self._open_camera)
        self.close_button.clicked.connect(self._close_camera)
        self.output_button.clicked.connect(self._choose_output_directory)
        self.start_button.clicked.connect(self._start_recording)
        self.stop_button.clicked.connect(self._stop_recording)
        self.view_results_button.clicked.connect(self._view_frame_results)
        self.analyze_video_button.clicked.connect(self._analyze_video)
        self.cancel_analysis_button.clicked.connect(self._cancel_video_analysis)
        self.show_marker_boxes_check.toggled.connect(
            lambda _checked: self._render_latest_frame()
        )
        self.refresh_usb_pu_button.clicked.connect(self._refresh_usb_pu_controls)
        self.clear_usb_pu_button.clicked.connect(self._clear_usb_pu_controls)
        for key, check in self.usb_pu_control_checks.items():
            check.toggled.connect(
                lambda _checked, key=key: self._usb_pu_controls_changed()
            )
        for key, spin in self.usb_pu_control_spins.items():
            spin.valueChanged.connect(
                lambda _value, key=key: self._usb_pu_spin_changed(key)
            )
        self.save_settings_button.clicked.connect(self._save_settings)
        self.reset_settings_button.clicked.connect(self._reset_settings)
        for spin in self._setting_spins():
            spin.valueChanged.connect(self._settings_changed)

    def _setting_spins(self) -> tuple[QSpinBox, ...]:
        return (
            self.threshold_spin,
            self.min_area_spin,
            self.max_area_spin,
            self.blur_spin,
            self.morph_spin,
        )

    @Slot()
    def _source_changed(self) -> None:
        is_rtsp = self._is_rtsp_source()
        self.usb_source_label.setVisible(not is_rtsp)
        self.device_combo.setVisible(not is_rtsp)
        self.refresh_button.setVisible(not is_rtsp)
        self.rtsp_url_edit.setVisible(is_rtsp)
        if self.worker is None:
            self.video_label.setText(self._video_prompt())
        self._update_controls()

    def _is_rtsp_source(self) -> bool:
        return self.source_combo.currentData() == "rtsp"

    def _video_prompt(self) -> str:
        return (
            "请输入 RTSP 地址并打开视频源"
            if self._is_rtsp_source()
            else "请打开 USB 相机或采集卡"
        )

    def _can_refresh_devices(self) -> bool:
        return not (
            self._is_rtsp_source()
            or self.worker is not None
            or self.analysis_worker is not None
            or self.recorder is not None
            or self.marker_panel.frame_capture is not None
            or self.dac_panel.active
            or self.dac_panel.busy
            or self.dac_panel.connected
        )

    @Slot()
    def _schedule_device_hotplug_refresh(self) -> None:
        if self._can_refresh_devices():
            self._hotplug_followups = [800, 1800]
            self.device_hotplug_timer.start(250)

    @Slot()
    def _run_hotplug_refresh(self) -> None:
        followups = list(self._hotplug_followups)
        self._refresh_devices()
        if followups and self._can_refresh_devices():
            next_delay = followups.pop(0)
            self._hotplug_followups = followups
            self.device_hotplug_timer.start(next_delay)

    @Slot()
    def _refresh_devices(self) -> None:
        # This is called at startup, on hotplug notifications, or by the explicit refresh button.
        if not self._can_refresh_devices():
            return
        self.device_hotplug_timer.stop()
        self._hotplug_followups.clear()
        self._device_selections[self._active_tab == 2] = self.device_combo.currentData()
        self.statusBar().showMessage('正在刷新设备列表……')
        try:
            if self._active_tab != 2:
                video_devices = probe_video_devices()
                video_devices_stale = False
            else:
                video_devices = self._cached_video_devices
                video_devices_stale = True
            dac_cameras = list(QMediaDevices.videoInputs())
        except OSError as error:
            self.statusBar().showMessage(
                f'设备枚举失败，未更新列表；现有列表可能已过期，请重试。原因：{error}'
            )
            return
        self._cached_video_devices = video_devices
        self._video_devices_stale = video_devices_stale
        self._cached_dac_cameras = dac_cameras
        self.dac_panel.set_cameras(self._cached_dac_cameras)
        self._populate_cached_devices()
        count = len(self._cached_dac_cameras) if self._active_tab == 2 else len(self._cached_video_devices)
        self.statusBar().showMessage(
            f'设备列表已刷新（发现 {count} 个 USB 视频设备）；新接入设备将自动刷新或可手动刷新。'
        )

    def _populate_cached_devices(self) -> None:
        dac = self._active_tab == 2
        selected = self._device_selections.get(dac, self._device_selections.get(not dac))
        selected_id = (bytes(selected.id()).decode() if isinstance(selected, QCameraDevice)
                       else getattr(selected, 'unique_id', None))
        normalized_selected_id = _identity(selected_id) if selected_id is not None else None
        self.device_combo.clear()
        matched = False
        if dac:
            self.device_combo.addItem('请选择目标 USB 设备', None)
            for camera in self._cached_dac_cameras:
                identity = bytes(camera.id()).decode()
                self.device_combo.addItem(f'{camera.description()} [{hashlib.sha256(identity.encode()).hexdigest()[:8]}]', camera)
                self.device_combo.setItemData(self.device_combo.count() - 1, identity, Qt.ItemDataRole.ToolTipRole)
                if normalized_selected_id is not None and _identity(identity) == normalized_selected_id:
                    self.device_combo.setCurrentIndex(self.device_combo.count() - 1)
        else:
            for device in self._cached_video_devices:
                self.device_combo.addItem(device.label, device)
                if device == selected or (
                    normalized_selected_id is not None
                    and device.unique_id is not None
                    and _identity(device.unique_id) == normalized_selected_id
                ):
                    self.device_combo.setCurrentIndex(self.device_combo.count() - 1)
                    matched = True
            if not self._cached_video_devices:
                self.device_combo.addItem('未发现 USB 视频设备', None)
            elif not matched:
                self.device_combo.setCurrentIndex(0)
        self._refresh_usb_resolutions()

    def _refresh_usb_resolutions(self) -> None:
        device = self.device_combo.currentData()
        choice = self._usb_resolution_selections.get(device.unique_id) if isinstance(device, VideoDevice) else None
        self.usb_resolution_combo.blockSignals(True)
        self.usb_resolution_combo.clear()
        self.usb_resolution_combo.addItem('设备默认', None)
        self._usb_resolution_error = ''
        if isinstance(device, VideoDevice):
            try:
                for size in supported_resolutions(device, self._cached_dac_cameras):
                    self.usb_resolution_combo.addItem(f'{size[0]} × {size[1]}', size)
            except ValueError as error:
                self._usb_resolution_error = str(error)
        else:
            self._usb_resolution_error = '请选择 USB 相机。'
        index = next((index for index in range(self.usb_resolution_combo.count())
                      if self.usb_resolution_combo.itemData(index) == choice), 0)
        self.usb_resolution_combo.setCurrentIndex(index)
        self.usb_resolution_combo.blockSignals(False)
        self._usb_resolution_selected()

    def _usb_resolution_selected(self) -> None:
        device = self.device_combo.currentData()
        if isinstance(device, VideoDevice) and device.unique_id:
            self._usb_resolution_selections[device.unique_id] = self.usb_resolution_combo.currentData()
        self._update_controls()

    def _can_change_usb_resolution(self) -> bool:
        return (
            self._active_tab == 0 and not self._is_rtsp_source()
            and isinstance(self.device_combo.currentData(), VideoDevice)
            and self.session is None and self.recorder is None
            and self.analysis_worker is None and self.marker_panel.frame_capture is None
            and self.worker is None
        )

    def _update_usb_resolution_status(self) -> None:
        if self._active_tab == 1:
            self.usb_resolution_status.setText('缺陷标记仅支持实际 1920 × 1080；不使用此设置。')
            return
        if self._active_tab == 2:
            self.usb_resolution_status.setText('DAC 使用独立的双路预览设置。')
            return
        if self._is_rtsp_source():
            self.usb_resolution_status.setText('RTSP 分辨率由视频源决定。')
            return
        if (self.worker is not None and self.active_source is not None
                and self.active_source.kind == 'usb' and self.resolution is not None):
            width, height = self.resolution
            requested = self.worker.usb_resolution
            text = f'当前实际：{width} × {height}'
            if requested is not None and requested != self.resolution:
                text += f'；相机未采用所选 {requested[0]} × {requested[1]}，请改选或检查驱动。'
            text += '；关闭设备后可更改。'
            if self._usb_resolution_error:
                text += f'；{self._usb_resolution_error}'
            self.usb_resolution_status.setText(text)
        else:
            self.usb_resolution_status.setText(self._usb_resolution_error or '请在打开设备前选择分辨率。')

    @Slot()
    def _open_camera(self) -> None:
        if self._active_tab == 2:
            try:
                if self._is_rtsp_source():
                    raise ValueError('DAC标定仅支持双USB设备')
                camera = self.device_combo.currentData()
                if not isinstance(camera, QCameraDevice):
                    raise ValueError('请选择目标USB设备')
                self.dac_panel.open_target(camera)
            except (ValueError, RuntimeError) as error:
                QMessageBox.warning(self, '无法打开标定设备', str(error))
            self._update_controls()
            return
        if self.worker is not None or self.analysis_worker is not None or self.session is not None:
            return
        if self._active_tab == 1 and not self.marker_panel.begin_preview():
            return
        try:
            settings = self._current_settings() if self._active_tab == 0 else DetectionSettings()
            source = self._selected_source()
        except (TypeError, ValueError) as error:
            QMessageBox.warning(self, "参数错误", str(error))
            return

        self.usb_pu_apply_timer.stop()
        self._reset_usb_pu_capabilities()
        worker = CaptureWorker(
            source, settings, preview_only=self._active_tab == 1,
            usb_resolution=(self.usb_resolution_combo.currentData()
                            if self._active_tab == 0 and source.kind == 'usb' else None),
        )
        self.marker_panel.source_kind = source.kind
        self.marker_panel.source_identity = (source.device_unique_id if source.kind == 'usb' else source.label)
        worker.camera_opened.connect(self._handle_camera_opened)
        worker.decode_info_ready.connect(self._handle_decode_info)
        worker.usb_pu_controls_ready.connect(self._handle_usb_pu_controls_ready)
        worker.usb_pu_control_error.connect(self._handle_usb_pu_control_error)
        worker.usb_pu_capabilities_ready.connect(self._handle_usb_pu_capabilities)
        worker.camera_error.connect(self._handle_camera_error)
        worker.finished.connect(self._handle_worker_finished)
        self.worker = worker
        self.active_source = source
        worker.start()
        self.device_status_label.setText("正在连接……")
        status_message = (
            "正在连接 RTSP 流……"
            if source.kind == "rtsp"
            else f"正在打开 {source.label}……"
        )
        self.statusBar().showMessage(status_message)
        self._update_controls()

    def _set_marker_capture(self, capture) -> None:
        if self.worker is not None:
            self.worker.set_frame_capture(capture)
        elif capture is not None:
            capture.finish(error='视频源未连接；无法采集。')
        self._update_controls()

    def _selected_source(self) -> VideoSource:
        if self._is_rtsp_source():
            return VideoSource.rtsp(self.rtsp_url_edit.text())
        device = self.device_combo.currentData()
        if not isinstance(device, VideoDevice):
            raise ValueError("请选择一个可用的 USB 相机或采集卡。")
        return VideoSource.usb(
            device.index, device.name, device_unique_id=device.unique_id,
        )

    @Slot()
    def _close_camera(self) -> None:
        self.usb_pu_apply_timer.stop()
        if self._active_tab == 2:
            self.dac_panel.close_connection()
            self._update_controls()
            return
        if self.session is not None:
            self._stop_recording()
        if self.worker is not None:
            self.worker.stop()
            if not self.worker.wait(3000):
                QMessageBox.warning(self, "视频源忙", "视频源仍在关闭，请稍后再试。")
                return
        self._reset_camera_state()

    @Slot(int, int, float)
    def _handle_camera_opened(
        self,
        width: int,
        height: int,
        source_fps: float,
    ) -> None:
        if self.sender() is not None and self.sender() is not self.worker:
            return
        self.source_fps = max(0.0, source_fps)
        self._show_camera_resolution(width, height)
        self.statusBar().showMessage("视频源已打开")
        self._update_controls()

    def _show_camera_resolution(self, width: int, height: int) -> None:
        self.resolution = (width, height)
        fps_text = f"，{self.source_fps:.2f} FPS" if self.source_fps > 0 else ""
        self.device_status_label.setText(f"已连接（{width} × {height}{fps_text}）")
        self._update_usb_resolution_status()

    @Slot(object)
    def _handle_decode_info(self, info: object) -> None:
        if self.sender() is not None and self.sender() is not self.worker:
            return
        if isinstance(info, DecodeInfo):
            self.decode_status_label.setText(info.label)

    def _set_usb_pu_spin_value(self, key: str, value: float) -> None:
        spin = self.usb_pu_control_spins.get(key)
        if spin is None or not spin.isEnabled():
            return
        # Readback must not widen the range reported by the device.
        if not spin.minimum() <= value <= spin.maximum():
            self.usb_pu_status_label.setText(f"{key} 回读值超出设备报告范围，请重新打开设备。")
            return
        blocked = spin.blockSignals(True)
        spin.setValue(value)
        spin.blockSignals(blocked)

    def _reset_usb_pu_capabilities(self) -> None:
        self.usb_pu_status_label.setText("尚未读取设备 PU 范围，参数输入已禁用。")
        self._updating_usb_pu_controls = True
        try:
            for key, _ in USB_PU_CONTROL_UI_SPECS:
                spin = self.usb_pu_control_spins[key]
                spin.setEnabled(False)
                self.usb_pu_control_checks[key].setEnabled(False)
                spin.setDecimals(0)
                spin.setRange(0, 0)
                spin.setSingleStep(1)
                spin.setToolTip("未获得设备范围")
        finally:
            self._updating_usb_pu_controls = False

    @Slot(str)
    def _handle_usb_pu_control_error(self, message: str) -> None:
        if self.sender() is not None and self.sender() is not self.worker:
            return
        self.usb_pu_status_label.setText(message)
        self.statusBar().showMessage(message)

    @Slot(object)
    def _handle_usb_pu_capabilities(self, ranges: object) -> None:
        if self.sender() is not None and self.sender() is not self.worker:
            return
        if not isinstance(ranges, dict):
            return
        self._updating_usb_pu_controls = True
        try:
            for key, spin in self.usb_pu_control_spins.items():
                control = ranges.get(key)
                check = self.usb_pu_control_checks[key]
                available = (control is not None and control.minimum is not None
                             and control.maximum is not None
                             and control.minimum <= control.maximum
                             and control.step is not None and control.step > 0)
                spin.setEnabled(available)
                check.setEnabled(available)
                if not available:
                    # A missing tool/device must not erase saved application flags.
                    if ranges:
                        check.setChecked(False)
                    continue
                spin.setDecimals(0)
                spin.setRange(control.minimum, control.maximum)
                spin.setSingleStep(control.step)
                spin.setToolTip(f"设备范围：{control.minimum}–{control.maximum}；步长：{control.step}")
            self.usb_pu_status_label.setText(
                "已读取设备 PU 范围；未报告有效范围的项已禁用。"
                if any(spin.isEnabled() for spin in self.usb_pu_control_spins.values())
                else "未获得设备 PU 范围，参数输入已禁用。"
            )
        finally:
            self._updating_usb_pu_controls = False

    @Slot(object)
    def _handle_usb_pu_controls_ready(self, values: object) -> None:
        if self.sender() is not None and self.sender() is not self.worker:
            return
        if not isinstance(values, dict):
            return
        try:
            settings = UsbPuControlSettings.from_dict(
                {str(key): value for key, value in values.items()}
            )
        except ValueError:
            return
        self._updating_usb_pu_controls = True
        try:
            for key, value in settings.active_values().items():
                self._set_usb_pu_spin_value(key, value)
        finally:
            self._updating_usb_pu_controls = False

    @Slot()
    def _refresh_usb_pu_controls(self) -> None:
        worker = self.worker
        if (
            worker is None
            or not worker.isRunning()
            or self.active_source is None
            or self.active_source.kind != "usb"
        ):
            self.statusBar().showMessage("请先打开 USB 相机再读取 PU 参数")
            return
        worker.refresh_usb_pu_controls()
        self.statusBar().showMessage("正在读取 USB 相机 PU 参数……")

    @Slot()
    def _clear_usb_pu_controls(self) -> None:
        self._apply_usb_pu_controls(UsbPuControlSettings())
        self._usb_pu_controls_changed()
        self.statusBar().showMessage("已清空 USB PU 参数应用项")

    def _current_usb_pu_controls(self) -> UsbPuControlSettings:
        values: dict[str, float] = {}
        for key, check in self.usb_pu_control_checks.items():
            if check.isEnabled() and check.isChecked():
                values[key] = self.usb_pu_control_spins[key].value()
        return UsbPuControlSettings.from_dict(values)

    def _apply_usb_pu_controls(self, settings: UsbPuControlSettings) -> None:
        values = settings.active_values()
        self._updating_usb_pu_controls = True
        try:
            for key, check in self.usb_pu_control_checks.items():
                checked = key in values
                blocked = check.blockSignals(True)
                check.setChecked(checked)
                check.blockSignals(blocked)
                if checked:
                    self._set_usb_pu_spin_value(key, values[key])
        finally:
            self._updating_usb_pu_controls = False

    def _usb_pu_spin_changed(self, key: str) -> None:
        if self._updating_usb_pu_controls:
            return
        check = self.usb_pu_control_checks.get(key)
        if check is not None and not check.isChecked():
            blocked = check.blockSignals(True)
            check.setChecked(True)
            check.blockSignals(blocked)
        self._usb_pu_controls_changed()

    def _usb_pu_controls_changed(self) -> None:
        if self._updating_usb_pu_controls:
            return
        try:
            settings = self._current_usb_pu_controls()
        except ValueError as error:
            QMessageBox.warning(self, "USB PU 参数错误", str(error))
            return
        self.config.usb_pu_controls = settings
        if self._has_running_usb_camera():
            if settings.active_values():
                self.usb_pu_apply_timer.start()
                self.statusBar().showMessage("USB PU 参数将在停止调整后应用")
            else:
                self.usb_pu_apply_timer.stop()
                if self.worker is not None:
                    self.worker.update_usb_pu_controls(settings)

    def _has_running_usb_camera(self) -> bool:
        return (
            self.worker is not None
            and self.worker.isRunning()
            and self.active_source is not None
            and self.active_source.kind == "usb"
        )

    @Slot()
    def _send_usb_pu_controls(self) -> None:
        if self._active_tab == 2:
            return
        if not self._has_running_usb_camera() or self.worker is None:
            return
        try:
            settings = self._current_usb_pu_controls()
        except ValueError as error:
            QMessageBox.warning(self, "USB PU 参数错误", str(error))
            return
        self.worker.update_usb_pu_controls(settings)
        self.statusBar().showMessage("已发送 USB PU 控制参数")

    @staticmethod
    def _as_rgb_frame(frame: object) -> np.ndarray | None:
        image_array = np.ascontiguousarray(np.asarray(frame, dtype=np.uint8))
        if image_array.ndim != 3 or image_array.shape[2] != 3:
            return None
        return image_array

    @staticmethod
    def _pixmap_from_rgb_frame(image_array: np.ndarray) -> QPixmap:
        height, width, _ = image_array.shape
        bytes_per_line = image_array.strides[0]
        image = QImage(
            image_array.data,
            width,
            height,
            bytes_per_line,
            QImage.Format.Format_RGB888,
        ).copy()
        return QPixmap.fromImage(image)

    @Slot(object, object, int, float, object)
    def _handle_frame(
        self,
        plain_frame: object,
        annotated_frame: object,
        spot_count: int,
        fps: float,
        spot_coordinates: tuple[tuple[float, float], ...] = (),
    ) -> None:
        plain_array = self._as_rgb_frame(plain_frame)
        annotated_array = self._as_rgb_frame(annotated_frame)
        if plain_array is None or annotated_array is None:
            return
        if plain_array.shape != annotated_array.shape:
            return

        self._display_detection = None
        self._display_arrays = (plain_array, annotated_array)
        self._render_latest_frame()
        self.spot_count_label.setText(str(spot_count))
        self.fps_label.setText(f"{fps:.1f} FPS")
        if math.isfinite(fps) and fps > 0:
            self._fps_samples.append(fps)
            del self._fps_samples[:-30]

    @Slot(str)
    def _handle_camera_error(self, message: str) -> None:
        if self.sender() is not None and self.sender() is not self.worker:
            return
        QMessageBox.critical(self, "视频源错误", message)
        if self.session is not None:
            self._stop_recording()
        self.statusBar().showMessage(message)

    @Slot()
    def _handle_worker_finished(self) -> None:
        if self.sender() is not None and self.sender() is not self.worker:
            return
        if self.session is not None:
            self._stop_recording()
        self._reset_camera_state()

    def _reset_camera_state(self) -> None:
        self.usb_pu_apply_timer.stop()
        self._reset_usb_pu_capabilities()
        worker = self.worker
        self.worker = None
        if worker is not None:
            worker.deleteLater()
        self.resolution = None
        self.source_fps = 0.0
        self._fps_samples.clear()
        self.active_source = None
        self.device_status_label.setText("未连接")
        self.decode_status_label.setText('解码状态：未连接')
        self.fps_label.setText("0.0")
        self.video_label.setPixmap(QPixmap())
        self.video_label.setText(self._video_prompt())
        self._display_detection = None
        self._display_arrays = None
        self.marker_panel.clear_preview()
        self.statusBar().showMessage("视频源已关闭")
        self._update_controls()

    @Slot()
    def _start_recording(self) -> None:
        if self.worker is None or not self.worker.isRunning():
            QMessageBox.warning(self, "无法记录", "请先打开视频源。")
            return
        try:
            settings = self._current_settings()
            source_fps = self.source_fps
            if source_fps <= 0 and self._fps_samples:
                sorted_samples = sorted(self._fps_samples)
                middle = len(sorted_samples) // 2
                if len(sorted_samples) % 2:
                    source_fps = sorted_samples[middle]
                else:
                    source_fps = (
                        sorted_samples[middle - 1] + sorted_samples[middle]
                    ) / 2
                self.source_fps = source_fps
            session = RecordingSession(
                self.config.output_directory,
                settings,
                source_fps=source_fps,
                export_spot_coordinates=self.export_spot_coordinates_check.isChecked(),
                record_video=True,
            )
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "无法开始记录", str(error))
            return
        self.session = session
        self._recording_stopping = False
        self.recorder = BackgroundRecorder(
            session, device=self.active_source.label if self.active_source else '相机',
            resolution=self.resolution,
        )
        self.recorder.finished.connect(self._recording_finished)
        self.recorder.start()
        self.worker.set_recorder(self.recorder, annotated=self.show_marker_boxes_check.isChecked())

        self.last_results_path = None
        self.record_status_label.setText("正在记录")
        self.elapsed_label.setText("00:00:00.000")
        self.frame_label.setText("0")
        self.elapsed_timer.start()
        self.statusBar().showMessage(f"正在记录到 {session.output_directory}")
        self._update_controls()

    @Slot()
    def _stop_recording(self) -> None:
        if self.recorder is None:
            return
        if self.worker is not None:
            self.worker.set_recorder(None)
        self._recording_stopping = True
        self.recorder.finish()
        self.record_status_label.setText('正在排空记录队列……')
        self._update_controls()

    @Slot()
    def _recording_finished(self) -> None:
        recorder = self.recorder
        if recorder is None or recorder.isRunning():
            return
        if self.sender() is not None and self.sender() is not recorder:
            return
        if self.worker is not None:
            self.worker.set_recorder(None)
        self.recorder = None
        self.session = None
        self._recording_stopping = False
        self.elapsed_timer.stop()
        summary = recorder.summary
        self.record_status_label.setText('记录不完整' if recorder.error else '已停止')
        self.frame_label.setText(str(recorder.written_count))
        if summary is not None:
            self.last_results_path = summary.csv_path
            self.elapsed_label.setText(self._format_duration(summary.duration_seconds))
            self.statusBar().showMessage(f'记录已保存到 {summary.output_directory}')
        self._update_controls()
        if recorder.error and not self._closing_window:
            QMessageBox.warning(self, '记录错误', recorder.error)
        if summary is not None and recorder.session.records and not self._closing_window:
            ResultsDialog(recorder.session.records, summary.output_directory, self,
                          duration_seconds=summary.duration_seconds,
                          source_fps=recorder.session.source_fps).exec()
        recorder.deleteLater()

    @Slot()
    def _analyze_video(self) -> None:
        if self.worker is not None or self.analysis_worker is not None:
            return
        try:
            settings = self._current_settings()
        except ValueError as error:
            QMessageBox.warning(self, "参数错误", str(error))
            return
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "选择需要分析的视频",
            "",
            "视频文件 (*.mp4 *.avi *.mov *.mkv *.m4v *.wmv *.mpg *.mpeg *.ts *.webm);;所有文件 (*)",
        )
        if not selected:
            return
        worker = VideoAnalysisWorker(
            Path(selected),
            self.config.output_directory,
            settings,
            show_marker_boxes=self.show_marker_boxes_check.isChecked(),
            export_spot_coordinates=self.export_spot_coordinates_check.isChecked(),
        )
        worker.finished.connect(self._handle_analysis_finished)
        self.analysis_worker = worker
        self.analysis_file_label.setText(Path(selected).name)
        self.analysis_file_label.setToolTip(selected)
        self.analysis_progress.setRange(0, 0)
        self.analysis_progress.setFormat("正在读取视频……")
        self.record_status_label.setText("正在分析视频")
        self.device_status_label.setText("视频文件")
        self.frame_label.setText("0")
        self.spot_count_label.setText("0")
        self.elapsed_label.setText("00:00:00.000")
        self.last_results_path = None
        self.statusBar().showMessage("正在逐帧分析视频并生成检测记录……")
        self._update_controls()
        worker.start()

    @Slot()
    def _cancel_video_analysis(self) -> None:
        if self.analysis_worker is not None:
            self.analysis_worker.stop()
            self.cancel_analysis_button.setEnabled(False)
            self.record_status_label.setText("正在停止并保存……")

    @Slot(object)
    def _handle_analysis_progress(self, progress: VideoAnalysisProgress) -> None:
        if self.analysis_worker is None:
            return
        if progress.total_frames > 0:
            self.analysis_progress.setRange(0, progress.total_frames)
            self.analysis_progress.setValue(
                min(progress.processed_frames, progress.total_frames)
            )
            self.analysis_progress.setFormat(
                f"{progress.processed_frames} / {progress.total_frames} 帧（%p%）"
            )
        else:
            self.analysis_progress.setFormat(f"已分析 {progress.processed_frames} 帧")
        self.frame_label.setText(str(progress.processed_frames))
        self.elapsed_label.setText(self._format_duration(progress.elapsed_seconds))
        self._handle_frame(
            progress.detection.plain_frame,
            progress.detection.annotated_frame,
            progress.detection.spot_count,
            progress.processing_fps,
            progress.detection.spot_coordinates,
        )

    @Slot()
    def _handle_analysis_finished(self) -> None:
        worker = self.analysis_worker
        if worker is None:
            return
        latest = worker.take_latest()
        if latest is not None:
            self._handle_analysis_progress(latest)
        self.analysis_worker = None
        result, error = worker.result, worker.error
        worker.deleteLater()
        self._fps_samples.clear()
        self._update_controls()
        if self.analysis_progress.maximum() == 0:
            self.analysis_progress.setRange(0, 100)
            self.analysis_progress.setValue(0)
        state = (
            "分析失败" if error else
            "已停止（部分记录）" if result is not None and result.status == "cancelled"
            else "分析完成"
        )
        self.record_status_label.setText(state)
        self.analysis_progress.setFormat(state)
        self.device_status_label.setText("未连接")
        if result is not None:
            summary = result.summary
            self.last_results_path = summary.csv_path
            self.elapsed_label.setText(self._format_duration(summary.duration_seconds))
            self.frame_label.setText(str(summary.total_frames))
            if result.status == "completed":
                self.analysis_progress.setRange(0, 100)
                self.analysis_progress.setValue(100)
            self.statusBar().showMessage(f"{state}，记录已保存到 {summary.output_directory}")
        else:
            self.statusBar().showMessage(error or state)
        if error:
            saved_message = (
                f"\n已保留 {result.summary.total_frames} 帧记录：{result.summary.output_directory}"
                if result is not None else ""
            )
            QMessageBox.critical(self, "视频分析失败", error + saved_message)
        if result is not None and result.records:
            ResultsDialog(
                result.records,
                result.summary.output_directory,
                self,
                duration_seconds=result.summary.duration_seconds,
                source_fps=result.source_fps,
            ).exec()

    @Slot()
    def _view_frame_results(self) -> None:
        initial_directory = (
            self.last_results_path.parent
            if self.last_results_path is not None and self.last_results_path.exists()
            else self.config.output_directory
        )
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "加载已保存的记录",
            str(initial_directory),
            "记录文件 (session.json spot_counts_fps_*.csv);;JSON 文件 (*.json);;CSV 文件 (*.csv)",
        )
        if not selected:
            return
        try:
            records, output_directory, duration_seconds, source_fps = load_recording(
                Path(selected)
            )
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "加载失败", str(error))
            return
        selected_path = Path(selected)
        self.last_results_path = (
            selected_path
            if selected_path.suffix.lower() == ".csv"
            else next(output_directory.glob("spot_counts_fps_*.csv"), selected_path)
        )
        ResultsDialog(
            records,
            output_directory,
            self,
            duration_seconds=duration_seconds,
            source_fps=source_fps,
        ).exec()
        self.statusBar().showMessage(f"已加载记录：{output_directory}")

    def _recording_error(self, message: str) -> None:
        QMessageBox.critical(self, "记录错误", message)
        self._stop_recording()

    @Slot()
    def _update_elapsed_time(self) -> None:
        if self.session is not None:
            self.elapsed_label.setText(
                self._format_duration(self.session.elapsed_seconds)
            )
        if self.recorder is not None:
            self.frame_label.setText(str(self.recorder.written_count))

    @staticmethod
    def _format_duration(seconds: float) -> str:
        milliseconds = round(seconds * 1000)
        hours, remainder = divmod(milliseconds, 3_600_000)
        minutes, remainder = divmod(remainder, 60_000)
        whole_seconds, millis = divmod(remainder, 1000)
        return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d}.{millis:03d}"

    @Slot()
    def _choose_output_directory(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "选择输出目录",
            str(self.config.output_directory),
        )
        if selected:
            self.config.output_directory = Path(selected)
            self.output_path_label.setText(selected)
            try:
                self.config.save()
            except OSError as error:
                QMessageBox.warning(self, "配置保存失败", str(error))

    @Slot()
    def _save_settings(self) -> None:
        try:
            self.config.detection = self._current_settings()
            self.config.usb_pu_controls = self._current_usb_pu_controls()
            self.config.export_spot_coordinates = (
                self.export_spot_coordinates_check.isChecked()
            )
            self.config.save()
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "参数保存失败", str(error))
            return
        self.statusBar().showMessage("参数已保存")

    @Slot()
    def _reset_settings(self) -> None:
        defaults = DetectionSettings()
        self._apply_settings(defaults)
        self._settings_changed()

    @Slot()
    def _settings_changed(self) -> None:
        try:
            settings = self._current_settings()
        except ValueError:
            return
        if self.worker is not None:
            self.worker.update_settings(settings)

    def _current_settings(self) -> DetectionSettings:
        settings = DetectionSettings(
            white_threshold=self.threshold_spin.value(),
            min_spot_area=self.min_area_spin.value(),
            max_spot_area=self.max_area_spin.value(),
            blur_kernel_size=self.blur_spin.value(),
            morphology_kernel_size=self.morph_spin.value(),
        )
        settings.validate()
        return settings

    def _apply_settings(self, settings: DetectionSettings) -> None:
        spins_and_values = (
            (self.threshold_spin, settings.white_threshold),
            (self.min_area_spin, settings.min_spot_area),
            (self.max_area_spin, settings.max_spot_area),
            (self.blur_spin, settings.blur_kernel_size),
            (self.morph_spin, settings.morphology_kernel_size),
        )
        for spin, value in spins_and_values:
            blocked = spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(blocked)

    def _update_controls(self) -> None:
        editable_resolution = self._can_change_usb_resolution() and not self._usb_resolution_error
        self.usb_resolution_combo.setEnabled(editable_resolution and self.usb_resolution_combo.count() > 1)
        self._update_usb_resolution_status()
        dac = self._active_tab == 2
        self.usb_scroll.setVisible(not dac)
        if dac:
            busy = self.dac_panel.busy or self.dac_panel.active
            connected = self.dac_panel.connected
            for widget in (self.source_combo, self.device_combo, self.refresh_button):
                widget.setEnabled(not busy and not connected)
            self.rtsp_url_edit.setEnabled(not busy and not connected)
            self.open_button.setEnabled(not busy and not connected and not self._is_rtsp_source()
                                        and isinstance(self.device_combo.currentData(), QCameraDevice))
            self.close_button.setEnabled(connected and not busy)
            self.usb_pu_controls_group.setEnabled(False)
            self.decode_status_label.setText('DAC双路预览：Qt Multimedia；活动硬解状态未知')
            for i in (0, 1):
                self.tabs.setTabEnabled(i, not busy)
            return
        for i in (0, 1):
            self.tabs.setTabEnabled(i, True)
        camera_running = self.worker is not None and self.worker.isRunning()
        analyzing = self.analysis_worker is not None
        recording = self.session is not None or analyzing
        source_busy = (
            self.worker is not None
            or analyzing
            or self.recorder is not None
            or self.marker_panel.frame_capture is not None
        )
        is_rtsp = self._is_rtsp_source()
        has_source = (
            bool(self.rtsp_url_edit.text().strip())
            if is_rtsp
            else self.device_combo.currentData() is not None
        )
        self.cancel_analysis_button.setEnabled(analyzing)
        self.source_combo.setEnabled(not source_busy)
        self.refresh_button.setEnabled(not source_busy and not is_rtsp)
        self.device_combo.setEnabled(not source_busy and not is_rtsp)
        self.rtsp_url_edit.setEnabled(not source_busy and is_rtsp)
        self.open_button.setEnabled(not source_busy and has_source)
        self.close_button.setEnabled(camera_running)
        self.output_button.setEnabled(not recording)
        self.start_button.setEnabled(camera_running and not recording and self._active_tab == 0)
        self.analyze_video_button.setEnabled(not source_busy and self._active_tab == 0)
        self.marker_panel.recapture_button.setEnabled(not source_busy)
        self.stop_button.setEnabled(self.session is not None and not self._recording_stopping)
        self.show_marker_boxes_check.setEnabled(not recording)
        self.view_results_button.setEnabled(not recording)
        self.save_settings_button.setEnabled(not recording)
        self.reset_settings_button.setEnabled(not recording)
        usb_pu_enabled = not is_rtsp and not recording
        usb_pu_camera_open = (
            camera_running
            and self.active_source is not None
            and self.active_source.kind == "usb"
        )
        self.usb_pu_controls_group.setEnabled(usb_pu_enabled)
        self.refresh_usb_pu_button.setEnabled(usb_pu_enabled and usb_pu_camera_open)
        for spin in self._setting_spins():
            spin.setEnabled(not recording)
        self.export_spot_coordinates_check.setEnabled(not recording)

    def _tab_changed(self, index: int) -> None:
        if index == self._active_tab:
            return
        previous = self._active_tab
        if previous == 2 and (self.dac_panel.active or self.dac_panel.busy):
            QMessageBox.information(self, '标定进行中', '请先完成或取消标定，等待输入恢复后切换。')
        elif previous == 2 and not self.dac_panel.confirm_discard():
            pass
        elif self.session is not None or self.recorder is not None or self.analysis_worker is not None:
            QMessageBox.information(self, "任务进行中", "请先停止记录或视频分析，再切换功能。")
        elif previous == 1 and not self.marker_panel.confirm_discard():
            pass
        else:
            self._close_camera()
            if self.worker is None:
                self._device_selections[previous == 2] = self.device_combo.currentData()
                self._active_tab = index
                if previous == 2:
                    self.decode_status_label.setText('解码状态：未知（未连接）')
                if index != 2 and self._video_devices_stale:
                    try:
                        self._cached_video_devices = probe_video_devices()
                        self._video_devices_stale = False
                    except OSError as error:
                        self.statusBar().showMessage(
                            f'设备枚举失败，未更新列表；现有列表可能已过期，请重试。原因：{error}'
                        )
                if index == 2 or previous == 2:
                    self._populate_cached_devices()
                self._update_controls()
                return
        self.tabs.blockSignals(True)
        self.tabs.setCurrentIndex(previous)
        self.tabs.blockSignals(False)

    def _poll_preview(self) -> None:
        if self.analysis_worker is not None:
            progress = self.analysis_worker.take_latest()
            if progress is not None:
                self._handle_analysis_progress(progress)
        if self.worker is None:
            return
        packet = self.worker.take_latest()
        if packet is None:
            return
        actual_resolution = (packet.plain_frame.shape[1], packet.plain_frame.shape[0])
        if actual_resolution != self.resolution:
            self._show_camera_resolution(*actual_resolution)
        if self._active_tab == 1:
            self.marker_panel.set_preview(packet.plain_frame)
        elif packet.detection is not None:
            self._display_detection = packet.detection
            self._display_arrays = None
            self._render_latest_frame()
            self.spot_count_label.setText(str(packet.detection.spot_count))
            self.fps_label.setText(f'{packet.fps:.1f} FPS')
            if math.isfinite(packet.fps) and packet.fps > 0:
                self._fps_samples.append(packet.fps)
                del self._fps_samples[:-30]

    def _render_latest_frame(self) -> None:
        show_markers = self.show_marker_boxes_check.isChecked()
        if self._display_detection is not None:
            frame = (self._display_detection.annotated_frame if show_markers
                     else self._display_detection.plain_frame)
        elif self._display_arrays is not None:
            frame = self._display_arrays[1 if show_markers else 0]
        else:
            return
        pixmap = self._pixmap_from_rgb_frame(frame)
        scaled = pixmap.scaled(
            self.video_label.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.video_label.setPixmap(scaled)

    def _register_windows_device_notification(self) -> None:
        if sys.platform != "win32" or self._device_notification_handle is not None:
            return
        hwnd = int(self.winId())
        if not hwnd:
            return
        user32 = ctypes.WinDLL("user32")
        user32.RegisterDeviceNotificationW.argtypes = [
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        user32.RegisterDeviceNotificationW.restype = wintypes.HANDLE
        flt = _DEV_BROADCAST_DEVICEINTERFACE_W(
            dbcc_size=ctypes.sizeof(_DEV_BROADCAST_DEVICEINTERFACE_W),
            dbcc_devicetype=5,  # DBT_DEVTYP_DEVICEINTERFACE
        )
        handle = user32.RegisterDeviceNotificationW(
            wintypes.HANDLE(hwnd),
            ctypes.byref(flt),
            0x00000004,  # DEVICE_NOTIFY_ALL_INTERFACE_CLASSES
        )
        self._device_notification_handle = handle or None

    def _unregister_windows_device_notification(self) -> None:
        if sys.platform != "win32" or self._device_notification_handle is None:
            return
        user32 = ctypes.WinDLL("user32")
        user32.UnregisterDeviceNotification.argtypes = [wintypes.HANDLE]
        user32.UnregisterDeviceNotification.restype = wintypes.BOOL
        user32.UnregisterDeviceNotification(wintypes.HANDLE(self._device_notification_handle))
        self._device_notification_handle = None

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._register_windows_device_notification()

    def nativeEvent(self, event_type, message):
        if sys.platform == "win32" and bytes(event_type) in (
            b"windows_generic_MSG",
            b"windows_dispatcher_MSG",
        ):
            try:
                address = int(message)
            except (TypeError, ValueError):
                address = 0
            if address:
                msg = wintypes.MSG.from_address(address)
                if msg.message == 0x0219 and msg.wParam in (0x0007, 0x8000, 0x8004):
                    self._schedule_device_hotplug_refresh()
        return super().nativeEvent(event_type, message)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._render_latest_frame()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.device_hotplug_timer.stop()
        if not self.dac_panel.confirm_close():
            event.ignore()
            return
        if not self.marker_panel.confirm_discard():
            event.ignore()
            return
        self.dac_panel.close_connection()
        if self.analysis_worker is not None:
            self.analysis_worker.stop()
            if not self.analysis_worker.wait(3000):
                event.ignore()
                self.record_status_label.setText("正在停止并保存，请稍后关闭窗口")
                return
            if self.analysis_worker.error:
                event.ignore()
                # The queued finished handler reports the error and saved files.
                return
            self.analysis_worker.deleteLater()
            self.analysis_worker = None
        self._closing_window = True
        if self.session is not None:
            self._stop_recording()
        if self.recorder is not None:
            if not self.recorder.wait(3000):
                self._closing_window = False
                event.ignore()
                self.record_status_label.setText('记录仍在保存，请稍后关闭窗口')
                return
            self._recording_finished()
        if self.worker is not None:
            self.worker.stop()
            if not self.worker.wait(3000):
                self._closing_window = False
                event.ignore()
                QMessageBox.warning(self, "无法退出", "相机仍在关闭，请稍后重试。")
                return
        self._unregister_windows_device_notification()
        self._hotplug_followups.clear()
        event.accept()
