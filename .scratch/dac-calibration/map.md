# DAC 人工标定实施进度

## Decisions-so-far

需求与测试边界均已由用户确认，见 [spec.md](spec.md)。

1. [数据与会话核心](issues/01-core.md)：已实现，21项新增测试通过。
2. [三平台控制与身份匹配](issues/02-device-adapters.md)：待实现。
3. [第三Tab与双路预览](issues/03-ui-integration.md)：待实现，依赖02。
4. [实机验收与分发](issues/04-acceptance.md)：待进行，不以模拟测试替代。

## Notes

当前新增模块尚未接入UI，主程序尚无DAC标定入口。没有执行任何真实设备设定值写入。全套测试156通过。

## Fog

- 参考项目macOS控制ID主要为USB拓扑位置，不能直接当作可靠跨会话设备序列号。必须区分控制端点、视频源关联和持久设备身份；身份有歧义时禁止续标。
- 原项目protocol.md对macOS访问和旧曲线接口的部分描述过时，以当前源码和人工标定需求为准。
- 三平台均需实现，但当前只能做macOS本地执行；Windows/Linux真实驱动验收仍需对应环境。
- 知识图谱不可用（ENOENT），以上为有界直接源码核对，不是全仓穷尽结论。
