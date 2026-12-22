# S1-B MCP 业务结果判定与失败退款隔离验收报告

验收日期为 2026-12-22，北京时间。适用 [积分计费技术规格与分阶段实施计划 V1.1](积分计费技术规格与分阶段实施计划.md) 的 V1 紧急账务安全范围及扩展 A38 门禁。

**结论：元典余额不足业务失败已真实复现；网关判定和自动退款修复已完成隔离验收。正式发布及恢复收费待授权。**

## 1. 事件与根因证据

上次 S1-B 正式切换中，生产候选在 14:07 左右调用元典 `yuandian_get_legal_article_detail`，LawVerify 请求 UUID 为 `3a851abf-dfe5-4749-ada6-81dd59ce6c06`。其 HTTP 状态为 200，但业务成功判定未通过，网关请求登记为 `succeeded`，产生 5 分消费且未退款。候选随后按上线门禁回滚。见 [S1-B 正式上线验收与回滚报告](S1-B正式上线验收与回滚报告.md) 和 [.work 原烟测证据](../../.work/billing-s1b-cutover-20261222/evidence/smoke-result.json)。

14:17:38，经用户批准，在独立诊断进程中使用元典同一供应商账户配置、法条分支以及原请求参数，直接调用元典。协议初始化和通知成功后，只发起一次真实收费工具请求，未通过 LawVerify 网关的用户积分入口。供应商请求工具及参数如下。

```json
{
  "name": "yuandian_get_legal_article_detail",
  "arguments": {
    "regulation_name": "中华人民共和国民法典",
    "article_number": "第五百七十七条"
  }
}
```

| 阶段 | HTTP | 耗时 | 证据 |
| --- | ---: | ---: | --- |
| initialize | 200 | 26 ms | 协议版本、能力和服务信息正常返回 |
| notifications/initialized | 202 | 26 ms | 接受通知 |
| tools/call | 200 | 59 ms | `result.isError=true`，内部业务结果 `success=false` |

供应商结构化内容及 `content[0].text` 的 JSON 都返回以下相同字段（摘录）。

```json
{
  "success": false,
  "message": "您当前账户可用余额不足，请及时充值后重试。",
  "requestId": null
}
```

供应商未返回具体数字错误码，JSON-RPC 顶层也没有 `error`。证据确认本次独立复现的具体原因为元典供应商账户可用余额不足。原正式烟测未保存完整供应商错误文本，因此无法追溯该历史单笔的原始错误码。2026-12-20 同工具的实际记录亦标记配额耗尽，与本次复现吻合。供应商账户实际余额和本次尝试是否收费需查采购账户账单。

直接诊断前后生产 API 容器与镜像指纹一致，诊断记录的 `tool_attempts` 为 1。脱敏证据见 [真实诊断结果](../../.work/mcp-business-outcome-s1b-20261222/diagnostic-result.json)。

代码层的直接根因为原 `routes/ai.ts` 在上游 HTTP 成功、正文读取完成后，无业务结果判断即调用 `commitSuccess()`。`billedAiRequest` 在请求成功提交后不再进入失败退款流程，导致无有效法源结果的工具尝试仍净扣 5 分。追加真实回包结构的隔离用例后，在旧代码上运行得到 `succeeded`，预期为 `refunded`，复现失败见 [修复前日志](../../cloud-server/.work/mcp-business-20261222/red.log)。

## 2. 实现范围与计费契约

| 文件 | 本次实施 |
| --- | --- |
| [routes/ai.ts](../../cloud-server/src/routes/ai.ts) | MCP 请求 ID 校验，将响应解析及业务结果判定置于 `commitSuccess()` 之前；合法业务错误经失败事务处理后转发供应商正文 |
| [integrations/mcp-result.ts](../../cloud-server/src/integrations/mcp-result.ts) | 三家供应商统一解析、JSON/SSE 回包完整性验证、包装层错误识别、检索/详情/版本历史结构验证和响应大小限制 |
| [scripts/test-ai-gateway.ts](../../cloud-server/src/scripts/test-ai-gateway.ts) | 添加全供应商回包计费矩阵、实际字段结构、错误边界、并发重复、退款故障及恢复回归 |

