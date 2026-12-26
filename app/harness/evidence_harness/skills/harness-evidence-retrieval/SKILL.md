---
name: "harness-evidence-retrieval"
description: "按当前授权与索引版本补检，逐项验证命中来源。"
---

# F5 证据补检

动作 `retrieve` 按授权检索候选，transactions 对齐交易身份。supplement 在当前任务范围内补检并复核版本。

candidates 按来源要求筛选证据，support 提取已核支持与必要反证。

输入由受信宿主绑定，执行入口为 `scripts/actions.py`。外部请求只能通过已授权的模型或法源适配器执行。执行状态依附当前任务，跨轮复用须重新验证业务产物。
