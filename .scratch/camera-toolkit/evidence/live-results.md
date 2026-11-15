# Real-device checkpoint

Supersedes the earlier statement in baseline/review notes that no real sources were authorized. User authorized complete USB acceptance and supplied a password-free internal RTSP source. No iPhone camera was opened.

## USB UV CAM-EC50C064

Actual pixels: 1920×1080, backend-reported FPS 30.00003. AVFoundation/FFmpeg reports raw UYVY output and exposes UYVY/YUYV/NV12/RGB pixel formats; this describes the application-facing stream, not proof of USB wire encoding. No application-level H.264 decode exists in this USB path.

30-minute offscreen UI recording at software checkpoint dd4b6f5:
- duration 1800.10 seconds;
- 51,080 successful reads and 51,080 recorded frames;
- 28.376 FPS, 112.28% process CPU (100% = one core);
- peak sampled RSS 473,464,832 bytes;
- no reported errors, completed session, no recording-queue overflow.

This is not proof that the device/driver delivered every sensor frame: measured throughput is below the reported 30 FPS. Test used original OpenCV default thread count, before final application startup switched to one thread.

Five-minute offscreen monitoring, same device and dimensions:
- baseline acc4c1e, 10 OpenCV threads: 100.80% CPU, 28.460 FPS;
- integration, 1 OpenCV thread: 57.36% CPU, 28.343 FPS.

~43% less CPU in this combined code+thread-policy comparison; cannot attribute all savings to code changes. Both tests were unpaced live runs, no recording. Final app startup defaults to one OpenCV thread with an environment override. Short repeated detector experiments independently support the thread-policy choice. Repeat a 30-minute soak with this final policy before declaring final release acceptance.

## RTSP

Probe: H.264 Main, 1920×1080, 30 FPS, yuvj420p. Earlier temporary OPTIONS/ffprobe timeouts later cleared; root cause unknown. No device reboot or configuration change performed.

PyAV 18.1.0 strict VideoToolbox can decode the real stream after bounded startup errors while waiting for decodable packets. Software/hardware post-warmup short test each decoded 180 valid frames; hardware had 24 startup errors and no subsequent runtime errors. This does not imply startup packets were recorded.

Loading PyAV and cv2 in one process emitted duplicate AVFoundation Objective-C class warnings. Implemented separate decoder process; parent never imports PyAV. Actual RTSP comparison including startup and pipe transfer:
- software: 180 frames, 6.797s wall, 2.113s combined parent+child CPU;
- hardware: 180 frames, 7.008s wall, 2.055s combined CPU, 20 startup decode errors.

Only ~2.7% less combined CPU in a single short run. No robust performance claim; hardware remains opt-in. Also validated isolated hardware/software paths on a generated local H.264 fixture (180 frames each).

## Runtime evidence and source references

PyAV codec context `is_hwaccel`, strict `allow_software_fallback=False`, H.264 codec restriction and successfully converted first frame establish the displayed hardware state. FFmpeg 8 source uses RequireHardwareAcceleratedVideoDecoder for H.264 (HEVC has different semantics and is not claimed here):
https://www.ffmpeg.org/doxygen/8.0/videotoolbox_8c_source.html
https://pyav.basswood.io/docs/stable/api/codec.html

URLs are passed over stdin to isolated decoder, not argv. Startup handshake/frame messages are bounded, reads time out, child is terminated/reaped on close. After first frame, decoder errors stop the stream instead of being skipped. Native decoder stderr is discarded to avoid credentials leaking.

## Remaining acceptance

- RTSP five-minute repeated end-to-end comparison and sustained recording.
- Final single-thread app 30-minute soak and native rather than offscreen UI checks.
- Hardware-enabled packaged runtime and distribution/license compliance verification.
- Actual camera-side CAL application (software compatibility only verified).

USB comparison detached worktree was removed automatically after completion. Raw camera recording artifacts remain under `/tmp/noise-toolkit-usb-30min` and `/tmp/noise-toolkit-usb-short`; images were not committed. Reports contain measurements, not camera images.
