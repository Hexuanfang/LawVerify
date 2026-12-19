# 接口与调用约定

本文件定义 Tauri 原生宿主、Python 后端与云网关的调用边界、请求回执和失败处理。现版云网关路径及认证字段以现行客户端兼容需求为准。

## 1. Tauri 原生宿主与本地 Python 后端

Tauri 原生宿主直接启动并监督 `app/desktop_backend` 的 Python 进程，发布包从同级的 `local-evidence-cpu` 运行时加载。工作区和解析进程使用 stdin/stdout 的 UTF-8 JSON Lines 消息，stdout 留给协议，stderr 用于日志。工作区及解析请求使用 `protocolVersion` 与 `op`。业务进程异常退出时由宿主报告错误，后续请求可启动新进程。

文件选择和目标目录由桌面宿主授权。协议传递文件授权令牌或受管文件引用，避免把原件、DOCX 和整个解析产物塞进控制消息。服务端验证令牌属于当前会话、操作及案例。Python 后端和解析运行时可由同一安装包分发。

| Tauri 命令 | 请求 | 回执与失败 |
| --- | --- | --- |
| `account_request` | 账号操作的 JSON 字符串 | Python 后端的账号响应或错误。 |
| `open_account_website` | `home`、`register`、`account` 或 `download` | 通过系统打开指定 LawVerify 网页，或返回错误。 |
| `current_app_version` | 无 | 返回原生宿主的实际应用版本字符串，无网络请求。 |
| `check_system_update` | 无；由宿主取得实际安装版本、系统和架构 | 通过 Python `check-release` 查询现有公开稳定版接口，返回高于当前版的版本字符串、`null` 或错误。 |
| `pick_import_files` / `read_import_file`（Windows） | 是否只允许文书，或已选择文件的授权 ID | 文件清单、是否选择目录，或文件字节。 |
| `process_docling_file` | 文件字节、解析方式、扩展名和材料信息 | Python 解析、补充识别或单页 PDF 预览回执。 |
| `workspace_snapshot` | 工作区操作的 JSON 字符串 | Python 工作区进程返回的操作回执。 |
| `store_workspace_blob` / `read_workspace_blob` | 文件字节和可选案件 ID，或受管文件 SHA-256 | 文件标识或文件字节。 |
| `save_word` | 合法 DOCX 文件名和字节 | 在系统下载目录创建文件，返回路径或错误。 |

原生命令注册见 [main.rs](../../app/src-tauri/src/main.rs)，输入校验及后端转发见 [bridge/](../../app/src-tauri/src/bridge/)。工作区业务失败可通过 `VERSION_CONFLICT`、`DUPLICATE_CASE_NAME` 等错误区分。保存 Word 时宿主校验文件名、文件头和大小，并避免覆盖已有文件。

## 2. Python 后端与 Docling

本机后端启动解析 worker 并等待就绪，先协商 `protocolVersion` 和产物 `schemaVersion`。工作请求只含材料任务元数据、受控输入引用和分配的产物输出位置。worker 的进度附带 `jobId` 及事件序号，完成时回传产物文件引用或失败类别。大 JSON 文件由 R06 从本地读取并校验，业务状态由本机后端 提交。

worker 意外退出或任务被取消后，由本机后端 处理该任务及进度。相同任务的迟到回执按版本丢弃，避免重入成功状态。重试继续使用可追溯的源文件和当前修订。

## 3. 本地 Python 后端 与云网关

