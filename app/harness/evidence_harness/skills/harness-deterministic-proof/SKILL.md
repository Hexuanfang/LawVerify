---
name: "harness-deterministic-proof"
description: "检查原文锚点、反证、必要来源以及支持条件。"
---

# F6 确定性事实证明

动作 `prove` 仅对符合条件的唯一原件构造证明。payment 和 amount 核对付款与金额，scope 核验付款来源及完整性，verified_fact 验证已批准事实及反证。

输入由受信宿主绑定，执行入口为 `scripts/actions.py`。外部请求只能通过已授权的模型或法源适配器执行。执行状态依附当前任务，跨轮复用须重新验证业务产物。
