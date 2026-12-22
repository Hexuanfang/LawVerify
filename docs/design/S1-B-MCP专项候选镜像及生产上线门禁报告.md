# S1-B MCP 专项候选镜像及生产上线门禁报告

验收日期为 2026-12-22，北京时间。本轮依据 [MCP 业务结果判定与失败退款隔离验收报告](S1-B-MCP业务结果判定与失败退款隔离验收报告.md)、[生产历史账务盘点与部署迁移回滚方案](S1-B生产历史账务盘点与部署迁移回滚方案.md) 和 [积分计费技术规格 V1.1](积分计费技术规格与分阶段实施计划.md) 执行重新构建、供应商余额核查、镜像回归、生产在线备份及上线门禁核查。

**结论：Linux 候选及账务技术预检全部通过，生产新备份恢复演练通过。元典供应商账户积分和权益余额均为 0，当前尚不能满足元典真实正常工具调用门禁。正式切换等待供应商条件满足及用户另行批准。**

## 1. 生产目标及候选身份

| 项目 | 核实结果 |
| --- | --- |
| 部署主机 | `60.205.199.126`（现行 LawVerify 云端 Linux 服务器） |
| 正式站点 | `https://lawverify.zhijing.fun` |
| 计划切换对象 | `lawverify-cloud-server-1` API 容器，现行 Compose 服务 `cloud-server` |
| 现行生产与回滚镜像 | `sha256:20d575e48ffa25a26e2057757e0d234f819f7dd02cad7f1025fffe490bbf41ec` |
| 新候选标签 | `lawverify-cloud-server:s1b-mcp-preflight-20261222t1434` |
| 新候选镜像 ID | `sha256:3207895ce175a96440fafd1b7d0c6de6dacd7b13e5a9d6cbd432a13943355694` |
| Linux 架构、运行时 | `linux/amd64`，Node.js `v22.23.1` |
| 测试镜像标签与 ID | `lawverify-cloud-server:s1b-mcp-test-20261222t1434`，`sha256:50f0c0428f0966b6fe2b57e012a6a6505322e35e64026f50a4b1c7a96796ef0e` |
| 本轮回滚标签 | `lawverify-cloud-server:rollback-s1b-mcp-preflight-20261222t1434`，与现行正式镜像 ID 一致 |
| 候选与备份证据服务端目录 | `/opt/lawverify/.deploy-cloud-backups/s1b-mcp-preflight-20261222t1434/`，属主 root，目录权限 `0700` |

两次构建合计 71 秒，使用原 Dockerfile、锁文件及 `npm ci`，基础 Node 镜像指纹与上次发布准备一致。生产源码与旧基线 79 项一致，新候选 81 项与本次受控源码及工作区逐项 SHA-256 一致。相对上次 S1-B 候选仅更新 `src/routes/ai.ts`、`src/scripts/test-ai-gateway.ts` 并新增 `src/integrations/mcp-result.ts`。源码及实际运行镜像的全部编译 JS、package.json 与 SQL 迁移合计 77 项指纹一致。真实供应商凭据与正式数据库环境未加载到构建、源码回归及运行镜像回归容器。

记录见 [候选镜像身份](../../.work/billing-s1b-mcp-preflight-20261222/evidence/candidate-image.txt)、[候选编译指纹](../../.work/billing-s1b-mcp-preflight-20261222/evidence/candidate-dist.sha256)、[测试编译指纹](../../.work/billing-s1b-mcp-preflight-20261222/evidence/test-dist.sha256)、[构建日志](../../.work/billing-s1b-mcp-preflight-20261222/evidence/candidate-image-build.log) 和 [候选源码校验](../../.work/billing-s1b-mcp-preflight-20261222/evidence/candidate-source-validation.log)。

## 2. 元典真实供应商账户余额

使用正式 API 容器实际配置的元典 API Key，在独立诊断进程通过元典官方余额查询分类 MCP 入口 `https://open.chineselaw.com/mcp/hallucination/stream` 建立连接并发现工具。官方 `tools/list` 返回的 `yuandian_get_user_balance` 定义说明该工具查询当前 API Key 对应积分及权益余额，无需传参。

2026-12-22 14:35:53，独立执行一次该只读余额工具请求，返回 HTTP 200、业务状态 200、`isError=false`。响应的结构化内容与 JSON 文本一致。

| 实际字段 | 结果 |
| --- | ---: |
| `pointBalance`（剩余积分） | 0 |
| `countBalance`（剩余次数/权益余额） | 0 |