| 路径 | 请求与权限 | 回执与状态 |
| --- | --- | --- |
| R13 模型网关 | `POST /api/ai/chat/completions`，按账户授权传入获准的片段和 UUID 请求编号。支持 JSON 对象及 JSON Schema 结构化输出。 | 结构化候选或网关、上游错误。候选进入本机核对。 |
| 区域 OCR | `POST /api/ai/ocr/layout-parsing`，仅传入获准裁剪的 PNG、JPEG 或 WEBP data URL。账户鉴权和请求编号沿用 AI 网关。 | GLM-OCR 布局及坐标回执，提交失败保留待补录区域。 |
| R14 第一段 | 桌面本地 Python 后端 请求 LawVerify-Node Cloud Server 的 `POST /api/ai/mcp/yuandian` 或 `POST /api/ai/mcp/pkulaw`。继续使用账户授权、`x-ai-request-id`、JSON-RPC `id/method/params` 和可选 `Mcp-Session-Id`。 | 网关返回法源结果、无命中、会话状态或错误；拒绝、超时都由本机任务接收。 |
| G14 第二段 | Cloud Server 按供应商白名单和租户会话转发 MCP，凭据取自云端配置。 | MCP 详情、无命中或供应商错误先回网关，再回 R14。 |
| 账户与计费 | 现有账户授权、账务及请求幂等语义保留。请求 ID 关联扣点、退款和对账。 | 账户状态或可回查的账务结果。异常中断后可检查待对账记录。 |

R14 不把案卷原件、完整稿件或本机路径发送给 MCP。提供可查法条名、条款、案号、时点等必要字段。未启用在线或发生上游故障时，保留本机核验的结果和相关缺源／待核状态。

北大法宝以服务端 `PKULAW_API_KEY` 鉴权。Node 网关允许类案、精确案号、案例详情、法条查询、法条详情及历史版本工具，并按供应商和查询分支分别管理会话。客户端通过 `params._meta["lawverify/source"]` 指明分支，网关选择固定服务端点并剥离该路由元数据。法条回退沿用账户授权和计费流程。 [桌面法源检索接入](legal-case-mcp.md)

## 4. 需要先测的兼容边界

- MCP 的 JSON 和事件流内容类型、会话头、请求 ID、权限、无命中、超时、退款与对账，在同一模拟上游中验证。
- 本机 IPC 测试覆盖多个任务消息、进度断连重订阅、子进程退出、超时后的迟到结果和 UTF-8 路径。文书锚点与材料分段按 [数据契约](data-contracts.md) 验证。

## 5. Docling 桌面接入

Tauri 主窗口的 `process_docling_file` 接收用户已选文件的二进制内容。桌面宿主在会话私有目录暂存文件，传给 Python 后端的控制消息只含生成的文件标识、操作类型、材料 ID、解析修订等元数据。Python 后端校验暂存位置与大小及 SHA-256。解析产物在同目录原子交付，Python 后端校验后返回给宿主。本机后端和 worker 协商协议及分段产物版本 1。

| 操作 | 入口数据 | 返回 |
| --- | --- | --- |
| `parse` | 暂存材料、材料 ID、解析修订，及是否为主动补充识别 | 分段产物 V1、页级覆盖、告警与状态。 |
| `supplement` | 暂存材料、材料 ID、解析修订 | 补充识别的分段产物。 |
| `render` | 暂存 PDF、从 1 开始的页码 | 单页预览和总页数。 |
| `getEvidencePreparation` | 当前案卷 ID、保存版本、文书 ID、当前 DOCX 受管哈希及程序阶段。无文书时 `documentId` 和 `hash` 为 `null`。 | `ready`、`indexReady`、`indexGeneration`、准备版本、材料切片及文书筛选/候选摘要、未入库材料及 `materialScope`（材料 ID、整份或部分页排除、原因、匹配文书和不可恢复的范围）。 |
| `startEvidencePreparation` | 与准备状态查询相同。页面明确授权在线筛选后提交 `review.allowOnline: true`。 | 准备任务 ID。完成时返回可持久化复用的准备状态。 |
| `startEvidenceReview` | 当前案卷 ID、保存版本、文书 ID、当前 DOCX 工作稿的受管哈希及程序阶段。页面明确授权在线核验后提交 `review.allowOnline: true`。 | Harness 核验任务 ID。准备产物缺失或过期时拒绝启动。 |
| `getClaimDecompositionPage` | 现有准备请求身份；`claimPage.kind`（`claims`、`unresolved`、`missing`、`relations`、`groups`、`sources`、`edits`），`offset`（从 0）、`limit`（1–100，默认 50），可选 `planBinding`。主张页支持 `query`、`state`（`all`、`VERIFIED`、`UNRESOLVED`）；关联明细可指定 `checkId`。 | 当前 `revision`、`planBinding`、`kind`、`offset`、`total`、`rows`。主张包含精确原文锚点、独立绑定及可调度候选（如有），已编辑主张可返回审计摘要。 |
| `previewClaimEdit` | 现有准备请求身份及 `claimEdit`（`planBinding`、`action`、`targets`、`outputs`、`reason`、`reviewer`）。`targets` 各含 `checkId`/`binding`；拆分 `outputs[].anchors` 为真实 UTF-16 选区；合并由后端重建原选区；归属纠正 `outputs[0].speaker` 指定陈述者。 | `previewDigest`、重建后主张、依赖影响 ID 及独立复核状态。只读预览。 |
| `commitClaimEdit` | 与预览完全一致的请求并提交 `claimEdit.previewDigest`；案卷修订须匹配。 | 新的工作区 `{revision,digest,snapshot}`；追加编辑审计，失效受影响批准和决定。页面应重新准备，提交重试可返回同一已保存快照。 |
| `readEvidenceReview` / `cancelEvidenceReview` | 本机准备或核验任务 ID | 阶段、停止回执或带范围证明的最终结果。 |

