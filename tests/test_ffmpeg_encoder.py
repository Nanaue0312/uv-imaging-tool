from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import subprocess
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from noise_detect.camera.video_analysis_worker import VideoAnalysisWorker
from noise_detect.detection.frame_marker import encode_frame_marker
from noise_detect.models import DetectionSettings
from noise_detect.recording import video_encoder
from noise_detect.recording.session import RecordingSession


@pytest.fixture(autouse=True)
def _reset_encoder_cache():
    video_encoder.clear_encoder_probe_cache()
    yield
    video_encoder.clear_encoder_probe_cache()


def _touch_exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"stub")
    if os.name != "nt":
        path.chmod(0o755)
    return path


def test_resolve_ffmpeg_binary_priority_and_invalid_override(tmp_path, monkeypatch):
    monkeypatch.delenv("NOISE_DETECT_ALLOW_SYSTEM_FFMPEG", raising=False)
    monkeypatch.delenv("NOISE_DETECT_FFMPEG_PATH", raising=False)
    monkeypatch.setattr(video_encoder, "__file__", str(tmp_path / "noise_detect/recording/video_encoder.py"))
    exe_name = video_encoder._ffmpeg_executable_name()
    bundled = _touch_exe(tmp_path / "tools" / "ffmpeg" / video_encoder._platform_key() / exe_name)
    override = _touch_exe(tmp_path / "custom" / exe_name)

    monkeypatch.setattr(
        video_encoder,
        "inspect_ffmpeg_binary",
        lambda path: video_encoder.FfmpegBinaryInfo(path.resolve(), "7.1", False, False, "--enable-shared"),
    )

    info, reason = video_encoder.resolve_ffmpeg_binary()
    assert info is not None and info.path == bundled.resolve() and reason == ""

    monkeypatch.setenv("NOISE_DETECT_FFMPEG_PATH", str(override))
    info, reason = video_encoder.resolve_ffmpeg_binary()
    assert info is not None and info.path == override.resolve() and reason == ""

    monkeypatch.setenv("NOISE_DETECT_FFMPEG_PATH", str(tmp_path / "missing" / exe_name))
    info, reason = video_encoder.resolve_ffmpeg_binary()
    assert info is None and "NOISE_DETECT_FFMPEG_PATH" in reason


def test_resolve_ffmpeg_binary_accepts_gpl_by_default_and_honors_require_lgpl(tmp_path, monkeypatch):
    monkeypatch.delenv("NOISE_DETECT_REQUIRE_LGPL", raising=False)
    monkeypatch.delenv("NOISE_DETECT_DISABLE_SYSTEM_FFMPEG", raising=False)
    monkeypatch.delenv("NOISE_DETECT_FFMPEG_PATH", raising=False)
    monkeypatch.setattr(video_encoder, "__file__", str(tmp_path / "noise_detect/recording/video_encoder.py"))
    exe_name = video_encoder._ffmpeg_executable_name()
    bundled = _touch_exe(tmp_path / "tools" / "ffmpeg" / video_encoder._platform_key() / exe_name)

    monkeypatch.setattr(
        video_encoder,
        "inspect_ffmpeg_binary",
        lambda path: video_encoder.FfmpegBinaryInfo(path.resolve(), "8.0", True, False, "--enable-gpl --enable-libx264"),
    )
    info, reason = video_encoder.resolve_ffmpeg_binary()
    assert info is not None and info.path == bundled.resolve() and reason == ""

    monkeypatch.setenv("NOISE_DETECT_REQUIRE_LGPL", "1")
    info, reason = video_encoder.resolve_ffmpeg_binary()
    assert info is None and "GPL" in reason


def test_probe_video_encoder_caches_and_falls_back_through_candidates(tmp_path, monkeypatch):
    monkeypatch.delenv("NOISE_DETECT_VIDEO_ENCODER", raising=False)
    fake_bin = video_encoder.FfmpegBinaryInfo(tmp_path / "ffmpeg.exe", "7.1", False, False, "")
    monkeypatch.setattr(video_encoder, "resolve_ffmpeg_binary", lambda: (fake_bin, ""))
    probe_calls: list[str] = []

    def fake_probe(_path, spec):
        probe_calls.append(spec.codec)
        if spec.codec == "h264_mf":
            return True, ""
        return False, "unavailable"

    monkeypatch.setattr(video_encoder, "_probe_single_spec", fake_probe)
    spec1, info1 = video_encoder.probe_video_encoder("auto")
    spec2, info2 = video_encoder.probe_video_encoder("auto")
    assert spec1 is not None and spec1.codec == "h264_mf"
    assert spec2 is not None and spec2.codec == "h264_mf"
    assert info1 == info2
    assert info1.state == "hardware"
    assert "h264_nvenc 不可用" in info1.reason
    assert len(probe_calls) == probe_calls.index("h264_mf") + 1


