# 噪声监测记录队列满：诊断与当前边界

Status: confirmed

## 用户要求

- 最终优先级为保持采集帧率并保存全部帧，不接受通过同步阻塞、主动丢帧或降低帧率绕过溢出。
- 用户希望长期连续记录。不能以取消显式队列、改用无界 Qt 信号积压来承诺这一点，也不能在未验证硬件吞吐的情况下承诺任意时长。
- 本轮只增加可定位瓶颈的诊断，不修改现有 8 帧容量、编码质量、图片/CSV/录像输出或超载保护。根本性能问题尚未确认修复。

## 已有记录证据（不记录设备身份、路径或图像内容）

最近失败记录：960×540，记录 10307 帧，约 343.62 秒，队列峰值 8；输出含录像，清单明确标记 failed。上一次记录 52137 帧、约 1737.91 秒，正常完成，但队列峰值同样到过 8。

失败记录的光斑数量中位数和 P99 都为 0，最多 10；最后 16 帧全部为 0。最后一段接收间隔仍在数十毫秒量级。现有清单没有分阶段写入耗时，不能据此判定是 JPEG 写入、录像、CSV、线程调度、磁盘或系统缓存导致停顿。

## 短时回放

`uv run python .scratch/recording-queue/replay.py --seconds 4 --fps 30`

读取最近已保存记录的最多三张图片，经真实 BackgroundRecorder / RecordingSession 路径，在原输出卷创建独立临时目录并清理。未打开相机、修改原记录或保存额外图片到仓库。

增加诊断前，120/120 帧保存成功，队列峰值 1。平均 JPEG 调用 1.55 ms、录像调用 1.18 ms、完整 append 8.67 ms；完整 append 最大约 26.16 ms。这是包含 OS 缓存的短时墙钟测量，不能证明磁盘持续物理吞吐，也没有复现五分钟后的真实停顿。

## 新增诊断

- `session.json.performance.stages`：annotation、prepare、jpeg_write、video_open、video_write、csv_write、append_total、video_finalize 的调用次数、平均/最大/总耗时。
- `source.overflow`：队列满采样时的排队数、容量、已保存帧数、拒收帧序号、相对采集时间，以及写入线程的活动阶段和已耗时。
- 耗时是墙钟时间，包括 OS 调度和写入缓存；不等于物理刷盘耗时。
- 只保留每个固定阶段的聚合计数与活动状态，不累积逐帧诊断样本，不写入源 URL、图像内容或设备身份。
- 正常结束与写入失败都尽量保存诊断。若进程被强制结束或磁盘无法写清单，不保证诊断落盘。

## 确定性回归与后续

`tests/test_recording_performance.py` 在真实 JPEG 调用期间模拟九帧继续到达，稳定复现队列满；确认溢出快照标识 jpeg_write，并排空保存此前接受的九帧。此测试验证诊断覆盖该故障模式，不冒充真实磁盘卡顿的根因验证。

用户使用新代码重试原分辨率、帧率与保存位置。再次发生时检查 performance 和 source.overflow，再按实测瓶颈优化。持续吞吐不足不能靠任何有限缓存保证无限时长；现有历史记录列表及录像容器也仍有长会话资源成本，尚未完成内存有界的长期记录改造。

## 2026-11-16 实测瓶颈定位与优化

查看 `output/20261116_133100_075671`、`133639_404232`、`143811_670355`、`144649_758715` 四个 960×540 真实记录的 `session.json.performance.stages` 发现：`prepare` 阶段平均耗时 **5.73–11.67 ms/帧**（最大 55.72 ms），占写入线程总耗时 `append_total`（8.80–16.70 ms）的 **65%–70%**，远高于 `jpeg_write`（1.86–3.27 ms）和 `video_write`（1.04–1.51 ms）。

根因在于：
1. `noise_detect/detection/frame_marker.py` 的 `decode_frame_marker()` 在裁剪左下角标记区域前对整帧执行 `_as_gray()` 浮点均值转换并用双重循环读取各单元格；
2. `SpotDetector.detect()` 已经解码过帧标记但未向记录阶段传递，导致 `RecordingSession.append()` 在 `prepare` 阶段对 RGB 帧再次重复整帧解码；
3. `DetectionResult.annotated_frame` 在无光斑帧（`not self.bounding_boxes`）仍对只读 `plain_frame` 执行整帧 `.copy()`。

已修复为：仅裁剪左下角标记区域做灰度与矢量化均值解码（540p/1080p 耗时由 ~5.3 ms / ~24.5 ms 降至 <0.1 ms），在 `DetectionResult` 中传递已检测的 `device_marker` 与 `device_marker_checked` 避免后台重复解码，并在无光斑时直接复用只读 `plain_frame`。
