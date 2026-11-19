from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

import cv2  # type: ignore[import-not-found]
import numpy as np  # type: ignore[import-not-found]
from matplotlib.backend_bases import MouseEvent  # type: ignore[import-not-found]
from matplotlib.backends.backend_qt import (  # type: ignore[import-not-found]
    NavigationToolbar2QT,
)
from matplotlib.backends.backend_qtagg import (  # type: ignore[import-not-found]
    FigureCanvasQTAgg,
)
from matplotlib.figure import Figure  # type: ignore[import-not-found]
from matplotlib.ticker import MaxNLocator  # type: ignore[import-not-found]
from PySide6.QtCore import QSize, Qt, QUrl  # type: ignore[import-not-found]
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from noise_detect.models import FrameRecord
from noise_detect.recording.metrics import (  # type: ignore[import-not-found]
    RecordingMetrics,
    calculate_metrics,
)
from noise_detect.ui.theme import (
    CONTROL_HEIGHT,
    apply_theme,
    chinese_font_properties,
    set_label_role,
    set_widget_property,
    style_video_placeholder,
)


def _resolve_session_video_path(output_directory: Path) -> Path | None:
    session_path = output_directory / "session.json"
    if session_path.is_file():
        try:
            payload = json.loads(session_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict):
            files = payload.get("files")
            if isinstance(files, dict):
                video_name = files.get("video")
                if isinstance(video_name, str) and video_name.strip():
                    candidate = output_directory / video_name
                    if candidate.is_file():
                        return candidate
    for fallback_name in ("recording.mp4", "recording.avi"):
        candidate = output_directory / fallback_name
        if candidate.is_file():
            return candidate
    return None


def _extract_video_frame_rgb(video_path: Path, frame_index: int) -> np.ndarray | None:
    target_index = max(0, int(frame_index) - 1)
    capture = cv2.VideoCapture(str(video_path), cv2.CAP_FFMPEG)
    if not capture.isOpened():
        capture.release()
        capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        capture.release()
        return None
    try:
        if target_index > 0:
            capture.set(cv2.CAP_PROP_POS_FRAMES, float(target_index))
        ok, frame = capture.read()
        if not ok or frame is None:
            return None
        if frame.ndim == 2:
            rgb = np.repeat(frame[:, :, np.newaxis], 3, axis=2)
        elif frame.ndim == 3 and frame.shape[2] == 3:
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        elif frame.ndim == 3 and frame.shape[2] == 4:
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGRA2RGB)
        else:
            return None
        return np.ascontiguousarray(rgb, dtype=np.uint8)
    finally:
        capture.release()


