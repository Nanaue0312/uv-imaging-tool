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
    QGridLayout,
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
from noise_detect.camera.resolutions import (
    _identity,
    camera_device_resolutions,
    supported_resolutions,
)
from noise_detect.camera.video_analysis_worker import (
    VideoAnalysisProgress,
    VideoAnalysisWorker,
)
from noise_detect.config import (
    AppConfig,
    MODULE_DAC_CALIB,
    MODULE_IMAGE_CALIB,
    MODULE_NOISE_DETECT,
)
from noise_detect.models import DetectionSettings, UsbPuControlSettings
from noise_detect.recording.result_loader import (  # type: ignore[import-not-found]
    load_recording,
)
from noise_detect.recording.session import RecordingSession
from noise_detect.recording.background import BackgroundRecorder
from noise_detect.recording.video_encoder import EncodeInfo
from noise_detect.ui.dataset_panel import DatasetPanel
from noise_detect.ui.dac_panel import DacPanel
from PySide6.QtMultimedia import QCameraDevice, QMediaDevices
from noise_detect.ui.results_dialog import ResultsDialog  # type: ignore[import-not-found]
from noise_detect.ui.theme import (
    CONTROL_HEIGHT,
    apply_theme,
    configure_group_box,
    set_button_role,
    set_label_role,
    style_video_placeholder,
)


