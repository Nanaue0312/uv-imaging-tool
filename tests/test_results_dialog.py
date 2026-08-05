from __future__ import annotations

from pathlib import Path

from matplotlib.backend_bases import MouseEvent  # type: ignore[import-not-found]
from PySide6.QtWidgets import QApplication  # type: ignore[import-not-found]

from noise_detect.models import FrameRecord
from noise_detect.ui.results_dialog import ResultsDialog  # type: ignore[import-not-found]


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
