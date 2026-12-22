# S1-B 正式发布准备及上线门禁验收报告

> 2026-12-22 · 依据积分计费技术规格 V1.1 和 S1-B 正式部署方案
>
> 本轮授权覆盖 Linux 候选镜像、生产在线备份、隔离恢复与发布前核验。用户已确认历史账本差额暂保留原值，实际生产切换须重新确认。

## 1. 阶段结果

S1-B Linux 候选镜像已在云服务器本机独立构建并通过源码及实际运行镜像回归。正式 PostgreSQL 已完成一次一致性逻辑备份，备份在独立容器中恢复、执行 014 迁移、再恢复初始归档，两次恢复均逐表验证完整性。历史积分余额和全部原业务表内容在恢复及迁移中保持原值。

候选镜像、旧版回滚标签、生产备份及受控的回滚源和配置文件已经就绪。生产 API、官网及 PostgreSQL 容器、运行镜像、运行环境和数据卷指纹经复核保持一致，生产迁移 014 和两个新增索引尚未执行。暂处于候选验收完成、待正式发布确认阶段。

## 2. Linux 候选镜像及构建证据

| 项目 | 实际结果 |
| --- | --- |
| 当前生产 API 镜像 | `sha256:20d575e48ffa25a26e2057757e0d234f819f7dd02cad7f1025fffe490bbf41ec` |
| S1-B 候选标签 | `lawverify-cloud-server:s1b-preflight-20261222t1336` |
| S1-B 候选镜像 ID | `sha256:219e7d80ee688ffdc800c52776fafcff84f340cbaad8131ae851e90b90299503` |
| 架构及运行时 | Linux/amd64，Node v22.23.1，双镜像构建合计约 64 秒 |
| 测试构建镜像 | `lawverify-cloud-server:s1b-test-20261222t1336`，ID `sha256:03d387b434893089dec9ef8695ad8cdf7db9f3397baf6534b71a9db331085089` |
| 基础镜像 | `node:22-alpine` 当地镜像 ID `sha256:bd168dc5d9d77ba5687dc7a31cc0f507c35b66c1d6af5f910154d3881df7c0ee` |
| 正式源基线及候选源 | 79 项正式源码和构建文件全部 SHA-256 匹配（较上次增加 .dockerignore 核验），候选 80 项匹配 |
| 构建变更 | 仅按批准范围覆盖 S1-B 已验收 7 个既有文件并新增 014，锁文件、Dockerfile 及其他正式源码一致 |
| 编译验证 | Linux 构建测试镜像与正式候选运行镜像 6 个关键 JS 文件、package.json 及全部 16 份迁移 SQL 指纹完全一致 |
| API 回滚标签 | `lawverify-cloud-server:rollback-s1b-preflight-20261222t1336` 指向当前正式镜像 `20d575…` |

候选和回滚镜像保留在服务器本机，当前 `lawverify-cloud-server:latest` 仍指向正式旧版。正式构建使用原 Dockerfile、锁文件及 `npm ci`，镜像构建和测试未加载生产环境变量或生产供应商凭据。

证据见 [候选运行镜像](../../.work/billing-s1b-release-preflight-20261222/evidence/candidate-image.txt)、[运行编译指纹](../../.work/billing-s1b-release-preflight-20261222/evidence/candidate-dist.sha256)、[Linux 镜像构建日志](../../.work/billing-s1b-release-preflight-20261222/evidence/candidate-image-build.log) 和 [候选源码指纹校验](../../.work/billing-s1b-release-preflight-20261222/evidence/candidate-source-validation.log)。

## 3. 正式数据库备份与实际隔离回滚

### 3.1 备份归档

| 项目 | 实际结果 |
| --- | --- |
| 数据库版本 | 正式 PostgreSQL 16.14 |
| 一致性快照 | 北京时间 2026-12-22 13:43:06，导出快照、只读事务及 pg_dump 使用同一 MVCC 快照 |
| 备份服务器目录 | `/opt/lawverify/.deploy-cloud-backups/s1b-preflight-20261222t1336/` |
| 备份文件 | `lawverify_cloud.pre-s1b.dump`，pg_dump 自定义归档格式 |
| 文件大小与 SHA-256 | 4,487,200 字节，`318ec4d82057ffd23e99ef74a00158cab6819b2e3a5bac694afad9aec85f2752` |
| 目录及文件权限 | 目录 0700、归档 0600，属主 root |
| 备份验证 | pg_restore 目录校验通过，归档 175 个对象条目；备份 SHA-256 二次校验相同 |
| 备份用时 | 约 3.394 秒，含快照查询及归档校验 |