该结果确认上次法条详情业务失败的供应商条件仍存在。此次仅查询余额，未发起真实法条/案例业务检索，未通过正式 LawVerify 记账入口，未充值或改变供应商配置。元典 API Key 未写入诊断日志，诊断前后正式 API 容器身份一致。证据见 [只读余额工具发现记录](../../.work/billing-s1b-mcp-preflight-20261222/yuandian-discover.json) 和 [实时余额查询记录](../../.work/billing-s1b-mcp-preflight-20261222/yuandian-balance.json)。官方入口依据为 [元典开放平台 MCP 接入说明](https://open.chineselaw.com/llms-full.txt) 中的 MCP Servers 分类表。

供应商账户余额为零，现阶段真实正常法条详情验收条件不满足。供应商充值或变更配置须独立授权。当前候选可在隔离环境正确处理余额不足业务错误退款，真实收费工具成功及失败账本仍须在获准的正式窗口验证。

## 3. Linux 源码及实际运行镜像回归

源码测试镜像与正式候选镜像分别执行了实际入口的网关测试。测试使用相同 Linux PostgreSQL 16 镜像、独立合成账户及独立容器网络命名空间，上游全部为模拟响应。

| 门禁 | 本轮结果 | 判定 |
| --- | --- | --- |
| A14/A18 余额、权限和普通账户直写 | 余额 0/1 分拒绝收费、账户直写禁止及跨账户来源校验 | 通过 |
| A19–A21 并发、UUID 及同源退款 | 100 并发、大小写归一、同源唯一退款约束 | 通过 |
| A24–A26 异常事务及恢复 | 退款提交故障、崩溃和双恢复进程、迟到结果、断流及断连 | 通过 |
| A37 三家 MCP 协议动作 | 9 个正常方法与协议失败均零积分流水、认证及去重 | 通过 |
| A38 三家 MCP 业务结果与退款 | 元典、北大法宝、威科 JSON/SSE 102 组分别在源码、实际运行镜像通过（各 102/102）；附加真实字段结构、无效和截断回包、并发重复及故障恢复全部通过 | 通过 |
| 原模型和商业功能 | 模型供应商 6/6，PostgreSQL 商业功能 8/8，原模型、OCR、Embedding、登录等网关回归 | 通过 |
| 实际镜像基础功能 | 健康、官网配置、模型下载完整性/Range、非法路径拒绝 | 通过 |
| 现有 Windows 客户端契约 | 本机 OCR、网关连接及 Harness 特定 MCP 路径 7/7 | 通过 |
| 生产官网静态兼容性 | 脚本核对生产官网资源中两个旧直写路径引用为 0；现存访问日志 71,173 行，consume/refund 各 3 个 POST、成功响应各 0 次 | 通过 |

日志如下，各执行命令成功退出。

- [Linux TypeScript 编译](../../.work/billing-s1b-mcp-preflight-20261222/evidence/linux-build.log)、[账务安全专项（19 组）](../../.work/billing-s1b-mcp-preflight-20261222/evidence/linux-billing.log)
- [Linux 源码网关](../../.work/billing-s1b-mcp-preflight-20261222/evidence/linux-ai.log)、[实际候选运行镜像网关](../../.work/billing-s1b-mcp-preflight-20261222/evidence/runtime-ai.log)
- [模型供应商 6 项](../../.work/billing-s1b-mcp-preflight-20261222/evidence/linux-provider.log)、[商业功能 PostgreSQL 8 项](../../.work/billing-s1b-mcp-preflight-20261222/evidence/linux-features.log)
- [运行镜像基础功能](../../.work/billing-s1b-mcp-preflight-20261222/evidence/runtime-model-site.log)、[Windows 客户端 7 项](../../.work/billing-s1b-mcp-preflight-20261222/desktop-gateway-compatibility.log)

依赖审计重新运行，确认 1 项中危、0 项高危及 0 项严重漏洞，和上次正式候选的原 `jsonwebtoken@9.0.3 → semver@7.8.5` 风险一致。锁定依赖未变，实际调用路径仍仅验证 Node 运行时固定范围，本轮沿用上次依赖风险处置口径。见 [审计结果](../../.work/billing-s1b-mcp-preflight-20261222/evidence/dependency-audit.json)、[依赖树](../../.work/billing-s1b-mcp-preflight-20261222/evidence/candidate-semver-tree.txt) 和 [GitHub 官方安全公告](https://github.com/advisories/GHSA-rfgr-cjwv-66j6)。

## 4. 刷新生产备份、隔离恢复及迁移现状

使用正式 PostgreSQL 导出的只读可重复读事务，同一 MVCC 快照下采集账务汇总、24 张公共数据表逐表内容指纹并执行 `pg_dump -Fc`。实际数据及受保护的旧源码、Compose、环境配置回滚备件均保留原服务器目录，本地仅保存脱敏证据及哈希。

| 项目 | 实际结果 |
| --- | --- |
| 生产在线备份快照 | 2026-12-22 14:36:23 |
| 归档 | `lawverify_cloud.pre-s1b.dump`，4,494,781 字节，目录 0700、归档 0600，root |
| SHA-256 | `bbebdbe8c4b08c81cd9f945816ff15a3b968a2204dcd5aec4c310387bf31984b` |
| 归档目录校验 | 177 个对象条目，备份完成约 3.144 秒 |
| 第一次完整隔离恢复 | 24 张表内容指纹全量吻合，约 2.171 秒 |
| 候选迁移入口 | 在已恢复独立库使用 Linux 实际候选运行 `dist/scripts/migrate.js`。迁移登记保持 19 条、014 唯一登记，全部 24 张表指纹不变；命令约 30.781 秒（含 PostgreSQL 客户端连接空闲退出时间） |
| 兼容回滚恢复 | 第二独立数据库恢复约 2.280 秒，24 张表指纹、schema 所有者、ACL、迁移序列均与归档及正式库一致 |

本轮生产已存在 014 和两个唯一索引，索引均有效且与候选独立库定义一致。真实备份包含已经提交的 014 状态，不再重复插入 014 记录或执行生产 DDL。下一次正式切换只需核实迁移状态，候选启动的迁移入口将识别已登记迁移。恢复容器无外部网络、无公开端口、独立临时数据目录，验收完成后已停止移除。

| 生产只读账务指标 | 14:36:23 备份快照 | 14:37:34 最新只读门禁 |
| --- | ---: | ---: |
| 积分账户 | 41 | 41 |
| 账户余额合计 | 2,749,444 | 2,749,444 |
| 账本流水 | 23,992 | 23,992 |
| 账本净额 | 367,770 | 367,770 |
| 网关请求 | 67,161 | 67,161 |
| 退款流水 | 88 | 88 |
| 负余额、重复退款、无效退款来源 | 0 | 0 |
| 在途和待退款请求 | 0 | 0 |
| UUID 归一重复、网关消费来源异常及孤立消费 | 0 | 0 |
| 历史差额账户/差额 | 12 / 2,382,874 分 | 12 / 2,382,874 分 |
| 迁移 014 登记/有效唯一索引 | 1 / 2 | 1 / 2 |

所有账务门禁字段与上轮 14:09:52 正式回滚后只读结果一致。历史差额、此前误扣及补偿状态保留原值。证据见 [备份归档摘要](../../.work/billing-s1b-mcp-preflight-20261222/evidence/backup-manifest.json)、[备份门禁](../../.work/billing-s1b-mcp-preflight-20261222/evidence/backup-snapshot-gate.json)、[完整恢复演练](../../.work/billing-s1b-mcp-preflight-20261222/evidence/full-restore/restore-verification.json) 和 [最终正式只读门禁](../../.work/billing-s1b-mcp-preflight-20261222/evidence/production-final-gate.json)。

## 5. 正式切换前上线门禁及回滚方案

| 门禁 | 本轮状态 |
| --- | --- |
| 新候选及实际运行镜像指纹，Linux 隔离回归 | 通过 |
| 正式库在线备份、完整恢复及已登记 014 兼容性 | 通过 |
| 正式 API、官网、PostgreSQL 容器身份、配置和卷保持原值 | 通过 |
| 回滚标签、现行部署源和配置备件及备份 SHA-256 | 通过 |
| 正式入口保护、健康及未登录鉴权 | 通过。公网首页、配置均 200，未认证 AI 状态 401，AI POST（含三家 MCP）及账户直接写入 POST 均 503 |
| 元典供应商权益条件 | **阻塞**。积分余额 0，次数余额 0，无法完成真实成功法条详情门禁 |
| 生产切换授权 | 待用户确认，未执行 |
| 切换前冻结并刷新最终备份 | 待实际获准窗口执行 |
| 真实网关 A37/A38、余额及权限、模型烟测和开放观察 | 待实际获准窗口及专用测试预算。威科真实具体响应及账本也待核验；macOS 真实端到端验收在其独立任务执行 |

保护入口的 9 项公网检查通过，现行 Nginx 保护配置与上一轮回滚备件逐字节相同。新候选及旧镜像在服务器本机保留，`lawverify-cloud-server:latest` 仍指向正式旧镜像，API、官网及 PostgreSQL 容器在本轮前后未重新启动。证据见 [公网保护核查](../../.work/billing-s1b-mcp-preflight-20261222/public-protection.json)、[保护配置指纹](../../.work/billing-s1b-mcp-preflight-20261222/evidence/web-protection-fingerprint.txt) 和 [最终版本、备份与隔离核对](../../.work/billing-s1b-mcp-preflight-20261222/evidence/final-verification.json)。

后续执行须先取得元典正常调用所需供给条件和用户明确正式切换授权。若要在元典供给不足时改变上线范围或验收顺序，需明确受影响功能、独立真实失败退款及补验预算、保持关闭的入口与恢复条件，再按修改后的门禁实施。在原方案发布窗口，重新冻结账务写入并刷新最终备份，确认 014 与索引仍在，按候选固定镜像 ID 仅切换 API 容器。真实账本成功工具一次净扣 5 分，真实业务失败扣 5/退 5、净额 0，免费协议净额 0。普通账户直接写入禁止，0/1 分拒绝收费。重放不增加上游调用或账务流水；账号及供应商真实调用预算单独授权。

任一关键线上门禁失败立即保持保护并回滚至本轮已核实的 `20d575e…` 镜像，保留已生效的 014 和唯一索引。开放收费前完成实际账本对账及 30 分钟观察，历史账务差额及补偿继续按原授权。

**本轮技术发布准备通过，整体正式上线授权仍待确认。元典供应商余额已确认是独立外部阻塞项。** 完整交付核查见 [最终验收核对 JSON](../../.work/billing-s1b-mcp-preflight-20261222/交付验收核对.json)。
