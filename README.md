# UV Imaging Tool（UV 成像工具集）

面向紫外（UV）成像相机与采集卡的跨平台 C++20 桌面工具集（Windows x64 / macOS Apple Silicon），基于 **Qt 6 Widgets + `QRhiWidget`（D3D11 / Metal GPU 渲染）+ `QCustomPlot` + 同进程 FFmpeg C API** 构建，专为 Intel N100 等低功耗主机与便携工作站优化。

应用通过三个互斥功能页（Tab）提供：
1. **噪声监测**：实时光斑监测、录像与离线视频文件分析
2. **画面采集与校正**：无损 BMP 采集、多数据集平场异常检测、人工手动像素标记与板端区域表部署
3. **DAC 曲线标定**：双 USB 相机 17 点人工亮度对齐与 4096 点单调 LUT 生成

---

## 目录

1. [核心功能总览](#1-核心功能总览)
2. [构建、测试与打包](#2-构建测试与打包)
3. [功能模块详解](#3-功能模块详解)
   - [3.1 噪声监测与视频文件分析](#31-噪声监测与视频文件分析)
   - [3.2 画面采集与校正（含人工手动标记）](#32-画面采集与校正含人工手动标记)
   - [3.3 双相机 DAC 曲线标定](#33-双相机-dac-曲线标定)
4. [性能与多媒体架构](#4-性能与多媒体架构)
   - [4.1 GPU 视频预览与复核画布 (`QRhiWidget`)](#41-gpu-视频预览与复核画布-qrhiwidget)
   - [4.2 同进程 FFmpeg 硬件编解码](#42-同进程-ffmpeg-硬件编解码)
   - [4.3 命令行基准测试 (`--benchmark`) 与冒烟测试 (`--smoke-test`)](#43-命令行基准测试---benchmark-与冒烟测试---smoke-test)
5. [USB 相机 PU 硬件参数控制与安全约束](#5-usb-相机-pu-硬件参数控制与安全约束)
6. [仓库结构与相关文档](#6-仓库结构与相关文档)

---

## 1. 核心功能总览

| 功能页（Tab） | 支持视频源 | 核心用途 | 主要输出产物 |
| :--- | :--- | :--- | :--- |
| **噪声监测** | USB 相机 / RTSP 流 / 本地视频文件 (`MP4`/`AVI`/`MOV`/`MKV`) | 实时检测并框选画面白色光斑，统计活跃率、分位数、尖峰率与每秒/每分钟光斑数；停止后展示 `QCustomPlot` 交互折线图与逐帧回放 | `spot_counts_fps_<N>.csv`、`recording.mp4`、`frames/frame_*.jpg`（默认仅存有光斑帧）、`session.json` |
| **画面采集与校正** | USB 相机 / RTSP 流（采集与板端部署要求 **1920×1080**） | 采集无损 BMP 帧集；导入任意本地图片或采集目录分析异常像素并支持画布人工手动涂抹/擦除标记；预览校正效果、导出 `.npz` 并转换为板端 `UVCRGN1` `.bin` 通过 ADB 上传 | 无损 BMP 帧集（`capture.json` + `*.bmp`）、区域校正包（`.npz` v2）及板端区域表（`regions_1920x1080.bin`） |
| **DAC 曲线标定** | 双 USB 相机（需固件支持 `dac-mode-v1` XU 接口） | 目标相机临时切入恒等线性模式 `y=x`，与参考相机在 17 个固定设定值点人工对齐整幅平均灰度，完成后自动恢复相机状态并生成 4096 点单调 LUT | LUT 压缩包 `dac-lut.zip`（`curve.bin` + `curve.csv` + `curve.json`） |

> **全局交互约束**：记录、连续抓帧或视频分析进行中必须先停止并等待后台排空完成后，才能切换功能页或退出应用；所有数据格式（`~/.noise_detect_tool.json`、`session.json`、`spot_counts_fps_<N>.csv`、`capture.json`、`.npz`、`UVCRGN1` `.bin`、`dac-lut.zip`）与历史数据保持 100% 双向兼容。

---

## 2. 构建、测试与打包

### 2.1 Windows x64（推荐：MSYS2 `CLANG64` LLVM/Clang + Ninja）

Windows 推荐直接使用 MSYS2 `CLANG64` 工具链（零 MSVC 依赖）：

```bash
# 在 MSYS2 CLANG64 终端安装构建与运行依赖
pacman -S --needed \
  mingw-w64-clang-x86_64-clang \
  mingw-w64-clang-x86_64-lld \
  mingw-w64-clang-x86_64-cmake \
  mingw-w64-clang-x86_64-ninja \
  mingw-w64-clang-x86_64-qt6-base \
  mingw-w64-clang-x86_64-qt6-multimedia \
  mingw-w64-clang-x86_64-qt6-shadertools \
  mingw-w64-clang-x86_64-qt6-svg \
  mingw-w64-clang-x86_64-opencv \
  mingw-w64-clang-x86_64-ffmpeg \
  mingw-w64-clang-x86_64-nlohmann-json \
  mingw-w64-clang-x86_64-catch
```

在 PowerShell（或 MSYS2 CLANG64 终端）中配置、构建、测试并生成独立便携目录：

```powershell
# 若在 PowerShell 中执行，先将 CLANG64 bin 目录加入 PATH（按实际安装路径调整）
$env:PATH = "C:\msys64\clang64\bin;" + $env:PATH

# 1. 配置并编译 Release 版本（CMake 会自动通过 FetchContent 拉取 miniz 与 QCustomPlot）
cmake --preset win-clang64-release
cmake --build --preset win-clang64-release --parallel

# 2. 运行全部 Catch2 单元测试
ctest --preset win-clang64-release --output-on-failure

# 3. 打包独立便携发行目录（输出至 build/win-clang64-release/dist/uv-imaging-tool.exe）
cmake --build --preset win-clang64-release --target deploy_windows

# 4. （可选）生成便携 ZIP 与 WiX MSI 安装包（需先安装 WiX v5：`dotnet tool install --global wix --version 5.0.2 && wix extension add -g WixToolset.UI.wixext/5.0.2`）
.\scripts\package_windows.ps1 -IncludeAdb

# 5. 启动冒烟测试或桌面界面
.\build\win-clang64-release\dist\uv-imaging-tool.exe --smoke-test
.\build\win-clang64-release\dist\uv-imaging-tool.exe
```

> 如需使用 MSVC + 官方 Qt6 构建，仓库同样提供 `win-msvc-release` / `win-msvc-debug` preset 与 `scripts/setup_qt.ps1`。

### 2.2 macOS Apple Silicon (`arm64`, macOS 27+)

```bash
# 1. 安装基础构建依赖与 Qt 6.8+（也可执行 ./scripts/setup_qt.sh）
brew install cmake ninja ffmpeg

# 2. 配置、编译并运行单元测试
cmake --preset macos-arm64-release -DCMAKE_PREFIX_PATH="$Qt6_DIR"
cmake --build --preset macos-arm64-release --parallel
ctest --preset macos-arm64-release --output-on-failure

# 3. 打包 .app 应用包并生成 .dmg 镜像
# deploy_macos 会自动写入 Contents/Resources/qt.conf、收拢 QtSvg 与 FFmpeg 等动态库、
# 清理 /opt/homebrew 与 /usr/local 依赖及 LC_RPATH、校验 Info.plist（含 NSCameraUsageDescription）并执行签名校验
cmake --build --preset macos-arm64-release --target deploy_macos
./scripts/create_dmg.sh "build/macos-release/bin/uv-imaging-tool.app" "build/release-artifacts/uv-imaging-tool-v0.2.0-macos-arm64.dmg"

# 4. 本地验证打包产物（挂载 DMG 拷贝至临时目录，在干净环境变量下测试）
hdiutil attach "build/release-artifacts/uv-imaging-tool-v0.2.0-macos-arm64.dmg" -mountpoint /tmp/uv-dmg-test
rm -rf /tmp/uv-test-app && mkdir -p /tmp/uv-test-app
ditto "/tmp/uv-dmg-test/uv-imaging-tool.app" "/tmp/uv-test-app/uv-imaging-tool.app"
hdiutil detach /tmp/uv-dmg-test

env -i HOME="$HOME" USER="$USER" PATH="/usr/bin:/bin:/usr/sbin:/sbin" \
  "/tmp/uv-test-app/uv-imaging-tool.app/Contents/MacOS/uv-imaging-tool" --version
env -i HOME="$HOME" USER="$USER" PATH="/usr/bin:/bin:/usr/sbin:/sbin" \
  "/tmp/uv-test-app/uv-imaging-tool.app/Contents/MacOS/uv-imaging-tool" --smoke-test
env -i HOME="$HOME" USER="$USER" PATH="/usr/bin:/bin:/usr/sbin:/sbin" \
  "/tmp/uv-test-app/uv-imaging-tool.app/Contents/MacOS/uv-imaging-tool" \
  --benchmark --frames 60 --mode record --record-video --video-encoder auto
open "/tmp/uv-test-app/uv-imaging-tool.app"
```

> **macOS 干净重打包提示**：若需要重新执行 `deploy_macos`，请先 `rm -rf build/macos-release/bin/uv-imaging-tool.app` 后再重新运行 `cmake --preset macos-arm64-release` 与编译，以确保 CMake 重新生成 `Contents/Info.plist` 且避免 `macdeployqt` 重复扫描旧包中的动态库。打开 GUI 首次点击「打开画面」时会弹出系统摄像头权限授权框，允许后正常显示画面并启用 Metal 渲染。

> **内部自动发版**：推送 `v*.*.*` Tag（如 `git tag v0.2.0 && git push origin v0.2.0`）会触发 `.github/workflows/release.yml`，自动产出 Windows 便携 ZIP + MSI 安装包、macOS DMG 及 `SHA256SUMS.txt` 并发布至 GitHub Releases。

---

## 3. 功能模块详解

### 3.1 噪声监测与视频文件分析

- **多源采集与灰度优先处理**：支持 USB 相机（`QtMultimedia`）、RTSP 网络流（同进程 FFmpeg 低延迟 UDP）与本地视频文件（`MP4`/`AVI`/`MOV`/`MKV`）。算法优先按单通道灰度帧处理；自动屏蔽设备固定角落的 10×16 **帧水印**区域，避免误计为光斑。
- **可调检测参数**：支持实时配置亮度阈值、光斑面积上下限、高斯模糊核大小与形态学开运算核大小，并可选导出 `spot_coordinates` 中心坐标列。
- **USB 分辨率诚实选择**：下拉框仅展示设备元数据声明的真实分辨率；打开设备时按所选尺寸请求，若驱动未采纳会在状态栏如实提示，绝不通过软件缩放伪装分辨率。
- **交互式结果折线图与回放**：停止记录或加载历史 `session.json` / `spot_counts_fps_*.csv` 后，展示 `QCustomPlot` 交互折线图（缩放、平移、分段跳转、每屏帧数调节），**双击任意数据点**即可预览该帧（有光斑帧读 `.jpg`，0 光斑帧从 `recording.mp4` 按帧号实时抽取）。
- **统计指标口径**：展示活跃率、非零帧中位数、非零帧 P95、尖峰率（默认 `≥ 5`）、累计光斑数、平均每秒/每分钟光斑数（末尾不足完整时段的帧组直接使用实际计数参与平均，不放大折算）。

输出目录结构：

```text
output/<设备名称>_YYYYMMDD_HHMMSS_microseconds/
├── frames/
│   ├── frame_000001.jpg      # 默认仅保存检测到光斑（spot_count > 0）的帧图片
│   └── ...
├── spot_counts_fps_30.csv    # 文件名携带四舍五入后的源帧率整数
├── recording.mp4             # 实时记录同步录制的视频（视频文件分析不生成）
└── session.json              # 会话元数据、检测参数、编码状态与性能统计
```

### 3.2 画面采集与校正（含人工手动标记）

采用页内三步工作台：

1. **画面采集**：打开 1920×1080 设备后，可设置采集时长与采集状态标签（如 `低亮度_增益4`），保存独立无损 BMP 帧集（`capture-*/capture.json` + `*.bmp`）并自动加入分析列表。
2. **数据集分析与 NPZ**：
   - 支持导入任意同尺寸本地图片目录（`.bmp`/`.png`/`.jpg`/`.tif`）或采集目录，也支持批量扫描父目录。
   - 自动检测亮/暗/软缺陷候选区域，并在 GPU 复核画布（`RhiDefectCanvas`）上交互式查看、筛选与勾选。
   - **人工手动标记像素**：针对自动算法漏检的缺陷，可在画布下方工具栏切换 **手动标记 / 擦除标记**，选择画笔大小（`1 px`、`3×3`、`5×5`、`9×9`、`13×13`），支持左键涂抹、右键擦除、中键或 `Shift+左键` 平移、40 步撤销与一键清空；实时显示光标像素坐标与亮度，手动像素按 8 邻域自动合并到右侧候选列表，并同步生效于 **校正后效果预览（`INPAINT_NS`）**、**导出 `.npz` v2** 以及 **发送到板端部署**。
3. **NPZ 转换与上传**：加载 1920×1080 `.npz`（或直接接收上一步结果），选择板端 Y 域（默认 `decoded-full`，可切换 `y-limited`），自动读取或填写 ADB 设备序列号，编译本地 `UVCRGN1` `.bin` 区域表（带 CRC32 校验）或直接通过 ADB 备份、上传并校验重启视频服务；也支持一键备份并删除设备端已有 `.bin` 文件。

### 3.3 双相机 DAC 曲线标定

面向支持 `dac-mode-v1` XU 接口（GUID `{41769EA2-04DE-E347-8B2B-F4341AFF003B}`，selector `0x0D`）的双 USB 相机，固件规范详见 [docs/dac-calibration-mode-firmware.md](docs/dac-calibration-mode-firmware.md)。

1. **严格设备身份关联**：顶部选择目标 USB 相机，本页选择参考 USB 相机；画面设备与底层硬件控制端点通过系统级唯一键严格匹配，重复或无法唯一关联时拒绝打开。
2. **接口检测与双路预览**：点击“检测 DAC 控制接口”（只读）通过后，打开双路实时预览。
3. **切入临时恒等模式**：点击“开始人工标定”自动备份两台相机原设定值与模式，仅将目标相机切入恒等线性模式 `y=x` 并读回校验；如发现残留线性模式须先显式恢复正常模式。
4. **17 点人工对齐采样**：依次在固定设定值 `0, 256, 512, ..., 3840, 4095` 调整目标输出码并应用；等待稳定期及双路新鲜帧到达后，参考整幅平均灰度差记录各点。若硬件固件拒绝或截断某个设定值，界面会明确弹窗提示写入值与读回值差异。
5. **完成恢复与导出 LUT ZIP**：全部 17 点单调不减后点击“完成并恢复”（自动恢复两台相机原状态并读回校验），再导出 `dac-lut.zip`（含 8192 字节 `curve.bin`、`curve.csv` 与带 CRC32 校验的 `curve.json`）。

---

## 4. 性能与多媒体架构

### 4.1 GPU 视频预览与复核画布 (`QRhiWidget`)

- 离线通过 Qt `qsb` 将 GLSL 着色器编译进应用程序资源（`shaders/video_quad.*`、`shaders/defect_overlay.*`）。
- 实时视频预览（`RhiVideoWidget`）与缺陷复核画布（`RhiDefectCanvas`）直接向 GPU 上传单通道 `R8` / `RGBA8` 纹理并在着色器内完成缩放、对比度拉伸与缺陷掩膜叠加，主线程不再执行 CPU 级 `QPixmap::scaled` 或全图拷贝。
- Windows 默认使用 Direct3D 11，macOS 使用 Metal。

### 4.2 同进程 FFmpeg 硬件编解码

- 全进程统一链接同一份 FFmpeg C 共享库（裁剪 OpenCV 关闭内置 FFmpeg），消除旧版跨进程管道复制与 macOS Objective-C 类名冲突（见 [docs/adr/0003-in-process-ffmpeg-c-api.md](docs/adr/0003-in-process-ffmpeg-c-api.md)）。
- **实时录像硬件编码**：Windows 按 `h264_qsv → h264_nvenc → h264_amf → h264_mf` 探测，macOS 使用 `h264_videotoolbox`，软件兜底 `libx264 / libopenh264 / mpeg4`。启用前执行 1 帧纯内存实测探针，锁定 **Full Range (`0–255`)** 防止暗部微弱光斑丢失或帧水印损坏，并采用 **Fragmented MP4** 抗断电封装。
- **RTSP 硬件解码**：Windows 优先 `d3d11va / qsv`，macOS 优先 `videotoolbox`；禁止隐式软解伪装，首帧解码成功后方报告为硬件解码。
- **调试环境变量**：
  - `NOISE_DETECT_VIDEO_ENCODER`：`auto` / `qsv` / `nvenc` / `amf` / `mf` / `videotoolbox` / `software`
  - `NOISE_DETECT_RTSP_DECODER`：`auto` / `d3d11va` / `qsv` / `videotoolbox` / `software`
  - `NOISE_DETECT_OPENCV_THREADS`：覆盖默认单线程 OpenCV 设置

### 4.3 命令行基准测试 (`--benchmark`) 与冒烟测试 (`--smoke-test`)

主程序内置无 GUI 合成基准与启动冒烟测试入口（无硬件全链路压力测试统一通过命令行 `--benchmark` 执行）：

```powershell
# Windows
# 1. 启动并测量窗口初始化耗时后立即退出
.\build\win-clang64-release\dist\uv-imaging-tool.exe --smoke-test

# 2. 运行 1080p 合成检测基准测试（纯监测）
.\build\win-clang64-release\dist\uv-imaging-tool.exe --benchmark --frames 300 --mode monitor

# 3. 运行 1080p 合成监测 + 硬件编码录像基准测试
.\build\win-clang64-release\dist\uv-imaging-tool.exe --benchmark --frames 300 --mode record --record-video --video-encoder auto
```

```bash
# macOS
APP_BIN="build/macos-release/bin/uv-imaging-tool.app/Contents/MacOS/uv-imaging-tool"
"$APP_BIN" --smoke-test
"$APP_BIN" --benchmark --frames 300 --mode monitor
"$APP_BIN" --benchmark --frames 300 --mode record --record-video --video-encoder auto
```

---

## 5. USB 相机 PU 硬件参数控制与安全约束

- **USB 相机只读打开原则**：打开或重新打开 USB 相机时，**仅查询硬件支持的控制范围与当前数值，绝不自动下发配置文件中的历史亮度/对比度/饱和度等数值**；仅在用户明确调节时写入，关闭设备立即取消待发写入。
- **RTSP 凭证仅驻留内存**：完整 `rtsp://` 地址仅保存在当前进程内存中，**绝不写入 `~/.noise_detect_tool.json`、CSV、命令行参数或 `session.json`**；持久化与日志中仅使用脱敏后的 `RTSP (host:port)` 标签。
- **全原生平台后端**：Windows 通过 Win32 `SetupDi` + Kernel Streaming (`DeviceIoControl`) 直控 VideoProcAmp 与 XU；macOS 通过编译进主程序的 Objective-C++ `IOKit` / `IOUSBLib` 直控，无需任何外部 CLI 工具。

---

## 6. 仓库结构与相关文档

```text
├── CMakeLists.txt             # C++20 / Qt6 构建定义与测试目标
├── CMakePresets.json          # Windows CLANG64 / MSVC 与 macOS arm64 预设
├── cmake/                     # FetchContent 依赖与双端 runtime 打包脚本
├── scripts/                   # Qt 安装、macOS .app/.dmg 与 Windows 打包脚本
├── packaging/                 # Windows MSI 安装包配置（WiX）
├── shaders/                   # QRhi GLSL 着色器（编译期生成 .qsb）
├── resources/                 # Qt 资源文件
├── src/
│   ├── core/                  # 配置、数据模型、帧水印、光斑检测、NPZ、区域表、DAC LUT
│   ├── media/                 # 同进程 FFmpeg 解码/硬编、异步录像、历史加载、视频分析
│   ├── calibration/           # 无损 BMP 采集、平场多数据集分析与手动像素合并、ADB 部署
│   ├── dac/                   # 双相机 DAC 标定状态机与预览同步
│   ├── platform/              # Windows KS / macOS IOKit 原生硬件控制
│   ├── benchmark/             # 内置命令行性能基准
│   └── ui/                    # Qt6 Widgets 界面、QRhi 渲染控件与 QCustomPlot 图表
├── tests/cpp/                 # Catch2 单元测试套件
├── GLOSSARY.md                # 项目领域术语表
└── docs/
    ├── adr/                   # 架构决策记录（ADR-0002 / ADR-0003）
    ├── dac-calibration-mode-firmware.md
    └── third-party/           # 第三方开源组件与原生控制说明
```
