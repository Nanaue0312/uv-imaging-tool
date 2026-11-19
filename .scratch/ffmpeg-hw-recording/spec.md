# FFmpeg 硬件编码录像与 1080p USB 实时监测优化规格

## 已确认产品与工程决策

1. **帧图保存契约**：录制与离线视频分析默认改为**仅存有光斑帧（`spot_count > 0`）**（`frame_image_policy="spots_only"`）；零光斑帧不生成散落 `.jpg`，`ResultsDialog` 双击 0 光斑帧时从短 GOP `recording.mp4` 按帧号按需抽帧显示（无录像时明确提示未单独存图）。保留 `frame_image_policy="all"` 兼容开关。
2. **FFmpeg 分发与打包形态**：PyInstaller 切换为 **`onedir` 目录分发**，随包附带经过门禁校验的**纯 LGPL `ffmpeg`**（置于 `tools/ffmpeg/`），三端均随包分发 `docs/third-party` 至 `licenses/`，禁止捆绑 `--enable-gpl` / `--enable-nonfree` 构建；支持环境变量 `NOISE_DETECT_FFMPEG_PATH` 与 `NOISE_DETECT_VIDEO_ENCODER` 覆盖及用户按 LGPLv3 自行替换。
3. **核心性能目标**：聚焦 **1080p / 高帧率 USB 实时监测 + 录像降 CPU / 提画质**——保留三端原生采集（Windows `CAP_DSHOW` + DirectShow 顺序与 UVC PU 绑定），采集读帧与光斑检测双线程解耦，UI 预览去除冗余 `QImage.copy()` 并采用快速缩放，录像侧直喂 `rgb24` 给异步独立 FFmpeg 硬件编码进程。

## 模块与参数契约

1. **基准工具 (`noise_detect/benchmark.py`)**：
   - 修复 `device_marker_checked` 透传、`cv2.setNumThreads(1)` 一致性、Windows `_rss_bytes()`（`GetProcessMemoryInfo`），新增 `--record-video`、`--all-frame-images`、`--async-recorder`、`--encoder`。
2. **仅存有光斑帧 + 按需抽帧 (`recording/session.py`, `background.py`, `ui/results_dialog.py`)**：
   - `BackgroundRecorder` 默认容量升至 `16`；保持“绝不静默丢帧，满队即停录并保留已完成数据”。
   - `RecordingSession` 按策略跳过 0 光斑 JPEG，免去 FFmpeg 路径下的 `RGB→BGR` 转换；`session.json` 记录 `frame_image_policy`、`saved_frame_images` 与 `encoding`。
   - `ResultsDialog` 修复 `image_path=""` 误判目录存在 bug，并支持通过 `cv2.CAP_FFMPEG` 按帧号抽取 `recording.mp4` 帧预览。
3. **纯 LGPL FFmpeg 硬件编码器 (`recording/video_encoder.py`) & 离线加固 (`camera/video_analysis_worker.py`)**：
   - **合规门禁**：默认拒绝 `--enable-gpl` / `--enable-nonfree` / `libx264` / `libx265`（仅本地显式 `NOISE_DETECT_ALLOW_SYSTEM_FFMPEG=1` 允许调试用系统构建）。
   - **1 帧实测探针**：按平台候选顺序（Windows: `h264_nvenc → h264_qsv → h264_amf → h264_mf → libopenh264/mpeg4 → opencv`；macOS: `h264_videotoolbox → ...`；Linux: `h264_vaapi → h264_nvenc → h264_v4l2m2m → ...`）用 640×480 `rgb24` 哑帧实测编码 1 帧至 `-f null -`，缓存结果并显式上报 `EncodeInfo`。
   - **编码参数契约**：
     - 显式锁定 Full Range（`-vf scale=in_range=full:out_range=full,format=<pix_fmt>` + `-color_range pc -colorspace bt709 -color_primaries bt709 -color_trc bt709`），保护 `white_threshold=220` 小光斑与 `frame_marker (16/64)` 精度。
     - 统一短 GOP 无 B 帧抗断电：`-bf 0 -g <round(fps)> -flush_packets 1 -movflags +frag_keyframe+empty_moov+default_base_moof`；`h264_mf` 强制加 `-scenario live_streaming` 与显式高质量码率；正常停止且文件 ≤ 256 MiB 时执行限时 `-c:v copy -movflags +faststart` 重封装。
   - **离线分析加固**：显式优先 `cv2.CAP_FFMPEG`；负值/异常 `CAP_PROP_FRAME_COUNT` 明确报错，防止损坏 MKV/容器静默判 `completed`。
4. **USB 实时流水线降 CPU (`camera/capture_worker.py`, `resolutions.py`, `ui/main_window.py`)**：
   - `CaptureWorker` 拆出内部检测线程：非录制态单槽覆盖最新帧（零积压），录制/抓帧态有界 FIFO（队满明确停录，不丢帧）；严格保障 `FakeCapture` 缓冲区所有权与退出排空顺序。
   - `resolutions.py` 新增 `CameraFormatInfo` 与 `supported_camera_formats()` 保留 `pixelFormat` 与 `maxFrameRate`。
   - `MainWindow` 去除 `_pixmap_from_rgb_frame` 冗余 `.copy()`，实时预览改用 `FastTransformation`，修复离线进度双帧求值，状态栏增加 `encode_status_label`。
5. **`onedir` 打包与合规 (`tools/fetch_lgpl_ffmpeg.py`, `*.spec`, `docs/third-party/README.md`, `README.md`)**：
   - 两份 `.spec` 切为 `onedir`（`exclude_binaries=True` + `COLLECT` + `upx=False`），三端均随包分发 `docs/third-party → licenses` 与 `tools/ffmpeg/<platform>/`。
   - `fetch_lgpl_ffmpeg.py` 拉取纯 LGPL 构建并校验 `-buildconf`/`-encoders`。

## 阶段验收记录

- [x] Step 0: 创建规格文件
- [x] Phase 1: 基准工具修复与改造前 1080p 基线测量（`baseline-before.json`: 54.47 FPS, CPU 98.35%, append_total 8.73ms/帧, 6,522,927 B）
- [x] Phase 2: 仅存有光斑帧契约 + `ResultsDialog` 按需抽帧
- [x] Phase 3: 纯 LGPL FFmpeg 硬件编码器 + 异步管道 + 离线加固（`h264_nvenc` / `h264_mf` 37 帧 @ 29.97 FPS 端到端通过，3/3 光斑 + 37/37 帧标记 100% 恢复，fMP4 `SIGKILL` 可恢复 GOP）
- [x] Phase 4: USB 采集/检测解耦与 UI 预览降 CPU
- [x] Phase 5: `onedir` 打包 + 拉取校验纯 LGPL FFmpeg `n8.1.3` + 改造后对比验收（`baseline-after.json`: 80.29 FPS, CPU 91.30%, append_total 0.095ms/帧, 30,474 B；全量 pytest 385 passed, 7 skipped；`dist/NoiseDetectTool/` 构建成功）