数据库备份及实际客户数据仅保存在原服务器受保护目录。项目本地归档只保留摘要、哈希、合成回归日志与验收报告。正式源、Compose 和现有环境文件的回滚备件同时保存在受保护目录，并已核对备件 SHA-256。实际生产环境变量内容未被写入本地日志。

此为正式环境正常运行期间的一致性备份，后续实际发布必须在批准的维护窗口排空写入、重新采集账务快照并刷新切换前备份，以覆盖本次备份后新增的充值、消费及其他业务记录。

### 3.2 真实数据隔离恢复及迁移

恢复使用与生产相同的 PostgreSQL 镜像 ID（16.14），运行独立容器、无外部网络、无公开端口，数据目录位于独立临时内存文件系统，未挂载正式 PostgreSQL 数据卷。恢复数据库仅通过容器内 PostgreSQL 客户端操作，未运行连接恢复库的业务 API。

| 数据项 | 备份快照 | 迁移后独立恢复库 |
| --- | ---: | ---: |
| 积分账户 | 40 | 40 |
| 余额合计 | 2,749,539 | 2,749,539 |
| 公共数据表 | 24 | 24 |
| 积分流水 | 23,954 | 23,954 |
| 流水净额 | 367,865 | 367,865 |
| 网关请求 | 67,105 | 67,105 |
| 原退款流水 | 88 | 88 |
| 历史差额账户/差额合计 | 12 / 2,382,874 分 | 12 / 2,382,874 分 |
| 迁移登记 | 18 | 19 |
| 014 登记及唯一索引 | 0 / 0 | 1 / 2 |

- 归档首次恢复的 24 张公共表均与备份快照逐表 SHA-256 完全吻合。
- 在独立恢复库执行原 014 SQL 和登记的单一事务。实测 310 ms，包含容器命令开销。两索引均有效且唯一，迁移登记表以外全部业务表的逐行归并内容 SHA-256 完全相同。
- 再从原归档建立独立回滚库，24 张公共表恢复至备份时内容，014 登记及两个索引均为 0。
- 追加完整归档恢复（保留归档属主及 ACL），首次恢复约 1.926 秒、重建回滚库约 1.937 秒。公共 schema 属主、ACL 及迁移序列在回滚库与正式库核查结果一致，迁移后的序列增加 1，与新登记数量对应。
- 所有恢复容器及合成回归容器验证完成后均已停止并移除，正式备份归档和候选镜像保留。

本次正式库只读快照确认负余额、同源重复退款、退款来源或金额异常、等价 UUID 重复、网关消费来源错配及孤立网关消费均为 0。用户已明确授权历史账本差额保留原值，完整内容哈希证明迁移未调整原有异常差额、既有历史流转记录或任何账户权益。已证实 60 分协议误扣及 10 分业务失败收费的补偿仍依独立审批办理。

证据见 [备份归档摘要](../../.work/billing-s1b-release-preflight-20261222/evidence/backup-manifest.json)、[备份快照账务门禁](../../.work/billing-s1b-release-preflight-20261222/evidence/backup-snapshot-gate.json)、[带完整属主及 ACL 的真实归档恢复演练](../../.work/billing-s1b-release-preflight-20261222/evidence/full-restore/restore-verification.json) 和 [014 索引定义](../../.work/billing-s1b-release-preflight-20261222/evidence/full-restore/migrated-indexes.jsonl)。

## 4. 上线门禁核查矩阵

### 4.1 已完成的发布前门禁

