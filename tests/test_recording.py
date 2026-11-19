import csv
import json
from pathlib import Path

import cv2  # type: ignore[import-not-found]
import numpy as np  # type: ignore[import-not-found]

from noise_detect.models import DetectionSettings
from noise_detect.recording.session import RecordingSession


def test_recording_exports_csv_chart_and_metadata(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path, DetectionSettings(), source_fps=30.0)
    first_frame = np.zeros((24, 32, 3), dtype=np.uint8)
    first_frame[:, :, 0] = 255
    second_frame = np.full((24, 32, 3), 127, dtype=np.uint8)
    session.append(2, first_frame)
    session.append(4, second_frame)
    summary = session.stop(device="相机 0", resolution=(640, 480))

    assert summary.total_frames == 2
    assert summary.csv_path.exists()
    assert summary.csv_path.name == "spot_counts_fps_30.csv"
    assert summary.chart_path is None
    assert summary.session_path.exists()

    with summary.csv_path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert [row["spot_count"] for row in rows] == ["2", "4"]
    assert [row["image_path"] for row in rows] == [
        "frames/frame_000001.jpg",
        "frames/frame_000002.jpg",
    ]
    assert "spot_coordinates" not in rows[0]
    assert "spot_coordinates" not in rows[0]
    for row in rows:
        image_path = summary.output_directory / row["image_path"]
        assert image_path.exists()
        assert cv2.imread(str(image_path)) is not None

    metadata = json.loads(summary.session_path.read_text(encoding="utf-8"))
    assert metadata["total_frames"] == 2
    assert metadata["resolution"] == [640, 480]
    assert metadata["source_fps"] == 30.0
    assert metadata["files"]["csv"] == "spot_counts_fps_30.csv"
    assert metadata["calculation_duration_seconds"] == round(2 / 30, 6)
    assert metadata["files"]["frames"] == "frames"
    assert metadata["export_spot_coordinates"] is False
    assert metadata["export_spot_coordinates"] is False
    assert "chart" not in metadata["files"]
    assert metadata["metrics"]["total_frames"] == 2
    assert metadata["metrics"]["active_rate"] == 1.0
    assert metadata["metrics"]["nonzero_median"] == 3.0
    assert metadata["metrics"]["nonzero_p95"] == 3.9
    assert metadata["metrics"]["total_spots"] == 6
    assert metadata["metrics"]["source_fps"] == 30.0
    assert metadata["metrics"]["spots_per_second"] == 6.0
    assert metadata["metrics"]["spots_per_minute"] == 6.0


def test_recording_optionally_exports_spot_coordinates(tmp_path: Path) -> None:
    session = RecordingSession(
        tmp_path,
        DetectionSettings(),
        source_fps=30.0,
        export_spot_coordinates=True,
    )
    frame = np.zeros((24, 32, 3), dtype=np.uint8)
    session.append(2, frame, spot_coordinates=((2, 3), (10.5, 11.25)))
    summary = session.stop(device="相机 0", resolution=(32, 24))

    with summary.csv_path.open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    assert rows[0]["spot_coordinates"] == "[[2.0,3.0],[10.5,11.25]]"
    assert json.loads(rows[0]["spot_coordinates"]) == [[2.0, 3.0], [10.5, 11.25]]
    assert session.records[0].spot_coordinates == ((2.0, 3.0), (10.5, 11.25))

    metadata = json.loads(summary.session_path.read_text(encoding="utf-8"))
    assert metadata["export_spot_coordinates"] is True


def test_recording_spots_only_skips_zero_spot_jpegs_by_default(tmp_path: Path) -> None:
    session = RecordingSession(tmp_path, DetectionSettings(), source_fps=30.0)
    frame = np.zeros((24, 32, 3), dtype=np.uint8)
    first = session.append(0, frame)
    second = session.append(2, frame)
    summary = session.stop(device="相机 0", resolution=(32, 24))

    assert first.image_path == ""
    assert second.image_path == "frames/frame_000002.jpg"
    assert not (summary.output_directory / "frames/frame_000001.jpg").exists()
    assert (summary.output_directory / "frames/frame_000002.jpg").is_file()
    assert session.saved_frame_images == 1
    metadata = json.loads(summary.session_path.read_text(encoding="utf-8"))
    assert metadata["frame_image_policy"] == "spots_only"
    assert metadata["saved_frame_images"] == 1


def test_recording_all_policy_saves_zero_spot_jpegs(tmp_path: Path) -> None:
    session = RecordingSession(
        tmp_path,
        DetectionSettings(),
        source_fps=30.0,
        frame_image_policy="all",
    )
    frame = np.zeros((24, 32, 3), dtype=np.uint8)
    first = session.append(0, frame)
    summary = session.stop(device="相机 0", resolution=(32, 24))

    assert first.image_path == "frames/frame_000001.jpg"
    assert (summary.output_directory / "frames/frame_000001.jpg").is_file()
    metadata = json.loads(summary.session_path.read_text(encoding="utf-8"))
    assert metadata["frame_image_policy"] == "all"
    assert metadata["saved_frame_images"] == 1
