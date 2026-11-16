# DAC 曲线标定实施进度

## Decisions-so-far

需求与四个测试边界均已由用户确认，见 [spec.md](spec.md)。

1. [数据与会话核心](issues/01-core.md)：已实现。固件golden比较53,248个输出一致。
2. [三平台控制与身份匹配](issues/02-device-adapters.md)：已实现，实机验收另列04。
3. [第三Tab与双路预览](issues/03-ui-integration.md)：已实现，包含模拟完整17点流程、断线和恢复测试。
4. [实机验收与分发](issues/04-acceptance.md)：未完成，不以模拟测试替代。

## Notes

当前UI已有DAC人工标定入口。native代码随项目交付，不依赖参考仓库路径；后台串行控制，原生操作隔离为超时子进程，Windows窗口版使用文件IPC。

路由端点与持久身份分离。严格按视频系统ID绑定控制端点，不使用产品名兜底。无唯一序列号的设备只能保有本连接身份，重新检测/关闭后旧工程不能续标；两路重复身份或同一物理端点拒绝开始。

macOS helper编译及Debug打包/worker入口离线验证已完成。Windows已在用户提供的x64机器上完成163通过/7平台跳过、原生KS ABI校验、只读设备枚举、Release/Debug打包与两种exe的DAC文件IPC验证，见[windows-checkpoint.md](windows-checkpoint.md)。该机器只有Integrated Webcam，没有DAC相机；Linux仍未实测。整个开发过程没有执行真实DAC输入写入。

测试与构建证据见 [implementation-checkpoint.md](implementation-checkpoint.md)。

## Remaining gates

- 指定两台真实目标/参考设备并确认恒等映射、固定曝光增益、稳定场景，然后授权实际DAC写入验收。
- 三平台分别验证权限、驱动、采集/控制身份对应、恢复输入及设备端部署效果。
- 无序列号/重复序列号的实际设备可能无法安全续标，需要固件身份支持，不弱化身份校验绕过。
- macOS当前需要CLT编译helper；来源许可、Qt Multimedia/FFmpeg与libusb分发合规待审，见docs/third-party/dac-native.md。
- 知识图谱不可用（ENOENT），使用直接源码核对，未声称图谱验证完备。