| 门禁 | 实际核查结果 | 判定 |
| --- | --- | --- |
| A40 版本一致性 | 现行正式源与候选允许差异核对，Linux 架构、运行镜像、编译、锁文件、迁移内容一致 | 通过 |
| A14 余额校验 | 余额不足 1 分的 2/5 分请求拒绝，余额恰好满足则扣至零，负余额拒绝 | Linux 专项通过 |
| A18 权限 | 未鉴权 401，直接消费及退款 403，跨账户退款来源拒绝，原报价、账本及申诉仍可用 | Linux 专项通过 |
| A19 并发消费 | 10 分余额、100 个不同 2 分扣除并发，5 笔成功、95 笔余额不足；网关第 4 个并发请求拒绝 | Linux 专项通过 |
| A20 幂等 | 同键 100 次仅一笔消费，UUID 重复及大小写变体、异负载/异来源冲突 | Linux 专项通过 |
| A21 同源退款 | 100 个不同退款键最多返还 10 分一次，唯一退款来源索引可拒绝重复 | Linux 专项通过 |
| A23–A26 异常恢复 | 故障注入、实际子进程退出、两个独立恢复进程、租约、迟到结果和客户端断流/断连覆盖 | Linux 专项通过 |
| A37/A38 法源计费 | 两家协议方法免费，成功工具调用固定 5 分，HTTP 503 失败全额退款，真实工具白名单与会话路径回归 | 源码及实际运行镜像隔离通过，使用模拟供应商 |
| A33/A40 真实库迁移 | 真实归档隔离恢复、迁移原子提交与两项有效唯一索引、次次回滚恢复原始表指纹及完整属主/ACL | 通过 |
| 数据异常保留 | 用户明确确认原值暂保留。历史差额 12 个账户、2,382,874 分及原业务表确切内容在恢复库迁移前后一致 | 通过 |
| 原业务回归 | OCR、Embedding、ASR、模型主备路由、账户登录及付款奖励；实际运行镜像健康、官网站点配置与模型文件完整/Range 响应 | 通过 |
| 当前客户端兼容性 | 已读桌面后端、Harness 和官网调用源码，现用实际收费路径为 AI 网关，未发现两直写接口使用。当前生产官网打包资源也无相关路径。自 12 月 12 日现存官网 70,624 行访问日志，两个直接写入路径 POST 均为 0。Windows 本地 OCR/网关传输契约测试 6 项通过 | 静态、日志和本地契约核查通过；真实 macOS 桌面端上线烟测待发布窗口 |
| 回滚材料与生产未切换核对 | 当前正式镜像回滚标签、源与配置安全备份及真实逻辑备份均就绪，最终容器 ID、环境及卷指纹一致，迁移 014 未登记 | 通过 |

实际 Linux 日志与统计：

- [TypeScript 构建](../../.work/billing-s1b-release-preflight-20261222/evidence/linux-build.log)通过。
- [账务安全专项](../../.work/billing-s1b-release-preflight-20261222/evidence/linux-billing.log) 19 组通过。
- [源码 AI 网关](../../.work/billing-s1b-release-preflight-20261222/evidence/linux-ai.log) 7 组通过。
- [模型提供方](../../.work/billing-s1b-release-preflight-20261222/evidence/linux-provider.log) 6 项通过。
- [账户、支付与奖励 PostgreSQL](../../.work/billing-s1b-release-preflight-20261222/evidence/linux-features.log) 8 项通过。
- [运行镜像 AI 网关](../../.work/billing-s1b-release-preflight-20261222/evidence/runtime-ai.log) 7 组通过。
- [运行镜像官网配置与模型文件烟测](../../.work/billing-s1b-release-preflight-20261222/evidence/runtime-model-site.log)通过。
- [Windows 本地网关契约](../../.work/billing-s1b-release-preflight-20261222/desktop-gateway-compatibility.log) 6 项通过。

### 4.2 现存依赖风险记录

实际 Linux 构建的依赖审计报告 1 个中危、0 个高危和 0 个严重漏洞。现行正式基线和 S1-B 候选依赖均为 `jsonwebtoken@9.0.3 → semver@7.8.5`，依赖树及锁文件相同。本次源码和实际运行依赖中的 semver 调用路径核查发现，`jsonwebtoken` 使用固定版本范围检验 Node 运行时，项目云端源码未直接调用该库进行用户输入的版本范围解析。

