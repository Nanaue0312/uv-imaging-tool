# 采用 C++ Qt 6 Widgets 与 QRhiWidget 替代 PySide6 + Matplotlib

在 Intel N100（低功耗 4 核能效 CPU + 支持 D3D11/QSV 的核显）等低性能 Windows 设备及 macOS 上，原 Python 3.13 + PySide6 + Matplotlib + PyInstaller 架构在启动延迟、主线程 CPU 图像缩放（`QPixmap::scaled`）以及 Matplotlib CPU 图表光栅化方面开销过大。我们决定在保留原生桌面控件体系与双端（Windows x64 / macOS arm64）一致体验的前提下，将应用整体迁移至 C++20 + Qt 6.8 Widgets，并将实时视频预览与复核画布统一迁移至 `QRhiWidget`（Windows 走 Direct3D 11，macOS 走 Metal），交互式图表迁移至 `QCustomPlot`。

## Considered Options

- **继续在 Python/PySide6 内做局部优化**：可减少部分缩放拷贝，但无法消除 Python 运行时、GIL 与 PyInstaller 冻结启动开销，也无法解决 Matplotlib 交互卡顿。
- **Dear ImGui + ImPlot + 原生窗口**：CPU 占用与体积更小，但需要重写全部原生表单、表格、中文输入法与文件对话框逻辑，且缺少内置跨平台多媒体枚举层，迁移成本明显高于 Qt 6 Widgets。
- **Qt Quick / QML**：引入 JS 引擎与场景图开销，对于密集表单、参数控件和表格工具反而不如 Qt Widgets 轻快。

## Consequences

- 实时视频预览与平场复核画布通过离线编译的 `.qsb` 着色器在 GPU 上直接上传单通道 `R8` 或 `RGBA8` 纹理完成缩放与叠加，不再在 UI 主线程执行 CPU 缩放。
- 三个功能页统一由 `QtMultimedia` 提供相机枚举与视频帧输入，Windows 硬件控制直调原生 KS `DeviceIoControl`，macOS 硬件控制通过编译进主程序的 Objective-C++ `IOKit`/`IOUSBLib` 模块实现，移除对 `uvc-util`、`libusb` 和运行时 `clang` 的依赖。
- 现有 Python 代码与文件协议在迁移验收期内保留作为黄金对照基准，验收完成后在重构分支移除。
