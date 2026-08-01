from __future__ import annotations

from pathlib import Path

from noise_detect.recording.file_naming import (  # type: ignore[import-not-found]
    build_csv_filename,
    parse_fps_from_csv_filename,
)


def test_csv_filename_rounds_camera_fps_to_integer() -> None:
    assert build_csv_filename(30.00003) == "spot_counts_fps_30.csv"
    assert build_csv_filename(29.6) == "spot_counts_fps_30.csv"
    assert build_csv_filename(29.4) == "spot_counts_fps_29.csv"
    assert parse_fps_from_csv_filename(Path("spot_counts_fps_30.csv")) == 30.0
