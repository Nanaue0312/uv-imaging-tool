# Optional macOS PyAV decoder notices

The optional isolated decoder uses PyAV 18.1.x (BSD-3-Clause). Its distribution metadata, authors and license are included in macOS PyInstaller builds using `copy_metadata('av')`.

The inspected PyAV 18.1.0 arm64 wheel's `avcodec_license()` reports **LGPL version 3 or later**; `avcodec_configuration()` does not include `--enable-gpl`. This is distinct from the locally installed Homebrew FFmpeg executable, which is GPL-enabled and is NOT bundled or used by the application backend.

FFmpeg license texts are included here. LGPLv3 incorporates GPLv3 terms; inclusion of the GPLv3 text does not mean this PyAV wheel was built with GPL-only features.

Upstream projects and source locations:

- https://github.com/PyAV-Org/PyAV (version 18.1.0)
- https://github.com/PyAV-Org/pyav-ffmpeg (wheel build recipes)
- https://ffmpeg.org/ and https://github.com/FFmpeg/FFmpeg

Runtime library versions inspected: avutil 60.26.102, avcodec 62.28.102, avformat 62.12.102, avdevice 62.3.102, avfilter 11.14.102, swscale 9.5.102, swresample 6.3.102.

Before redistributing a release, verify the exact wheel/build, preserve all upstream notices and fulfill the corresponding-source and replacement/relinking requirements of its applicable licenses. Including these notices alone is not a claim of completed distribution compliance. Production release acceptance remains open in the local tracker.