USB_PU_CONTROL_UI_SPECS = (
    ("brightness", "亮度", "调整画面整体明暗基准（硬件 PU 控制）"),
    ("contrast", "对比度", "调整画面明暗反差强度（硬件 PU 控制）"),
    ("saturation", "饱和度", "调整色彩鲜艳度，仅影响彩色输出（硬件 PU 控制）"),
    ("hue", "色调", "调整画面色相偏移（硬件 PU 控制）"),
    ("sharpness", "锐度", "调整边缘锐化强度（硬件 PU 控制）"),
    ("gamma", "Gamma", "调整硬件 Gamma 亮度响应曲线"),
    ("gain", "增益", "调整传感器信号模拟/数字放大增益"),
    ("backlight_compensation", "背光补偿", "调整强背光场景下的亮度补偿"),
    ("white_balance_temperature", "白平衡色温", "手动设定白平衡色温（开启自动白平衡时设备可能忽略）"),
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
        self.setWindowTitle("UV Image 工具集")
        self._active_tab = 0
        self._cached_video_devices = []
        self._cached_dac_cameras = []
        self._video_devices_stale = False
        self._device_selections = {}
        self._usb_resolution_selections: dict[str, tuple[int, int] | None] = {}
        self._usb_resolution_error = ''
        self._last_dac_target_resolution: tuple[int, int] | None = None
        self.resize(1340, 800)
        apply_theme(self)

        self.config = AppConfig.load()
        self.worker: CaptureWorker | None = None
        self.analysis_worker: VideoAnalysisWorker | None = None
        self.active_source: VideoSource | None = None
        self.session: RecordingSession | None = None
        self.recorder: BackgroundRecorder | None = None
        self._recording_stopping = False
        self._reload_handoff = False
        self._reload_expected = None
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
        self._update_output_path_label()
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
        root.setContentsMargins(10, 10, 10, 8)
        root.setSpacing(8)

        device_group = QGroupBox("视频源连接")
        device_rows = QVBoxLayout(device_group)
        device_layout = QHBoxLayout()
        device_layout.setSpacing(6)
        device_rows.addLayout(device_layout)
        self.source_combo = QComboBox()
        self.source_combo.addItem("USB 视频设备", "usb")
        self.source_combo.addItem("RTSP 流", "rtsp")
        self.source_combo.setMinimumWidth(120)
        self.source_combo.setToolTip(
            "选择视频输入来源：USB 视频设备（UVC 相机或采集卡）或网络 RTSP 视频流"
        )
        self.usb_source_label = QLabel("USB 设备：")
        self.device_combo = _RefreshingComboBox(self._refresh_devices)
        self.device_combo.setToolTip(
            "选择待连接的 USB 相机或视频采集卡；展开列表或设备热插拔时自动刷新"
        )
        self.refresh_button = QPushButton("刷新设备")
        self.refresh_button.setToolTip("重新扫描当前已连接的 USB 视频设备")
        self.rtsp_url_edit = QLineEdit()
        self.rtsp_url_edit.setPlaceholderText("rtsp://服务器地址:端口/流路径（仅本次运行有效，不写入配置）")
        self.rtsp_url_edit.setToolTip(
            "输入以 rtsp:// 开头的流地址；地址与凭据不会写入配置文件或会话记录"
        )
        self.rtsp_url_edit.setVisible(False)
        self.open_button = QPushButton("打开设备")
        set_button_role(self.open_button, "primary")
        self.open_button.setToolTip("打开当前选定视频源并启动实时画面预览")
        self.close_button = QPushButton("关闭设备")
        self.close_button.setToolTip("断开当前视频源并释放硬件或网络资源")
        self.output_button = QPushButton("选择输出根目录")
        self.output_button.setToolTip(
            "选择三模块共用的数据输出根目录（默认 /tmp，其下按 noise-detect、image-calib、dac-calib 分目录保存）"
        )
        self.output_path_label = QLabel()
        set_label_role(self.output_path_label, "pathBadge")
        self.output_path_label.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Fixed,
        )
        self.output_path_label.setFixedHeight(CONTROL_HEIGHT)
        self.output_path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.start_button = QPushButton("开始记录")
        set_button_role(self.start_button, "success")
        self.start_button.setToolTip(
            "开始逐帧记录白色光斑数量、时间戳、帧图像、同步录像及 session.json"
        )
        self.stop_button = QPushButton("停止记录")
        set_button_role(self.stop_button, "danger")
        self.stop_button.setToolTip(
            "停止实时记录，待后台写入队列排空后自动展示交互式统计结果折线图"
        )
        self.view_results_button = QPushButton("加载历史记录")
        self.view_results_button.setToolTip(
            "加载已保存的 session.json 或 spot_counts_fps_*.csv，重新查看统计指标与交互式折线图"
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
        resolution_layout.setSpacing(6)
        self.usb_resolution_panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.usb_resolution_combo = QComboBox()
        self.usb_resolution_combo.addItem('设备默认', None)
        self.usb_resolution_combo.setMinimumWidth(120)
        self.usb_resolution_combo.setToolTip(
            '列出当前所选 USB 设备声明支持的视频分辨率；适用于“噪声监测”“画面采集与校正”及“DAC 曲线标定”目标设备，须在打开设备前设定。'
        )
        self.usb_resolution_status = QLabel()
        set_label_role(self.usb_resolution_status, "muted")
        self.usb_resolution_status.setWordWrap(True)
        resolution_layout.addWidget(QLabel('视频分辨率：'))
        resolution_layout.addWidget(self.usb_resolution_combo)
        resolution_layout.addWidget(self.usb_resolution_status, 1)
        device_rows.addWidget(self.usb_resolution_panel)
        root.addWidget(device_group)

        task_group = QGroupBox("任务控制")
        task_layout = QVBoxLayout(task_group)
        recording_layout = QHBoxLayout()
        recording_layout.setSpacing(6)
        recording_tag = QLabel("实时记录：")
        set_label_role(recording_tag, "statusNeutral")
        recording_layout.addWidget(recording_tag)
        recording_layout.addWidget(self.output_button)
        recording_layout.addWidget(self.output_path_label, 1)
        recording_layout.addWidget(self.start_button)
        recording_layout.addWidget(self.stop_button)
        recording_layout.addWidget(self.view_results_button)
        task_layout.addLayout(recording_layout)

        analysis_layout = QHBoxLayout()
        analysis_layout.setSpacing(6)
        analysis_tag = QLabel("离线分析：")
        set_label_role(analysis_tag, "statusNeutral")
        self.analyze_video_button = QPushButton("选择视频并分析")
        set_button_role(self.analyze_video_button, "primary")
        self.analyze_video_button.setToolTip(
            "导入 MP4、AVI、MOV、MKV 等离线视频文件，按当前检测参数与源帧率逐帧统计白色光斑并保存记录"
        )
        self.cancel_analysis_button = QPushButton("停止分析并保存")
        set_button_role(self.cancel_analysis_button, "danger")
        self.cancel_analysis_button.setToolTip(
            "中止当前离线视频分析，保存并保留已完成帧的 CSV、图像及会话记录"
        )
        self.analysis_progress = QProgressBar()
        self.analysis_progress.setRange(0, 100)
        self.analysis_progress.setValue(0)
        self.analysis_progress.setFormat("等待分析")
        self.analysis_file_label = QLabel("未选择视频文件")
        set_label_role(self.analysis_file_label, "pathBadge")
        self.analysis_file_label.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Fixed,
        )
        self.analysis_file_label.setFixedHeight(CONTROL_HEIGHT)
        analysis_layout.addWidget(analysis_tag)
        analysis_layout.addWidget(self.analyze_video_button)
        analysis_layout.addWidget(self.cancel_analysis_button)
        analysis_layout.addWidget(self.analysis_file_label, 1)
        analysis_layout.addWidget(self.analysis_progress, 1)
        task_layout.addLayout(analysis_layout)

        monitor = QWidget()
        monitor_layout = QVBoxLayout(monitor)
        monitor_layout.setContentsMargins(0, 8, 0, 0)
        monitor_layout.setSpacing(8)
        monitor_layout.addWidget(task_group)

        self.video_label = QLabel(self._video_prompt())
        self.video_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video_label.setMinimumSize(480, 260)
        self.video_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        style_video_placeholder(self.video_label)
        monitor_layout.addWidget(self.video_label, 1)

        status_group = QGroupBox("实时监测状态")
        status_layout = QHBoxLayout(status_group)
        status_layout.setSpacing(14)
        self.device_status_label = QLabel("未连接")
        set_label_role(self.device_status_label, "statusNeutral")
        self.record_status_label = QLabel("未记录")
        set_label_role(self.record_status_label, "statusNeutral")
        self.elapsed_label = QLabel("00:00:00.000")
        set_label_role(self.elapsed_label, "metricValue")
        self.frame_label = QLabel("0")
        set_label_role(self.frame_label, "metricValue")
        self.spot_count_label = QLabel("0")
        set_label_role(self.spot_count_label, "metricHighlight")
        self.fps_label = QLabel("0.0")
        set_label_role(self.fps_label, "metricValue")
        for caption, widget in (
            ("设备：", self.device_status_label),
            ("状态：", self.record_status_label),
            ("当前光斑：", self.spot_count_label),
            ("帧率：", self.fps_label),
            ("时长：", self.elapsed_label),
            ("帧数：", self.frame_label),
        ):
            pair = QHBoxLayout()
            pair.setSpacing(4)
            cap = QLabel(caption)
            set_label_role(cap, "muted")
            pair.addWidget(cap)
            pair.addWidget(widget)
            status_layout.addLayout(pair)
        status_layout.addStretch(1)
        monitor_layout.addWidget(status_group)

        settings_group = QGroupBox("光斑检测参数")
        settings_layout = QVBoxLayout(settings_group)
        self.threshold_spin = self._make_spin(0, 255)
        self.threshold_spin.setToolTip(
            "灰度亮度二值化阈值（0–255）。仅像素亮度 ≥ 该值才会进入光斑识别；调高可过滤较暗背景噪点。"
        )
        self.threshold_spin.setMinimumWidth(72)
        self.min_area_spin = self._make_spin(1, 10_000_000)
        self.min_area_spin.setSuffix(" px²")
        self.min_area_spin.setMinimumWidth(112)
        self.min_area_spin.setToolTip(
            "单个白色光斑允许的最小像素面积。小于此面积的孤立亮点将被忽略，用于抑制单像素随机噪点。"
        )
        self.max_area_spin = self._make_spin(1, 10_000_000)
        self.max_area_spin.setSuffix(" px²")
        self.max_area_spin.setMinimumWidth(112)
        self.max_area_spin.setToolTip(
            "单个白色光斑允许的最大像素面积。超过此面积的亮区将被忽略，避免将大面积反光计入光斑。"
        )
        self.blur_spin = self._make_spin(1, 31, step=2)
        self.blur_spin.setSuffix(" px")
        self.blur_spin.setMinimumWidth(72)
        self.blur_spin.setToolTip(
            "高斯模糊核大小（须为正奇数，设为 1 表示跳过模糊）。适当增大可平滑高频噪点。"
        )
        self.morph_spin = self._make_spin(1, 31, step=2)
        self.morph_spin.setSuffix(" px")
        self.morph_spin.setMinimumWidth(72)
        self.morph_spin.setToolTip(
            "形态学闭运算核大小（须为正奇数，设为 1 表示跳过）。用于连接相近像素并填补光斑内部孔洞。"
        )
        params_row = QHBoxLayout()
        params_row.setSpacing(12)
        for caption, spin in (
            ("白色阈值：", self.threshold_spin),
            ("最小面积：", self.min_area_spin),
            ("最大面积：", self.max_area_spin),
            ("模糊核：", self.blur_spin),
            ("形态学核：", self.morph_spin),
        ):
            pair = QHBoxLayout()
            pair.setSpacing(4)
            pair.addWidget(QLabel(caption))
            pair.addWidget(spin)
            params_row.addLayout(pair)
        params_row.addStretch(1)
        settings_layout.addLayout(params_row)

        options_row = QHBoxLayout()
        options_row.setSpacing(12)
        self.show_marker_boxes_check = QCheckBox("显示画面标记框与编号")
        self.show_marker_boxes_check.setChecked(True)
        self.show_marker_boxes_check.setToolTip(
            "开启后在实时预览、保存帧图像及同步录像中叠加白色光斑方框与序号；须在开始记录前设定。"
        )
        self.export_spot_coordinates_check = QCheckBox("导出光斑中心坐标至 CSV")
        self.export_spot_coordinates_check.setToolTip(
            "开启后在 CSV 的 spot_coordinates 列写入每帧光斑质心坐标 JSON 数组 [[x, y], ...]（以左上角为原点）。"
        )
        self.save_settings_button = QPushButton("保存参数")
        self.save_settings_button.setMinimumWidth(88)
        self.save_settings_button.setToolTip(
            "将当前光斑检测参数、CSV 坐标导出开关及 USB PU 参数配置保存至本地配置文件"
        )
        self.reset_settings_button = QPushButton("恢复默认")
        set_button_role(self.reset_settings_button, "subtle")
        self.reset_settings_button.setMinimumWidth(88)
        self.reset_settings_button.setToolTip("将光斑检测参数恢复为系统默认值（须点击“保存参数”方能持久化）")
        settings_buttons = QHBoxLayout()
        settings_buttons.setSpacing(6)
        settings_buttons.addWidget(self.save_settings_button)
        settings_buttons.addWidget(self.reset_settings_button)
        options_row.addWidget(self.show_marker_boxes_check)
        options_row.addWidget(self.export_spot_coordinates_check)
        options_row.addStretch(1)
        options_row.addLayout(settings_buttons)
        settings_layout.addLayout(options_row)
        monitor_layout.addWidget(settings_group)

        self.usb_pu_controls_group = QGroupBox("USB 相机 PU 参数控制")
        self.usb_pu_controls_group.setToolTip(
            "仅适用于 USB 视频设备（RTSP 与离线视频不适用）。打开设备时仅读取支持项与当前硬件值，"
            "不会自动写入已保存数值；仅勾选“应用”且手动修改后方会写入设备。"
        )
        usb_pu_layout = QVBoxLayout(self.usb_pu_controls_group)
        usb_pu_grid = QGridLayout()
        usb_pu_grid.setContentsMargins(0, 0, 0, 0)
        usb_pu_grid.setHorizontalSpacing(10)
        usb_pu_grid.setVerticalSpacing(6)
        usb_pu_grid.setColumnStretch(0, 0)
        usb_pu_grid.setColumnStretch(1, 0)
        usb_pu_grid.setColumnStretch(2, 1)
        for row_idx, (key, label, tip) in enumerate(USB_PU_CONTROL_UI_SPECS):
            name_label = QLabel(f"{label}：")
            name_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            apply_check = QCheckBox("应用")
            apply_check.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            apply_check.setMinimumWidth(max(apply_check.sizeHint().width() + 6, 54))
            apply_check.setToolTip(f"勾选后允许将右侧“{label}”数值写入 USB 相机")
            value_spin = self._make_control_spin(0, 0, 1, 0)
            value_spin.setMinimumWidth(96)
            value_spin.setToolTip(tip)
            usb_pu_grid.addWidget(name_label, row_idx, 0)
            usb_pu_grid.addWidget(
                apply_check,
                row_idx,
                1,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            )
            usb_pu_grid.addWidget(value_spin, row_idx, 2)
            self.usb_pu_control_checks[key] = apply_check
            self.usb_pu_control_spins[key] = value_spin
        usb_pu_layout.addLayout(usb_pu_grid)
        usb_pu_buttons = QHBoxLayout()
        usb_pu_buttons.setContentsMargins(0, 4, 0, 0)
        usb_pu_buttons.setSpacing(8)
        self.refresh_usb_pu_button = QPushButton("读取当前值")
        self.refresh_usb_pu_button.setToolTip("从已打开的 USB 相机重新读取各 PU 控制项的当前硬件值")
        self.clear_usb_pu_button = QPushButton("清空应用项")
        set_button_role(self.clear_usb_pu_button, "subtle")
        self.clear_usb_pu_button.setToolTip("取消全部“应用”勾选并清除待执行的写入请求，不更改相机当前值")
        usb_pu_buttons.addWidget(self.refresh_usb_pu_button, 1)
        usb_pu_buttons.addWidget(self.clear_usb_pu_button, 1)
        usb_pu_layout.addLayout(usb_pu_buttons)
        self.usb_pu_status_label = QLabel()
        set_label_role(self.usb_pu_status_label, "muted")
        self.usb_pu_status_label.setWordWrap(True)
        usb_pu_layout.addWidget(self.usb_pu_status_label)

        self.tabs = QTabWidget()
        self.tabs.addTab(monitor, "噪声监测")
        self.tabs.setTabToolTip(
            0,
            "对连续实时画面或离线视频中的白色光斑进行检测、数量统计并生成交互式结果折线图",
        )
        self.marker_panel = DatasetPanel(
            output_root=self.config.module_output_directory(MODULE_IMAGE_CALIB)
        )
        self.marker_panel.reload_preview_hooks = (self._prepare_reload_preview, self._restore_reload_preview,
                                                 self._end_reload_handoff)
        self.tabs.addTab(self.marker_panel, "画面采集与校正")
        self.tabs.setTabToolTip(
            1,
            "采集 1920×1080 无损帧集，分析任意本地图片数据集并生成 NPZ，转换为板端 .bin 缺陷校正表或通过 ADB 上传",
        )
        self.dac_panel = DacPanel(
            output_root=self.config.module_output_directory(MODULE_DAC_CALIB)
        )
        self.tabs.addTab(self.dac_panel, "DAC 曲线标定")
        self.tabs.setTabToolTip(
            2,
            "基于参考设备与目标设备开展双 USB 人工亮度标定，建立传递曲线并导出完整映射表（LUT）ZIP",
        )
        shared = QHBoxLayout()
        shared.setSpacing(10)
        shared.addWidget(self.tabs, 1)
        usb_scroll = QScrollArea()
        self.usb_scroll = usb_scroll
        usb_scroll.setWidgetResizable(True)
        usb_panel = QWidget()
        usb_panel.setObjectName("usbScrollPanel")
        usb_panel.setStyleSheet("#usbScrollPanel { background-color: #f1f5f9; }")
        usb_layout = QVBoxLayout(usb_panel)
        usb_layout.setContentsMargins(0, 32, 0, 0)
        usb_layout.setSpacing(0)
        usb_layout.addWidget(self.usb_pu_controls_group)
        usb_layout.addStretch(1)
        usb_scroll.setWidget(usb_panel)
        usb_scroll.setStyleSheet("QScrollArea { background-color: #f1f5f9; border: none; }")
        usb_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        usb_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        usb_scroll.setMinimumWidth(310)
        usb_scroll.setMaximumWidth(325)
        shared.addWidget(usb_scroll)
        root.addLayout(shared, 1)

        self.decode_status_label = QLabel("解码状态：未知（OpenCV 后端未提供硬件解码状态）")
        set_label_role(self.decode_status_label, "muted")
        self.decode_status_label.setToolTip(
            "显示当前实时视频流的解码器状态；仅在确认启用硬件加速后方会显示已启用"
        )
        self.encode_status_label = QLabel("编码状态：未录制")
        set_label_role(self.encode_status_label, "muted")
        self.encode_status_label.setToolTip(
            "显示当前录像编码器状态（仅在经 1 帧探针实测通过后报告硬件编码）"
        )
        self.setMinimumSize(760, 0)

        for group in (device_group, task_group, status_group, settings_group,
                      self.usb_pu_controls_group):
            configure_group_box(group)
        self.usb_pu_controls_group.adjustSize()

        self.setCentralWidget(central)
        self.statusBar().addPermanentWidget(self.encode_status_label)
        self.statusBar().addPermanentWidget(self.decode_status_label)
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
        self.marker_panel.capture_changed.connect(self._set_marker_capture)
        self.marker_panel.workflow_step_changed.connect(self._update_controls)
        self.source_combo.currentIndexChanged.connect(self._source_changed)
        self.rtsp_url_edit.textChanged.connect(self._source_changed)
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
        self._sync_marker_source()
        self._update_controls()

    def _sync_marker_source(self):
        if self._active_tab != 1 or self.worker is not None or self.marker_panel.frame_capture is not None:
            return
        try:
            source = self._selected_source()
        except ValueError:
            self.marker_panel.set_source('rtsp' if self._is_rtsp_source() else 'usb', None, '未连接设备')
            return
        # Never persist RTSP paths/credentials. The ephemeral key distinguishes
        # two streams on the same host; the displayed identity stays redacted.
        mode = (source.device_index, self.usb_resolution_combo.currentData()) if source.kind == 'usb' else hash(source.rtsp_url)
        identity = source.device_unique_id if source.kind == 'usb' else source.label
        self.marker_panel.set_source(source.kind, identity, source.label, mode=mode)

    def _is_rtsp_source(self) -> bool:
        return self.source_combo.currentData() == "rtsp"

    def _video_prompt(self) -> str:
        return (
            "请在顶部输入 RTSP 流地址并点击“打开设备”，\n或点击上方“选择视频并分析”导入离线视频文件"
            if self._is_rtsp_source()
            else "请在顶部选择 USB 设备并点击“打开设备”，\n或点击上方“选择视频并分析”导入离线视频文件"
        )

    def _can_refresh_devices(self) -> bool:
        return not (
            self._is_rtsp_source()
            or self._reload_handoff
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
            f'设备列表已刷新（共发现 {count} 个 USB 视频设备）；支持热插拔自动刷新或手动刷新。'
        )

    def _populate_cached_devices(self) -> None:
        dac = self._active_tab == 2
        selected = self._device_selections.get(dac, self._device_selections.get(not dac))
        selected_id = (bytes(selected.id()).decode() if isinstance(selected, QCameraDevice)
                       else getattr(selected, 'unique_id', None))
        normalized_selected_id = _identity(selected_id) if selected_id is not None else None
        # Repopulating an unchanged selection must not invalidate a scan task.
        blocked = self.device_combo.blockSignals(True)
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
        self.device_combo.blockSignals(blocked)
        self._refresh_usb_resolutions()

    @staticmethod
    def _selected_device_resolution_key(device: object) -> str | None:
        if isinstance(device, VideoDevice):
            raw_id = device.unique_id
        elif isinstance(device, QCameraDevice):
            raw_id = bytes(device.id()).decode('utf-8', errors='replace')
        else:
            return None
        if not raw_id:
            return None
        return _identity(raw_id)

    def _refresh_usb_resolutions(self) -> None:
        device = self.device_combo.currentData()
        key = self._selected_device_resolution_key(device)
        choice = self._usb_resolution_selections.get(key) if key is not None else None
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
        elif isinstance(device, QCameraDevice):
            try:
                for size in camera_device_resolutions(device):
                    self.usb_resolution_combo.addItem(f'{size[0]} × {size[1]}', size)
            except ValueError as error:
                self._usb_resolution_error = str(error)
        else:
            self._usb_resolution_error = (
                '请选择目标 USB 设备。' if self._active_tab == 2 else '请选择 USB 视频设备。'
            )
        index = next((index for index in range(self.usb_resolution_combo.count())
                      if self.usb_resolution_combo.itemData(index) == choice), 0)
        self.usb_resolution_combo.setCurrentIndex(index)
        self.usb_resolution_combo.blockSignals(False)
        self._usb_resolution_selected()

    def _usb_resolution_selected(self) -> None:
        key = self._selected_device_resolution_key(self.device_combo.currentData())
        if key is not None:
            self._usb_resolution_selections[key] = self.usb_resolution_combo.currentData()
        self._sync_marker_source()
        self._update_controls()

    def _can_change_usb_resolution(self) -> bool:
        if self._is_rtsp_source():
            return False
        device = self.device_combo.currentData()
        valid_device = (
            isinstance(device, QCameraDevice)
            if self._active_tab == 2
            else isinstance(device, VideoDevice)
        )
        return (
            valid_device
            and self.session is None
            and self.recorder is None
            and self.analysis_worker is None
            and self.marker_panel.frame_capture is None
            and self.worker is None
            and not self.dac_panel.connected
            and not self.dac_panel.active
            and not self.dac_panel.busy
        )

    def _update_usb_resolution_status(self) -> None:
        if self._is_rtsp_source():
            if self._active_tab == 2:
                self.usb_resolution_status.setText('DAC 人工亮度标定仅支持双 USB 设备，不支持 RTSP 流。')
                set_label_role(self.usb_resolution_status, "statusWarning")
            else:
                self.usb_resolution_status.setText('RTSP 视频流分辨率由网络视频源决定。')
                set_label_role(self.usb_resolution_status, "muted")
            return
        if self._active_tab == 2:
            previews = getattr(self.dac_panel, 'previews', ())
            target_preview = previews[1] if len(previews) >= 2 else None
            if self.dac_panel.connected and target_preview is not None:
                actual = (
                    getattr(self.dac_panel, '_actual_resolutions', {}).get(1)
                    or getattr(target_preview, 'actual_resolution', None)
                )
                requested = getattr(target_preview, 'requested_resolution', None)
                matched = getattr(target_preview, 'resolution_matched', True)
                if actual is not None:
                    width, height = actual
                    text = f'目标设备当前实际：{width} × {height}'
                    mismatch = requested is not None and (not matched or actual != requested)
                    if mismatch:
                        text += f'；设备未采用所选 {requested[0]} × {requested[1]}，请改选其他分辨率或检查设备'
                    text += '；关闭设备后可更改。'
                    self.usb_resolution_status.setText(text)
                    set_label_role(
                        self.usb_resolution_status,
                        "statusWarning" if mismatch else "statusSuccess",
                    )
                elif requested is not None and not matched:
                    selected_res = getattr(target_preview, 'selected_resolution', None)
                    fallback = (
                        f'（已回退至 {selected_res[0]} × {selected_res[1]}）'
                        if selected_res else ''
                    )
                    self.usb_resolution_status.setText(
                        f'目标设备未声明所选 {requested[0]} × {requested[1]}{fallback}，等待首帧画面；关闭设备后可更改。'
                    )
                    set_label_role(self.usb_resolution_status, "statusWarning")
                elif requested is not None:
                    self.usb_resolution_status.setText(
                        f'已请求目标设备分辨率 {requested[0]} × {requested[1]}，正在等待首帧画面；关闭设备后可更改。'
                    )
                    set_label_role(self.usb_resolution_status, "muted")
                else:
                    self.usb_resolution_status.setText('目标设备已按默认预览格式打开，正在等待首帧画面；关闭设备后可更改。')
                    set_label_role(self.usb_resolution_status, "muted")
                return
            if self.dac_panel.connected or self.dac_panel.active or self.dac_panel.busy:
                self.usb_resolution_status.setText('DAC 设备已连接或控制操作进行中，暂不可更改目标设备分辨率。')
                set_label_role(self.usb_resolution_status, "muted")
                return
            if self._usb_resolution_error:
                self.usb_resolution_status.setText(self._usb_resolution_error)
                set_label_role(
                    self.usb_resolution_status,
                    "statusWarning" if isinstance(self.device_combo.currentData(), QCameraDevice) else "muted",
                )
            else:
                self.usb_resolution_status.setText(
                    '可在打开设备前选择目标设备分辨率（“设备默认”将沿用默认预览格式）。'
                )
                set_label_role(self.usb_resolution_status, "muted")
            return
        if (self.worker is not None and self.active_source is not None
                and self.active_source.kind == 'usb' and self.resolution is not None):
            width, height = self.resolution
            requested = self.worker.usb_resolution
            text = f'当前实际：{width} × {height}'
            mismatch = requested is not None and requested != self.resolution
            non_1080p_marker = self._active_tab == 1 and self.resolution != (1920, 1080)
            if mismatch:
                text += f'；相机未采用所选 {requested[0]} × {requested[1]}，请改选其他分辨率或检查驱动'
            if non_1080p_marker:
                text += '；当前非 1920 × 1080，仅支持预览（数据集采集须为 1920 × 1080）'
            text += '；关闭设备后可更改。'
            if self._usb_resolution_error:
                text += f' {self._usb_resolution_error}'
            self.usb_resolution_status.setText(text)
            set_label_role(
                self.usb_resolution_status,
                "statusWarning" if (mismatch or non_1080p_marker) else "statusSuccess",
            )
        elif (self.worker is not None or self.session is not None or self.recorder is not None
              or self.analysis_worker is not None or self.marker_panel.frame_capture is not None):
            self.usb_resolution_status.setText('当前任务或视频流运行中，暂不可更改分辨率。')
            set_label_role(self.usb_resolution_status, "muted")
        elif self._usb_resolution_error:
            self.usb_resolution_status.setText(self._usb_resolution_error)
            set_label_role(
                self.usb_resolution_status,
                "statusWarning" if isinstance(self.device_combo.currentData(), VideoDevice) else "muted",
            )
        elif self._active_tab == 1:
            self.usb_resolution_status.setText(
                '可在打开设备前选择视频分辨率（选“设备默认”时将优先请求 1920 × 1080；数据集采集须为实际 1920 × 1080）。'
            )
            set_label_role(self.usb_resolution_status, "muted")
        else:
            self.usb_resolution_status.setText(
                '可在打开设备前选择视频分辨率（“设备默认”将沿用设备默认输出）。'
            )
            set_label_role(self.usb_resolution_status, "muted")

    @Slot()
    def _open_camera(self) -> None:
        if self._active_tab == 2:
            try:
                if self._is_rtsp_source():
                    raise ValueError('DAC 人工亮度标定仅支持双 USB 设备。')
                camera = self.device_combo.currentData()
                if not isinstance(camera, QCameraDevice):
                    raise ValueError('请选择目标 USB 设备。')
                target_resolution = self.usb_resolution_combo.currentData()
                self.dac_panel.open_target(camera, target_resolution=target_resolution)
            except (ValueError, RuntimeError) as error:
                QMessageBox.warning(self, '无法打开标定设备', str(error))
            self._update_controls()
            return
        if self.worker is not None or self.analysis_worker is not None or self.session is not None:
            return
        try:
            settings = self._current_settings() if self._active_tab == 0 else DetectionSettings()
            source = self._selected_source()
        except (TypeError, ValueError) as error:
            QMessageBox.warning(self, "参数错误", str(error))
            return

        if self._active_tab == 1:
            self._sync_marker_source()
            if not self.marker_panel.begin_preview():
                return
        self._start_capture_worker(source, settings, self.usb_resolution_combo.currentData()
                                   if source.kind == 'usb' else None)

    def _start_capture_worker(self, source, settings, resolution):
        self.usb_pu_apply_timer.stop()
        self._reset_usb_pu_capabilities()
        worker = CaptureWorker(
            source, settings, preview_only=self._active_tab == 1,
            usb_resolution=resolution,
        )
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
        set_label_role(self.device_status_label, "statusWarning")
        status_message = (
            "正在连接 RTSP 流……"
            if source.kind == "rtsp"
            else f"正在打开 {source.label}……"
        )
        self.statusBar().showMessage(status_message)
        self._update_controls()

    def _prepare_reload_preview(self, identity):
        if (self._active_tab != 1 or self._closing_window or self._recording_stopping
                or self.session is not None or self.analysis_worker is not None or self.recorder is not None
                or self.marker_panel.frame_capture is not None
                or self.dac_panel.active
                or self.dac_panel.connected or self.dac_panel.busy):
            raise ValueError('录像、采集、验证或标定中，不能打断当前任务。')
        token = None
        if self.worker is not None:
            source = self.active_source
            if (not source or source.kind != 'usb' or not self.resolution or not self.worker.isRunning()
                    or (identity is not None and (not identity or source.device_unique_id != identity))):
                raise ValueError('无法核实当前预览的来源及实际分辨率，请先手动关闭预览。')
            token = source, self.resolution
        self._reload_handoff = True  # hotplug refresh must not reset a frozen task during maintenance
        if token is not None:
            self._close_camera()
            if self.worker is not None:
                self._reload_handoff = False
                raise ValueError('预览句柄尚未释放，未重启相机。')
        return token

    def _end_reload_handoff(self):
        self._reload_handoff = False

    def _restore_reload_preview(self, token):
        source, resolution = token
        if (self.worker is not None or self._active_tab != 1 or self._selected_source() != source):
            raise ValueError('预览来源已经改变，请手动选择原设备。')
        matches = [d for d in probe_video_devices() if d.unique_id == source.device_unique_id]
        if len(matches) != 1 or matches[0].index != source.device_index:
            raise ValueError('原 USB 设备缺失、重复或枚举顺序改变；不会打开其他设备。')
        # Reopen the verified source at its previous actual resolution.
        self._reload_expected = resolution
        self._start_capture_worker(source, DetectionSettings(), resolution)
        return ' 已请求恢复原设备和分辨率，等待首帧。'

    def _set_marker_capture(self, capture) -> None:
        if self.worker is not None:
            self.worker.set_frame_capture(capture)
        elif capture is not None:
            capture.finish(error='视频源未连接，无法执行连续抓帧。')
        self._update_controls()

    def _selected_source(self) -> VideoSource:
        if self._is_rtsp_source():
            return VideoSource.rtsp(self.rtsp_url_edit.text())
        device = self.device_combo.currentData()
        if not isinstance(device, VideoDevice):
            raise ValueError("请选择可用的 USB 相机或视频采集卡。")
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
                QMessageBox.warning(self, "视频源忙", "视频源仍在关闭中，请稍后再试。")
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
        set_label_role(self.device_status_label, "statusSuccess")
        self._update_usb_resolution_status()

    @Slot(object)
    def _handle_decode_info(self, info: object) -> None:
        if self.sender() is not None and self.sender() is not self.worker:
            return
        if isinstance(info, DecodeInfo):
            self.decode_status_label.setText(info.label)

    def _update_encode_status_label(self, info: object) -> None:
        if isinstance(info, EncodeInfo):
            self.encode_status_label.setText(info.display_text())
            self.encode_status_label.setToolTip(
                f"编码后端：{info.backend or '未知'}；编解码器：{info.codec or '未知'}"
                + (f"；说明：{info.reason}" if info.reason else "")
            )
        elif self.recorder is None:
            self.encode_status_label.setText("编码状态：未录制")
            self.encode_status_label.setToolTip(
                "显示当前录像编码器状态（仅在经 1 帧探针实测通过后报告硬件编码）"
            )

    def _set_usb_pu_spin_value(self, key: str, value: float) -> None:
        spin = self.usb_pu_control_spins.get(key)
        if spin is None or not spin.isEnabled():
            return
        # Readback must not widen the range reported by the device.
        if not spin.minimum() <= value <= spin.maximum():
            self.usb_pu_status_label.setText(f"{key} 回读值超出设备声明范围，请重新打开设备。")
            return
        blocked = spin.blockSignals(True)
        spin.setValue(value)
        spin.blockSignals(blocked)

    def _reset_usb_pu_capabilities(self) -> None:
        self.usb_pu_status_label.setText("尚未读取设备 PU 范围，参数输入已禁用。")
        self._updating_usb_pu_controls = True
        try:
            for key, _label, _tip in USB_PU_CONTROL_UI_SPECS:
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
                "已读取设备 PU 范围；未声明有效范围的项已禁用。"
                if any(spin.isEnabled() for spin in self.usb_pu_control_spins.values())
                else "未获取设备 PU 范围，参数输入已禁用。"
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
            self.statusBar().showMessage("请先打开 USB 相机后再读取 PU 参数")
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
                self.statusBar().showMessage("USB PU 参数将在停止调整后写入设备")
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
        self.statusBar().showMessage("已下发 USB PU 控制参数")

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
        )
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
        if self._reload_expected is not None:
            self.marker_panel.reload_preview_feedback.emit('预览已关闭，未收到可核对的新帧。')
        self._reload_expected = None
        if worker is not None:
            worker.deleteLater()
        self.resolution = None
        self.source_fps = 0.0
        self._fps_samples.clear()
        self.active_source = None
        self.device_status_label.setText("未连接")
        set_label_role(self.device_status_label, "statusNeutral")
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
            device_label = self.active_source.label if self.active_source else '相机'
            session = RecordingSession(
                self.config.module_output_directory(MODULE_NOISE_DETECT),
                settings,
                source_fps=source_fps,
                export_spot_coordinates=self.export_spot_coordinates_check.isChecked(),
                record_video=True,
                device_name=device_label,
            )
            if self.resolution is not None:
                try:
                    session.prepare_video_writer(*self.resolution)
                except (OSError, ValueError, RuntimeError):
                    session.abort()
                    raise
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "无法开始记录", str(error))
            return
        self.session = session
        self._recording_stopping = False
        self.recorder = BackgroundRecorder(
            session, device=device_label,
            resolution=self.resolution,
        )
        self.recorder.finished.connect(self._recording_finished)
        self.recorder.start()
        self.worker.set_recorder(self.recorder, annotated=self.show_marker_boxes_check.isChecked())

        self.last_results_path = None
        self.record_status_label.setText("正在记录")
        set_label_role(self.record_status_label, "statusSuccess")
        if session.encode_info is not None:
            self._update_encode_status_label(session.encode_info)
        else:
            self.encode_status_label.setText("编码状态：正在探测并启动……")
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
        self.record_status_label.setText('正在排空后台写入队列……')
        set_label_role(self.record_status_label, "statusWarning")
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
        set_label_role(
            self.record_status_label,
            "statusError" if recorder.error else "statusNeutral",
        )
        self.frame_label.setText(str(recorder.written_count))
        self._update_encode_status_label(recorder.encode_info)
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
            self.config.module_output_directory(MODULE_NOISE_DETECT),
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
        set_label_role(self.record_status_label, "statusSuccess")
        self.device_status_label.setText("离线视频文件")
        set_label_role(self.device_status_label, "statusNeutral")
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
        self._display_detection = progress.detection
        self._display_arrays = None
        self._render_latest_frame()
        self.spot_count_label.setText(str(progress.detection.spot_count))
        self.fps_label.setText(f"{progress.processing_fps:.1f} FPS")
        if math.isfinite(progress.processing_fps) and progress.processing_fps > 0:
            self._fps_samples.append(progress.processing_fps)
            del self._fps_samples[:-30]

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
        set_label_role(
            self.record_status_label,
            "statusError" if error else (
                "statusWarning" if result is not None and result.status == "cancelled"
                else "statusSuccess"
            ),
        )
        self.analysis_progress.setFormat(state)
        self.device_status_label.setText("未连接")
        set_label_role(self.device_status_label, "statusNeutral")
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
        noise_dir = self.config.module_output_directory(MODULE_NOISE_DETECT)
        initial_directory = (
            self.last_results_path.parent
            if self.last_results_path is not None and self.last_results_path.exists()
            else (noise_dir if noise_dir.exists() else self.config.output_directory)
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

    def _update_output_path_label(self) -> None:
        noise_dir = self.config.module_output_directory(MODULE_NOISE_DETECT)
        image_dir = self.config.module_output_directory(MODULE_IMAGE_CALIB)
        dac_dir = self.config.module_output_directory(MODULE_DAC_CALIB)
        self.output_path_label.setText(str(noise_dir))
        self.output_path_label.setToolTip(
            f"当前输出根目录：{self.config.output_directory}\n"
            f"• 噪声监测：{noise_dir}\n"
            f"• 画面采集与校正：{image_dir}\n"
            f"• DAC 曲线标定：{dac_dir}"
        )

    @Slot()
    def _choose_output_directory(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "选择输出根目录",
            str(self.config.output_directory),
        )
        if selected:
            new_root = Path(selected)
            try:
                self.marker_panel.set_output_root(new_root / MODULE_IMAGE_CALIB)
            except ValueError as error:
                QMessageBox.warning(self, '无法切换输出目录', str(error))
                return
            self.config.output_directory = new_root
            self.dac_panel.set_output_root(self.config.module_output_directory(MODULE_DAC_CALIB))
            self._update_output_path_label()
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
        show_usb_pu = (not dac) and (
            self._active_tab != 1 or self.marker_panel.workflow_tabs.currentIndex() == 0
        )
        self.usb_scroll.setVisible(show_usb_pu)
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
            self.decode_status_label.setText('DAC 双路预览：Qt Multimedia（硬件解码状态未知）')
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
            QMessageBox.information(self, '标定进行中', '请先完成或取消当前标定，待设备状态恢复后再切换页面。')
        elif previous == 2 and not self.dac_panel.confirm_discard():
            pass
        elif self.session is not None or self.recorder is not None or self.analysis_worker is not None:
            QMessageBox.information(self, "任务进行中", "请先停止当前记录或离线视频分析后再切换页面。")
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
                self._sync_marker_source()
                self._update_controls()
                return
        self.tabs.blockSignals(True)
        self.tabs.setCurrentIndex(previous)
        self.tabs.blockSignals(False)

    def _poll_preview(self) -> None:
        if self._active_tab == 2 and self.dac_panel.connected:
            previews = getattr(self.dac_panel, 'previews', ())
            target_actual = (
                getattr(self.dac_panel, '_actual_resolutions', {}).get(1)
                or (getattr(previews[1], 'actual_resolution', None) if len(previews) >= 2 else None)
            )
            if target_actual != self._last_dac_target_resolution:
                self._last_dac_target_resolution = target_actual
                self._update_usb_resolution_status()
        elif self._last_dac_target_resolution is not None:
            self._last_dac_target_resolution = None
        if self.recorder is not None:
            self._update_encode_status_label(self.recorder.encode_info)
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
        if self._reload_expected is not None:
            expected, self._reload_expected = self._reload_expected, None
            if actual_resolution != expected:
                self._close_camera()
                message = '恢复预览时实际分辨率改变，已停止预览，请手动核对。'
                self.marker_panel.reload_preview_feedback.emit(message)
                self.statusBar().showMessage(message)
                return
            message = '已收到原分辨率的新帧，视频恢复；校正效果仍待核验。'
            self.marker_panel.reload_preview_feedback.emit(message)
            self.statusBar().showMessage(message)
        if actual_resolution != self.resolution:
            self._show_camera_resolution(*actual_resolution)
        if self._active_tab == 1:
            self.marker_panel.set_preview(packet.plain_frame, captured_at=packet.captured_at)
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
            Qt.TransformationMode.FastTransformation,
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
                self.record_status_label.setText("正在停止并保存分析结果，请稍后再关闭窗口")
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
                self.record_status_label.setText('记录仍在写入保存，请稍后再关闭窗口')
                return
            self._recording_finished()
        if self.worker is not None:
            self.worker.stop()
            if not self.worker.wait(3000):
                self._closing_window = False
                event.ignore()
                QMessageBox.warning(self, "无法退出", "视频源仍在关闭中，请稍后重试。")
                return
        self._unregister_windows_device_notification()
        self._hotplug_followups.clear()
        event.accept()
