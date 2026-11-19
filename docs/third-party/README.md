# Optional macOS PyAV decoder notices

The optional isolated decoder uses PyAV 18.1.x (BSD-3-Clause). Its distribution metadata, authors and license are included in macOS PyInstaller builds using `copy_metadata('av')`.

The inspected PyAV 18.1.0 arm64 wheel's `avcodec_license()` reports **LGPL version 3 or later**; `avcodec_configuration()` does not include `--enable-gpl`. This is distinct from the locally installed Homebrew FFmpeg executable, which is GPL-enabled and is NOT bundled or used by the application backend.

FFmpeg license texts are included here. LGPLv3 incorporates GPLv3 terms; inclusion of the GPLv3 text does not mean this PyAV wheel was built with GPL-only features.

Upstream projects and source locations:

- https://github.com/PyAV-Org/PyAV (version 18.1.0)
- https://github.com/PyAV-Org/pyav-ffmpeg (wheel build recipes)
- https://ffmpeg.org/ and https://github.com/FFmpeg/FFmpeg

Runtime library versions inspected: avutil 60.26.102, avcodec 62.28.102, avformat 62.12.102, avdevice 62.3.102, avfilter 11.14.102, swscale 9.5.102, swresample 6.3.102.

## Bundled FFmpeg encoder CLI (Windows / Linux / macOS)

For hardware-accelerated H.264 recording (`noise_detect/recording/video_encoder.py`), the PyInstaller `onedir` packages bundle `docs/third-party/` into `licenses/` on all platforms and collect a standalone pre-built FFmpeg binary staged under `tools/ffmpeg/<platform>/` into `tools/ffmpeg/` inside the `onedir` bundle (alongside the executable or `_internal/tools/ffmpeg/`).

- Staging & verification script: `tools/fetch_lgpl_ffmpeg.py` fetches official pre-built FFmpeg binaries (Windows `win64-gpl-shared` and Linux `linux64-gpl` from BtbN `FFmpeg-Builds`, macOS `arm64` from `ffmpeg.martin-riedl.de`), verifies SHA-256 against upstream `checksums.sha256` where available, writes `FFMPEG_SOURCE.json`, and checks required hardware encoders (`h264_nvenc`, `h264_mf`, `h264_vaapi`, `h264_videotoolbox`) and `h264_metadata` bitstream filter.
- Upstream FFmpeg / binary provider locations:
  - https://ffmpeg.org/ and https://github.com/FFmpeg/FFmpeg
  - https://github.com/BtbN/FFmpeg-Builds
  - https://ffmpeg.martin-riedl.de/
- Replacement & override: Users may place any official pre-built `ffmpeg` executable under `tools/ffmpeg/<platform>/` (or `tools/ffmpeg/` inside the `onedir` distribution directory), rely on system `PATH`, or set `NOISE_DETECT_FFMPEG_PATH` to point to a custom FFmpeg binary.

Before redistributing a release, verify the exact wheel/build, preserve all upstream notices and fulfill the corresponding-source and replacement/relinking requirements of its applicable licenses. Including these notices alone is not a claim of completed distribution compliance. Production release acceptance remains open in the local tracker.
