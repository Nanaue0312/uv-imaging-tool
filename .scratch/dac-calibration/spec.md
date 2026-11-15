# 双相机 DAC 人工标定集成规格

Status: confirmed

Implementation: data/session core, three-platform native adapters, third Tab and dual-preview workflow implemented. Hardware acceptance and platform-specific distribution checks remain open.

Test seams confirmed by user: calibration/interpolation/export; project persistence; device writes/restoration; Tab/dual-preview lifecycle. Real-device validation remains separate.

## 已确认范围

- 新增第三个独立Tab，与光斑监测、缺陷标记互斥运行。
- 仅双USB：顶部目标设备连接栏保持稳定，参考设备选择位于标定页。两路画面与控制必须匹配同一设备身份，不能按易变索引猜测绑定。
- 整合人工17点标定和4096项LUT导出；不迁入旧固件在线曲线编辑，不自动搜索、不上传、不重启相机。
- Windows/Linux/macOS同时提供实现；实机验收分别记录，模拟测试不替代实机验证。
- 标定前人工确认目标已使用恒等映射、两台曝光增益固定且场景稳定；不能从曲线读回失败推断固件型号或映射状态。
- 标定只写PU设定值，写后读回确认；结束/取消/关闭或故障时尽力恢复两台原输入并读回确认。恢复失败清楚告警，不宣称恢复成功；异常退出不保证恢复。
- 活动标定期间禁止主动切换Tab或设备，必须完成或取消。断线停止并保留数据，不自动重连续标。
- 17个参考输入：0,256,...,3840,4095。参考输入固定x，人工调整目标输入y；范围0..4095。
- 测量为整幅平均灰度，默认稳定500ms可调整。只接收稳定期之后的新帧；任一帧超过2秒或输入读回不一致不得记录。两路最新帧不是硬件同步或多轮统计。
- 允许覆盖点。全部17点齐全且输出单调不减才生成LUT；允许平台区，端点不强制0/4095，不静默修正下降点。
- 分段线性插值与整数四舍五入，与参考项目一致。导出ZIP含curve.bin（4096×uint16小端、8192字节）、curve.csv、curve.json。标记人工点、保留设备/测量/恢复证据及CRC，不宣称已部署或所有输入已验证。
- 可保存、恢复未完成标定工程。恢复续标必须严格匹配原设备身份并重新确认条件；身份不匹配/歧义只允许查看和在数据有效时导出，不允许续标。条件变化新建工程。

## 已最终确认的补充约束

- 活动标定锁定通用USB参数写入、视频源切换和参考设备切换，避免其他入口干扰标定；关闭程序仍允许经确认取消与恢复。
- 工程使用版本化数据和原子写入，记录点保留原测量时间；恢复时不将旧测量包装为实时验证。
- 复用参考项目必要的协议、设备适配和插值逻辑，但交付不能依赖参考仓库绝对路径或其虚拟环境；采集必须协调现有相机生命周期，不重复打开同一设备。
- 三平台分别提供能力/故障提示；只有通过真实设备验收的平台才标为已验证。当前环境仅能执行macOS本地测试。
- 实机DAC写入测试须先确认两台设备身份及标定前提，不能自动使用其他摄像头或沿用之前仅授权读取/录制的权限。

## 参考与已知限制

参考项目：/Users/nanaue/Project/dac-curve-gui。
README与manual_dialog.py说明最新人工标定流程；protocol.md部分内容仍描述旧XU曲线流程及旧macOS访问方式，移植时必须核对当前实现，不照搬过时说明。
知识图谱工具当前启动失败，源码核对需采用直接读取，不能声称已完成图谱覆盖验证。
