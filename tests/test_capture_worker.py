from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import Mock, call, patch

import cv2  # type: ignore[import-not-found]
import numpy as np
import pytest

from noise_detect.camera.capture_worker import (
    CaptureWorker,
    RTSP_FFMPEG_CAPTURE_OPTIONS,
    RTSP_OPEN_TIMEOUT_MSEC,
    RTSP_READ_TIMEOUT_MSEC,
    VideoDevice,
    VideoSource,
    apply_usb_pu_controls,
    open_capture,
    open_rtsp_capture,
    open_video_capture,
    probe_camera_indices,
    probe_video_devices,
    read_usb_pu_controls,
    resolve_capture_fps,
)
from noise_detect.models import DetectionSettings, UsbPuControlSettings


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
            "noise_detect.camera.capture_worker._macos_video_devices",
            return_value=[],
        ),
        patch(
            "noise_detect.camera.capture_worker.open_video_capture",
            side_effect=make_capture,
        ) as open_capture,
    ):
        assert probe_camera_indices(max_devices=3) == [1]

    assert [call.args[0] for call in open_capture.call_args_list] == [0, 1, 2]
    assert all(capture.release.called for capture in captures)


def test_windows_probe_preserves_directshow_names_indices_and_ids() -> None:
    # Names must come from DirectShow order, not Qt/SetupAPI order. Two
    # identical names remain distinct, including cameras not yet ready to open.
    candidates = [
        VideoDevice(0, "UV CAM", "usb-path-a"),
        VideoDevice(1, "Unavailable camera", "usb-path-b"),
        VideoDevice(2, "UV CAM", "usb-path-c"),
    ]
    captures = [Mock(), Mock(), Mock()]
    for capture, opened in zip(captures, (True, False, True)):
        capture.isOpened.return_value = opened
    with (
        patch("noise_detect.camera.capture_worker.sys.platform", "win32"),
        patch("noise_detect.camera.capture_worker._windows_video_devices",
              return_value=candidates),
        patch("noise_detect.camera.capture_worker.open_video_capture",
              side_effect=captures) as open_capture,
    ):
        assert probe_video_devices(max_devices=3) == candidates
    open_capture.assert_not_called()


def test_windows_empty_inventory_does_not_probe_indices() -> None:
    capture = Mock()
    capture.isOpened.return_value = True
    with (
        patch("noise_detect.camera.capture_worker.sys.platform", "win32"),
        patch("noise_detect.camera.capture_worker._windows_video_devices",
              return_value=[]),
        patch("noise_detect.camera.capture_worker.open_video_capture", return_value=capture) as open_capture,
    ):
        assert probe_video_devices(max_devices=1) == []
    open_capture.assert_not_called()


def test_windows_name_lookup_converts_metadata_without_reordering() -> None:
    with patch("noise_detect.camera.windows_devices.enumerate_video_devices",
               return_value=[("UV CAM", "path-b"), ("UV CAM", "path-a")]):
        from noise_detect.camera.capture_worker import _windows_video_devices

        assert _windows_video_devices() == [
            VideoDevice(0, "UV CAM", "path-b"), VideoDevice(1, "UV CAM", "path-a")]


def test_windows_name_lookup_failure_is_not_an_empty_inventory() -> None:
    with patch("noise_detect.camera.windows_devices.enumerate_video_devices",
               side_effect=OSError("COM unavailable")):
        from noise_detect.camera.capture_worker import _windows_video_devices

        with pytest.raises(OSError, match="COM unavailable"):
            _windows_video_devices()


def test_windows_open_video_capture_uses_directshow_backend() -> None:
    capture = Mock()
    with (
        patch("noise_detect.camera.capture_worker.sys.platform", "win32"),
        patch(
            "noise_detect.camera.capture_worker.cv2.VideoCapture",
            return_value=capture,
        ) as open_video,
    ):
        assert open_video_capture(2) is capture

    open_video.assert_called_once_with(2, cv2.CAP_DSHOW)