class ResultsDialog(QDialog):
    """Interactive line chart shown after recording stops."""

    WINDOW_SIZE_OPTIONS = (50, 100, 250, 500, 1000)
    HOVER_DISTANCE_PIXELS = 12.0

    def __init__(
        self,
        records: Sequence[FrameRecord],
        output_directory: Path,
        parent: QWidget | None = None,
        *,
        duration_seconds: float | None = None,
        source_fps: float | None = None,
    ) -> None:
        super().__init__(parent)
        self.records = tuple(records)
        self.output_directory = output_directory
        self._video_path = _resolve_session_video_path(self.output_directory)
        self.window_index = 0
        self.visible_records: tuple[FrameRecord, ...] = ()
        self.hovered_record: FrameRecord | None = None
        self.chart_font = chinese_font_properties()
        self.metrics = calculate_metrics(
            self.records,
            duration_seconds=duration_seconds,
            source_fps=source_fps,
        )

        self.setWindowTitle("逐帧白色光斑统计折线图")
        self.resize(1220, 780)
        self.setModal(True)
        apply_theme(self)
        self._build_ui()
        self._render_chart()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        metrics_grid = QGridLayout()
        metrics_grid.setSpacing(8)
        self.metric_labels: dict[str, QLabel] = {}
        for index, (key, title, value, tooltip) in enumerate(self._metric_presentations(self.metrics)):
            card = QFrame()
            set_widget_property(card, "role", "metricCard")
            card.setToolTip(tooltip)
            card.setCursor(Qt.CursorShape.WhatsThisCursor)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(10, 6, 10, 6)
            card_layout.setSpacing(2)

            title_label = QLabel(title)
            set_label_role(title_label, "muted")
            title_label.setToolTip(tooltip)

            value_label = QLabel(value)
            set_label_role(value_label, "metricHighlight" if key in ("total_spots", "active_rate") else "metricValue")
            value_label.setToolTip(tooltip)
            value_label.setCursor(Qt.CursorShape.WhatsThisCursor)

            card_layout.addWidget(title_label)
            card_layout.addWidget(value_label)
            metrics_grid.addWidget(card, index // 4, index % 4)
            self.metric_labels[key] = value_label
        root.addLayout(metrics_grid)

        self.figure = Figure(figsize=(10, 6), dpi=100, layout="constrained")
        self.canvas = FigureCanvasQTAgg(self.figure)
        self.axes = self.figure.subplots()
        self.navigation_toolbar = NavigationToolbar2QT(self.canvas, self)
        self.navigation_toolbar.setIconSize(QSize(18, 18))
        self.navigation_toolbar.setFixedHeight(CONTROL_HEIGHT + 2)
        self.navigation_toolbar.setToolTip(
            "可使用缩放、平移、复位及图片导出工具调整或保存折线图"
        )

        toolbar_row = QHBoxLayout()
        toolbar_row.setSpacing(6)
        toolbar_row.addWidget(self.navigation_toolbar, 1)
        toolbar_row.addWidget(QLabel("每屏显示："))
        self.window_size_combo = QComboBox()
        for size in self.WINDOW_SIZE_OPTIONS:
            self.window_size_combo.addItem(f"{size} 帧", size)
        self.window_size_combo.addItem("全部帧", 0)
        self.window_size_combo.setCurrentText("250 帧")
        self.window_size_combo.setMinimumWidth(104)
        self.window_size_combo.setToolTip("设置单屏折线图显示的帧数区间；总帧数较多时建议分段查看")
        self.window_size_combo.currentIndexChanged.connect(self._window_size_changed)
        toolbar_row.addWidget(self.window_size_combo)
        root.addLayout(toolbar_row)

        chart_card = QFrame()
        set_widget_property(chart_card, "role", "panelCard")
        chart_layout = QVBoxLayout(chart_card)
        chart_layout.setContentsMargins(6, 6, 6, 6)
        chart_layout.addWidget(self.canvas, 1)
        root.addWidget(chart_card, 1)

        self.hover_label = QLabel("将鼠标悬停于折线数据点，可查看帧序号、光斑数与经过时间；双击数据点可打开对应帧图像")
        self.hover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hover_label.setMinimumHeight(32)
        set_label_role(self.hover_label, "infoBanner")
        root.addWidget(self.hover_label)

        footer = QHBoxLayout()
        footer.setSpacing(6)
        self.previous_button = QPushButton("上一段")
        self.previous_button.setMinimumWidth(76)
        self.previous_button.setToolTip("查看上一帧区间")
        self.next_button = QPushButton("下一段")
        self.next_button.setMinimumWidth(76)
        self.next_button.setToolTip("查看下一帧区间")
        self.range_label = QLabel()
        set_label_role(self.range_label, "statusNeutral")
        self.window_jump_combo = QComboBox()
        self.window_jump_combo.setMinimumWidth(160)
        self.window_jump_combo.setToolTip("直接跳转至指定帧分段")
        close_button = QPushButton("关闭")
        close_button.setMinimumWidth(76)

        self.previous_button.clicked.connect(self._previous_window)
        self.next_button.clicked.connect(self._next_window)
        self.window_jump_combo.currentIndexChanged.connect(
            self._window_jump_changed
        )
        close_button.clicked.connect(self.accept)

        footer.addWidget(self.previous_button)
        footer.addWidget(self.next_button)
        footer.addWidget(self.range_label)
        footer.addStretch(1)
        footer.addWidget(QLabel("跳转至："))
        footer.addWidget(self.window_jump_combo)
        footer.addWidget(close_button)
        root.addLayout(footer)

        self.canvas.mpl_connect("motion_notify_event", self._handle_hover)
        self.canvas.mpl_connect("button_press_event", self._handle_double_click)
        self.canvas.mpl_connect("figure_leave_event", self._clear_hover)

    @property
    def window_size(self) -> int:
        value = self.window_size_combo.currentData()
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return 250
        return len(self.records) if parsed == 0 else parsed

    @property
    def window_count(self) -> int:
        if not self.records:
            return 1
        size = max(1, self.window_size)
        return (len(self.records) + size - 1) // size

    def _render_chart(self) -> None:
        self.window_index = min(max(self.window_index, 0), self.window_count - 1)
        start = self.window_index * max(1, self.window_size)
        end = start + max(1, self.window_size)
        self.visible_records = self.records[start:end]
        self.hovered_record = None

        self.axes.clear()
        if self.visible_records:
            frame_indices = [record.frame_index for record in self.visible_records]
            spot_counts = [record.spot_count for record in self.visible_records]
            show_markers = len(self.visible_records) <= 500
            self.line = self.axes.plot(
                frame_indices,
                spot_counts,
                color="#2563eb",
                linewidth=1.25,
                marker="o" if show_markers else None,
                markersize=3.5 if show_markers else 0,
                markerfacecolor="#ffffff",
                markeredgecolor="#2563eb",
                markeredgewidth=1.0,
            )[0]
            self.axes.set_xlim(frame_indices[0], frame_indices[-1] or 1)
        else:
            self.line = self.axes.plot([], [])[0]
            self.axes.text(
                0.5,
                0.5,
                "本次记录暂无有效帧",
                transform=self.axes.transAxes,
                horizontalalignment="center",
                verticalalignment="center",
            )

        self.axes.set_title("每帧白色光斑数量", fontproperties=self.chart_font)
        self.axes.set_xlabel("帧序号", fontproperties=self.chart_font)
        self.axes.set_ylabel("光斑数", fontproperties=self.chart_font)
        self.axes.xaxis.set_major_locator(MaxNLocator(integer=True))
        self.axes.yaxis.set_major_locator(MaxNLocator(integer=True))
        self.axes.grid(True, alpha=0.25)

        self.annotation = self.axes.annotate(
            "",
            xy=(0, 0),
            xytext=(14, 18),
            textcoords="offset points",
            bbox={"boxstyle": "round,pad=0.45", "fc": "white", "ec": "#2563eb"},
            arrowprops={"arrowstyle": "->", "color": "#2563eb"},
            annotation_clip=True,
            fontsize=10,
            fontproperties=self.chart_font,
            zorder=5,
        )
        # Hover text must not participate in constrained-layout calculations;
        # otherwise changing its text can resize and visually stretch the chart.
        self.annotation.set_in_layout(False)
        self.annotation.set_visible(False)

        if self.visible_records:
            first = self.visible_records[0].frame_index
            last = self.visible_records[-1].frame_index
            self.range_label.setText(
                f"帧 {first}–{last} · 第 {self.window_index + 1}/{self.window_count} 段"
            )
        else:
            self.range_label.setText("无数据")

        self._refresh_window_jump_options()
        self.previous_button.setEnabled(self.window_index > 0)
        self.next_button.setEnabled(self.window_index + 1 < self.window_count)
        self.hover_label.setText("将鼠标悬停于折线数据点，可查看帧序号、光斑数与经过时间；双击数据点可打开对应帧图像")
        self.canvas.draw_idle()

    @staticmethod
    def _metric_presentations(
        metrics: RecordingMetrics,
    ) -> tuple[tuple[str, str, str, str], ...]:
        return (
            (
                "total_frames",
                "统计总帧数",
                f"{metrics.total_frames}",
                "本次记录成功保存并纳入统计的画面总帧数。",
            ),
            (
                "active_rate",
                "光斑活跃率",
                f"{metrics.active_rate:.2%}",
                "至少检测到 1 个光斑的帧数 ÷ 总帧数，表示出现白色光斑的时间占比。",
            ),
            (
                "nonzero_median",
                "非零帧中位数",
                f"{metrics.nonzero_median:g}",
                "仅统计光斑数大于 0 的帧，其中位数反映活跃帧的典型光斑数量，受大量零值帧或极端尖峰的影响较小。",
            ),
            (
                "nonzero_p95",
                "非零帧 P95",
                f"{metrics.nonzero_p95:g}",
                "仅统计非零帧；约 95% 的活跃帧光斑数不超过该值，用于反映活跃帧的高位水平。",
            ),
            (
                "spike_rate",
                f"尖峰率 (≥{metrics.spike_threshold})",
                f"{metrics.spike_rate:.2%}",
                f"光斑数达到或超过 {metrics.spike_threshold} 的帧数 ÷ 总帧数，表示高光斑尖峰出现的频率。",
            ),
            (
                "total_spots",
                "累计光斑数",
                f"{metrics.total_spots}",
                "全部帧检测光斑数的累计总和；同一持续光斑可能在连续多帧中被重复计数。",
            ),
            (
                "spots_per_second",
                "平均每秒光斑",
                f"{metrics.spots_per_second:.2f}",
                "按相机 FPS 将记录划分为每秒帧组，分别累加各组光斑数后取算术平均；末组不足一秒时直接计入实际光斑数，不作整秒折算。",
            ),
            (
                "spots_per_minute",
                "平均每分钟光斑",
                f"{metrics.spots_per_minute:.2f}",
                "按相机 FPS × 60 将记录划分为每分钟帧组，分别累加各组光斑数后取算术平均；末组不足一分钟时直接计入实际光斑数，不作整分钟折算。",
            ),
        )

    def _record_at_event(self, event: MouseEvent) -> FrameRecord | None:
        if (
            not self.visible_records
            or event.inaxes is not self.axes
            or event.x is None
            or event.y is None
        ):
            return None

        data_points = np.asarray(
            [
                (record.frame_index, record.spot_count)
                for record in self.visible_records
            ],
            dtype=np.float64,
        )
        pixel_points = self.axes.transData.transform(data_points)
        mouse = np.asarray([event.x, event.y], dtype=np.float64)
        distances = np.linalg.norm(pixel_points - mouse, axis=1)
        if distances.size == 0:
            return None
        nearest_index = distances.tolist().index(min(distances))
        if distances[nearest_index] > self.HOVER_DISTANCE_PIXELS:
            return None
        return self.visible_records[nearest_index]

    def _handle_hover(self, event: MouseEvent) -> None:
        record = self._record_at_event(event)
        if record is None:
            self._clear_hover()
            return

        self.hovered_record = record
        self.annotation.xy = (record.frame_index, record.spot_count)
        nearest_pixel = self.axes.transData.transform(
            [(record.frame_index, record.spot_count)]
        )[0].tolist()
        if len(nearest_pixel) != 2:
            self._clear_hover()
            return
        point_x, point_y = nearest_pixel
        if not isinstance(point_x, (int, float)) or not isinstance(
            point_y, (int, float)
        ):
            self._clear_hover()
            return
        offset, horizontal_alignment, vertical_alignment = (
            self._adaptive_annotation_position(point_x, point_y)
        )
        self.annotation.set_position(offset)
        self.annotation.set_horizontalalignment(horizontal_alignment)
        self.annotation.set_verticalalignment(vertical_alignment)
        self.annotation.set_text(
            f"帧序号：{record.frame_index}\n光斑数：{record.spot_count}"
        )
        self.annotation.set_visible(True)
        if record.image_path:
            hint = "双击查看帧图像"
        elif self._video_path is not None:
            hint = "无光斑 · 双击从录像抽帧查看"
        else:
            hint = "无光斑 · 未单独保存帧图像"
        self.hover_label.setText(
            f"第 {record.frame_index} 帧 · 检测到 {record.spot_count} 个光斑 · "
            f"经过时间 {record.elapsed_seconds:.3f} 秒 · {hint}"
        )
        self.canvas.draw_idle()

    def _handle_double_click(self, event: MouseEvent) -> None:
        """Open the image when a chart data point is double-clicked."""
        if not getattr(event, "dblclick", False) or event.button != 1:
            return
        record = self._record_at_event(event)
        if record is None:
            return
        self.hovered_record = record
        self._open_record_image(record)

    def _adaptive_annotation_position(
        self,
        point_x: float,
        point_y: float,
    ) -> tuple[
        tuple[int, int],
        Literal["left", "right"],
        Literal["bottom", "top"],
    ]:
        """Place the tooltip toward the chart interior near every edge."""
        axes_bounds = self.axes.get_window_extent()
        place_left = point_x > axes_bounds.x0 + axes_bounds.width / 2
        place_below = point_y > axes_bounds.y0 + axes_bounds.height / 2
        horizontal_offset = -16 if place_left else 16
        vertical_offset = -16 if place_below else 16
        horizontal_alignment = "right" if place_left else "left"
        vertical_alignment = "top" if place_below else "bottom"
        return (
            (horizontal_offset, vertical_offset),
            horizontal_alignment,
            vertical_alignment,
        )

    def _clear_hover(self, _event: object | None = None) -> None:
        if hasattr(self, "annotation"):
            self.annotation.set_visible(False)
        self.hovered_record = None
        self.hover_label.setText("将鼠标悬停于折线数据点，可查看帧序号、光斑数与经过时间；双击数据点可打开对应帧图像")
        self.canvas.draw_idle()

    def _refresh_window_jump_options(self) -> None:
        window_count = self.window_count
        current_index = self.window_index
        blocked = self.window_jump_combo.blockSignals(True)
        try:
            self.window_jump_combo.clear()
            window_size = max(1, self.window_size)
            for index in range(window_count):
                start = index * window_size
                end = min(start + window_size, len(self.records))
                if start < end:
                    first = self.records[start].frame_index
                    last = self.records[end - 1].frame_index
                    label = f"第 {index + 1} 段（帧 {first}–{last}）"
                else:
                    label = f"第 {index + 1} 段"
                self.window_jump_combo.addItem(label, index)
            self.window_jump_combo.setCurrentIndex(current_index)
        finally:
            self.window_jump_combo.blockSignals(blocked)
        self.window_jump_combo.setEnabled(window_count > 1)

    def _window_jump_changed(self, index: int) -> None:
        if index < 0 or index == self.window_index:
            return
        self.window_index = index
        self._render_chart()

    def _window_size_changed(self) -> None:
        self.window_index = 0
        self._render_chart()

    def _previous_window(self) -> None:
        self.window_index -= 1
        self._render_chart()

    def _next_window(self) -> None:
        self.window_index += 1
        self._render_chart()

    def _open_record_image(self, record: FrameRecord) -> None:
        if record.image_path:
            image_path = self.output_directory / record.image_path
            if not image_path.is_file():
                QMessageBox.warning(
                    self,
                    "图像不存在",
                    f"未找到第 {record.frame_index} 帧图像：\n{image_path}",
                )
                return
            preview = ImagePreviewDialog(
                record.frame_index,
                record.spot_count,
                image_path,
                self,
            )
            preview.exec()
            return

        if self._video_path is not None:
            rgb_frame = _extract_video_frame_rgb(self._video_path, record.frame_index)
            if rgb_frame is None:
                QMessageBox.warning(
                    self,
                    "无法提取帧图像",
                    f"无法从录像中读取第 {record.frame_index} 帧：\n{self._video_path}",
                )
                return
            preview = ImagePreviewDialog(
                record.frame_index,
                record.spot_count,
                rgb_frame=rgb_frame,
                video_path=self._video_path,
                parent=self,
            )
            preview.exec()
            return

        QMessageBox.information(
            self,
            "未保存帧图像",
            f"第 {record.frame_index} 帧未检测到白色光斑，未单独保存帧图像。",
        )


class ImagePreviewDialog(QDialog):
    def __init__(
        self,
        frame_index: int,
        spot_count: int,
        image_path: Path | None = None,
        parent: QWidget | None = None,
        *,
        rgb_frame: np.ndarray | None = None,
        video_path: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.image_path = image_path
        self.video_path = video_path
        self.setWindowTitle(f"第 {frame_index} 帧 · 光斑数 {spot_count}")
        self.resize(960, 700)
        apply_theme(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)
        title = QLabel(f"帧序号：{frame_index}　|　检测光斑数：{spot_count}")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")
        root.addWidget(title)

        image_label = QLabel()
        image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        style_video_placeholder(image_label)
        if rgb_frame is not None:
            array = np.ascontiguousarray(rgb_frame, dtype=np.uint8)
            qimage = QImage(
                array.data,
                array.shape[1],
                array.shape[0],
                array.strides[0],
                QImage.Format.Format_RGB888,
            ).copy()
            pixmap = QPixmap.fromImage(qimage)
        elif image_path is not None:
            pixmap = QPixmap(str(image_path))
        else:
            pixmap = QPixmap()
        image_label.setPixmap(
            pixmap.scaled(
                920,
                600,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
        root.addWidget(image_label, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        buttons.addStretch(1)
        open_target = self.image_path or self.video_path
        if open_target is not None:
            button_label = (
                "使用系统默认应用打开"
                if self.image_path is not None
                else "使用系统默认应用打开录像"
            )
            open_file_button = QPushButton(button_label)
            open_file_button.setMinimumWidth(148)
            open_file_button.clicked.connect(self._open_file)
            buttons.addWidget(open_file_button)
        close_button = QPushButton("关闭")
        close_button.setMinimumWidth(76)
        close_button.clicked.connect(self.accept)
        buttons.addWidget(close_button)
        root.addLayout(buttons)

    def _open_file(self) -> None:
        target = self.image_path or self.video_path
        if target is None or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))):
            QMessageBox.warning(self, "无法打开", f"无法打开文件：\n{target}")
