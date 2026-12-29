---
name: "harness-recalculate-deadline"
description: "根据授权材料复算诉讼上诉期限或已评审的商事仲裁程序期间，当用户给出期限陈述、送达凭证或仲裁规则要求核实时使用。"
---

# 期限复算

## Harness 运行时

该能力由 Harness 通过 `POST /v2/verify` 启动。客户端提交授权快照内的原文片段、案件轨道、程序阶段和原有证据字段。批量请求继续使用 `items`。需要结构化核验时使用当前快照中已评审的检查项 ID。Harness 从 [scripts/actions.py](scripts/actions.py) 加载本项的 Python 动作。业务结果、进度、模型和 MCP 外发许可沿用现有接口规则。

## 核验与输出

围绕有效送达、适用规则和计日条件读取起算与期满结果。回证或规则缺失时，保留可回查的缺口。核验该项或解读回包时，读取[核验要求](references/verification.md)。保留服务返回的原文锚点、覆盖范围和待核原因。

## 独立运行与验收

用本项目的 Python 3.13 环境执行 `python scripts/run.py --eval`，该命令在本地启动回环 Harness 并运行[本包用例](evals/cases.json)。评测会校验[合成请求样例](assets/request.json)。使用已授权的运行实例时，将自己的 UTF-8 JSON 请求文件作为脚本参数。命令依赖已配置的 Harness 服务和进程内令牌；可加 `--stream` 查看 SSE。
