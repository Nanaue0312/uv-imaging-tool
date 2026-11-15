# 04 三平台验收与分发

Type: task
Status: ready-for-human
Blocked by: 02, 03

分开记录各平台实现、自动化测试、打包与真实设备验收。不把模拟/离线测试算作驱动和固件实测。

实机操作前确认目标和参考身份、恒等映射、固定曝光增益与稳定场景；现有录制许可不等于DAC写入许可。禁止自动选用iPhone或其他无关设备。

验收包含17点完成/取消、两台原输入恢复、断线与恢复失败、工程续标、导出长度/CRC/插值，设备端人工部署后复验单独记录。Windows/Linux尚需对应DAC硬件环境。

## Windows checkpoint

用户提供Windows SSH测试机，所有主要环境和产物放在D:\\noise-toolkit-test\\469eaff-20261115-a7c2。Windows 11 AMD64 / Python3.13.17：163 passed，7项macOS/POSIX专用测试明确跳过；原生KS结构校验通过。Release/Debug均构建并通过exe只读DAC子进程枚举测试。

只发现Integrated Webcam，没有DAC相机；未开启摄像头、未写入DAC。交互桌面、真实双机标定及Linux验收仍未完成。详情见../windows-checkpoint.md。
