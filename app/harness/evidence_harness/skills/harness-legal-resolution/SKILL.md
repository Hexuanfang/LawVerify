---
name: "harness-legal-resolution"
description: "按批准范围、版本、查询身份和时限核对权威法源。"
---

# F8 权威法源解析

内部动作 `resolve` 由 Harness 在当前核验范围内调用。按批准范围、版本、查询身份和时限核对权威法源。

lookup 读取受信快照，source 验证权威详情，date 校验法源日期。

输入由受信宿主绑定，执行入口为 `scripts/actions.py`。外部请求只能通过已授权的模型或法源适配器执行。执行状态依附当前任务，跨轮复用须重新验证业务产物。