该项为 2026-12-15 公布的版本范围解析 ReDoS 风险（GHSA-rfgr-cjwv-66j6，CVE-2026-137201），7.x 修复版为 7.8.6。属于既有依赖风险，当前核查没有发现用户可控范围到该调用的路径。后续独立升级锁文件时应处理；本次 S1-B 未扩大依赖变更范围。详见 [实际 npm audit 报告](../../.work/billing-s1b-release-preflight-20261222/evidence/dependency-audit.json)、[候选及正式依赖树](../../.work/billing-s1b-release-preflight-20261222/evidence/candidate-semver-tree.txt)、[实际运行调用路径](../../.work/billing-s1b-release-preflight-20261222/evidence/runtime-semver-callsites.txt) 和 [GitHub 官方安全公告](https://github.com/advisories/GHSA-rfgr-cjwv-66j6)。

### 4.3 正式切换阶段才可执行的门禁

| 待办 | 原因及标准 |
| --- | --- |
| 发布授权、业务在途协调及维护窗口 | 需用户确认本次实际候选镜像、API 容器切换、014 生产迁移及维护范围，并协调 P0/P1 及真实用户。 |
| 最终排空和快照刷新 | 正式服务仍在运行，此轮为在线备份。切换前冻结新账务写入、排空请求、确认支付回调与发放作业，并重新获取生产只读门禁及一致性备份。 |
| 正式迁移与运行指纹 | 在生产只执行已经验证的 014 原子迁移及登记，核对冻结窗口账务、镜像 ID、编译产物及官网/数据库容器和卷。 |
| 公网正式账本烟测 | 新版候选启用后执行 A14/A18/A37/A38 的正式测验。六个协议 RPC 必须免费且正常回包，付费工具和模型计划 12 分账本净扣需明确授权，使用独立测试账户。外部供应商费用按实际发生单独记账。 |
| 开放与监控 | 应用健康、鉴权、账务守恒、支付回调、真实客户端烟测及 30 分钟、次日对账通过。越权、透支、重复退款、协议误扣或指纹异常触发停止收费及回滚。 |

现阶段没有运行 S1-B 生产进程、正式数据库 DDL 或真实付费调用。所有已完成门禁均是当前发布前阶段实际可执行的证据；正式切换、真实线上验证和维护后监控按方案仍需完成。

## 5. 交付时生产状态与正式切换确认

实际交付前的正式数据库只读核查（北京时间 13:49:15）显示现时生产账户 40 个、余额合计 2,749,492 分、积分流水 23,970 条、网关请求 67,129 条。相较备份快照已经产生正常业务活动，因此切换前刷新快照及备份是必要步骤。

现有负余额、重复退款、来源异常、等价 UUID 冲突、在途及待退款请求均为 0。历史差额账户数及合计与备份、隔离恢复时一致。API、官网、PostgreSQL 的容器 ID、镜像、启动时刻、运行环境、数据卷和迁移文件指纹与准备阶段前一致，正式数据库仍为 18 条迁移登记，014 及新增索引为 0。

现有正式公网首页和站点配置返回 HTTP 200，未登录 AI 状态入口返回 401，见 [公网基线健康与鉴权](../../.work/billing-s1b-release-preflight-20261222/public-baseline-health.json)。访问日志与备份文件权限见 [生产兼容性及备份核对](../../.work/billing-s1b-release-preflight-20261222/production-compatibility-and-backup.txt)。

完整证据见 [交付时生产核对](../../.work/billing-s1b-release-preflight-20261222/evidence/final-verification.json)、[最终生产只读门禁](../../.work/billing-s1b-release-preflight-20261222/evidence/production-final-gate.json)、[回滚镜像](../../.work/billing-s1b-release-preflight-20261222/evidence/rollback-image.txt)、[回滚备件指纹](../../.work/billing-s1b-release-preflight-20261222/evidence/rollback-files.sha256)。

**阶段判定为 S1-B Linux 候选及正式备份恢复演练通过，发布前门禁已核查，等待用户确认正式切换。** 下一阶段依据 [生产部署迁移回滚方案](S1-B生产历史账务盘点与部署迁移回滚方案.md) 执行，范围应明确到本报告候选镜像、迁移 014、API 短时维护和实际线上烟测预算。生产历史账务按用户已确认的原值保留，真实补偿另行审批。


后续执行结果（2026-12-22 14:10）：用户已批准正式切换，生产 014 迁移成功。真实元典工具业务失败导致发布验收未通过，旧 API 已回滚并启用保护入口。完整记录及实际账务守恒证据见 [正式上线验收与回滚报告](S1-B正式上线验收与回滚报告.md)。