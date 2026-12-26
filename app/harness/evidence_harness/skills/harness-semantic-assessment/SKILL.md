---
name: "harness-semantic-assessment"
description: "仅使用已登记任务模板，依照模型授权、时限和派发预算执行。"
---

# F7 受控语义评估

内部动作 `evaluate` 由 Harness 在当前核验范围内调用。仅使用已登记任务模板，依照模型授权、时限和派发预算执行。

prepare 处理 D3 首抽、D5 独立复核与局部修复。focus 按争议锚点裁切完整分句。

输入由受信宿主绑定，执行入口为 `scripts/actions.py`。外部请求只能通过已授权的模型或法源适配器执行。执行状态依附当前任务，跨轮复用须重新验证业务产物。
