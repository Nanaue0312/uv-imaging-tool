from __future__ import annotations

import csv
import json
from pathlib import Path

from noise_detect.recording.result_loader import (  # type: ignore[import-not-found]
    load_recording,
)


def test_load_recording_from_session_file(tmp_path: Path) -> None:
    output = tmp_path / "session"
    output.mkdir()
    csv_path = output / "spot_counts_fps_30.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(
            [
                "frame_index",
                "timestamp",
                "elapsed_seconds",
                "spot_count",
                "image_path",
                "spot_coordinates",
            ]
        )
        writer.writerow(
            [
                1,
                "2026-01-01T00:00:00+08:00",
                "0.1",
                3,
                "frames/a.jpg",
                '[[2.0,3.0],[10.5,11.25]]',
            ]
        )
        writer.writerow([2, "2026-01-01T00:00:00+08:00", "0.2", 0, "frames/b.jpg"])
        writer.writerow([3, "2026-01-01T00:00:00+08:00", "0.3", 0, ""])
    session_path = output / "session.json"
    session_path.write_text(
        json.dumps(
            {
                "duration_seconds": 0.3,
                "source_fps": 999.0,
                "files": {"csv": "spot_counts_fps_30.csv"},
            }
        ),
        encoding="utf-8",
    )

    records, directory, duration_seconds, source_fps = load_recording(session_path)

    assert directory == output.resolve()
    assert duration_seconds == 0.3
    assert source_fps == 30.0
    assert [record.frame_index for record in records] == [1, 2, 3]
    assert [record.spot_count for record in records] == [3, 0, 0]
    assert records[0].image_path == "frames/a.jpg"
    assert records[2].image_path == ""
    assert records[0].spot_coordinates == ((2.0, 3.0), (10.5, 11.25))