def test_open_video_writer_falls_back_to_opencv_for_tiny_or_odd_dimensions(tmp_path, monkeypatch):
    fake_bin = video_encoder.FfmpegBinaryInfo(tmp_path / "ffmpeg.exe", "7.1", False, False, "")
    monkeypatch.setattr(video_encoder, "resolve_ffmpeg_binary", lambda: (fake_bin, ""))
    monkeypatch.setattr(video_encoder, "_probe_single_spec", lambda _p, spec: (spec.codec == "h264_nvenc", ""))

    writer = video_encoder.open_video_writer(tmp_path, 31, 23, 30.0)
    try:
        assert isinstance(writer, video_encoder.OpenCvVideoWriter)
        assert writer.encode_info.state == "fallback_opencv"
        assert "31x23" in writer.encode_info.reason
    finally:
        writer.close()


def test_ffmpeg_writer_propagates_async_write_error_and_drains_stderr(tmp_path, monkeypatch):
    class FakeStdin:
        closed = False

        def write(self, _data):
            raise BrokenPipeError("broken pipe")

        def close(self):
            self.closed = True

    class FakeStderr:
        def __init__(self):
            self._chunks = [b"rtsp://user:secret@host/stream encoder failure\n", b""]

        def read(self, _size):
            return self._chunks.pop(0) if self._chunks else b""

    class FakeProc:
        def __init__(self):
            self.stdin = FakeStdin()
            self.stderr = FakeStderr()
            self.returncode = 1

        def poll(self):
            return None

        def wait(self, timeout=None):
            _ = timeout
            return 1

        def terminate(self):
            pass

        def kill(self):
            pass

    monkeypatch.setattr(video_encoder.subprocess, "Popen", lambda *a, **kw: FakeProc())
    spec = video_encoder._platform_encoder_specs()[0]
    info = video_encoder.EncodeInfo(state="hardware", backend=spec.backend, codec=spec.codec)
    writer = video_encoder.FfmpegVideoWriter(
        tmp_path / "ffmpeg.exe",
        spec,
        tmp_path / "recording.mp4",
        640,
        480,
        30.0,
        info,
    )
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    with pytest.raises(OSError):
        for _ in range(40):
            writer.write(frame)
            time.sleep(0.01)
    assert "secret" not in writer._stderr_summary()
    writer.close(finalize_faststart=False)


def test_ffmpeg_writer_keeps_fmp4_when_faststart_fails(tmp_path, monkeypatch):
    class FakeStdin:
        closed = False

        def write(self, _data):
            pass

        def close(self):
            self.closed = True

    class FakeStderr:
        def read(self, _size):
            return b""

    class FakeProc:
        def __init__(self):
            self.stdin = FakeStdin()
            self.stderr = FakeStderr()
            self.returncode = 0

        def poll(self):
            return None

        def wait(self, timeout=None):
            _ = timeout
            return 0

    out_path = tmp_path / "recording.mp4"
    out_path.write_bytes(b"valid-fmp4-payload")
    monkeypatch.setattr(video_encoder.subprocess, "Popen", lambda *a, **kw: FakeProc())
    monkeypatch.setattr(
        video_encoder.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=1, stdout=b"", stderr=b"remux failed"),
    )
    spec = video_encoder._platform_encoder_specs()[0]
    info = video_encoder.EncodeInfo(state="hardware", backend=spec.backend, codec=spec.codec)
    writer = video_encoder.FfmpegVideoWriter(
        tmp_path / "ffmpeg.exe",
        spec,
        out_path,
        640,
        480,
        30.0,
        info,
    )
    writer.close(finalize_faststart=True)
    assert out_path.read_bytes() == b"valid-fmp4-payload"


def _require_real_ffmpeg():
    binary_info, reason = video_encoder.resolve_ffmpeg_binary()
    if binary_info is None:
        pytest.skip(reason or "No usable FFmpeg binary available for real encoder test")
    return binary_info


