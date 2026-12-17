# 第三方组件与开源许可证说明

本软件采用 **C++20 + Qt 6 Widgets + QRhi + 同进程 FFmpeg C API** 构建，以下列出运行时直接链接或嵌入编译的主要第三方组件及其来源与许可证信息：

## 1. Qt 6（Core / Gui / Widgets / Multimedia / PrintSupport / ShaderTools / Svg）

- 上游主页：<https://www.qt.io/>
- 许可协议：LGPLv3 / GPLv3（随平台发行包按动态库分发，可按 LGPLv3 条款替换运行库）
- 用途：跨平台桌面窗口、原生控件、`QRhiWidget` GPU 渲染管线（Windows D3D11 / macOS Metal）与 USB 相机视频流枚举及采集。

## 2. FFmpeg（libavformat / libavcodec / libavfilter / libavutil / libswscale / libswresample）

- 上游主页：<https://ffmpeg.org/> · <https://github.com/FFmpeg/FFmpeg>
- Windows 预编译发行来源：MSYS2 CLANG64 软件包或 BtbN `FFmpeg-Builds`（<https://github.com/BtbN/FFmpeg-Builds>）
- macOS 发行来源：Homebrew `ffmpeg`
- 许可协议：详见本目录 `FFmpeg-COPYING.LGPLv3` 与 `FFmpeg-COPYING.GPLv3`。
- 用途：同进程内直接调用 C API 执行 RTSP 硬件解码（Windows D3D11VA/QSV、macOS VideoToolbox）与实时录像硬件 H.264 编码（Full Range 0–255 + Fragmented MP4）。

## 3. OpenCV（裁剪模块：core / imgproc / imgcodecs / photo）

- 上游主页：<https://opencv.org/> · <https://github.com/opencv/opencv>
- 许可协议：Apache-2.0
- 用途：光斑连通域检测、平场异常区域分析、`INPAINT_NS` 像素插值修复与无损 BMP/PNG/TIFF/JPEG 编解码（关闭内置 FFmpeg 与 HighGUI）。

## 4. QCustomPlot 2.1.1

- 上游主页：<https://www.qcustomplot.com/>
- 许可协议：GPLv3
- 用途：噪声监测结果交互式折线图与 DAC 标定传递曲线可视化。

## 5. nlohmann/json、miniz 与 Catch2

- `nlohmann/json`（MIT）：<https://github.com/nlohmann/json> — 配置文件、`session.json`、`capture.json` 与 `curve.json` 读写。
- `miniz`（MIT）：<https://github.com/richgel999/miniz> — `.npz` 压缩包与 `dac-lut.zip` 打包/解包。
- `Catch2`（BSL-1.0，仅测试目标）：<https://github.com/catchorg/Catch2> — C++ 单元测试框架。
