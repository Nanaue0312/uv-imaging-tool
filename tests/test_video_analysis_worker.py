from pathlib import Path
import re

import cv2
import numpy as np

from noise_detect.camera.video_analysis_worker import VideoAnalysisWorker
from noise_detect.models import DetectionSettings


def _write_video(path: Path) -> None:
    writer = cv2.VideoWriter(
        str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (32, 24), True
    )
    assert writer.isOpened()
    try:
        for x in (4, 12, 20):
            frame = np.zeros((24, 32, 3), dtype=np.uint8)
            cv2.circle(frame, (x, 12), 2, (255, 255, 255), -1)
            writer.write(frame)
    finally:
        writer.release()


def test_video_analysis_writes_frame_time_axis_and_metadata(tmp_path: Path) -> None:
    video_path = tmp_path / "spots.avi"
    _write_video(video_path)

    worker = VideoAnalysisWorker(video_path, tmp_path / "output", DetectionSettings())
    worker.run()

    assert worker.error is None
    assert worker.result is not None
    result = worker.result
    assert result.status == "completed"
    assert len(result.records) == 3
    assert [record.frame_index for record in result.records] == [1, 2, 3]
    assert result.records[0].elapsed_seconds == 0.0
    assert result.records[-1].elapsed_seconds == 0.2
    assert re.fullmatch(
        r"视频文件_spots_\d{8}_\d{6}_\d{6}", result.summary.output_directory.name
    )
    assert result.summary.csv_path.exists()
    metadata = (result.summary.output_directory / "session.json").read_text(
        encoding="utf-8"
    )
    assert '"kind": "video_file"' in metadata
    assert '"time_basis": "frame_index / source_fps (first frame at 0)"' in metadata
    progress = worker.take_latest()
    assert progress.processed_frames == 3
    assert worker.take_latest() is None


def test_video_analysis_hides_marker_boxes_in_saved_frames(tmp_path: Path) -> None:
    video_path = tmp_path / "spots.avi"
    _write_video(video_path)

    worker = VideoAnalysisWorker(
        video_path,
        tmp_path / "output",
        DetectionSettings(min_spot_area=1, blur_kernel_size=1, morphology_kernel_size=1),
        show_marker_boxes=False,
    )
    worker.run()

    assert worker.error is None
    assert worker.result is not None
    assert worker.result.records[0].spot_count == 1
    image_path = worker.result.summary.output_directory / "frames/frame_000001.jpg"
    saved_frame = cv2.imread(str(image_path))
    assert saved_frame is not None
    assert saved_frame[9, 2].max() < 80


def test_video_analysis_skips_zero_spot_frame_jpegs(tmp_path: Path) -> None:
    video_path = tmp_path / "spots.avi"
    _write_video(video_path)

    worker = VideoAnalysisWorker(video_path, tmp_path / "output", DetectionSettings())
    worker.run()

    assert worker.error is None
    assert worker.result is not None
    assert [record.spot_count for record in worker.result.records] == [0, 0, 0]
    assert [record.image_path for record in worker.result.records] == ["", "", ""]
    assert list((worker.result.summary.output_directory / "frames").glob("*.jpg")) == []


def test_video_analysis_can_cancel_and_keeps_partial_records(tmp_path: Path) -> None:
    video_path = tmp_path / "spots.avi"
    _write_video(video_path)

    worker = VideoAnalysisWorker(video_path, tmp_path / "output", DetectionSettings())
    worker.stop()
    worker.run()

    assert worker.error is None
    assert worker.result is not None
    assert worker.result.status == "cancelled"
    assert worker.result.records == []
    assert worker.result.summary.csv_path.exists()


def test_video_analysis_rejects_negative_reported_frame_count(tmp_path: Path, monkeypatch) -> None:
    video_path = tmp_path / "corrupt.mkv"
    video_path.write_bytes(b"corrupt")

    class CorruptCapture:
        def isOpened(self) -> bool:
            return True

        def get(self, prop: int) -> float:
            if prop == cv2.CAP_PROP_FPS:
                return 30.0
            if prop == cv2.CAP_PROP_FRAME_COUNT:
                return -276701161105643264.0
            return 0.0

        def release(self) -> None:
            pass

    monkeypatch.setattr(cv2, "VideoCapture", lambda *_args, **_kwargs: CorruptCapture())
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    worker = VideoAnalysisWorker(video_path, output_dir, DetectionSettings())
    worker.run()

    assert worker.error is not None and "元数据异常" in worker.error
    assert worker.result is None
    assert list(output_dir.iterdir()) == []
