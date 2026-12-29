# 法条引证与适用性核验要求

- 提交含完整法名、条款、引文的授权原文。有已确认事实日期时可按现有契约传入 `event_date`。涉及已评审要件或版本冲突时沿用已配置的检查项。
- 查看 `legal_references.items[]` 中 `kind=statute` 的身份、引文、版本、效力日期、`temporal_status`，以及可用的 `citation_policy` 和 `review.issues[].applicability`。
- 分别报告来源已定位、原文已核和给定时点的适用性。旧法由事实时点和过渡依据决定。事实日期、窗口或已评审前提缺失时保留待核，供应商错误保持来源故障。
