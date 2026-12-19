---
name: "harness-recalculate-amount"
description: "复算民商事文书中的买卖货款余额、借款本金、借款利息以及文书明列的亏损分担比例和金额差额。"
---

# 金额复算

## Harness 运行时

该能力由 Harness 通过 `POST /v2/verify` 启动。客户端提交授权快照内的原文片段、案件轨道、程序阶段和原有证据字段。批量请求继续使用 `items`。需要结构化核验时使用当前快照中已评审的检查项 ID。Harness 从 [scripts/actions.py](scripts/actions.py) 加载本项的 Python 动作。业务结果、进度、模型和 MCP 外发许可沿用现有接口规则。

## 核验与输出

逐项读回复算依据、文书金额及差额。未确认利率、未分配款项和流水覆盖不足按实际结果报告。核验该项或解读回包时，读取[核验要求](references/verification.md)。保留服务返回的原文锚点、覆盖范围和待核原因。

文书列明亏损总额、分担比例及分担金额时按十进制定点算术复算，金额四舍五入到分；诉请与复算分担额的差额一并核对。算术一致时，材料所载真实损失、约定与诉请仍由普通事实及专项核验判断，复算本身不产生支持性证据。

## 独立运行与验收

用本项目的 Python 3.13 环境执行 `python scripts/run.py --eval`，该命令在本地启动回环 Harness 并运行[本包用例](evals/cases.json)。评测会校验[合成请求样例](assets/request.json)。使用已授权的运行实例时，将自己的 UTF-8 JSON 请求文件作为脚本参数。命令依赖已配置的 Harness 服务和进程内令牌；可加 `--stream` 查看 SSE。
