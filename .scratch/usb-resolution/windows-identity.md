# Windows 分辨率列表设备标识匹配修复

## 复现与根因

当前 Windows 机器只读枚举得到 DirectShow、Qt 各一台相机，但 supported_resolutions 抛出“无法通过设备标识唯一匹配分辨率列表”。连续两次重新枚举仍失败，排除本次问题由缓存刷新造成。

比较标识结构（不记录完整设备路径、名称或序列号）确认：设备实例路径及流后缀完全一致，只有接口类别 GUID 不同。DirectShow 使用 KSCATEGORY_CAPTURE，Qt 使用 KSCATEGORY_VIDEO_CAMERA。之前只归一化大小写和 @device:pnp: 前缀，遗漏了该类别差异。

## 修改及边界

- 仅在 Windows 上归一化这两个已确认的类别，不随意删除所有 GUID。
- 保留完整实例路径、USB 接口号和流后缀；不同物理设备或流不能因此互相匹配。
- 归一化后多个候选仍拒绝，不回退到设备名称或枚举顺序。
- 添加纯匹配和真实 UI 刷新调用路径回归测试，修复前能复现失败，修复后通过。

## 本机验证

原始只读枚举复现命令在修复后成功返回：960×540、1280×720、1920×1080。Qt 的 6 个格式去重为 3 个尺寸。未打开视频流、未修改相机设置；本次验证仅证明本机设备匹配与能力列表查询已恢复，不代表所有分辨率均完成实拍协商验收。

## 类别定义来源

- [Microsoft: KSCATEGORY_CAPTURE](https://learn.microsoft.com/en-us/windows-hardware/drivers/install/kscategory-capture)：{65E8773D-8F56-11D0-A3B9-00A0C9223196}
- [Microsoft: KSCATEGORY_VIDEO_CAMERA](https://learn.microsoft.com/en-us/windows-hardware/drivers/install/kscategory-video-camera)：{E5323777-F976-4F5B-9B55-B94699C46E44}