def test_resolve_capture_fps_uses_backend_value_without_reading_frames() -> None:
    capture = Mock()
    capture.get.return_value = 29.97

    assert resolve_capture_fps(capture) == 29.97
    capture.read.assert_not_called()


def test_resolve_capture_fps_rechecks_after_stream_warmup() -> None:
    capture = Mock()
    capture.get.side_effect = [0.0, 30.0]
    capture.read.return_value = (True, object())

    assert resolve_capture_fps(capture, warmup_frames=2) == 30.0
    assert capture.read.call_count == 2


def test_resolve_capture_fps_measures_frame_arrival_when_driver_reports_zero() -> None:
    capture = Mock()
    capture.get.return_value = 0.0
    capture.read.return_value = (True, object())

    with patch(
        "noise_detect.camera.capture_worker.time.monotonic_ns",
        side_effect=[1_000_000_000, 1_050_000_000, 1_100_000_000, 1_150_000_000],
    ):
        measured_fps = resolve_capture_fps(
            capture,
            warmup_frames=0,
            sample_frames=4,
        )

    assert measured_fps == 20.0


def test_resolve_capture_fps_returns_zero_when_frames_cannot_be_sampled() -> None:
    capture = Mock()
    capture.get.return_value = float("nan")
    capture.read.return_value = (False, None)

    assert resolve_capture_fps(capture, warmup_frames=1, sample_frames=2) == 0.0


def test_macos_probe_preserves_capture_card_name() -> None:
    captures = [Mock(), Mock()]
    for capture in captures:
        capture.isOpened.return_value = True

    with (
        patch("noise_detect.camera.capture_worker.sys.platform", "darwin"),
        patch(
            "noise_detect.camera.capture_worker._macos_video_devices",
            return_value=[VideoDevice(0, "AFN_Cap video"), VideoDevice(1, "FaceTime HD Camera")],
        ),
        patch(
            "noise_detect.camera.capture_worker.open_video_capture",
            side_effect=captures,
        ) as open_capture,
    ):
        assert probe_video_devices() == [
            VideoDevice(index=0, name="AFN_Cap video"),
            VideoDevice(index=1, name="FaceTime HD Camera"),
        ]

    assert [call.args[0] for call in open_capture.call_args_list] == [0, 1]
    assert all(capture.release.called for capture in captures)


