"""FFmpeg hardware/software video encoder with runtime probing and safe fallback."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable

import cv2  # type: ignore[import-not-found]
import numpy as np  # type: ignore[import-not-found]

VIDEO_FILENAME_STEM = "recording"
OPENCV_CODEC_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("mp4v", ".mp4"),
    ("MJPG", ".avi"),
)
VALID_ENCODER_MODES = (
    "auto",
    "nvenc",
    "qsv",
    "amf",
    "mf",
    "videotoolbox",
    "vaapi",
    "software",
    "opencv",
)
MAX_FASTSTART_BYTES = 256 * 1024 * 1024
H264_FULL_RANGE_BSF = (
    "h264_metadata=video_full_range_flag=1:"
    "colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1"
)
_PROBE_TIMEOUT_SECONDS = 2.5
_INSPECT_TIMEOUT_SECONDS = 5.0
_STDERR_TAIL_BYTES = 4096

_PROBE_CACHE_LOCK = threading.Lock()
_BINARY_INSPECT_CACHE: dict[tuple[str, int], FfmpegBinaryInfo] = {}
_SPEC_PROBE_CACHE: dict[tuple[str, str], tuple[bool, str]] = {}
_ENCODER_PROBE_CACHE: dict[tuple[object, ...], tuple[str | None, EncodeInfo]] = {}


def _creation_flags() -> int:
    if sys.platform == "win32":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    return 0


def _platform_key() -> str:
    if sys.platform == "win32":
        return "win32"
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def _ffmpeg_executable_name() -> str:
    return "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"


@dataclass(frozen=True)
class EncodeInfo:
    state: str = "unknown"
    backend: str = "unknown"
    codec: str = ""
    pixel_format: str = ""
    color_range: str = ""
    reason: str = ""

    @property
    def label(self) -> str:
        return self.display_text()

    def display_text(self) -> str:
        state_text = {
            "hardware": "硬件编码",
            "software": "软件编码",
            "fallback_opencv": "OpenCV 回退",
            "unavailable": "不可用",
            "unknown": "未知",
        }.get(self.state, self.state)
        parts = [f"编码状态：{state_text}"]
        detail = " ".join(part for part in (self.backend, self.codec) if part)
        if detail:
            parts.append(detail)
        if self.reason:
            parts.append(self.reason)
        return " · ".join(parts)

    def to_dict(self) -> dict[str, str]:
        return {
            "state": self.state,
            "backend": self.backend,
            "codec": self.codec,
            "pixel_format": self.pixel_format,
            "color_range": self.color_range,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class FfmpegBinaryInfo:
    path: Path
    version: str
    is_gpl: bool
    is_nonfree: bool
    buildconf: str


@dataclass(frozen=True)
class _EncoderSpec:
    key: str
    codec: str
    backend: str
    state: str
    target_pix_fmt: str
    min_width: int
    min_height: int
    h264_bsf: bool
    extra_args_builder: Callable[[int, int, float], list[str]]
    probe_args_builder: Callable[[], list[str]] | None = None
    vf_prefix: str | None = None
    note: str = ""


def clear_encoder_probe_cache() -> None:
    with _PROBE_CACHE_LOCK:
        _BINARY_INSPECT_CACHE.clear()
        _SPEC_PROBE_CACHE.clear()
        _ENCODER_PROBE_CACHE.clear()


def _is_usable_binary(path: Path) -> bool:
    if not path.is_file():
        return False
    if sys.platform != "win32" and not os.access(path, os.X_OK):
        return False
    return True


def inspect_ffmpeg_binary(path: Path) -> FfmpegBinaryInfo:
    resolved = path.resolve()
    try:
        mtime_ns = resolved.stat().st_mtime_ns
    except OSError as error:
        raise OSError(f"无法访问 FFmpeg 可执行文件 {resolved}: {error}") from error
    cache_key = (str(resolved), mtime_ns)
    with _PROBE_CACHE_LOCK:
        cached = _BINARY_INSPECT_CACHE.get(cache_key)
    if cached is not None:
        return cached

    version_proc = subprocess.run(
        [str(resolved), "-hide_banner", "-version"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_INSPECT_TIMEOUT_SECONDS,
        creationflags=_creation_flags(),
    )
    if version_proc.returncode != 0:
        raise OSError(f"无法检查 FFmpeg 版本（exit={version_proc.returncode}）")

    buildconf_proc = subprocess.run(
        [str(resolved), "-hide_banner", "-buildconf"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_INSPECT_TIMEOUT_SECONDS,
        creationflags=_creation_flags(),
    )
    version_text = version_proc.stdout or ""
    buildconf_text = buildconf_proc.stdout if buildconf_proc.returncode == 0 else ""
    combined = f"{version_text}\n{buildconf_text}".lower()

    first_line = next((line.strip() for line in version_text.splitlines() if line.strip()), "")
    is_gpl = any(
        flag in combined
        for flag in ("--enable-gpl", "--enable-libx264", "--enable-libx265")
    )
    is_nonfree = "--enable-nonfree" in combined

    info = FfmpegBinaryInfo(
        path=resolved,
        version=first_line,
        is_gpl=is_gpl,
        is_nonfree=is_nonfree,
        buildconf=buildconf_text.strip(),
    )
    with _PROBE_CACHE_LOCK:
        _BINARY_INSPECT_CACHE[cache_key] = info
    return info


def _bundled_ffmpeg_candidates() -> list[Path]:
    exe_name = _ffmpeg_executable_name()
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "tools" / "ffmpeg" / exe_name)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "tools" / "ffmpeg" / exe_name)
    repo_root = Path(__file__).resolve().parents[2]
    candidates.append(repo_root / "tools" / "ffmpeg" / _platform_key() / exe_name)
    return candidates


def resolve_ffmpeg_binary() -> tuple[FfmpegBinaryInfo | None, str]:
    require_lgpl = os.environ.get("NOISE_DETECT_REQUIRE_LGPL") == "1"
    disable_system = os.environ.get("NOISE_DETECT_DISABLE_SYSTEM_FFMPEG") == "1"
    override = os.environ.get("NOISE_DETECT_FFMPEG_PATH", "").strip()
    if override:
        override_path = Path(override).expanduser()
        if not _is_usable_binary(override_path):
            return None, f"NOISE_DETECT_FFMPEG_PATH 指定的 FFmpeg 不存在或不可执行：{override}"
        try:
            info = inspect_ffmpeg_binary(override_path)
        except (OSError, subprocess.SubprocessError) as error:
            return None, f"无法验证指定的 FFmpeg：{error}"
        if require_lgpl and (info.is_gpl or info.is_nonfree):
            return None, f"指定的 FFmpeg 包含 GPL/nonfree 组件，已拒绝加载：{override_path}"
        return info, ""

    rejection_reason = ""
    for candidate in _bundled_ffmpeg_candidates():
        if not _is_usable_binary(candidate):
            continue
        try:
            info = inspect_ffmpeg_binary(candidate)
        except (OSError, subprocess.SubprocessError) as error:
            rejection_reason = f"随包 FFmpeg 检查失败：{error}"
            continue
        if require_lgpl and (info.is_gpl or info.is_nonfree):
            rejection_reason = f"检测到 GPL/nonfree 构建，已拒绝加载：{candidate}"
            continue
        return info, ""

    if not disable_system and not require_lgpl:
        system_ffmpeg = shutil.which(_ffmpeg_executable_name()) or shutil.which("ffmpeg")
        if system_ffmpeg:
            try:
                info = inspect_ffmpeg_binary(Path(system_ffmpeg))
                return info, ""
            except (OSError, subprocess.SubprocessError) as error:
                return None, f"系统 FFmpeg 检查失败：{error}"

    if rejection_reason:
        return None, rejection_reason
    return None, "未找到可用的 FFmpeg 可执行文件，已回退 OpenCV 编码"


def _mf_bitrate_args(width: int, height: int, fps: float) -> list[str]:
    effective_fps = max(1.0, min(120.0, fps))
    bitrate = max(6_000_000, min(20_000_000, round(width * height * effective_fps * 0.22)))
    return ["-scenario", "live_streaming", "-b:v", str(bitrate)]


def _linux_vaapi_device() -> str | None:
    dri = Path("/dev/dri")
    if not dri.is_dir():
        return None
    for node in sorted(dri.glob("renderD*")):
        if os.access(node, os.R_OK | os.W_OK):
            return str(node)
    return None


def _platform_encoder_specs() -> list[_EncoderSpec]:
    software_specs = [
        _EncoderSpec(
            key="software",
            codec="libx264",
            backend="FFmpeg / x264",
            state="software",
            target_pix_fmt="yuv420p",
            min_width=32,
            min_height=32,
            h264_bsf=True,
            extra_args_builder=lambda _w, _h, _fps: [
                "-preset",
                "ultrafast",
                "-crf",
                "17",
            ],
        ),
        _EncoderSpec(
            key="software",
            codec="libopenh264",
            backend="FFmpeg / OpenH264",
            state="software",
            target_pix_fmt="yuv420p",
            min_width=32,
            min_height=32,
            h264_bsf=True,
            extra_args_builder=lambda w, h, fps: [
                "-b:v",
                str(max(4_000_000, min(20_000_000, round(w * h * max(1.0, fps) * 0.22)))),
            ],
        ),
        _EncoderSpec(
            key="software",
            codec="mpeg4",
            backend="FFmpeg / MPEG-4",
            state="software",
            target_pix_fmt="yuv420p",
            min_width=16,
            min_height=16,
            h264_bsf=False,
            extra_args_builder=lambda _w, _h, _fps: ["-q:v", "2"],
        ),
    ]

    if sys.platform == "win32":
        return [
            _EncoderSpec(
                key="nvenc",
                codec="h264_nvenc",
                backend="FFmpeg / NVENC",
                state="hardware",
                target_pix_fmt="nv12",
                min_width=160,
                min_height=120,
                h264_bsf=True,
                extra_args_builder=lambda _w, _h, _fps: [
                    "-preset",
                    "p2",
                    "-rc",
                    "vbr",
                    "-cq",
                    "18",
                    "-b:v",
                    "0",
                    "-maxrate",
                    "24M",
                    "-bufsize",
                    "48M",
                ],
            ),
            _EncoderSpec(
                key="qsv",
                codec="h264_qsv",
                backend="FFmpeg / QSV",
                state="hardware",
                target_pix_fmt="nv12",
                min_width=160,
                min_height=120,
                h264_bsf=True,
                extra_args_builder=lambda _w, _h, _fps: [
                    "-preset",
                    "veryfast",
                    "-global_quality",
                    "18",
                    "-look_ahead",
                    "0",
                ],
            ),
            _EncoderSpec(
                key="amf",
                codec="h264_amf",
                backend="FFmpeg / AMF",
                state="hardware",
                target_pix_fmt="nv12",
                min_width=160,
                min_height=120,
                h264_bsf=True,
                extra_args_builder=lambda _w, _h, _fps: [
                    "-usage",
                    "transcoding",
                    "-quality",
                    "balanced",
                    "-rc",
                    "cqp",
                    "-qp_i",
                    "18",
                    "-qp_p",
                    "18",
                ],
            ),
            _EncoderSpec(
                key="mf",
                codec="h264_mf",
                backend="FFmpeg / MediaFoundation",
                state="hardware",
                target_pix_fmt="nv12",
                min_width=64,
                min_height=64,
                h264_bsf=True,
                extra_args_builder=_mf_bitrate_args,
                note="由 Windows MediaFoundation 调度编码",
            ),
            *software_specs,
        ]

    if sys.platform == "darwin":
        return [
            _EncoderSpec(
                key="videotoolbox",
                codec="h264_videotoolbox",
                backend="FFmpeg / VideoToolbox",
                state="hardware",
                target_pix_fmt="nv12",
                min_width=160,
                min_height=120,
                h264_bsf=True,
                extra_args_builder=lambda _w, _h, _fps: [
                    "-realtime",
                    "1",
                    "-allow_sw",
                    "0",
                    "-q:v",
                    "70",
                ],
            ),
            *software_specs,
        ]

    specs: list[_EncoderSpec] = []
    vaapi_device = _linux_vaapi_device()
    if vaapi_device is not None:
        specs.append(
            _EncoderSpec(
                key="vaapi",
                codec="h264_vaapi",
                backend="FFmpeg / VAAPI",
                state="hardware",
                target_pix_fmt="nv12",
                min_width=160,
                min_height=120,
                h264_bsf=True,
                vf_prefix=f"vaapi_device={vaapi_device}",
                extra_args_builder=lambda _w, _h, _fps: ["-rc_mode", "CQP", "-qp", "18"],
            )
        )
    specs.extend(
        [
            _EncoderSpec(
                key="nvenc",
                codec="h264_nvenc",
                backend="FFmpeg / NVENC",
                state="hardware",
                target_pix_fmt="nv12",
                min_width=160,
                min_height=120,
                h264_bsf=True,
                extra_args_builder=lambda _w, _h, _fps: [
                    "-preset",
                    "p2",
                    "-rc",
                    "vbr",
                    "-cq",
                    "18",
                    "-b:v",
                    "0",
                    "-maxrate",
                    "24M",
                    "-bufsize",
                    "48M",
                ],
            ),
            _EncoderSpec(
                key="vaapi",
                codec="h264_v4l2m2m",
                backend="FFmpeg / V4L2-M2M",
                state="hardware",
                target_pix_fmt="nv12",
                min_width=160,
                min_height=120,
                h264_bsf=True,
                extra_args_builder=lambda w, h, fps: [
                    "-b:v",
                    str(max(6_000_000, min(20_000_000, round(w * h * max(1.0, fps) * 0.22)))),
                ],
            ),
            *software_specs,
        ]
    )
    return specs


def _select_specs(mode: str) -> list[_EncoderSpec]:
    all_specs = _platform_encoder_specs()
    if mode == "auto":
        return all_specs
    if mode == "opencv":
        return []
    return [spec for spec in all_specs if spec.key == mode]


def _build_ffmpeg_encode_args(
    ffmpeg_path: Path,
    spec: _EncoderSpec,
    width: int,
    height: int,
    fps: float,
    output_target: str,
    *,
    probe_only: bool = False,
) -> list[str]:
    gop = max(1, round(fps)) if fps > 0 else 30
    effective_fps = fps if fps > 0 else 30.0
    cmd = [
        str(ffmpeg_path),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
    ]
    if spec.vf_prefix and spec.vf_prefix.startswith("vaapi_device="):
        device = spec.vf_prefix.split("=", 1)[1]
        cmd.extend(["-vaapi_device", device])
    cmd.extend(
        [
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{width}x{height}",
            "-r",
            f"{effective_fps:.6f}",
            "-i",
            "pipe:0",
        ]
    )
    if probe_only:
        cmd.extend(["-frames:v", "1"])

    vf = f"scale=in_range=full:out_range=full,format={spec.target_pix_fmt}"
    if spec.codec == "h264_vaapi":
        vf = f"{vf},hwupload"

    cmd.extend(
        [
            "-vf",
            vf,
            "-color_range",
            "pc",
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-c:v",
            spec.codec,
            *spec.extra_args_builder(width, height, effective_fps),
            "-bf",
            "0",
            "-g",
            str(gop),
        ]
    )
    if spec.h264_bsf:
        cmd.extend(["-bsf:v", H264_FULL_RANGE_BSF])

    if probe_only:
        cmd.extend(["-f", "null", output_target])
    else:
        cmd.extend(
            [
                "-flush_packets",
                "1",
                "-movflags",
                "+frag_keyframe+empty_moov+default_base_moof",
                "-f",
                "mp4",
                output_target,
            ]
        )
    return cmd


def _extract_probe_error(stderr_text: str, returncode: int) -> str:
    lines = [line.strip() for line in stderr_text.splitlines() if line.strip()]
    if not lines:
        return f"exit={returncode}"
    priority_keywords = (
        "driver does not support",
        "minimum required",
        "cannot load",
        "error",
        "failed",
        "invalid",
        "not found",
        "unavailable",
    )
    for line in lines:
        lower = line.lower()
        if "nothing was written into output file" in lower:
            continue
        if any(keyword in lower for keyword in priority_keywords):
            return line
    for line in lines:
        if "nothing was written into output file" not in line.lower():
            return line
    return lines[-1]


def _probe_single_spec(ffmpeg_path: Path, spec: _EncoderSpec) -> tuple[bool, str]:
    cache_key = (str(ffmpeg_path), spec.codec)
    with _PROBE_CACHE_LOCK:
        cached = _SPEC_PROBE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    probe_w, probe_h = max(640, spec.min_width), max(480, spec.min_height)
    raw = np.zeros((probe_h, probe_w, 3), dtype=np.uint8).tobytes()
    cmd = _build_ffmpeg_encode_args(
        ffmpeg_path,
        spec,
        probe_w,
        probe_h,
        30.0,
        "-",
        probe_only=True,
    )
    try:
        proc = subprocess.run(
            cmd,
            input=raw,
            capture_output=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            creationflags=_creation_flags(),
        )
    except (OSError, subprocess.SubprocessError) as error:
        result = (False, str(error))
        with _PROBE_CACHE_LOCK:
            _SPEC_PROBE_CACHE[cache_key] = result
        return result
    if proc.returncode == 0:
        result = (True, "")
    else:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        result = (False, _extract_probe_error(err, proc.returncode))
    with _PROBE_CACHE_LOCK:
        _SPEC_PROBE_CACHE[cache_key] = result
    return result


def _normalized_encoder_mode(encoder_mode: str | None = None) -> str:
    mode = (encoder_mode or os.environ.get("NOISE_DETECT_VIDEO_ENCODER", "auto")).strip().lower()
    if mode not in VALID_ENCODER_MODES:
        raise ValueError(
            "NOISE_DETECT_VIDEO_ENCODER 必须是 auto、nvenc、qsv、amf、mf、"
            "videotoolbox、vaapi、software 或 opencv。"
        )
    return mode


def probe_video_encoder(encoder_mode: str | None = None) -> tuple[_EncoderSpec | None, EncodeInfo]:
    mode = _normalized_encoder_mode(encoder_mode)
    if mode == "opencv":
        return None, EncodeInfo(
            state="fallback_opencv",
            backend="OpenCV",
            reason="已配置使用 OpenCV VideoWriter",
        )

    binary_info, binary_reason = resolve_ffmpeg_binary()
    cache_key = (
        mode,
        sys.platform,
        os.environ.get("NOISE_DETECT_ALLOW_SYSTEM_FFMPEG", ""),
        str(binary_info.path) if binary_info is not None else "",
        binary_reason,
    )
    with _PROBE_CACHE_LOCK:
        cached = _ENCODER_PROBE_CACHE.get(cache_key)
    if cached is not None:
        spec_key, cached_info = cached
        if spec_key is None:
            return None, cached_info
        for spec in _select_specs(mode):
            if spec.codec == spec_key:
                return spec, cached_info

    if binary_info is None:
        info = EncodeInfo(
            state="fallback_opencv",
            backend="OpenCV",
            reason=binary_reason,
        )
        with _PROBE_CACHE_LOCK:
            _ENCODER_PROBE_CACHE[cache_key] = (None, info)
        return None, info

    candidates = _select_specs(mode)
    failures: list[str] = []
    for spec in candidates:
        ok, error_detail = _probe_single_spec(binary_info.path, spec)
        if ok:
            reason = spec.note
            if failures:
                prefix = "，".join(failures)
                reason = f"{prefix}；{reason}" if reason else prefix
            info = EncodeInfo(
                state=spec.state,
                backend=spec.backend,
                codec=spec.codec,
                pixel_format=spec.target_pix_fmt,
                color_range="pc",
                reason=reason,
            )
            with _PROBE_CACHE_LOCK:
                _ENCODER_PROBE_CACHE[cache_key] = (spec.codec, info)
            return spec, info
        failures.append(f"{spec.codec} 不可用")

    reason = "，".join(failures) if failures else f"未找到模式 {mode} 对应的可用编码器"
    info = EncodeInfo(
        state="fallback_opencv",
        backend="OpenCV",
        reason=f"{reason}，已回退 OpenCV",
    )
    with _PROBE_CACHE_LOCK:
        _ENCODER_PROBE_CACHE[cache_key] = (None, info)
    return None, info


class FfmpegVideoWriter:
    """Asynchronous rawvideo-to-MP4 writer backed by a standalone FFmpeg process."""

    accepts_rgb = True

    def __init__(
        self,
        ffmpeg_path: Path,
        spec: _EncoderSpec,
        output_path: Path,
        width: int,
        height: int,
        fps: float,
        encode_info: EncodeInfo,
        *,
        queue_capacity: int = 16,
    ) -> None:
        self.ffmpeg_path = ffmpeg_path
        self.spec = spec
        self.path = output_path
        self.frame_size = (width, height)
        self.width = width
        self.height = height
        self.fps = fps if fps > 0 else 30.0
        self.encode_info = encode_info
        self._queue: queue.Queue[np.ndarray | None] = queue.Queue(maxsize=max(2, queue_capacity))
        self._process: subprocess.Popen[bytes] | None = None
        self._stderr_lock = threading.Lock()
        self._stderr_tail = bytearray()
        self._error_lock = threading.Lock()
        self._error: str | None = None
        self._closed = False
        self._writer_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._start_process()

    def _start_process(self) -> None:
        cmd = _build_ffmpeg_encode_args(
            self.ffmpeg_path,
            self.spec,
            self.width,
            self.height,
            self.fps,
            str(self.path),
            probe_only=False,
        )
        self._process = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=_creation_flags(),
        )
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            name="ffmpeg-stderr-drain",
            daemon=True,
        )
        self._stderr_thread.start()
        self._writer_thread = threading.Thread(
            target=self._writer_loop,
            name="ffmpeg-stdin-writer",
            daemon=True,
        )
        self._writer_thread.start()

    def _set_error(self, message: str) -> None:
        with self._error_lock:
            if self._error is None:
                self._error = message

    def _get_error(self) -> str | None:
        with self._error_lock:
            return self._error

    def _drain_stderr(self) -> None:
        proc = self._process
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                chunk = proc.stderr.read(4096)
                if not chunk:
                    break
                with self._stderr_lock:
                    self._stderr_tail.extend(chunk)
                    if len(self._stderr_tail) > _STDERR_TAIL_BYTES:
                        del self._stderr_tail[:-_STDERR_TAIL_BYTES]
        except OSError:
            pass

    def _stderr_summary(self) -> str:
        with self._stderr_lock:
            raw = bytes(self._stderr_tail).decode("utf-8", errors="replace").strip()
        # Redact any accidental paths/credentials; keep concise error detail.
        return re.sub(r"rtsp://\S+", "rtsp://[redacted]", raw)[-512:]

    def _writer_loop(self) -> None:
        proc = self._process
        if proc is None or proc.stdin is None:
            self._set_error("FFmpeg 编码进程管道未打开。")
            return
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                proc.stdin.write(memoryview(item).cast("B"))
        except (OSError, ValueError) as error:
            self._set_error(f"FFmpeg 视频写入失败：{error}")
        finally:
            try:
                if proc.stdin is not None and not proc.stdin.closed:
                    proc.stdin.close()
            except OSError:
                pass

    def write(self, rgb_frame: np.ndarray) -> None:
        if self._closed:
            raise OSError("视频编码器已关闭。")
        err = self._get_error()
        if err is not None:
            raise OSError(err)
        proc = self._process
        if proc is not None and proc.poll() is not None:
            detail = self._stderr_summary()
            raise OSError(f"FFmpeg 编码进程已提前退出（exit={proc.returncode}）{': ' + detail if detail else ''}")

        frame = np.asarray(rgb_frame, dtype=np.uint8)
        if frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError("视频编码帧必须是 RGB 三通道图像。")
        if (frame.shape[1], frame.shape[0]) != (self.width, self.height):
            frame = cv2.resize(frame, (self.width, self.height))
        if not frame.flags["C_CONTIGUOUS"] or frame.flags.writeable:
            frame = np.ascontiguousarray(frame.copy(), dtype=np.uint8)

        deadline = time.monotonic() + 2.0
        while True:
            err = self._get_error()
            if err is not None:
                raise OSError(err)
            if proc is not None and proc.poll() is not None:
                detail = self._stderr_summary()
                raise OSError(f"FFmpeg 编码进程已退出（exit={proc.returncode}）{': ' + detail if detail else ''}")
            try:
                self._queue.put(frame, timeout=0.05)
                return
            except queue.Full:
                if time.monotonic() >= deadline:
                    raise OSError("FFmpeg 编码写入队列阻塞超时。")

    def close(self, *, finalize_faststart: bool = True, timeout: float = 2.0) -> None:
        if self._closed:
            return
        self._closed = True
        proc = self._process
        writer_thread = self._writer_thread
        stderr_thread = self._stderr_thread

        if not finalize_faststart:
            while not self._queue.empty():
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break

        if writer_thread is not None and writer_thread.is_alive():
            try:
                self._queue.put(None, timeout=0.5 if finalize_faststart else 0.05)
            except queue.Full:
                pass
            writer_thread.join(timeout=timeout)

        if proc is not None:
            try:
                if proc.stdin is not None and not proc.stdin.closed:
                    proc.stdin.close()
            except OSError:
                pass
            try:
                returncode = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    returncode = proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    returncode = proc.wait(timeout=1.0)
        else:
            returncode = 0

        if stderr_thread is not None and stderr_thread.is_alive():
            stderr_thread.join(timeout=0.5)

        err = self._get_error()
        if finalize_faststart:
            if err is not None:
                raise OSError(err)
            if returncode != 0:
                detail = self._stderr_summary()
                raise OSError(
                    f"FFmpeg 视频封装失败（exit={returncode}）{': ' + detail if detail else ''}"
                )
            self._remux_faststart()

    def _remux_faststart(self) -> None:
        try:
            if not self.path.is_file():
                return
            size = self.path.stat().st_size
        except OSError:
            return
        if size <= 0 or size > MAX_FASTSTART_BYTES:
            return
        temp_path = self.path.with_name(f".{self.path.stem}.faststart{self.path.suffix}")
        try:
            proc = subprocess.run(
                [
                    str(self.ffmpeg_path),
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(self.path),
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    "-f",
                    "mp4",
                    str(temp_path),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=1.5,
                creationflags=_creation_flags(),
            )
            if proc.returncode == 0 and temp_path.is_file() and temp_path.stat().st_size > 0:
                os.replace(temp_path, self.path)
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            try:
                if temp_path.exists():
                    temp_path.unlink()
            except OSError:
                pass


class OpenCvVideoWriter:
    """Fallback OpenCV VideoWriter exposing the same lifecycle contract."""

    accepts_rgb = False

    def __init__(
        self,
        writer: cv2.VideoWriter,
        path: Path,
        width: int,
        height: int,
        encode_info: EncodeInfo,
    ) -> None:
        self._writer: cv2.VideoWriter | None = writer
        self.path = path
        self.frame_size = (width, height)
        self.encode_info = encode_info

    def write(self, bgr_frame: np.ndarray) -> None:
        if self._writer is None:
            raise OSError("OpenCV 录像写入器已关闭。")
        self._writer.write(bgr_frame)

    def close(self, *, finalize_faststart: bool = True, timeout: float = 2.0) -> None:
        _ = finalize_faststart, timeout
        writer = self._writer
        self._writer = None
        if writer is not None:
            writer.release()


def _open_opencv_writer(
    output_directory: Path,
    width: int,
    height: int,
    fps: float,
    *,
    reason: str = "",
) -> OpenCvVideoWriter:
    effective_fps = fps if fps > 0 else 30.0
    last_error: str | None = None
    for codec, suffix in OPENCV_CODEC_CANDIDATES:
        path = output_directory / f"{VIDEO_FILENAME_STEM}{suffix}"
        writer = cv2.VideoWriter(
            str(path),
            cv2.VideoWriter_fourcc(*codec),
            effective_fps,
            (width, height),
        )
        if writer.isOpened():
            info = EncodeInfo(
                state="fallback_opencv",
                backend="OpenCV",
                codec=codec,
                pixel_format="bgr24",
                color_range="unknown",
                reason=reason,
            )
            return OpenCvVideoWriter(writer, path, width, height, info)
        writer.release()
        if path.exists():
            path.unlink()
        last_error = f"编码器 {codec} 不可用"
    raise OSError(f"无法创建录像文件：{last_error}")


def open_video_writer(
    output_directory: Path,
    width: int,
    height: int,
    fps: float,
    *,
    encoder_mode: str | None = None,
) -> FfmpegVideoWriter | OpenCvVideoWriter:
    mode = _normalized_encoder_mode(encoder_mode)
    primary_spec, encode_info = probe_video_encoder(mode)
    if primary_spec is None:
        return _open_opencv_writer(
            output_directory,
            width,
            height,
            fps,
            reason=encode_info.reason,
        )

    binary_info, _ = resolve_ffmpeg_binary()
    if binary_info is None:
        return _open_opencv_writer(
            output_directory,
            width,
            height,
            fps,
            reason=encode_info.reason,
        )

    candidates = _select_specs(mode)
    if primary_spec in candidates:
        start_index = candidates.index(primary_spec)
        ordered_specs = candidates[start_index:]
    else:
        ordered_specs = [primary_spec]

    even_dimensions = (width > 0 and height > 0 and width % 2 == 0 and height % 2 == 0)
    fallback_reasons: list[str] = []
    if encode_info.reason:
        fallback_reasons.append(encode_info.reason)

    for index, spec in enumerate(ordered_specs):
        if not even_dimensions or width < spec.min_width or height < spec.min_height:
            fallback_reasons.append(
                f"{spec.codec} 不支持尺寸 {width}x{height}"
            )
            continue
        if index > 0:
            ok, err = _probe_single_spec(binary_info.path, spec)
            if not ok:
                fallback_reasons.append(f"{spec.codec} 不可用")
                continue
        output_path = output_directory / f"{VIDEO_FILENAME_STEM}.mp4"
        spec_info = EncodeInfo(
            state=spec.state,
            backend=spec.backend,
            codec=spec.codec,
            pixel_format=spec.target_pix_fmt,
            color_range="pc",
            reason="；".join(dict.fromkeys(r for r in fallback_reasons if r)),
        )
        try:
            return FfmpegVideoWriter(
                binary_info.path,
                spec,
                output_path,
                width,
                height,
                fps,
                spec_info,
            )
        except OSError as error:
            fallback_reasons.append(f"{spec.codec} 启动失败：{error}")
            if output_path.exists():
                try:
                    output_path.unlink()
                except OSError:
                    pass

    return _open_opencv_writer(
        output_directory,
        width,
        height,
        fps,
        reason="；".join(dict.fromkeys(r for r in fallback_reasons if r)),
    )