入卷准备从受管工作区读取当前案卷原件和稿件，构建并持久化材料切片及向量索引，完成文书分块、筛选及初始召回关联。材料或文书输入变化时自动补准备。确认核验信息后，如果稿件、索引代次、实际筛选范围与筛选模式一致，复用已回查的普通证据关联，生成并校验当前快照及专项配置。开始核验读取已准备产物并绑定到当前快照，直接启动 Harness。托管核验最多两个批次并发，每批最多四个片段，终态仍按文书原序汇总。回执包含稿件哈希、案卷和索引代次，证据携带材料版本和原文定位。调用方按案卷与文书版本丢弃过时回执，未完成的部分保留待核状态。

核验工作台采纳正文修改后，保存当前工作稿并自动准备。在线模式一次授权本轮准备及重核，准备及当前核验信息确认后使用现有 `startEvidenceReview` 的 `review.forceFull: false` 发起增量重核。跨版本复用适用已有闭合专项依赖校验，普通事实及依赖变化项按原有规则重核。全案汇总继续基于本轮完整回执生成。

P2 指定主张局部重核使用 `getClaimDecompositionPage.claimPage.targets`（最多 20 个 `checkId`/`binding`）查询 `selectionScope`，返回请求、闭包、必要片段、未映射主张以及可能的最大全文范围。执行时 `startEvidenceReview.review.claimSelection` 携带 `targets`、`planBinding`、`requiredFragmentIds`、布尔 `allowExpansion`，并使用 `forceFull: false`。同片段、关系组及依赖闭包内事项强制重核。既有历史片段复用规则通过后才可复用其他片段，额外需重核的范围在未获扩大授权时停止调度并提示数量。最终 `reuse.claimSelection` 包含请求和影响主张、必要、计划重核、扩展、已收到回执、待完成及复用片段。原 Harness `/v2/verify` 和 SSE 契约继续兼容。D3、D4、D5 准备进度通过现有本机 phase 事件返回 `decomposition_extract`、`decomposition_normalize`、`decomposition_review`，状态摘要在可选 `document.upstream.decomposition.stages`。

材料实际建库解析 PDF 时，现有本机 `phase` 事件可返回 `stage: "index_material_pages"`，`done` 为当前材料已处理的物理页数（包含已处理但识别失败的页），`total` 为当前材料总页数。开始解析时从零计数，页数未知时 `total: 0`，后续直接使用 Docling 实际完成页事件。每份新材料单独计数；原 `index_materials` 保留完整材料份数进度。已命中解析缓存、已复用索引及原文投影的材料不模拟逐页事件，向量构建沿用既有阶段。旧回执缺少该阶段时继续显示原有进度。该事件不进入持久化数据格式或 Harness SSE。

