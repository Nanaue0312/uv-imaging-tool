# UV Image 工具集

面向紫外（UV）成像相机与采集卡的跨平台桌面工具集（Windows / macOS / Linux），通过三个互斥功能页（Tab）提供**实时噪声光斑监测**、**1080p 画面缺陷人工标记**和**双 USB 相机 DAC 亮度曲线标定**。

---

## 目录

1. [核心功能总览](#1-核心功能总览)
2. [快速开始（运行、测试与打包）](#2-快速开始运行测试与打包)
3. [功能模块详解](#3-功能模块详解)
   - [3.1 噪声监测与视频文件分析](#31-噪声监测与视频文件分析)
   - [3.2 1080p 画面缺陷标记](#32-1080p-画面缺陷标记)
   - [3.3 双相机 DAC 曲线标定](#33-双相机-dac-曲线标定)
4. [硬件加速编解码与性能架构](#4-硬件加速编解码与性能架构)
   - [4.1 实时录像 FFmpeg 硬件编码](#41-实时录像-ffmpeg-硬件编码)
   - [4.2 RTSP 硬件解码（macOS VideoToolbox）](#42-rtsp-硬件解码macos-videotoolbox)
   - [4.3 采集-检测-记录流水线与队列过载保护](#43-采集-检测-记录流水线与队列过载保护)
   - [4.4 命令行基准测试 (`noise_detect.benchmark`)](#44-命令行基准测试-noise_detectbenchmark)
5. [USB 相机 PU 硬件参数控制](#5-usb-相机-pu-硬件参数控制)

---

## 1. 核心功能总览

| 功能页（Tab） | 支持视频源 | 核心用途 | 主要输出产物 |
| :--- | :--- | :--- | :--- |
| **噪声监测** | USB 相机 / RTSP 流 / 本地视频文件 (`MP4`/`AVI`/`MOV`/`MKV`) | 实时检测并框选画面白色光斑，统计活跃率、分位数、尖峰率与每秒/每分钟光斑数，停止后展示交互式折线图与逐帧回放 | `spot_counts_fps_<N>.csv`、`recording.mp4`、`frames/frame_*.jpg`（默认仅存有光斑帧）、`session.json` |
| **画面缺陷标记** | USB 相机 / RTSP 流（要求实际尺寸 **1920×1080**） | 抓取 1080p 单帧或连续无损 BMP 帧集，使用画笔/画线/点选标记亮点 `1` 与暗点 `0`，支持多参考图共享标记与撤销重做 | 标记工程 (`project.json` + `frame-<sha256>.png`)、相机端坏点表 (`.cal`)、连续抓帧帧集 (`capture.json` + `*.bmp`) |
| **DAC 曲线标定** | 双 USB 相机（需固件支持 `dac-mode-v1` XU 接口） | 目标相机临时切入线性模式 `y=x`，与参考相机在 17 个固定参考点人工对齐平均灰度，生成 4096 点单调 LUT | 标定工程 (`project.json`)、LUT 压缩包 (`curve.bin` + `curve.csv` + `curve.json`) |

> **全局交互约束**：记录、连续抓帧或视频分析进行中必须先停止并等待后台排空完成后，才能切换功能页或退出应用；未保存的缺陷标记或 DAC 标定工程在切换、重新采集、加载和退出前均会弹窗提示。

---

## 2. 快速开始（运行、测试与打包）

### 2.1 环境准备与运行

项目固定使用 **Python 3.13**（OpenCV 与 PySide6 在三端与该版本兼容稳定），并通过 **Git LFS** 管理 `tools/ffmpeg/<win32|linux|darwin>/` 下的三端官方预编译 FFmpeg 二进制。

首次克隆或切换过 Python 版本后，请按如下步骤初始化环境：

```powershell
# 1. 确保已拉取 Git LFS 二进制文件（含三端 FFmpeg）
git lfs pull

# 2. 重建并同步 Python 3.13 虚拟环境（Windows PowerShell 示例）
Remove-Item -Recurse -Force .venv -ErrorAction SilentlyContinue
uv python install 3.13
uv sync

# 3. 启动桌面应用
uv run python main.py
```

日常直接启动：

```bash
uv run python main.py
```

### 2.2 运行自动化测试

```bash
uv run pytest
```

### 2.3 三端打包（PyInstaller `onedir`）

项目采用 `onedir` 目录分发模式（禁用 UPX），打包时会自动将当前平台的 `tools/ffmpeg/<platform>/` 打入发行包 `tools/ffmpeg/`，并将 `docs/third-party/` 打入 `licenses/`（macOS 还会额外打入 `tools/macos/uvc-util`）：

```bash
# 构建正式窗口版（输出至 dist/uv-imaging-tool/）
uv run pyinstaller --noconfirm uv-imaging-tool.spec

# 构建带控制台的调试版（输出至 dist/uv-imaging-tool-debug/）
uv run pyinstaller --noconfirm uv-imaging-tool-debug.spec
```

如需单独更新或重新校验三端官方预编译 FFmpeg 二进制：

```bash
uv run python tools/fetch_lgpl_ffmpeg.py --platform win32
uv run python tools/fetch_lgpl_ffmpeg.py --platform linux
uv run python tools/fetch_lgpl_ffmpeg.py --platform darwin
```

---

## 3. 功能模块详解

### 3.1 噪声监测与视频文件分析

#### 主要特性
- **多源采集与灰度优先处理**：支持 UVC USB 相机、USB 视频采集卡、RTSP 网络流与本地视频文件导入。算法优先按单通道灰度帧处理；当驱动返回三通道重复灰度时直接取首通道运算。
- **可调检测参数**：支持实时配置亮度阈值、光斑面积上下限、高斯模糊核大小和形态学开运算核大小（不显示二值化中间图，不在录制中实时重绘折线图以降低 UI 开销）。
- **可选光斑中心坐标导出**：开启“检测参数 → 光斑坐标”开关后，CSV 额外输出 `spot_coordinates` JSON 数组（如 `[[22.0,12.0],[73.5,53.5]]`，左上角为原点，`x` 向右、`y` 向下），并持久化到 `session.json`。
- **交互式结果折线图**：停止记录或加载历史记录后弹出折线图，支持调整每屏帧数、分段跳转、缩放平移、悬停查看帧详情；**双击任意数据点即可预览该帧画面**（有光斑帧直接读取保存的 `.jpg`，0 光斑帧自动从 `recording.mp4` 按帧号实时抽取）。

#### 视频源连接与 USB 分辨率选择
- **USB 视频设备**：
  1. 在“噪声监测”页顶部选择 USB 设备及“USB 分辨率（监测）”，再点击“打开设备”。
  2. 分辨率下拉框**仅列出设备声明支持的真实尺寸**（来自缓存的 Qt 相机格式元数据，通过设备唯一标识严格关联，不按名称或顺序猜测），默认“设备默认”。
  3. 分辨率仅在打开设备前可选；连接中、预览中、记录中或视频分析期间均锁定。
  4. 状态栏如实展示相机实际返回的画面尺寸；若驱动忽略了所选尺寸会明确提示，**程序绝不通过软件缩放画面来伪装分辨率设置成功**。
- **RTSP 网络流**：
  - 输入 `rtsp://` 地址后打开，固定采用低延迟 UDP 采集策略。
  - **凭证安全保护**：完整 RTSP URL 仅保留在当前进程内存中，**绝不写入配置文件、CSV、命令行参数或 `session.json`**；记录中的设备名称仅保留脱敏后的 `主机:端口`。
- **本地视频文件分析**：
  - 点击“选择视频并分析”可导入 `MP4`、`AVI`、`MOV`、`MKV` 等文件，后台按最高吞吐逐帧检测（不按原片播放速度等待），时间戳严格按 `frame_index / 视频源 FPS` 计算，且不会重复生成 `recording.mp4`。
  - 视频文件必须具备有效的 FPS 元数据；分析中途可点击“停止分析并保存”，已完成帧会完整保留并在 `session.json` 中标记为 `cancelled`。

#### 输出目录结构与数据格式
每次实时记录或视频分析均在 `output/` 下创建以设备名称与时间戳命名的独立子目录：

```text
output/<设备名称>_YYYYMMDD_HHMMSS_microseconds/
├── frames/
│   ├── frame_000001.jpg      # 默认仅保存检测到光斑（spot_count > 0）的帧图片
│   └── ...
├── spot_counts_fps_30.csv    # 文件名携带四舍五入后的源帧率整数
├── recording.mp4             # 实时记录同步录制的视频（视频文件分析不生成）
└── session.json              # 会话元数据、检测参数、编码状态与性能统计
```

- **帧率测定与恢复**：CSV 文件名携带四舍五入后的整数源帧率（如 `30.00003 FPS` 保存为 `spot_counts_fps_30.csv`）。若驱动未报告 FPS，程序在打开视频源时通过连续采样帧间隔测算；开始记录前仍不可用时采用界面最近 30 帧间隔中位数。通过“加载记录”打开历史 `session.json` 或 `spot_counts_fps_*.csv` 时，严格从 CSV 文件名恢复帧率。
- **统计指标口径**：
  - 展示指标包括：活跃率、非零帧中位数、非零帧 P95、尖峰率（默认阈值 `≥ 5`）、累计光斑数、平均每秒光斑数、平均每分钟光斑数。
  - 每秒/每分钟指标分别按 `FPS` 帧与 `FPS × 60` 帧切分时间段，统计各段光斑总数后取算术平均；**末尾不足 1 秒或 1 分钟的帧组直接使用该组实际光斑总数参与平均，不按完整时段放大折算**。

---

### 3.2 1080p 画面缺陷标记

1. **打开 1080p 视频源**：切换到“画面缺陷标记”Tab，打开 USB 或 RTSP 视频源。USB 默认请求 `1920×1080`，但仅在实际返回帧为 **1920×1080、8-bit RGB** 时允许抓帧（绝不放大 720p 伪造校正坐标）。
2. **单帧或连续无损抓帧**：
   - 点击“抓取 1080p 单帧”，或设置采集时长（默认 10 秒，范围 1–600 秒）后点击“连续抓帧”。
   - 连续抓帧在独立 `capture-*` 子目录下以**无损 BMP** 逐帧保存实际采集到的所有原始 RGB 画面（不受界面 30 Hz 预览刷新率限制，不执行光斑检测），并在 `capture.json` 中记录帧列表、序号、相对时间及 `stats` 吞吐指标。
   - **磁盘带宽提示**：1080p @ 30 FPS 无损 BMP 约需 `178 MiB/s`（10 秒约 `1.74 GiB`），请确保磁盘空间与写入带宽充足。采集线程向后台写盘线程通过容量为 16 帧的有界队列提交，写盘采用临时文件原子重命名（利用系统页缓存，不逐张强制 `fsync`）。若磁盘持续跟不上、信号中断或提前停止，会明确标记不完整并保留已落盘图片。
3. **多参考图共享标记与编辑**：
   - 采集结束后自动关闭视频源（也可通过“打开帧集”按需浏览历史抓帧目录，不会一次性将全部 BMP 读入内存）。
   - 同一帧集的所有参考图**共用同一套缺陷标记与撤销/重做历史**，切换参考图不会清空标记。
   - 支持标记**亮点 `1`** 或**暗点 `0`**：提供“涂抹”（画笔半径 `0–30` 像素，`0` 为单像素，一笔可整体撤销）、点选、画线（自动展开为像素列表）、精确删除（`Shift + 点击`仅删除单个像素）、滚轮高倍缩放（自动显示像素网格）与中键平移。
4. **工程保存与 `.cal` 坏点校正表导入/导出**：
   - **标记工程与帧集解耦**：保存工程仅保存当前选中参考图（内容寻址 `frame-<sha256>.png`）和整套共享标记到 `project.json`（原子更新），不复制整个 BMP 帧集。
   - **`.cal` 校正表格式**（兼容相机端 `yuv_bad_pixel_check`，左上角起始 0-based 1080p 坐标）：
     ```text
     BAD_PIXELS_V1 1920 1080 2
     100 200 1
     500 300 0
     ```
   - 导入 `.cal` 支持替换或合并；类型冲突、尺寸不符、数量不符或越界记录均严格拒绝。允许保存空工程，但禁止导出 0 个坏点的空 `.cal` 文件。

---

### 3.3 双相机 DAC 曲线标定

> **状态说明**：本功能面向支持 `dac-mode-v1` XU 模式接口（当前候选 selector `0x0D`）的双 USB 相机，提供 17 节点人工对齐标定与 4096 点 LUT 导出（不提供旧版 17 节点曲线直接读写、自动匹配或直接上传相机）。固件对接规范详见 [docs/dac-calibration-mode-firmware.md](docs/dac-calibration-mode-firmware.md)。

#### 标定流程
1. **设备选择与唯一关联**：顶部选择目标 USB 相机，本页选择参考 USB 相机（设备列表缓存自启动或手动点击“刷新设备”）。画面与底层控制接口必须通过系统级设备唯一标识严格匹配，无法唯一关联或两路身份重复时拒绝打开。
2. **接口检测与开启预览**：点击“检测 DAC 控制接口”（只读），通过后点击顶部“打开设备”启动双路 Qt Multimedia 预览。
3. **切入临时线性模式**：固定两台相机曝光/增益并对准稳定均匀场景，点击“开始 / 继续人工标定”。程序自动备份两台相机的原始输入与模式，仅将**目标相机切入临时线性模式 `y=x`** 并读回确认（无需删除相机内 `/userdata/dac_curve.bin` 或重启），参考相机保持正常映射。若检测到上次异常退出残留的线性模式，须先点击“恢复正常模式”并确认。
4. **17 点人工对齐采样**：依次选择固定参考点 `0, 256, ..., 3840, 4095`，调整目标 `y` 后点击“应用目标输入”；等待稳定期（默认 500 ms）及两路新画面到达后，参考整幅平均灰度差点击“记录 / 覆盖此点”（未应用的值、超过 2 秒的陈旧画面、读回不一致或模式变化均禁止记录）。
5. **完成恢复与导出 LUT ZIP**：17 个节点全部记录且满足**单调不减**（允许平台区与非零端点）后，点击“完成并恢复”（自动恢复两台相机原输入与模式并读回校验），随后点击“导出 LUT ZIP”。

#### 导出产物与跨平台约束
- **LUT ZIP 内容**：包含 `curve.bin`（4096 个 `uint16` 小端值，共 8192 字节，整数四舍五入线性插值）、`curve.csv` 与 `curve.json`（完整记录人工采样点、设备身份、原输入、模式会话证据、恢复结果及 CRC32）。
- **断点续标约束**：随时可保存未完成工程（version 2 格式，兼容读取 version 1）。仅当设备具备唯一硬件序列号且身份严格匹配时才允许跨插拔续标；无唯一序列号的设备断开重连后，旧工程仅支持查看或导出已有结果。
- **各平台原生控制后端**：
  - **Windows**：基于 KS / `VideoProcAmp` 原生控制，隔离在带超时的独立子进程中并通过临时 JSON 文件 IPC 通信（兼容无标准输入输出的窗口版 `.exe`）。
  - **macOS**：PyUSB / `libusb` 仅负责枚举与描述符读取，控制指令走原生 `IOUSBLib` helper（首次运行需 Xcode Command Line Tools 的 `clang` 自动编译至用户缓存目录，无需 `sudo`，不抢占预览接口）。
  - **Linux**：基于 V4L2 / UVC 控制（需当前用户具备对应 `/dev/video*` 设备读写权限）。
  - 来源与许可证说明详见 [docs/third-party/dac-native.md](docs/third-party/dac-native.md)。

---

## 4. 硬件加速编解码与性能架构

### 4.1 实时录像 FFmpeg 硬件编码

实时监测录制 `recording.mp4` 时，默认由 `noise_detect/recording/video_encoder.py` 启动独立 `ffmpeg` 子进程执行异步硬件 H.264 编码：

| 平台 | 随包二进制路径（Git LFS 管理） | 硬件编码探测优先级 | 软件与兜底回退链 |
| :--- | :--- | :--- | :--- |
| **Windows** | `tools/ffmpeg/win32/ffmpeg.exe` | `h264_nvenc → h264_qsv → h264_amf → h264_mf` | `libx264 → libopenh264 → mpeg4 → OpenCV` |
| **macOS** | `tools/ffmpeg/darwin/ffmpeg` | `h264_videotoolbox` | `libx264 → libopenh264 → mpeg4 → OpenCV` |
| **Linux** | `tools/ffmpeg/linux/ffmpeg` | `h264_vaapi → h264_nvenc → h264_v4l2m2m` | `libx264 → libopenh264 → mpeg4 → OpenCV` |

- **真实验证门禁**：启动前必须通过 **1 帧纯内存实测探针**（并在录制启动前预先热身打开编码器，避免首帧阻塞实时采集队列），通过后才在底部状态栏与 `session.json` 的 `encoding` 字段中报告“硬件编码”。
- **灰度保真与抗断电封装**：
  - 统一锁定 **Full Range (`0–255`)** 色彩空间（`-vf scale=in_range=full:out_range=full,format=nv12 -color_range pc` + `-bsf:v h264_metadata=video_full_range_flag=1`），防止硬件编码器默认按 Limited Range (`16–235`) 压缩导致暗部微弱紫外光斑丢失或帧序号水印（`frame_marker`）损坏。
  - 采用无 B 帧短 GOP（`-bf 0 -g <FPS>`）与 **Fragmented MP4 (`frag_keyframe+empty_moov+default_base_moof`)** 实时刷盘；即使录制中途意外断电或进程被强杀，已落盘片段依然可读可分析。正常停止且文件不超过 `256 MiB` 时，自动快速 remux 为 `+faststart` 标准 MP4。
- **相关环境变量**：
  - `NOISE_DETECT_VIDEO_ENCODER`：覆盖编码器策略，可选 `auto`（默认）、`nvenc`、`qsv`、`amf`、`mf`、`videotoolbox`、`vaapi`、`software`、`opencv`。
  - `NOISE_DETECT_FFMPEG_PATH`：显式指定自定义 `ffmpeg` 可执行文件路径。

### 4.2 RTSP 硬件解码（macOS VideoToolbox）

- **macOS 自动硬解优先**：macOS 拉取 H.264 RTSP 流时，默认在独立子进程中优先启用 PyAV `h264_videotoolbox` 硬件解码（隔离进程可避免 PyAV 与 OpenCV 各自内置 FFmpeg 的 Objective-C 运行时冲突，RTSP URL 经 `stdin` 传入而不暴露在进程命令行中）。
- **显式分级回退**：仅在禁用隐式软解回退且成功产出首帧后才报告“硬件解码”；启动失败则依次回退至 PyAV 软件解码、OpenCV `CAP_FFMPEG`。Windows / Linux 默认保持 OpenCV 解码。
- **调试环境变量**：可设置 `NOISE_DETECT_RTSP_DECODER` 为 `auto`（默认）、`videotoolbox`、`software` 或 `opencv`。

### 4.3 采集-检测-记录流水线与队列过载保护

- **采集与检测双线程解耦**：`CaptureWorker` 内部将相机 `capture.read()` 读帧线程与 `SpotDetector.detect()` 检测线程通过有界队列解耦（预览模式保持单槽最新帧零积压，录制模式缓冲上限 16 帧），预览 UI 以约 30 Hz 刷新最新帧槽，绝不拖慢后台满帧率检测与记录。
- **仅存有光斑帧 JPEG（`spots_only`）**：默认仅当该帧检测到光斑（`spot_count > 0`）时才编码并保存 `frames/frame_*.jpg`；0 光斑帧跳过 JPEG 编码与磁盘 I/O，直接由硬件编码写入 `recording.mp4`。
- **后台记录有界队列（容量 16 帧）与诊断**：后台写盘线程若遇到持续磁盘带宽不足导致 16 帧队列满，会明确停止接受新帧、排空已接收数据并将 `session.json` 标记为 `failed`（同时在 `source.overflow` 与 `performance.stages` 中记录各阶段平均/最大耗时与阻塞点），绝不静默丢帧或无限占用内存。
- **OpenCV 线程数控制**：启动时默认限制 OpenCV 为 `1` 个工作线程以显著降低 1080p 监测时的多核争用 CPU 占用；可通过 `NOISE_DETECT_OPENCV_THREADS=<正整数>` 覆盖。

### 4.4 命令行基准测试 (`noise_detect.benchmark`)

可在无 GUI 环境下运行合成基准或真实相机基准，量化各阶段耗时、FPS、CPU 占用（100% 为单核）与内存 RSS：

```bash
# 1. 不接触相机的 1080p 合成基准测试（含硬件编码录像与后台异步记录）
uv run python -m noise_detect.benchmark --synthetic --frames 300 --mode record --record-video --async-recorder --output /tmp/bench-record --report /tmp/bench.json

# 2. 真实 USB 相机监测基准测试
uv run python -m noise_detect.benchmark --usb 0 --frames 9000 --mode monitor --report /tmp/usb-monitor.json

# 3. 真实 RTSP 流监测基准测试（从环境变量读取地址，避免命令行泄露凭证）
uv run python -m noise_detect.benchmark --rtsp-env CAMERA_RTSP_URL --frames 9000 --mode monitor --report /tmp/rtsp-monitor.json
```

---

## 5. USB 相机 PU 硬件参数控制

- **只读打开原则**：打开或重新打开 USB 相机时，**仅查询设备支持的控制项范围与当前硬件值，绝不自动写入配置文件中保存的亮度、对比度等历史数值**。需修改时可在打开设备后手动调节或勾选“应用”；关闭设备会自动取消尚未触发的延迟写入。
- **各平台实现方式**：
  - **Windows / Linux**：直接通过系统 DirectShow / V4L2 与 OpenCV 后端读取控制项范围并读写参数，无需 `uvc-util`。
  - **macOS**：视频流由 OpenCV / AVFoundation 采集；亮度、对比度、饱和度、色调、锐度、Gamma、增益、背光补偿和白平衡色温通过内置的 `tools/macos/uvc-util` 按硬件原始整数范围读写并回读校验（开启自动白平衡的相机可能拒绝手动色温写入，程序不会强行改写其自动模式，也不会用软件滤镜伪装硬件调节）。

### 5.1 macOS 内置 `uvc-util` 与设备 LocationID 匹配

- **查找优先级**：`NOISE_DETECT_UVC_UTIL` 环境变量显式路径 → 应用内置 `tools/macos/uvc-util` → 系统 `PATH`。
- **设备三元组精确匹配**：macOS 扫描相机时解析 `system_profiler` 的 `spcamera_unique-id`（按 `32 位 LocationID + 16 位 VID + 16 位 PID` 拆解），与 `uvc-util --list-devices` 联合匹配，后续控制直接指定 USB `LocationID`，绝不把 OpenCV 顺序索引盲传给 `uvc-util`。如遇特殊设备需人工指定目标 LocationID，可核对后设置：
  ```bash
  export NOISE_DETECT_UVC_LOCATION_ID=0x00100000
  uv run python main.py
  ```
- **手动编译或替换 `uvc-util`**：当前仓库内置的 `tools/macos/uvc-util` 为 `arm64` 构建（最低系统声明 macOS 27.0，许可证位于 `tools/macos/uvc-util.LICENSE`）。如需在 Intel Mac 或旧版 macOS 上重新编译替换：
  ```bash
  mkdir -p "$HOME/.local/src" "$HOME/.local/bin"
  git clone https://github.com/jtfrey/uvc-util.git "$HOME/.local/src/uvc-util"
  git -C "$HOME/.local/src/uvc-util" checkout 8110da7025c95eea3096a7181af9a46c0cc7ac37
  (
    cd "$HOME/.local/src/uvc-util/src"
    clang -o "$HOME/.local/bin/uvc-util" -framework IOKit -framework Foundation \
      uvc-util.m UVCController.m UVCType.m UVCValue.m
  )
  cp "$HOME/.local/bin/uvc-util" tools/macos/uvc-util
  chmod +x tools/macos/uvc-util
  ```
