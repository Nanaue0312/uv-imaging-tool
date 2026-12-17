# DAC 原生控制适配说明

C++ 重构版本的 DAC 与 USB VideoProcAmp 硬件控制已全部内置为主程序原生模块，不再依赖 Python `pyusb`、`libusb`、`uvc-util` 或运行时 `clang` 临时编译：

- **Windows（`src/platform/win/win_ks_control.cpp`）**：
  - 直接通过 Win32 `SetupDi` 枚举与 Kernel Streaming (`KSPROPERTY_VIDEOPROCAMP_*` / UVC Extension Unit `DeviceIoControl`) 执行只读属性查询、饱和度设定值读写以及 `dac-mode-v1` XU 模式切换（GUID `{41769EA2-04DE-E347-8B2B-F4341AFF003B}`，selector `0x0D`）。
  - 缓存已解析的 XU / VideoProcAmp 节点句柄（`WinKsDacHandle`），每次读写仅执行单属性 IOCTL。
- **macOS（`src/platform/macos/mac_iokit_control.mm`）**：
  - 编译进主程序的 Objective-C++ `IOKit` / `IOUSBLib` 控制实现，通过 `IOUSBInterfaceInterface` 执行 UVC PU 与 XU 控制请求（selector `0x0D`，unit ID `6`），严格按 USB `locationID` + `VID/PID` 关联设备，不抢占预览流接口。

协议实现参考原内部仓库 `dac-curve-gui`（提交 `4d2e1d03df592b2df7ab2614e4c8f7bc89823176`）的 XU 与 VideoProcAmp 控制语义；详见 [docs/dac-calibration-mode-firmware.md](../dac-calibration-mode-firmware.md)。
