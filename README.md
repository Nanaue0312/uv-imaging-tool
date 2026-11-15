# 相机工具集：光斑监测、缺陷标记与 DAC 人工标定

桌面应用通过三个互斥 Tab 提供光斑监测、1080p 人工缺陷标记和双 USB DAC 人工亮度标定。前两个功能支持 USB / RTSP；DAC 标定只支持具备对应控制接口的 USB 设备。光斑监测检测并框选每帧中的白色光斑，记录光斑数量和时长；停止记录后显示交互式折线图，输出 CSV 和会话参数。

## 相机缺陷标记

1. 切换到“相机缺陷标记”Tab，选择 USB 或 RTSP，打开视频源。
2. 实际帧尺寸为 **1920×1080、8-bit RGB** 时可以抓帧。USB 会请求 1080p，但以设备实际返回尺寸为准；软件不会放大 720p 来生成校正坐标。
3. 点击“抓取 1080p 单帧”，停止持续采集，在独立快照上标记。此模式不执行光斑检测。
4. 选择亮点 `1` 或暗点 `0`；支持点选、画线、精确删除、撤销/重做、标记显隐。滚轮缩放、中键平移，高倍缩放显示像素网格；Shift+点击只删除该像素，不删除邻近点。
5. 保存工程后可继续编辑；导出 `.cal` 交给相机端。导出文件不等于保存工程。

工程目录包含 `project.json` 和无标记的 `frame-<sha256>.png`。图像使用内容寻址文件名，最后原子更新清单，避免保存中断破坏原工程。工程记录源类型、可用 USB 标识或脱敏 RTSP 主机标签与快照时间，不保存完整 RTSP URL。旧图像文件可能保留，不会自动删除用户文件。

校正表格式与 `yuv_bad_pixel_check` 兼容：

```text
BAD_PIXELS_V1 1920 1080 2
100 200 1
500 300 0
```

坐标为 1080p 输出画面的左上角起始、0-based 像素坐标，不保证等同于 Sensor RAW 坐标。只导出一份 1080p 表；其他输出分辨率如何应用，由相机端负责。画线会展开为像素列表，每个坐标只保留一种类型。

导入时支持显式替换/合并；完全重复记录须确认去重，类型冲突、错误尺寸、数量不符和越界记录均拒绝，不会部分导入。相机端零点表语义未知，因此允许保存空工程，但禁止导出零点 `.cal`。

记录或视频分析进行中必须先结束任务才能切换 Tab。未保存工程在切换、重新采集、加载和退出前会提示。

## 双相机 DAC 人工标定

新增第三个 Tab，参考 `dac-curve-gui` 的新固件人工标定流程，不提供旧17节点曲线写入、自动匹配或LUT上传。**三平台控制代码已接入，但尚未完成三平台真实相机验收。**

1. 程序启动时获取设备列表；切换到“DAC 人工标定”只使用缓存，不自动刷新或重置选择。接入/移除设备后，点击顶部“刷新设备”更新当前功能的列表。顶部选目标 USB 设备，本页选另一台参考设备。点击“检测 DAC 控制接口”（只读），再点击顶部“打开设备”打开两路预览。
2. 画面与控制接口必须通过系统设备标识唯一关联，不按名称猜测。设备下拉框显示短标识，悬停可查看完整标识。无法唯一关联时拒绝打开，不自动选择其他摄像头。
3. 人工移走目标 `/userdata/dac_curve.bin` 并重启，确认目标使用 `y=x`；参考映射不变，两台固定曝光/增益并对准稳定场景。GUI 无法验证活动 LUT。点击“开始 / 继续人工标定”并确认这些前提后才会写输入。
4. 选择固定参考点 `0,256,...,3840,4095`，修改目标 `y` 后点击“应用目标输入”。等待稳定期（默认500ms）和两路新画面，点击“记录 / 覆盖此点”。未应用的数字、超过2秒的画面或输入读回不一致不能记录。显示整幅平均灰度与目标减参考的亮度差，不是硬件同步采样或多轮统计。
5. 活动标定锁定 Tab、设备选择和通用 USB 参数。完成或取消时分别恢复两台原输入并读回确认；异常明确报错。断线/预览过期停止标定，不自动重连续标。关闭时先确认取消，等待恢复完成后再次关闭。
6. 随时保存未完成工程；加载工程后，只有身份严格匹配且重新确认条件才能续标。**缺少唯一序列号的设备仅有本连接身份，重新检测/断开后旧工程只能查看或导出有效结果，不能续标**；两路身份重复也不能开始。工程保存失败不覆盖旧文件。
7. 17点齐全且单调不减后，点击“完成并恢复输入”，再“导出 LUT ZIP”。允许平台区与非零端点，不自动修正下降点。图中虚线仅是 `y=x` 参考，不代表读回的设备活动映射。

