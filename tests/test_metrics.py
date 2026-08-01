from __future__ import annotations

from noise_detect.models import FrameRecord
from noise_detect.recording.metrics import (  # type: ignore[import-not-found]
    calculate_metrics,
)


def test_calculate_zero_aware_recording_metrics() -> None:
    counts = [0, 1, 2, 0, 5, 0, 10]
    records = [
        FrameRecord(
            frame_index=index,
            timestamp="2026-01-01T00:00:00+08:00",
            elapsed_seconds=index * 0.5,
            spot_count=count,
            image_path=f"frames/frame_{index:06d}.jpg",
        )
        for index, count in enumerate(counts, start=1)
    ]

    metrics = calculate_metrics(records, duration_seconds=3.5, spike_threshold=5)

    assert metrics.total_frames == 7
    assert metrics.active_frames == 4
    assert metrics.active_rate == 4 / 7
    assert metrics.nonzero_median == 3.5
    assert round(metrics.nonzero_p95, 2) == 9.25
    assert metrics.spike_frames == 2
    assert metrics.spike_rate == 2 / 7
    assert metrics.total_spots == 18
    assert metrics.spots_per_second == 18 / 3.5
    assert metrics.spots_per_minute == 18 * 60 / 3.5


def test_metrics_match_single_active_frame_example() -> None:
    records = [
        FrameRecord(
            frame_index=index,
            timestamp="2026-01-01T00:00:00+08:00",
            elapsed_seconds=(index - 1) / 30,
            spot_count=1 if index == 17 else 0,
            image_path=f"frames/frame_{index:06d}.jpg",
        )
        for index in range(1, 18)
    ]

    metrics = calculate_metrics(records, source_fps=22.015)

    assert metrics.total_frames == 17
    assert metrics.active_frames == 1
    assert round(metrics.active_rate * 100, 2) == 5.88
    assert metrics.nonzero_median == 1
    assert metrics.nonzero_p95 == 1
    assert metrics.spike_frames == 0
    assert metrics.spike_rate == 0
    assert metrics.total_spots == 1
    assert metrics.spots_per_second == 1
    assert round(metrics.duration_seconds, 6) == round(17 / 22.015, 6)
    assert metrics.spots_per_minute == 1


def test_partial_second_group_uses_actual_total_without_scaling() -> None:
    records = [
        FrameRecord(
            frame_index=index,
            timestamp="2026-01-01T00:00:00+08:00",
            elapsed_seconds=(index - 1) / 30,
            spot_count=1,
            image_path="",
        )
        for index in range(1, 16)
    ]

    metrics = calculate_metrics(
        records,
        duration_seconds=0.9,
        source_fps=30.0,
    )

    assert metrics.duration_seconds == 0.5
    assert metrics.total_spots == 15
    assert metrics.spots_per_second == 15.0
    assert metrics.spots_per_minute == 15.0


def test_metrics_average_complete_and_partial_frame_groups() -> None:
    counts = [8] + [0] * 29 + [9] + [0] * 29 + [7] + [0] * 26
    records = [
        FrameRecord(
            frame_index=index,
            timestamp="2026-01-01T00:00:00+08:00",
            elapsed_seconds=(index - 1) / 30,
            spot_count=count,
            image_path="",
        )
        for index, count in enumerate(counts, start=1)
    ]

    metrics = calculate_metrics(records, source_fps=30.0)

    assert len(records) == 87
    assert metrics.total_spots == 24
    assert metrics.spots_per_second == 8.0
    assert metrics.spots_per_minute == 24.0