@pytest.mark.parametrize("encoder_mode", ["nvenc", "mf"])
def test_real_ffmpeg_full_range_and_analysis_roundtrip(tmp_path, encoder_mode):
    if os.name == "nt" and encoder_mode in ("nvenc", "mf"):
        pass
    else:
        pytest.skip("Windows hardware encoder test")

    _require_real_ffmpeg()
    spec, info = video_encoder.probe_video_encoder(encoder_mode)
    if spec is None:
        pytest.skip(f"{encoder_mode} unavailable on this machine: {info.reason}")

    # Build a 960x540 frame (frame_marker requires width >= 960 so cell >= 3)
    # with 3 spots (>=5 px after 3x3 Gaussian + morph open) and an embedded
    # frame_marker (low=16, high=64).
    width, height = 960, 540
    fps = 29.97
    total_frames = 37
    out_root = tmp_path / "rec"
    out_root.mkdir()
    session = RecordingSession(
        out_root,
        DetectionSettings(),
        source_fps=fps,
        record_video=True,
        frame_image_policy="spots_only",
        video_encoder_factory=lambda directory, w, h, f: video_encoder.open_video_writer(
            directory, w, h, f, encoder_mode=encoder_mode
        ),
    )

    for index in range(1, total_frames + 1):
        frame = np.zeros((height, width, 3), dtype=np.uint8)
        frame[100:105, 100:105] = 255
        frame[180:186, 220:226] = 235
        frame[260:265, 340:345] = 245
        frame = encode_frame_marker(frame, index, stream_id=987654321)
        frame.setflags(write=False)
        session.append(
            3,
            frame,
            elapsed_seconds=(index - 1) / fps,
            device_stream_id=987654321,
            device_frame_seq=index,
            device_marker_checked=True,
        )
    summary = session.stop(
        device="test-cam",
        resolution=(width, height),
        duration_seconds=total_frames / fps,
    )
    assert session.video_path is not None and session.video_path.suffix == ".mp4"
    assert session.encode_info is not None and session.encode_info.codec == spec.codec

    # Read back with VideoAnalysisWorker and verify exact frame count, all 3 spots, and all 37 markers.
    analysis_out = tmp_path / "analysis"
    analysis_out.mkdir()
    worker = VideoAnalysisWorker(
        session.video_path,
        analysis_out,
        DetectionSettings(),
        show_marker_boxes=False,
    )
    worker.run()
    assert worker.error is None, worker.error
    assert worker.result is not None
    assert worker.result.status == "completed"
    assert len(worker.result.records) == total_frames
    assert all(rec.spot_count == 3 for rec in worker.result.records), [
        (rec.frame_index, rec.spot_count) for rec in worker.result.records if rec.spot_count != 3
    ]
    assert [rec.device_frame_seq for rec in worker.result.records] == list(range(1, total_frames + 1))
    assert all(rec.device_stream_id == 987654321 for rec in worker.result.records)
    assert summary.total_frames == total_frames


def test_real_ffmpeg_fmp4_survives_sigkill_with_recoverable_gop(tmp_path):
    binary_info = _require_real_ffmpeg()
    spec, _info = video_encoder.probe_video_encoder("auto")
    if spec is None:
        pytest.skip("No FFmpeg encoder available")

    out_path = tmp_path / "killed.mp4"
    writer = video_encoder.FfmpegVideoWriter(
        binary_info.path,
        spec,
        out_path,
        640,
        480,
        15.0,
        video_encoder.EncodeInfo(state=spec.state, backend=spec.backend, codec=spec.codec),
    )
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    frame[120:126, 120:126] = 255
    for _ in range(35):
        writer.write(frame)
    # Wait until writer queue drains to stdin (at least two 15-frame GOPs flushed).
    deadline = time.monotonic() + 5.0
    while not writer._queue.empty() and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.25)
    proc = writer._process
    assert proc is not None
    proc.kill()
    proc.wait(timeout=2.0)
    writer.close(finalize_faststart=False)

    assert out_path.is_file() and out_path.stat().st_size > 0
    cap = cv2.VideoCapture(str(out_path), cv2.CAP_FFMPEG)
    try:
        assert cap.isOpened()
        decoded = 0
        while True:
            ok, _ = cap.read()
            if not ok:
                break
            decoded += 1
        assert decoded >= 15
    finally:
        cap.release()