ZIP 包含 `curve.bin`（4096个uint16小端值，8192字节）、`curve.csv` 和 `curve.json`，保留人工点、设备身份、原输入、恢复结果及CRC32。插值使用整数四舍五入，不宣称4096点全部实测，也不宣称文件已部署。手工部署到相机后的效果需要另外验证。

### 平台与运行约束

- macOS：PyUSB/libusb只做枚举与描述符读取，控制走原生IOUSBLib helper，不抢占预览接口。首次使用需要 Xcode Command Line Tools（`clang`），helper编译到用户缓存目录，无需sudo。
- Windows：KS/VideoProcAmp控制，已在Windows 11 x64上通过自动化测试、原生ABI校验、只读枚举和Release/Debug打包程序的DAC文件IPC测试；该测试机未连接DAC相机，实际标定仍待验证。Linux：V4L2/UVC控制，用户须有对应设备权限，原生运行与实机验证待完成。Windows证据见 `.scratch/dac-calibration/windows-checkpoint.md`。
- 控制操作在后台串行执行，原生操作隔离在有超时的子进程；窗口版打包通过临时JSON文件通信，不依赖Windows窗口程序不存在的标准输入输出。
- 双路预览使用Qt Multimedia，各自只有一个最新帧槽；切换功能前关闭预览，不与光斑监测重复打开同一设备。预览的活动硬解状态未验证，不受RTSP解码环境变量控制。
- 强制终止进程、断电或系统故障不能保证恢复设备输入。工程会保留未知恢复状态，不伪报成功。

进度与验收边界见 `.scratch/dac-calibration/`，来源与分发注意事项见 `docs/third-party/dac-native.md`。

## 性能与解码状态

- 实时采集只执行一次；检测结果携带采集序号，预览与记录共享结果。
- 预览使用一个最新结果槽，约 30 Hz 刷新；不会因此减少检测或记录帧。视频文件分析也使用有界最新预览。
- JPEG 编码与图片写入由后台记录线程执行，队列容量为 8 帧。过载时停止接受新帧，排空已接受帧，并把会话标记为 `failed`，不静默丢弃统计。
- 停止记录异步排空队列，完成后显示结果。记录期间固定是否保存标记框；开始前设置。
- 未需要的标记图按需生成，不为每帧同时创建两个显示对象。

**默认自动选择，硬解优先，无需设置环境变量。** macOS RTSP 会尝试独立进程的 PyAV H.264 VideoToolbox 硬解，启动失败则回退 PyAV 软件解码，再失败则回退 OpenCV；其他平台保持 OpenCV。USB 采集不受此策略影响。活动解码证据未知时如实显示“未知”。调试时可设置 `NOISE_DETECT_RTSP_DECODER` 为 `auto`（默认）、`videotoolbox`、`software` 或 `opencv`，覆盖自动策略。硬解仅在禁用隐式软件回退且成功产出首帧后显示已启用，启动失败会显式回退软件解码，再失败则回退 OpenCV。运行中解码失败会停止记录并标记不完整，不静默跳帧或自动重连。

独立进程避免 PyAV/OpenCV 各自 FFmpeg 的 Objective-C 类冲突；URL 经 stdin 传递，不放入子进程命令行。实际 H.264 RTSP 已通过短测，但计入进程间像素传输后的 CPU 收益较小；自动策略是用户选择的硬件优先策略，不是实时性能竞速，不保证最低总 CPU。持续验收见 `.scratch/camera-toolkit/issues/06-hardware-backend.md`。分发注意事项见 `docs/third-party/README.md`。

