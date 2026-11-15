# 隔离可选的 VideoToolbox 解码进程

macOS 上现有 OpenCV 和 PyAV wheel 各自携带 FFmpeg，同进程导入实测出现 `AVFFrameReceiver` / `AVFAudioReceiver` Objective-C 类重名警告，存在崩溃风险。因此可选的 PyAV/VideoToolbox 路径放入不导入 Qt/OpenCV 的独立进程，以 stdin 传递源地址、以有界管道传输 BGR 帧；冻结应用在导入主界面前分派解码子进程入口。

代价是额外进程、像素传输开销和分发依赖；不能把解码器内部节省的 CPU 直接当成应用总收益。经用户确认，默认采用自动硬件优先策略：macOS RTSP 尝试独立硬解，启动失败回退软件，再回退 OpenCV；其他平台保持 OpenCV。调试环境变量可以覆盖。H.264 硬解须禁用隐式软件回退并实际产出首帧才标为硬件；启动前可有界等待关键帧，进入运行后解码失败不能静默跳过。此自动策略基于硬件优先偏好，而非声称全链路性能最优；持续运行及总开销验收仍独立记录。
