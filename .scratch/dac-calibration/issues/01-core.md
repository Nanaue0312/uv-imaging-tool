# 01 标定、工程、导出与输入恢复核心

Type: task
Status: ready-for-agent
Resolution: resolved
Blocked by: none

## Answer

实现 noise_detect/dac/calibration.py 与 session.py：固定17点、严格整数/亮度/时间校验、下降冲突拒绝、允许平台区及非零端点、4096项整数半入插值、8192字节小端二进制和CSV/JSON ZIP。

工程版本校验、部分点保存、原子替换、严格设备身份匹配；保留原输入、确认时间、停止与恢复结果。未完成会话不伪报已恢复。

会话在写入前备份两台输入；参考点选择、目标调整均写后读回；记录使用捕获时刻的新帧，稳定期/过期/未来时间检查；写入或读回失败自动停止并尝试分别恢复两台输入。stop幂等，停止后拒绝继续操作。

验证：21项核心测试，完整回归156 passed。另对照参考项目由固件生成的golden fixture，13条曲线的53,248个输出全部一致，摘要及fixture SHA256见../golden-comparison.json；不属于硬件验收。先观察新增接口缺失的失败，再实现通过，随后补异常路径与边界。无实机操作。

## Limits

SetpointDevice为待接入的公开硬件边界，并不是三平台后端已经实现。调用须由单一所有者串行化；UI需将耗时控制操作安排到合适线程。FrameSample必须来自采集时间而非UI回调到达时间。
