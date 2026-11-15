# 02 三平台设备控制与严格身份匹配

Type: task
Status: ready-for-agent
Resolution: resolved
Blocked by: 01

移植/适配参考项目必要控制代码，交付不得依赖参考仓库路径。只暴露设定值读取/写入，不提供旧曲线写入或LUT上传。

平台：macOS原生IOUSBLib helper（USB枚举可复用pyusb/libusb）、Windows KS/VideoProcAmp、Linux V4L2。核对依赖、打包资源和来源说明。

必须解决：持久身份与端口索引不同、同型号双设备不能按名称猜测、画面控制关联有歧义时禁止开始、身份不明时不能续标。能力探测只读，不写入默认值。不支持/失联设备给出明确状态，单次控制操作有界。

通过公开设备边界模拟断线、读回不一致、恢复失败和权限错误。真实DAC写入仍需确认两台设备及安全前提。

## Answer

已实现 devices.py/worker.py 和 native/ 三平台后端。只读发现、严格视频ID关联、按序列号或仅本连接标识区分持久身份；请求前检查连接指纹，禁止按名称或单独VID/PID猜测目标。设备操作有进程超时，原生写入API只允许设定值；冻结窗口程序使用私有临时文件IPC。

公开边界测试覆盖重复/缺失序列号、关联歧义、替换设备拒写、超时、关闭后拒绝操作和窗口程序IPC。macOS helper已编译，冻结worker入口已验证（无设备访问的未知操作）。Windows/Linux真实运行和设备验收属于04，尚未通过。