D3/D5 性能优化后，`decomposition_extract`、`decomposition_review` 的 `done`/`total` 表示本阶段实际已处理模型批次和计划批次；加入 `decomposition_repair_1`、`decomposition_repair_2` 两个 D5 局部重拆子阶段，采用相同批次计数。不增加明细字段。已完成回包校验（包括失败）和通过校验的复用批次均计入 `done`；熔断后未发起的批次保留待核，不计入已处理数。纯本地规则阶段 `total: 0`，沿用动态条。旧版缺少子阶段的回执继续兼容，Harness SSE 与持久化工作区契约不受影响。

`startEvidencePreparation.review.retryDecomposition` 是用户主动授权的可选布尔字段，缺省为 `false`。设为 `true` 时要求在线、指定当前文书及索引的 `PARTIAL` / `UNAVAILABLE` 准备产物，并存在可定位的未闭合模型范围。有效首抽与独立复核检查点复用，未成功批次和与待核范围相交的局部修复重新处理；重试中断时可续用本轮已通过校验的检查点。已有核验回执的文书须先标记为待重核，成功发布新准备产物后按当前主张绑定重新确认，原准备产物保留为历史。其他操作不接受启用该字段。

用户批准 `documents[].reviewContext.claimConfirmationPending` 可选布尔字段。首次无有效设置的桌面准备提供文书及关联候选，D3–D5 延至设置确认后执行。页面通过现有 `saveDocumentProjection` 保存 `confirmed: true`、`claimConfirmationPending: true` 的设置，获取按当前设置拆解的主张。最终确认后保存 `claimConfirmationPending: false` 及逐主张批准。在相同案卷、稿件、索引、有效类型、原文范围及独立复核输入时直接重绑定已发布 D5 成果，D6 和核验配置按当前批准重建；实际变化时仅重新执行不能通过精确输入及授权校验的批次。未闭合的相同已发布批次保留待核，主动重试仍通过原批准入口。`startEvidenceReview` 拒绝待设置或主张待确认的准备结果，旧记录字段缺省兼容。现有 phase 事件形状不变，直接复用的 D3/D5 不发执行事件。

准备结果 `document.upstream` 提供 `sourceKey`、案件上下文、文书类型、程序阶段、候选日期、材料分类、原文争点、计算字段和检查项候选。`procedureSources` 提供独立专项文书来源的原件 ID、类型、定位、原文及来源 ID；普通检查的证据候选不包含这些来源。页面以既有 `saveDocumentProjection` 保存文书的可选 `reviewContext`，再按新保存版本查询准备状态。上下文和已确认材料、检查项、授权、专项原文来源的变化使文书准备失效，同一原始材料内容的索引可以复用。模型核验权限和法源查询权限独立。未批准的候选可保留通用核验，受管案卷已配置的专项审批优先采用。

`document.upstream` 还提供 `caseDetailsCandidates`、`suggestedTemplate`、`specialtyOptions`、`specialtyCandidates`、逐材料 `metadataCandidates`、逐检查 `factCandidates` 和 `specialtyStatus`。页面按案由与阶段呈现适用专项，保存后根据当前准备结果显示 `BOUND`、`NEEDS_INPUT`、`NEEDS_APPROVAL`、`STALE` 或 `NOT_REQUESTED`。`BOUND` 表示输入已映射到本轮规则配置，实际判断取最终核验回执；回执可选 `specialty_configuration` 保存对应配置状态。旧版回执缺省为空。 [动态信息确认规格](dynamic-review-context.md)

DE-5 扩展准备回执的可选 `document.upstream.decomposition`（版本、原文及索引身份、放行、可映射、未映射、预览及待解析数量）和 `checks[].claim`（主张 ID、绑定摘要、元素类型、角色、肯否、陈述方式、组及必要来源 ID）。页面批准独立主张时，在既有 `reviewContext.checks[candidateId]` 保存 `claimBinding` 与真实 UTF-16 `anchors`，由后端复验。原段批准继续兼容。

