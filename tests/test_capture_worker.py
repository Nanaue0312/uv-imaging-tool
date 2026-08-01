from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import Mock, patch

import cv2  # type: ignore[import-not-found]

from noise_detect.camera.capture_worker import (
    RTSP_FFMPEG_CAPTURE_OPTIONS,
    RTSP_OPEN_TIMEOUT_MSEC,
    RTSP_READ_TIMEOUT_MSEC,
    VideoSource,
    open_capture,
    open_rtsp_capture,
    probe_camera_indices,
)


def test_linux_probe_uses_video_device_paths() -> None:
    paths = [Path("/dev/video2"), Path("/dev/video0"), Path("/dev/video-note")]

    with (
        patch("noise_detect.camera.capture_worker.sys.platform", "linux"),
        patch("noise_detect.camera.capture_worker.Path.glob", return_value=paths),
        patch("noise_detect.camera.capture_worker.open_video_capture") as open_capture,
    ):
        assert probe_camera_indices() == [0, 2]

    open_capture.assert_not_called()


def test_macos_probe_opens_camera_indices() -> None:
    captures: list[Mock] = []

    def make_capture(index: int) -> Mock:
        capture = Mock()
        capture.isOpened.return_value = index == 1
        captures.append(capture)
        return capture

    with (
        patch("noise_detect.camera.capture_worker.sys.platform", "darwin"),
        patch(
            "noise_detect.camera.capture_worker.open_video_capture",
            side_effect=make_capture,
        ) as open_capture,
    ):
        assert probe_camera_indices(max_devices=3) == [1]

    assert [call.args[0] for call in open_capture.call_args_list] == [0, 1, 2]
    assert all(capture.release.called for capture in captures)


def test_rtsp_source_validates_url_and_redacts_credentials() -> None:
    source = VideoSource.rtsp("rtsp://operator:secret@camera.example.test:8554/live")

    assert source.kind == "rtsp"
    assert source.rtsp_url == "rtsp://operator:secret@camera.example.test:8554/live"
    assert source.label == "RTSP camera.example.test:8554"
    assert "operator" not in source.label
    assert "secret" not in source.label


def test_rtsp_source_rejects_invalid_urls() -> None:
    for url in ("", "http://camera.example.test/live", "rtsp:///live", "rtsp://camera:bad/live"):
        try:
            VideoSource.rtsp(url)
        except ValueError:
            continue
        raise AssertionError(f"无效 RTSP 地址未被拒绝：{url}")


def test_open_rtsp_capture_uses_fixed_low_latency_configuration() -> None:
    capture = Mock()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch("noise_detect.camera.capture_worker.cv2.VideoCapture", return_value=capture) as open_video,
    ):
        assert open_rtsp_capture("rtsp://camera.example.test/live") is capture
        assert os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] == (
            "rtsp_transport;udp|max_delay;0|reorder_queue_size;0|"
            "fflags;nobuffer|flags;low_delay|avioflags;direct|"
            "probesize;32|analyzeduration;0"
        )
        assert RTSP_FFMPEG_CAPTURE_OPTIONS == os.environ[
            "OPENCV_FFMPEG_CAPTURE_OPTIONS"
        ]

    assert open_video.call_args.args == (
        "rtsp://camera.example.test/live",
        cv2.CAP_FFMPEG,
        [
            cv2.CAP_PROP_OPEN_TIMEOUT_MSEC,
            RTSP_OPEN_TIMEOUT_MSEC,
            cv2.CAP_PROP_READ_TIMEOUT_MSEC,
            RTSP_READ_TIMEOUT_MSEC,
        ],
    )


def test_open_capture_delegates_to_rtsp_opener() -> None:
    source = VideoSource.rtsp("rtsp://camera.example.test/live")
    capture = Mock()
    with patch(
        "noise_detect.camera.capture_worker.open_rtsp_capture", return_value=capture
    ) as open_rtsp:
        assert open_capture(source) is capture

    open_rtsp.assert_called_once_with(source.rtsp_url)
