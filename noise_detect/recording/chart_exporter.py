from __future__ import annotations

from pathlib import Path
from typing import Sequence

import matplotlib

matplotlib.use("Agg")
from matplotlib.figure import Figure  # noqa: E402

from noise_detect.models import FrameRecord


def export_chart(records: Sequence[FrameRecord], output_path: Path) -> Path | None:
    if not records:
        return None

    elapsed = [record.elapsed_seconds for record in records]
    counts = [record.spot_count for record in records]
    average = sum(counts) / len(counts)

    figure = Figure(figsize=(10, 5), dpi=140, layout="constrained")
    axes = figure.subplots()
    axes.plot(elapsed, counts, linewidth=1.0, color="#2563eb")
    axes.set_title("White Spot Count Over Time")
    axes.set_xlabel("Elapsed Time (s)")
    axes.set_ylabel("Spot Count")
    axes.grid(True, alpha=0.3)
    axes.text(
        0.99,
        0.98,
        f"frames={len(records)}  min={min(counts)}  max={max(counts)}  avg={average:.2f}",
        transform=axes.transAxes,
        horizontalalignment="right",
        verticalalignment="top",
        fontsize=9,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(output_path)
    figure.clear()
    return output_path
