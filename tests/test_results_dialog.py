from __future__ import annotations

import json
from pathlib import Path

import cv2  # type: ignore[import-not-found]
import numpy as np  # type: ignore[import-not-found]
from matplotlib.backend_bases import MouseEvent  # type: ignore[import-not-found]
from PySide6.QtWidgets import QApplication, QMessageBox  # type: ignore[import-not-found]

from noise_detect.models import FrameRecord
from noise_detect.ui.results_dialog import (  # type: ignore[import-not-found]
    ImagePreviewDialog,
    ResultsDialog,
)


def test_results_dialog_segments_chart_and_shows_hovered_frame(
    tmp_path: Path,
) -> None:
    application = QApplication.instance() or QApplication([])
    records = [
        FrameRecord(
            frame_index=index,
            timestamp=f"2026-01-01T00:00:{index % 60:02d}+08:00",
            elapsed_seconds=index / 30,
            spot_count=index % 5,
            image_path=f"frames/frame_{index:06d}.jpg",
        )
        for index in range(1, 301)
    ]

    dialog = ResultsDialog(records, tmp_path, duration_seconds=10.0)

    assert application is not None
    assert dialog.window_size == 250
    assert (
        dialog.metrics.spots_per_second
        == sum(record.spot_count for record in records) / 10
    )
    assert dialog.window_count == 2
    assert dialog.chart_font.get_file() is not None
    assert "时间占比" in dialog.metric_labels["active_rate"].toolTip()
    assert "典型光斑数量" in dialog.metric_labels["nonzero_median"].toolTip()
    assert "95%" in dialog.metric_labels["nonzero_p95"].toolTip()
    assert "尖峰出现的频率" in dialog.metric_labels["spike_rate"].toolTip()
    assert "每秒帧组" in dialog.metric_labels["spots_per_second"].toolTip()
    assert "每分钟帧组" in dialog.metric_labels["spots_per_minute"].toolTip()
    assert dialog.visible_records[0].frame_index == 1
    assert dialog.visible_records[-1].frame_index == 250

    assert dialog.window_jump_combo.count() == 2
    dialog.window_jump_combo.setCurrentIndex(1)

    assert dialog.visible_records[0].frame_index == 251
    assert dialog.visible_records[-1].frame_index == 300

    record = dialog.visible_records[9]
    x, y = dialog.axes.transData.transform((record.frame_index, record.spot_count))
    event = MouseEvent("motion_notify_event", dialog.canvas, x, y)
    dialog._handle_hover(event)

    assert dialog.hovered_record == record
    assert f"帧序号：{record.frame_index}" in dialog.annotation.get_text()
    assert f"光斑数：{record.spot_count}" in dialog.annotation.get_text()
    assert "状态：" not in dialog.annotation.get_text()
    assert "含义：" not in dialog.annotation.get_text()
    assert not hasattr(dialog, "open_image_button")

    opened_records: list[FrameRecord] = []
    dialog._open_record_image = lambda selected: opened_records.append(selected)  # type: ignore[method-assign]
    double_click = MouseEvent(
        "button_press_event",
        dialog.canvas,
        x,
        y,
        button=1,
        dblclick=True,
    )
    dialog._handle_double_click(double_click)
    assert opened_records == [record]

    assert not dialog.annotation.get_in_layout()
    dialog.canvas.draw()

    bounds = dialog.axes.get_window_extent()
    left_bottom = dialog._adaptive_annotation_position(bounds.x0, bounds.y0)
    right_top = dialog._adaptive_annotation_position(bounds.x1, bounds.y1)
    assert left_bottom == ((16, 16), "left", "bottom")
    assert right_top == ((-16, -16), "right", "top")
    dialog.close()


def test_results_dialog_handles_empty_image_path_without_video(tmp_path: Path, monkeypatch) -> None:
    QApplication.instance() or QApplication([])
    record = FrameRecord(
        frame_index=1,
        timestamp="2026-01-01T00:00:00+08:00",
        elapsed_seconds=0.0,
        spot_count=0,
        image_path="",
    )
    dialog = ResultsDialog([record], tmp_path, duration_seconds=0.1)
    infos: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda _parent, title, text: infos.append((title, text)),
    )
    monkeypatch.setattr(
        ImagePreviewDialog,
        "exec",
        lambda _self: (_ for _ in ()).throw(AssertionError("should not open directory")),
    )
    dialog._open_record_image(record)
    assert len(infos) == 1
    assert "未检测到白色光斑" in infos[0][1]
    dialog.close()


def test_results_dialog_extracts_zero_spot_frame_from_recording_video(tmp_path: Path, monkeypatch) -> None:
    QApplication.instance() or QApplication([])
    video_path = tmp_path / "recording.avi"
    writer = cv2.VideoWriter(str(video_path), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (32, 24), True)
    assert writer.isOpened()
    try:
        for value in (20, 120, 220):
            writer.write(np.full((24, 32, 3), value, dtype=np.uint8))
    finally:
        writer.release()
    (tmp_path / "session.json").write_text(
        json.dumps({"files": {"video": "recording.avi"}}),
        encoding="utf-8",
    )
    records = [
        FrameRecord(1, "2026-01-01T00:00:00+08:00", 0.0, 0, ""),
        FrameRecord(2, "2026-01-01T00:00:00+08:00", 0.1, 0, ""),
        FrameRecord(3, "2026-01-01T00:00:00+08:00", 0.2, 0, ""),
    ]
    dialog = ResultsDialog(records, tmp_path, duration_seconds=0.3)
    shown: list[tuple[int, int, Path | None, Path | None]] = []

    def fake_exec(self_preview: ImagePreviewDialog) -> int:
        shown.append((self_preview.video_path is not None, self_preview.image_path is None, self_preview.video_path, self_preview.image_path))
        return 0

    monkeypatch.setattr(ImagePreviewDialog, "exec", fake_exec)
    dialog._open_record_image(records[1])
    assert shown == [(1, 1, video_path, None)]
    dialog.close()