继续使用 `billedAiRequest`、`failAiRequest` 及 `reconcileAiRequests` 等已验收的 S1-B 事务和恢复逻辑。收费工具仍于准入阶段严格核验余额并扣 5 分，业务有效后提交成功；协议动作免费。

| 上游结果 | 网关回包及状态 | 用户扣除 | 用户返还 | 净扣 |
| --- | --- | ---: | ---: | ---: |
| 初始化、通知、目录正常或失败 | 正常协议回包；失败结果登记失败 | 0 | 0 | 0 |
| 合法工具成功，有效数据或明确空列表 | HTTP 200 原始正文，`succeeded` | 5 | 0 | 5 |
| JSON-RPC `error`、`isError=true`、`success=false`、业务错误码/状态、配额不足 | 合法业务错误保留 HTTP 200 和原始正文，`refunded` | 5 | 5 | 0 |
| HTTP 非 2xx、无效 JSON、SSE 截断、错 ID/版本、空或无法消费的业务结构、超大小 | HTTP 502 对应网关错误，`refunded` | 5 | 5 | 0 |
| 退款提交暂时失败 | 失败回包；`refund_pending`，恢复任务完成后 `refunded` | 5 | 恢复后 5 | 恢复后 0 |
| 相同 LawVerify UUID 重放 | HTTP 409，上游调用总数仍为 1 | 追加 0 | 追加 0 | 追加 0 |
| 缺少 MCP RPC ID、非法认证、工具禁止或余额不足等准入失败 | 在上游调用前拒绝 | 0 | 0 | 0 |

退款按服务器端原消费关联、同源唯一性及原账户执行。退款失败时仍需依赖原 S1-B 恢复任务，恢复完成前账户可用余额可能暂时减少 5 分。有效的业务失败正文保留现有应用对错误的识别方式；无效结果使用 `MCP_INVALID_RESPONSE`、`MCP_INVALID_TOOL_CONTENT` 或 `MCP_RESPONSE_TOO_LARGE`。JSON 与 SSE 均校验对应 JSON-RPC ID；SSE 必须存在完整事件。兼容已有客户端 2,000,000 字节读取上限。错误日志仅记录供应商、请求编号及判定分类，业务明细不写入新增日志。

检索结构依据 [元典与北大法宝 MCP 返回字段](../development/元典与北大法宝MCP返回字段.md) 及现有客户端适配器。明确的有效空数组仍按有效逻辑调用计费。法条或案例行中出现“余额不足”等文本或业务无关的代码字段不会触发退款。威科已纳入通用 RPC/业务错误规则及案例列表结构的隔离测试，真实供应商完整输出结构仍需独立实测确认。

## 3. 隔离验收结果

使用本机 Node.js 22.14.0 和 PostgreSQL 16.16，独立 PostgreSQL 实例仅监听 `127.0.0.1`，业务用例使用独立测试 schema、合成账户和模拟上游。源码隔离目录为 `cloud-server/.work/mcp-business-20261222/`。运行后数据库已正常停止。未在本轮隔离用例中连接正式数据库或真实供应商。

三供应商、两种媒体格式、17 种业务情形组成 102 组矩阵，每组分别断言 HTTP 状态、合法回包原文、请求状态、消费与退款流水、余额以及相同 UUID 重发。每个失败情形净扣 0，每个有效有结果或无命中情形净扣 5，重发均拒绝且上游只调用一次。按逐笔通过的断言汇总，12 组有效结果毛扣及净扣 60 分，90 组失败毛扣 450 分并返还 450 分，合计毛扣 510 分、退款 450 分、净扣 60 分，全部为隔离模拟数据。

| 验收项 | 结果 |
| --- | --- |
| A37 三家正常协议方法 9 项及免费失败 | 通过，无消费及退款流水；账户 0 分目录仍可用 |
| A38-1 三家 JSON/SSE 102 组计费和重放 | 通过，成功净扣 5 分，失败净扣 0 分 |
| A38-2 已知法条检索、案例检索、法条/案例详情、版本和历史及字符串 ID | 通过，9 组合法结构仅消费一次 |
| A38-3 截断、多行、重复事件、无效 JSON、空正文、超大小与缺少 RPC ID | 通过，完整合法事件成功；无效回包退款；缺 ID 拒绝上游 |
| A38-4 并发重复失败请求及恢复 | 通过，三个相同 UUID 并发只发起一次上游请求，实际一条消费和一条退款 |
| A24/A25 退款故障恢复 | 通过，注入终态提交异常后保留 `refund_pending`，退款事务回滚；移除故障并并发恢复后只返还一次，余额恢复 |
| A14/A18–A21 余额、权限和并发账务 | 通过，0/1 分拒绝收费、普通账户无法直接记账；原 100 并发消费/退款及幂等套件通过 |
| A26 原模型 SSE、异常终止、客户端断连、迟到结果 | 通过 |