应用启动时默认限制 OpenCV 为一个工作线程：本机 1080p USB 五分钟对比中，线程调整配合新版链路显著降低 CPU，吞吐接近原版。可设置 `NOISE_DETECT_OPENCV_THREADS` 为正整数覆盖。该结果不是所有设备/分辨率的保证，也不表示已实现满 30 FPS。

### 性能诊断

不接触相机的合成测试：

```bash
uv run python -m noise_detect.benchmark --synthetic --frames 300 --report /tmp/monitor.json
```

明确选择设备后进行真实输入测试：

```bash
uv run python -m noise_detect.benchmark --usb 0 --frames 9000 --mode monitor --report /tmp/usb-monitor.json
# 在本地安全设置 CAMERA_RTSP_URL；不要将含凭证的 URL 放在命令行参数中。
uv run python -m noise_detect.benchmark --rtsp-env CAMERA_RTSP_URL --frames 9000 --mode monitor --report /tmp/rtsp-monitor.json
```

`--mode preview` 只读取并转换颜色，`monitor` 加入检测，`record --output <目录>` 另加入带框 JPEG 与 CSV 写入。报告包含阶段耗时、处理吞吐、进程 CPU（100% 为一个核）与 RSS 采样。它是无界面诊断，不测量 Qt 显示开销，不证明活动硬解，也不能用合成结果替代真实设备收益。

## 功能

- 扫描并打开 UVC USB 相机、USB 视频采集卡，或拉取 RTSP 网络相机画面
- 实时显示带光斑方框的灰度画面
- 可配置亮度阈值、面积范围、模糊和形态学核大小
- 可选将每帧检测到的光斑中心坐标输出到 CSV，便于分析光斑运动规律
- 显示当前光斑数量、处理帧率和记录时长
- 逐帧写入 CSV，并保存带检测框的当前帧图片
- 开始记录时同步录制视频 `recording.mp4`，停止记录时自动截断并封装为可播放文件
- 停止后弹出交互式折线图，可调整每屏帧数、按分段直接跳转、缩放和平移
- 鼠标悬停到数据点时显示该帧序号、光斑数和经过时间；双击数据点自动显示对应图片
- 显示活跃率、非零帧中位数、非零帧 P95、尖峰率（默认阈值 ≥5）
- 记录相机源帧率，并显示累计光斑数、平均每秒光斑数和平均每分钟光斑数
- 每秒指标按 FPS 帧切分后统计各秒段光斑总数并取算术平均；每分钟按 FPS × 60 帧切分并取平均
- 最后不足一秒或一分钟的帧组直接使用该组实际光斑总数参与平均，不按完整时段折算
- 生成可重新加载的 `session.json` 会话参数
- 可通过主界面的“加载记录”选择 `session.json` 或 `spot_counts.csv`，恢复交互式折线图
- 可通过“选择视频并分析”直接导入 MP4、AVI、MOV、MKV 等视频文件，后台逐帧统计光斑并直接输出检测记录；支持停止分析并保留已完成帧
- 视频分析不按播放速度等待，记录时间使用 `frame_index / 视频源 FPS`，因此结果时间轴与原视频一致
- 不显示二值图像，不实时绘制曲线

## 运行

项目固定使用 Python 3.13（OpenCV 在 Windows 上与该版本兼容稳定）。首次运行或
切换过 Python 版本后，请重建虚拟环境：

```powershell
Remove-Item -Recurse -Force .venv
uv python install 3.13
uv sync
uv run python main.py
```

后续直接运行：

```powershell
uv run python main.py
```

开发测试：

```bash
uv run pytest
```

## USB 相机 PU 参数控制

- **Windows / Linux**：保持使用 OpenCV 的设备后端，不需要安装 `uvc-util`。
- **macOS**：视频仍由 OpenCV / AVFoundation 采集；亮度、对比度、饱和度、色调、锐度、Gamma、增益、背光补偿和白平衡色温通过外部 `uvc-util` 控制。只提供设备实际报告的控制项，界面使用设备范围和步长，写入后回读验证。
- **RTSP / 视频文件**：不调用 UVC 控制。

### macOS 内置 uvc-util

项目在 `tools/macos/uvc-util` 附带工具，直接运行 `uv run python main.py` 即可，无需额外安装或设置 PATH。工具按应用目录定位，与启动时的工作目录无关。两个 PyInstaller spec 在 macOS 打包时也会带上工具和许可证；Windows/Linux 不会携带或使用它。

