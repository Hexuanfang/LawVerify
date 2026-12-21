# 事实与证据核对核验要求

- 提交待核事实的原文和授权证据引用。已有已评审的来源要求时，提交对应的 `review_check_ids`。证据不足时由 Harness 决定补检和局部复判。
- 从 `evidence.claims[]` 和适用的 `review.checks[].sources[]` 读取主张、`verdict`、`search_status`、原文定位和缺口。分别呈现 `SUPPORT`、`OPPOSE` 与 `CONTEXT`，说明各自支持或反对的具体交易和限定。
- 把材料不足、有效检索无结果、反向证据和权限或索引错误作为各自的结论保留。同额、同名或相似背景只能按返回的证据关系呈现。
