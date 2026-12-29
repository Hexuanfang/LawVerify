---
name: "harness-document-coverage"
description: "将原文结构、待核段和快照绑定为逐段覆盖清单。"
---

# F2 文书范围与覆盖清单

动作 `structure` 按材料版本建立文书范围、附件和待核清单。coverage 跟踪逐段执行及不可读区域。

sections 提取裁判文书段落，substance 识别待核实质文字。

输入由受信宿主绑定，执行入口为 `scripts/actions.py`。外部请求只能通过已授权的模型或法源适配器执行。执行状态依附当前任务，跨轮复用须重新验证业务产物。