def test_usb_source_preserves_device_name_for_ui_and_session() -> None:
    source = VideoSource.usb(0, "AFN_Cap video")

    assert source.kind == "usb"
    assert source.device_index == 0
    assert source.label == "AFN_Cap video"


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
    observed_options = []
    def open_with_options(*args):
        observed_options.append(os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS"))
        return capture
    with (
        patch.dict(os.environ, {'NOISE_DETECT_RTSP_DECODER': 'opencv'}, clear=True),
        patch("noise_detect.camera.capture_worker.cv2.VideoCapture", side_effect=open_with_options) as open_video,
    ):
        assert open_rtsp_capture("rtsp://camera.example.test/live") is capture
        assert observed_options[0] == (
            "rtsp_transport;udp|max_delay;0|reorder_queue_size;0|"
            "fflags;nobuffer|flags;low_delay|avioflags;direct|"
            "probesize;32|analyzeduration;0"
        )
        assert RTSP_FFMPEG_CAPTURE_OPTIONS == observed_options[0]
        assert "OPENCV_FFMPEG_CAPTURE_OPTIONS" not in os.environ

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


def test_open_capture_delegates_to_usb_opener() -> None:
    source = VideoSource.usb(0, "AFN_Cap video")
    capture = Mock()
    with patch(
        "noise_detect.camera.capture_worker.open_video_capture", return_value=capture
    ) as open_usb:
        assert open_capture(source) is capture

    open_usb.assert_called_once_with(0)


def test_open_capture_delegates_to_rtsp_opener() -> None:
    source = VideoSource.rtsp("rtsp://camera.example.test/live")
    capture = Mock()
    with patch(
        "noise_detect.camera.capture_worker.open_rtsp_capture", return_value=capture
    ) as open_rtsp:
        assert open_capture(source) is capture

    open_rtsp.assert_called_once_with(source.rtsp_url)


def test_apply_usb_pu_controls_writes_active_values() -> None:
    capture = Mock()
    capture.set.return_value = True

    results = apply_usb_pu_controls(
        capture,
        UsbPuControlSettings(brightness=12.0, contrast=34.0),
    )

    assert results == {"brightness": True, "contrast": True}
    assert capture.set.call_args_list == [
        call(cv2.CAP_PROP_BRIGHTNESS, 12.0),
        call(cv2.CAP_PROP_CONTRAST, 34.0),
    ]


def test_read_usb_pu_controls_returns_finite_values() -> None:
    capture = Mock()
    values = {
        cv2.CAP_PROP_BRIGHTNESS: 12.0,
        cv2.CAP_PROP_CONTRAST: 34.0,
    }
    capture.get.side_effect = lambda property_id: values.get(property_id, float("nan"))

    controls = read_usb_pu_controls(capture)

    assert controls["brightness"] == 12.0
    assert controls["contrast"] == 34.0
    assert "saturation" not in controls


@pytest.mark.parametrize(
    "kind,preview_only,requested,expected",
    [
        ("usb", False, (640, 480), [(cv2.CAP_PROP_FRAME_WIDTH, 640), (cv2.CAP_PROP_FRAME_HEIGHT, 480)]),
        ("usb", False, None, []),
        ("usb", True, (640, 480), [(cv2.CAP_PROP_FRAME_WIDTH, 640), (cv2.CAP_PROP_FRAME_HEIGHT, 480)]),
        ("usb", True, (1920, 1080), [(cv2.CAP_PROP_FRAME_WIDTH, 1920), (cv2.CAP_PROP_FRAME_HEIGHT, 1080)]),
        ("usb", True, None, [(cv2.CAP_PROP_FRAME_WIDTH, 1920), (cv2.CAP_PROP_FRAME_HEIGHT, 1080)]),
        ("rtsp", False, (640, 480), []),
        ("rtsp", True, (640, 480), []),
    ],
)
def test_capture_worker_applies_usb_resolution_before_probing_in_both_modes(
    monkeypatch, kind, preview_only, requested, expected,
) -> None:
    source = VideoSource.usb(0) if kind == "usb" else VideoSource.rtsp("rtsp://example.test/live")
    worker = CaptureWorker(
        source,
        DetectionSettings(),
        preview_only=preview_only,
        usb_resolution=requested,
    )

    class FakeCapture:
        def __init__(self) -> None:
            self.set_calls: list[tuple[int, int]] = []
            self.probed = False

        def isOpened(self) -> bool:
            return True

        def set(self, prop: int, value: int) -> bool:
            assert not self.probed
            self.set_calls.append((prop, value))
            return True

        def get(self, prop: int) -> float:
            self.probed = True
            assert self.set_calls == expected
            return 30.0 if prop == cv2.CAP_PROP_FPS else 8.0

        def read(self):
            assert self.set_calls == expected
            worker.stop()
            return True, np.zeros((8, 8, 3), np.uint8)

        def release(self) -> None:
            pass

    capture = FakeCapture()
    monkeypatch.setattr("noise_detect.camera.capture_worker.open_capture", lambda _src: capture)
    worker.run()
    assert capture.set_calls == expected
    packet = worker.take_latest()
    assert packet is not None
    assert packet.plain_frame.shape == (8, 8, 3)


@pytest.mark.parametrize("size", [(0, 480), (640, -1), (640, True), (640,), (640.0, 480)])
def test_capture_worker_rejects_invalid_usb_resolution(size) -> None:
    with pytest.raises(ValueError):
        CaptureWorker(VideoSource.usb(0), DetectionSettings(), usb_resolution=size)
