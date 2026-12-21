---
name: "harness-verify-document-consistency"
description: "对照同案卷多份材料，当用户要求核对原审判项与上诉请求、一审请求与答辩或反诉、仲裁协议与请求范围时使用。"
---

# 跨材料一致性

## Harness 运行时

该能力由 Harness 通过 `POST /v2/verify` 启动。客户端提交授权快照内的原文片段、案件轨道、程序阶段和原有证据字段。批量请求继续使用 `items`。需要结构化核验时使用当前快照中已评审的检查项 ID。Harness 从 [scripts/actions.py](scripts/actions.py) 加载本项的 Python 动作。业务结果、进度、模型和 MCP 外发许可沿用现有接口规则。

## 核验与输出

对照已评审检查项的双方原文、案卷和材料版本。错版、跨案、缺少一侧或无法唯一定位时，按回包保留待核项。核验该项或解读回包时，读取[核验要求](references/verification.md)。保留服务返回的原文锚点、覆盖范围和待核原因。

## 独立运行与验收

用本项目的 Python 3.13 环境执行 `python scripts/run.py --eval`，该命令在本地启动回环 Harness 并运行[本包用例](evals/cases.json)。评测会校验[合成请求样例](assets/request.json)。使用已授权的运行实例时，将自己的 UTF-8 JSON 请求文件作为脚本参数。命令依赖已配置的 Harness 服务和进程内令牌；可加 `--stream` 查看 SSE。
