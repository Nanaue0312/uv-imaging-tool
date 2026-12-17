# 同进程直调 FFmpeg C API 统一硬解与硬编

在 C++ 重构中，我们将 OpenCV 编译为关闭内置 FFmpeg（`WITH_FFMPEG=OFF`），使全进程仅链接同一份 FFmpeg 共享库（`libavformat`/`libavcodec`/`libavutil`/`libswscale`/`libavfilter`），并在同进程内直接调用 FFmpeg C API 完成 RTSP 硬件解码（Windows 优先 D3D11VA/QSV，macOS 优先 VideoToolbox）与实时录像硬件编码（Windows 优先 QSV/NVENC/AMF/MF，macOS 优先 VideoToolbox，软件兜底 `libx264`）。此决策正式取代原有 `0001-isolate-videotoolbox-decoder.md` 的跨进程隔离方案。

## Considered Options

- **保留独立子进程解码与外部 `ffmpeg` 可执行文件录像（原 ADR-0001 方案）**：该方案在 Python 时代用于规避 `opencv-python` 与 `PyAV` 各自内置 FFmpeg 引发的 macOS Objective-C 类冲突，以及避免 Python GIL 阻塞编码。但每帧 1080p 裸像素经管道跨进程拷贝在 N100 等低功耗设备上造成显著额外 CPU 与内存带宽开销，且增加子进程生命周期与 IPC 复杂度。C++ 中统一链接单一 FFmpeg 库后，Objective-C 类重名根因已不复存在。

## Consequences

- 仍严格保留原硬解与硬编的显式核验契约：硬件解码禁用隐式软解回退并须成功解码首帧才报告为硬件解码，运行中解码失败不静默跳过；硬件编码须通过 1 帧纯内存实测探针并锁定 Full Range (`0–255`) 与 Fragmented MP4 抗断电封装。
- 保留 `NOISE_DETECT_RTSP_DECODER` 与 `NOISE_DETECT_VIDEO_ENCODER` 调试环境变量，便于现场排查驱动兼容性。
