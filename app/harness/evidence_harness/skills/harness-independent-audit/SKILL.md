---
name: "harness-independent-audit"
description: "从当前索引独立读取实际引用，供主张和全案核验复查。"
---

# F9 原件回查与独立审计

动作 `ledger` 独立回查原件并返回主张结果、待重核项与未覆盖区域。audit 读取当前引用，verify 验证单条引文，claims 汇总逐项结果。

checks 复核已批准的检查，quote 逐字回查引文。

release 校验 D5 放行清单及关系，targets 回查定向复核目标，recheck 依据实际结果和依赖生成待处理清单。

输入由受信宿主绑定，执行入口为 `scripts/actions.py`。外部请求只能通过已授权的模型或法源适配器执行。执行状态依附当前任务，跨轮复用须重新验证业务产物。
