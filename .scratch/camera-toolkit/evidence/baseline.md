# Baseline and feasibility evidence

## Environment actually inspected

- Apple M4, arm64, macOS 27.0.1.
- Existing `.venv`: Python 3.12.13, OpenCV 4.14.0. No environment upgrade performed (README recommendation remains Python 3.13).
- OpenCV reports FFmpeg/AVFoundation enabled, GStreamer disabled.
- System FFmpeg 9.0.2 lists `videotoolbox` and `vulkan` in `-hwaccels`.
- This is compiled capability evidence, NOT proof of an active hardware decoder.
- Installed Homebrew FFmpeg configuration includes `--enable-gpl --enable-version3`; do not bundle it without a distribution/license decision.
- Device enumeration reports `UV CAM-EC50C064` and an iPhone continuity camera. Neither was opened during this implementation. Choose the intended USB device explicitly; do not accidentally activate the continuity camera.
- No real RTSP source was supplied or contacted.

## Software baseline

Integration base `acc4c1ea5cd5d1d2199065d4615a9d05ebef2003`: 87 tests passed, offscreen. Existing unrelated install script remains untouched.

New benchmark entry point: `python -m noise_detect.benchmark`.

Commands actually executed:

```sh
.venv/bin/python -m noise_detect.benchmark --synthetic --frames 120 --mode preview --report .scratch/camera-toolkit/evidence/synthetic-preview.json
.venv/bin/python -m noise_detect.benchmark --synthetic --frames 120 --mode monitor --report .scratch/camera-toolkit/evidence/synthetic-monitor.json
.venv/bin/python -m noise_detect.benchmark --synthetic --frames 120 --mode record --output /tmp/noise-toolkit-benchmark.mNgBTc --report .scratch/camera-toolkit/evidence/synthetic-record.json
```

These short smoke measurements use a static 1080p frame and an unpaced loop. They measure stage behavior, not camera FPS, Qt performance, hardware acceleration, or sustained resource usage. No end-to-end improvement percentage is claimed.

`synthetic-detector-comparison.json`: loaded the baseline detector source using `git show acc4c1e:noise_detect/detection/spot_detector.py` into an isolated module; ran baseline/current with the same default settings and synthetic 1080p frame (black with a 4×4 white block at 100,100), three alternating runs each, 30 warmup + 300 measured frames, both with annotations consumed and with annotations unused. It isolates the lazy annotation change; it is not a substitute for full application measurement.

## Primary documentation consulted

- OpenCV 4.13 video I/O properties: https://docs.opencv.org/4.13.0/d4/d15/group__videoio__flags__base.html — hardware acceleration is an open-time parameter, with backend-dependent default. The enum/property is not sufficient runtime proof of actual VideoToolbox decode.
- FFmpeg 9.0 VideoToolbox implementation reference: https://www.ffmpeg.org/doxygen/9.0/videotoolbox_8c.html — exposes both enable and require hardware decoder specification constants. A future adapter needs actual session/frame evidence, not merely a requested option.
- Direct fetch of ffmpeg.org/ffmpeg.html was blocked by the web tool's address policy; not used as verified evidence.

## Next real-device checks

1. Confirm target USB device (candidate UV CAM-EC50C064); explicitly approve activation and output capture.
2. Provide RTSP via a locally configured environment variable; never commit the URL or credentials.
3. Measure the same scene and device mode before/after; log codec negotiation and real dimensions/FPS.
4. Run five-minute baselines and 30-minute sustained recording checks; set resource/latency thresholds from these measurements.
5. Only then select/integrate a hardware backend and decide packaging. Existing OpenCV remains the compatibility implementation with UI state `unknown`.

Hardware ticket 06 and release acceptance ticket 07 remain open. Synthetic output and automated mocks must not close them.
