from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from noise_detect.models import FrameRecord

DEFAULT_SPIKE_THRESHOLD = 5


@dataclass(frozen=True, slots=True)
class RecordingMetrics:
    total_frames: int
    active_frames: int
    active_rate: float
    nonzero_median: float
    nonzero_p95: float
    spike_threshold: int
    spike_frames: int
    spike_rate: float
    duration_seconds: float
    source_fps: float
    total_spots: int
    spots_per_second: float
    spots_per_minute: float

    def to_dict(self) -> dict[str, int | float]:
        return asdict(self)


def percentile(values: Sequence[int], probability: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower] * 1.0
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def average_spots_per_frame_group(
    counts: Sequence[int],
    frames_per_group: int,
) -> float:
    """Average group totals, counting a final partial group without scaling."""
    if frames_per_group < 1:
        raise ValueError("每组帧数必须大于 0。")
    if not counts:
        return 0.0

    group_totals = [
        sum(counts[start : start + frames_per_group])
        for start in range(0, len(counts), frames_per_group)
    ]
    return sum(group_totals) / len(group_totals)


def calculate_metrics(
    records: Sequence[FrameRecord],
    *,
    duration_seconds: float | None = None,
    source_fps: float | None = None,
    spike_threshold: int = DEFAULT_SPIKE_THRESHOLD,
) -> RecordingMetrics:
    if spike_threshold < 1:
        raise ValueError("尖峰阈值必须大于 0。")

    counts = [record.spot_count for record in records]
    nonzero_counts = [count for count in counts if count > 0]
    total_frames = len(counts)
    active_frames = len(nonzero_counts)
    spike_frames = sum(count >= spike_threshold for count in counts)
    total_spots = sum(counts)

    fps = max(0.0, source_fps or 0.0)
    measured_duration = max(
        (record.elapsed_seconds for record in records),
        default=0.0,
    )
    requested_duration = (
        max(0.0, duration_seconds) if duration_seconds is not None else 0.0
    )
    if fps > 0 and total_frames > 0:
        duration = total_frames / fps
        frames_per_second = max(1, round(fps))
        spots_per_second = average_spots_per_frame_group(
            counts,
            frames_per_second,
        )
        spots_per_minute = average_spots_per_frame_group(
            counts,
            frames_per_second * 60,
        )
    else:
        duration = requested_duration or measured_duration
        spots_per_second = total_spots / duration if duration > 0 else 0.0
        spots_per_minute = total_spots * 60 / duration if duration > 0 else 0.0

    return RecordingMetrics(
        total_frames=total_frames,
        active_frames=active_frames,
        active_rate=active_frames / total_frames if total_frames else 0.0,
        nonzero_median=percentile(nonzero_counts, 0.5),
        nonzero_p95=percentile(nonzero_counts, 0.95),
        spike_threshold=spike_threshold,
        spike_frames=spike_frames,
        spike_rate=spike_frames / total_frames if total_frames else 0.0,
        duration_seconds=duration,
        source_fps=fps,
        total_spots=total_spots,
        spots_per_second=spots_per_second,
        spots_per_minute=spots_per_minute,
    )