核验终态及历史回执可选 `claim_review` 版本 1，保存稿件、索引及拆解/关联运行身份，主张级检查、来源状态、真实回执引用、组关系和诊断。普通事实与已批准专项继续使用同一 `/v2/verify`，现有请求字段及 SSE 事件沿用原契约。`appendEvidenceReviewDecision` 的 `decision` 可选 `targetType`（缺省 `CHECK`，独立主张为 `CLAIM`）和 `claimBinding`。主张复核使用本轮 `runId`、`checkId`、绑定摘要及复核理由。后端核对当前案卷、文书、材料、历史回执和来源批准后追加记录。旧审计记录保持原解释。

桌面后端分批使用 SSE 接收 Harness 核验，通过 `X-Harness-Model-Output: 1` 订阅实际模型输出。`readEvidenceReview` 通过 `workspace_snapshot` 调用，传入上次进度版本 `after`，返回当前批次、各片段阶段、已返回的结论及该版本之后的 `events`。事件具有递增 `seq`、当前批次 `batch` 和本轮经过时间 `elapsedMs`。`model_output` 事件含 `callId`、`model`、`stage`、`state`、`offset`、`text` 和适用的片段 `id`。动作事件保留可用的补检轮次、数量和耗时。Harness 上游缓冲丢失事件时返回 `kind: gap` 和丢失数量 `count`。桌面缓冲保留最近 1024 个事件，游标早于缓冲时 `eventsDropped` 为真。运行页内的模型输出只供查看，批次结论按案卷快照和片段 ID 校验后发布，最终回执仍须通过稿件哈希及索引代次校验后才保存。连接中断且未收到终态的片段保持未完成。

桌面可以对核验后的分片显式提交 `startLegalSearch`。本地工作区进程承接云网关通信，通过 `readLegalJob` 返回分片和来源类型对应的增量状态，通过 `cancelLegalJob` 回收任务。详情请求走 `startLegalDetail` 和同一回执机制。分片状态与命中引用通过案件快照保存。

显式法条引用按分片返回 `articles[]` 清单，含查询键、法规名、条号及原引用写法。逐条回执通过 `articleKey` 关联清单，携带当前状态和候选。重新检索可提交 `completedArticles[]`，其中列出已保存的已命中、无命中及账务状态未知的查询键。清单的可选 `reuseKey` 指向其中一项，桌面复用该项回执。同一条的不同款项共用条级查询。读取回执时以 `after` 继续，`more` 表示已有后续回执待取。

## 6. 桌面工作稿提交与恢复

新建案件先用 `saveDocumentProjection` 登记名称，再提交材料。工作稿、核验状态与审阅数据沿用同一保存接口。Tauri 仅向主窗口开放 `workspace_snapshot`，直接进入 Python 的工作区模式，保存和恢复独立于文档解析任务。

| 操作 | 输入 | 回执 |
| --- | --- | --- |
| `storeWorkspaceBlob` / `stageWorkspaceBlob` | 会话暂存标识，写入时可带案件 ID，读取时带 SHA-256 | 文件标识或明确的读取错误。文件字节走本地暂存。 |
| `saveDocumentProjection` | 案件 ID、预期保存版本、V1 案件快照 | 已提交版本。案件名冲突返回 `DUPLICATE_CASE_NAME`。版本冲突保留未提交变更。 |
| `listWorkspaceCases` / `loadWorkspaceCase` | 查询或案件 ID | 已保存案件清单或最新完整快照。 |
| `deleteWorkspaceCase` | 案件 ID、预期保存版本 | 清理完成后返回 `true`。版本变化时返回 `VERSION_CONFLICT`。可重试同一删除请求。 |

只有成功回执才表示提交完成。文件发布先于快照发布，快照版本与文件引用一起生效。关闭进程后从应用数据目录恢复工作稿、已保存框的当前范围和首次摘录，以及文书级下一序号。存储读取失败时返回错误，允许重试。