**当前附带文件的兼容性：arm64，二进制声明最低 macOS 27.0。** 它复制自本机已编译文件，不适用于 Intel Mac 或更早的 macOS。发布到不同机器前，需要使用兼容目标系统和架构的构建替换此文件，并验证实际运行。保留可执行权限，第三方许可证位于 `tools/macos/uvc-util.LICENSE`。

查找顺序为：`NOISE_DETECT_UVC_UTIL` 显式指定 → 应用内 `tools/macos/uvc-util` → `PATH` 中的 `uvc-util`。如果之前设置的环境变量已失效，执行 `unset NOISE_DETECT_UVC_UTIL` 后重新启动应用；显式指定错误时不会偷偷改用其他文件。

### 手动编译或替换工具

`uvc-util` 不是 pip 依赖。缺失或控制失败会在 PU 面板中提示，不会因此关闭视频源。需要重新编译时，可以使用下面已核对 CLI 格式的上游版本；首次编译需安装 Xcode Command Line Tools（`xcode-select --install`）。编译产物的架构及最低系统版本取决于编译选项和工具链。

```bash
# 在项目目录之外下载、编译；无需 sudo。
mkdir -p "$HOME/.local/src" "$HOME/.local/bin"
git clone https://github.com/jtfrey/uvc-util.git "$HOME/.local/src/uvc-util"
git -C "$HOME/.local/src/uvc-util" checkout 8110da7025c95eea3096a7181af9a46c0cc7ac37
(
  cd "$HOME/.local/src/uvc-util/src"
  clang -o "$HOME/.local/bin/uvc-util" -framework IOKit -framework Foundation \
    uvc-util.m UVCController.m UVCType.m UVCValue.m
)
export NOISE_DETECT_UVC_UTIL="$HOME/.local/bin/uvc-util"
"$NOISE_DETECT_UVC_UTIL" --list-devices

# 回到本应用项目目录运行
uv run python main.py
```

也可以将编译产物复制到本项目的 `tools/macos/uvc-util` 替换内置版本，保留执行权限；使用内置版本时不依赖 Finder/IDE 是否继承终端环境。Windows/Linux 会忽略这些 UVC 环境变量。

### 设备匹配与限制

macOS 设备扫描会保留 `system_profiler` 返回的 `spcamera_unique-id`，并随当前视频源传入 UVC 控制层。对于已识别的 USB 摄像头十六进制标识，按 `LocationID（32 位）+ VID（16 位）+ PID（16 位）` 解析，与 `uvc-util --list-devices` 三项联合匹配。例如 `0x113000022070016` 对应 LocationID `0x01130000`、VID `0x2207`、PID `0x0016`；视频名称 `UV CAM-EC50C064` 与 USB 名称 `UVC` 不同也能匹配，同型号设备则通过位置区分。

后续命令使用 USB **LocationID**，不会把 OpenCV 的设备索引直接传给 `uvc-util`。标识存在但格式未知、设备已断开或匹配不唯一时拒绝自动控制，不退回名称猜测（例如 iPhone 连续互通相机的 UUID 不是 USB 标识）。只有系统未提供标识时，才尝试唯一同名匹配。此解析针对已识别的 USB 标识格式，不假定所有 macOS 摄像头都采用相同格式。

一般不再需要手动指定 LocationID；如果之前设置过，可以执行 `unset NOISE_DETECT_UVC_LOCATION_ID` 后重启应用。换 USB 插口后点击“刷新设备”重新扫描，再打开设备即可。确实需要手动指定控制对象时，请核对列表后设置：

```bash
# 示例值，必须替换为你正在采集的那台设备的 LocationID。
export NOISE_DETECT_UVC_LOCATION_ID=0x00100000
uv run python main.py
```

该变量是显式覆盖：请确保与界面所选视频源一致；切换视频源、USB 插口或重新连接后应重新核对。如果所选源提供了可识别的 USB 标识，应用还会校验手动目标是否与标识一致，不一致时提示取消旧的环境变量。未找到设备或匹配有歧义时拒绝调参，不会猜测目标。