实际执行命令及结果如下，退出码全部为 0。命令在隔离源码中运行，复用工作区已安装的依赖。

| 命令 | 结果及日志 |
| --- | --- |
| `node --import tsx src/scripts/test-ai-gateway.ts` | 通过 [测试日志](../../cloud-server/.work/mcp-business-20261222/gateway-final.log) |
| `node --import tsx src/scripts/test-billing-safety.ts` | 通过，19 项 PASS [测试日志](../../cloud-server/.work/mcp-business-20261222/billing-final.log) |
| `node --import tsx --test src/scripts/test-chat-provider.ts` | 通过，6/6 [测试日志](../../cloud-server/.work/mcp-business-20261222/providers-final.log) |
| `node --import tsx src/scripts/test-referrals-analytics.ts --postgres` | 通过，8/8 [测试日志](../../cloud-server/.work/mcp-business-20261222/features-final.log) |
| `node <现有 TypeScript 编译器>/tsc -p tsconfig.json` | 通过 [构建日志](../../cloud-server/.work/mcp-business-20261222/build-final.log) |

[退出码记录](../../cloud-server/.work/mcp-business-20261222/results.json)、[本次文件 SHA-256 对照](../../.work/mcp-business-outcome-s1b-20261222/fingerprints.json)及[全源码与迁移 78 项一致性记录](../../.work/mcp-business-outcome-s1b-20261222/full-source-comparison.json)均已保存。隔离验证没有新建正式镜像或改变应用依赖、迁移、既有收费标准。

## 4. 正式环境风险及下一次发布门禁

本次隔离修复尚未部署正式环境。依据 12.8 的上线回滚记录，正式 API 仍使用回滚镜像 `sha256:20d575e48ffa25a26e2057757e0d234f819f7dd02cad7f1025fffe490bbf41ec`，迁移 014 已提交，收费入口处于保护状态。本轮诊断确认了容器及镜像身份；未重新检查正式公网保护路由。原账本差额、历史误扣及上次元典失败实际扣除的 5 分按既有授权保留原状。

下一次正式发布须完成以下门禁。

1. 核实元典供应商账户余额及实际账单；充值或更换配置需单独授权。保留经证实的错误回包以验收失败退款。
2. 重新构建包含专项目标文件及原 S1-B 改造的 Linux 候选，验证源、依赖锁、JS 和镜像指纹。在新候选上重复 A14、A18–A26、A37、A38 及构建检查。
3. 核对生产迁移 014 已执行及唯一索引状态，刷新备份并检查恢复可用性、排空在途请求、明确候选与回滚镜像，按用户批准范围进行切换。
4. 另行确认真实线上验收账户及预算。真实有效工具每次实际毛扣及净扣 5 分，真实 HTTP 200 业务失败毛扣 5、退款 5、净扣 0，并对照账本 UUID 和余额；不允许重复上游调用、重复消费或退款。元典恢复服务后须验证真实正常法条详情，威科收费启用前须验证实际响应及有效/失败账本证据。不能安全触发的供应商失败场景保留隔离证据和待验记录。
5. 协议调用正常、毛扣净扣均为 0；普通账户直接记账禁止；0/1 分收费工具拒绝；候选健康和公网鉴权通过。切换后观察原方案要求的 30 分钟，并核对无新增负余额、重复退款、异常来源或超时未恢复账务；任一关键门禁失败立即执行已批准回滚程序。

当这些正式门禁全部满足并取得开放收费授权后，方可关闭 S1-B 的生产风险。后续历史补偿、V2 用量计价与 P0/P1 联合真实链路验收继续按各自批准范围执行。
