---
name: "harness-event-identification"
description: "以已核事实、事项、原件和声明识别事件并标出冲突。"
---

# F4 事件识别与冲突

内部动作 `events` 由 Harness 在当前核验范围内调用。以已核事实、事项、原件和声明识别事件并标出冲突。

动作 affected 根据新增原件和交易身份识别受影响主张。

transactions 核对交易编号，prerequisites 返回事件未确认的检查项。

输入由受信宿主绑定，执行入口为 `scripts/actions.py`。外部请求只能通过已授权的模型或法源适配器执行。执行状态依附当前任务，跨轮复用须重新验证业务产物。