macOS 参数使用设备的原始整数，不使用 0～1 归一化比例；不支持的参数会禁用，越界、非整数或不符合步长的设置会被拒绝。已有配置包含无效项时，本批次不写入，请调整或“清空应用”后重试。开启自动白平衡的设备可能拒绝或覆盖手动色温，本应用不会自动改变其自动模式。

硬件未实现对应 UVC 控制时无法调节，也不会用软件滤镜伪装成硬件参数。系统版本、设备驱动及预览期间的 USB 访问兼容性仍需实机验证。可先用 `uvc-util -L <LocationID> -S saturation` 查看能力，用 `-g saturation` 读取当前值；测试写入时记录原值，使用范围内的整数，并在测试后恢复。

## 输出

每次记录会创建独立目录：

```text
output/YYYYMMDD_HHMMSS_microseconds/
├── frames/
│   ├── frame_000001.jpg
│   ├── frame_000002.jpg
│   └── ...
├── spot_counts_fps_30.csv
├── recording.mp4
└── session.json
```

`recording.mp4` 是实时记录期间同步录制的视频，内容与保存的帧图片一致（随“显示标记框”开关决定是否带检测框），帧率使用相机源帧率。停止记录时视频被截断并完成封装；若 OpenCV 不支持 MP4 编码，会回退为 `recording.avi`（MJPG）。视频文件分析不会重复生成视频。

CSV 文件名包含相机源帧率四舍五入后的整数，例如相机报告
`30.00003 FPS` 时保存为 `spot_counts_fps_30.csv`。如果 USB/视频后端未提供
有效帧率，软件会在打开视频源时通过连续采样帧的到达间隔估算帧率；开始记录前
仍不可用时，会使用界面最近 30 帧处理间隔的中位数。软件加载 CSV 时严格从
文件名读取帧率，不使用写死的默认值。

默认 CSV 字段为：`frame_index,timestamp,elapsed_seconds,spot_count,image_path`。
在主界面的“检测参数 → 光斑坐标”开关打开后，会额外增加
`spot_coordinates` 字段。该字段是 JSON 数组，按检测顺序保存每帧光斑的像素中心坐标，
例如 `[[22.0,12.0],[73.5,53.5]]`；没有检测到光斑时为 `[]`。坐标原点在画面左上角，
`x` 向右、`y` 向下。开关状态会随参数保存，并记录在 `session.json` 中。

`image_path` 是相对于本次记录目录的图片路径，例如
`frames/frame_000001.jpg`。图片包含算法绘制的光斑方框和编号，可以用来逐帧核对统计结果。

`session.json` 会保存检测参数、文件位置以及统计指标。要恢复记录，点击软件主界面的
“加载记录”，选择本次目录中的 `session.json` 或 `spot_counts_fps_*.csv`，软件会从 CSV 文件名恢复帧率，重新计算指标并显示同样的交互式折线图。

## 视频源说明

除实时 USB/RTSP 采集外，主界面的“视频文件分析”会在输出目录创建同样的独立记录目录。视频文件记录的 `session.json` 会额外保存 `source.kind=video_file`、源文件名、报告总帧数和时间基准。视频必须能提供有效源帧率；若文件的 FPS 元数据缺失，请先使用 FFmpeg 等工具补齐或转码。

视频分析过程中可以点击“停止分析并保存”，程序会完成当前已读取帧的 CSV 与图片导出，并标记会话状态为 `cancelled`。解码失败时已完成的记录同样会保留，错误信息会显示在提示框中。


可在主界面的“来源”中选择 USB 视频设备或 RTSP 流：

- **USB 视频设备**：扫描系统中的 UVC 相机和 USB 视频采集卡。macOS 下会显示系统报告的设备名称，例如 `AFN_Cap video（设备 0）`，选择后即可打开；采集卡需要先接入有效的视频信号。
- **RTSP 流**：输入以 `rtsp://` 开头的地址后打开。地址仅在本次运行期间保留，不会写入应用配置、CSV 或 `session.json`；记录的设备名称只会保存不含认证信息的主机与端口。

RTSP 使用固定的低延时采集策略；该策略不在界面中展示或配置。网络流首次连接失败或播放中断时会停止采集；若正在记录，已采集帧和 CSV 会保留并自动打开结果窗口。

算法优先按单通道灰度帧处理；部分驱动即使连接灰度传感器也会返回三个重复通道，程序会取第一个通道作为灰度数据。
