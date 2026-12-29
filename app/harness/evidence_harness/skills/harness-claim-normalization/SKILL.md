---
name: "harness-claim-normalization"
description: "保留原文依据，规范金额、期间、日期、币种和极性。"
---

# F3 主张字段规范化

动作 `normalize` 归并主张和来源要求。fields 提取带原文锚点的字段，field 规范单个值，claim 保留批准主张的语义及身份。

identity、statement 与 role 统一身份、主张和陈述角色。roles 按批处理相同引句。

输入由受信宿主绑定，执行入口为 `scripts/actions.py`。外部请求只能通过已授权的模型或法源适配器执行。执行状态依附当前任务，跨轮复用须重新验证业务产物。
