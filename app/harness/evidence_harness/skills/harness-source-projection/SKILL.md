---
name: "harness-source-projection"
description: "按原件版本、授权材料类别和专项页定位识别当事人陈述。"
---

# F1 原件投影与来源识别

动作 `project` 逐片段保留布局、限制、原文锚点、规范字段字符映射与 UTF-16 位置。source_role 检查来源角色。

field 与 line 复验唯一字段和整行位置。

输入由受信宿主绑定，执行入口为 `scripts/actions.py`。外部请求只能通过已授权的模型或法源适配器执行。执行状态依附当前任务，跨轮复用须重新验证业务产物。
