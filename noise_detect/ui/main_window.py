from __future__ import annotations

from pathlib import Path

import numpy as np  # type: ignore[import-not-found]
from PySide6.QtCore import QTimer, Qt, Slot  # type: ignore[import-not-found]
from PySide6.QtGui import (  # type: ignore[import-not-found]
    QCloseEvent,
    QImage,
    QPixmap,
    QResizeEvent,
)
from PySide6.QtWidgets import (  # type: ignore[import-not-found]
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from noise_detect.camera.capture_worker import (
    CaptureWorker,
    VideoSource,
    probe_camera_indices,
)
from noise_detect.config import AppConfig
from noise_detect.models import DetectionSettings
from noise_detect.recording.result_loader import (  # type: ignore[import-not-found]
    load_recording,
)
from noise_detect.recording.session import RecordingSession
from noise_detect.ui.results_dialog import ResultsDialog  # type: ignore[import-not-found]


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("灰度画面白色光斑统计")
        self.resize(1180, 760)

        self.config = AppConfig.load()
        self.worker: CaptureWorker | None = None
        self.active_source: VideoSource | None = None
        self.session: RecordingSession | None = None
        self.resolution: tuple[int, int] | None = None
        self.source_fps = 0.0
        self.latest_pixmap: QPixmap | None = None
        self.last_results_path: Path | None = None

        self._build_ui()
        self._apply_settings(self.config.detection)
        self.output_path_label.setText(str(self.config.output_directory))
        self._connect_signals()
        self._refresh_devices()
        self._update_controls()

        self.elapsed_timer = QTimer(self)
        self.elapsed_timer.setInterval(50)
        self.elapsed_timer.timeout.connect(self._update_elapsed_time)

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)

        device_group = QGroupBox("设备与记录")
        device_layout = QHBoxLayout(device_group)
        self.source_combo = QComboBox()
        self.source_combo.addItem("USB 相机", "usb")
        self.source_combo.addItem("RTSP 流", "rtsp")
        self.usb_source_label = QLabel("USB 相机：")
        self.device_combo = QComboBox()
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
        device_layout.addWidget(self.device_combo)
        device_layout.addWidget(self.refresh_button)
        device_layout.addWidget(self.rtsp_url_edit, 1)
        device_layout.addWidget(self.open_button)
        device_layout.addWidget(self.close_button)
        device_layout.addWidget(self.output_button)
        device_layout.addWidget(self.output_path_label, 1)
        device_layout.addWidget(self.start_button)
        device_layout.addWidget(self.stop_button)
        device_layout.addWidget(self.view_results_button)
        root.addWidget(device_group)

        content_layout = QHBoxLayout()
        self.video_label = QLabel("请打开 USB 相机")
        self.video_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video_label.setMinimumSize(720, 540)
        self.video_label.setStyleSheet(
            "QLabel { background: #111827; color: #d1d5db; border: 1px solid #374151; }"
        )
        content_layout.addWidget(self.video_label, 1)

        side_layout = QVBoxLayout()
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
        settings_buttons = QHBoxLayout()
        self.save_settings_button = QPushButton("保存参数")
        self.reset_settings_button = QPushButton("恢复默认")
        settings_buttons.addWidget(self.save_settings_button)
        settings_buttons.addWidget(self.reset_settings_button)
        settings_form.addRow(settings_buttons)
        side_layout.addWidget(settings_group)
        side_layout.addStretch(1)
        content_layout.addLayout(side_layout)
        root.addLayout(content_layout, 1)

        self.setCentralWidget(central)
        self.statusBar().showMessage("就绪")

    @staticmethod
    def _make_spin(minimum: int, maximum: int, step: int = 1) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setSingleStep(step)
        return spin

    def _connect_signals(self) -> None:
        self.source_combo.currentIndexChanged.connect(self._source_changed)
        self.rtsp_url_edit.textChanged.connect(self._update_controls)
        self.refresh_button.clicked.connect(self._refresh_devices)
        self.open_button.clicked.connect(self._open_camera)
        self.close_button.clicked.connect(self._close_camera)
        self.output_button.clicked.connect(self._choose_output_directory)
        self.start_button.clicked.connect(self._start_recording)
        self.stop_button.clicked.connect(self._stop_recording)
        self.view_results_button.clicked.connect(self._view_frame_results)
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
        return "请输入 RTSP 地址并打开视频源" if self._is_rtsp_source() else "请打开 USB 相机"

    @Slot()
    def _refresh_devices(self) -> None:
        if self._is_rtsp_source():
            return
        self.device_combo.clear()
        self.statusBar().showMessage("正在扫描相机设备……")
        indices = probe_camera_indices()
        for index in indices:
            self.device_combo.addItem(f"相机 {index}", index)
        if not indices:
            self.device_combo.addItem("未发现相机", None)
            self.statusBar().showMessage("未发现可用的 USB 相机")
        else:
            self.statusBar().showMessage(f"发现 {len(indices)} 个相机设备")
        self._update_controls()

    @Slot()
    def _open_camera(self) -> None:
        try:
            settings = self._current_settings()
            source = self._selected_source()
        except (TypeError, ValueError) as error:
            QMessageBox.warning(self, "参数错误", str(error))
            return

        worker = CaptureWorker(source, settings)
        worker.frame_ready.connect(self._handle_frame)
        worker.camera_opened.connect(self._handle_camera_opened)
        worker.camera_error.connect(self._handle_camera_error)
        worker.finished.connect(self._handle_worker_finished)
        self.worker = worker
        self.active_source = source
        worker.start()
        self.device_status_label.setText("正在连接……")
        status_message = "正在连接 RTSP 流……" if source.kind == "rtsp" else "正在打开相机……"
        self.statusBar().showMessage(status_message)
        self._update_controls()

    def _selected_source(self) -> VideoSource:
        if self._is_rtsp_source():
            return VideoSource.rtsp(self.rtsp_url_edit.text())
        device_index = self.device_combo.currentData()
        if device_index is None:
            raise ValueError("请选择一个可用的 USB 相机。")
        try:
            return VideoSource.usb(int(device_index))
        except (TypeError, ValueError) as error:
            raise ValueError("USB 相机编号无效。") from error

    @Slot()
    def _close_camera(self) -> None:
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
        self.resolution = (width, height)
        self.source_fps = max(0.0, source_fps)
        fps_text = f"，{self.source_fps:.2f} FPS" if self.source_fps > 0 else ""
        self.device_status_label.setText(f"已连接（{width} × {height}{fps_text}）")
        self.statusBar().showMessage("视频源已打开")
        self._update_controls()

    @Slot(object, int, float)
    def _handle_frame(
        self,
        frame: object,
        spot_count: int,
        fps: float,
    ) -> None:
        image_array = np.asarray(frame, dtype=np.uint8)
        if image_array.ndim != 3 or image_array.shape[2] != 3:
            return
        height, width, _ = image_array.shape
        bytes_per_line = image_array.strides[0]
        image = QImage(
            image_array.data,
            width,
            height,
            bytes_per_line,
            QImage.Format.Format_RGB888,
        ).copy()
        self.latest_pixmap = QPixmap.fromImage(image)
        self._render_latest_frame()
        self.spot_count_label.setText(str(spot_count))
        self.fps_label.setText(f"{fps:.1f} FPS")

        if self.session is not None:
            try:
                record = self.session.append(spot_count, image_array)
            except (OSError, RuntimeError, ValueError) as error:
                self._recording_error(str(error))
                return
            self.frame_label.setText(str(record.frame_index))

    @Slot(str)
    def _handle_camera_error(self, message: str) -> None:
        QMessageBox.critical(self, "视频源错误", message)
        if self.session is not None:
            self._stop_recording()
        self.statusBar().showMessage(message)

    @Slot()
    def _handle_worker_finished(self) -> None:
        if self.session is not None:
            self._stop_recording()
        self._reset_camera_state()

    def _reset_camera_state(self) -> None:
        worker = self.worker
        self.worker = None
        if worker is not None:
            worker.deleteLater()
        self.resolution = None
        self.source_fps = 0.0
        self.active_source = None
        self.device_status_label.setText("未连接")
        self.fps_label.setText("0.0")
        self.video_label.setPixmap(QPixmap())
        self.video_label.setText(self._video_prompt())
        self.latest_pixmap = None
        self.statusBar().showMessage("视频源已关闭")
        self._update_controls()

    @Slot()
    def _start_recording(self) -> None:
        if self.worker is None or not self.worker.isRunning():
            QMessageBox.warning(self, "无法记录", "请先打开视频源。")
            return
        try:
            settings = self._current_settings()
            session = RecordingSession(
                self.config.output_directory,
                settings,
                source_fps=self.source_fps,
            )
        except (OSError, ValueError) as error:
            QMessageBox.critical(self, "无法开始记录", str(error))
            return
        self.session = session

        self.last_results_path = None
        self.record_status_label.setText("正在记录")
        self.elapsed_label.setText("00:00:00.000")
        self.frame_label.setText("0")
        self.elapsed_timer.start()
        self.statusBar().showMessage(f"正在记录到 {session.output_directory}")
        self._update_controls()

    @Slot()
    def _stop_recording(self) -> None:
        session = self.session
        if session is None:
            return
        self.session = None
        self.elapsed_timer.stop()
        device_name = (
            self.active_source.label
            if self.active_source is not None
            else self.device_combo.currentText()
        )
        try:
            summary = session.stop(device=device_name, resolution=self.resolution)
        except (OSError, RuntimeError, ValueError) as error:
            session.abort()
            QMessageBox.critical(self, "导出失败", str(error))
            self.record_status_label.setText("导出失败")
        else:
            self.last_results_path = summary.csv_path
            self.record_status_label.setText("已停止")
            self.elapsed_label.setText(self._format_duration(summary.duration_seconds))
            results_dialog = ResultsDialog(
                session.records,
                summary.output_directory,
                self,
                duration_seconds=summary.duration_seconds,
                source_fps=session.source_fps,
            )
            results_dialog.exec()
            self.statusBar().showMessage(f"记录已保存到 {summary.output_directory}")
        self._update_controls()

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
            self.config.save()
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "参数保存失败", str(error))
            return
        self.statusBar().showMessage("检测参数已保存")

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
        camera_running = self.worker is not None and self.worker.isRunning()
        recording = self.session is not None
        is_rtsp = self._is_rtsp_source()
        has_source = (
            bool(self.rtsp_url_edit.text().strip())
            if is_rtsp
            else self.device_combo.currentData() is not None
        )
        self.source_combo.setEnabled(not camera_running)
        self.refresh_button.setEnabled(not camera_running and not is_rtsp)
        self.device_combo.setEnabled(not camera_running and not is_rtsp)
        self.rtsp_url_edit.setEnabled(not camera_running and is_rtsp)
        self.open_button.setEnabled(not camera_running and has_source)
        self.close_button.setEnabled(camera_running)
        self.output_button.setEnabled(not recording)
        self.start_button.setEnabled(camera_running and not recording)
        self.stop_button.setEnabled(recording)
        self.view_results_button.setEnabled(not recording)
        self.save_settings_button.setEnabled(not recording)
        self.reset_settings_button.setEnabled(not recording)
        for spin in self._setting_spins():
            spin.setEnabled(not recording)

    def _render_latest_frame(self) -> None:
        if self.latest_pixmap is None:
            return
        scaled = self.latest_pixmap.scaled(
            self.video_label.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.video_label.setPixmap(scaled)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._render_latest_frame()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.session is not None:
            self._stop_recording()
        if self.worker is not None:
            self.worker.stop()
            if not self.worker.wait(3000):
                event.ignore()
                QMessageBox.warning(self, "无法退出", "相机仍在关闭，请稍后重试。")
                return
        event.accept()
