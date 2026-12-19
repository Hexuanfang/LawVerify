# 数据、分段与持久化契约

本文件定义模块交换的业务对象、版本和定位约定。字段为重写首版设计，后续的 JSON Schema 与合成样例放在 `contracts/`，契约变更应同时更新接口文档和验收用例。

## 1. 实体与归属

| 对象 | 首版关键字段 | 所有者及约束 |
| --- | --- | --- |
| Case | `caseId, name, plaintiff, defendant, ourSide, court?, caseVersion` | 本机 Python 后端。一个案卷下有多份证据材料、文书和任务。 |
| Material | `caseId, materialId, originalRef, sourceSha256, relativePath?, parseRevision, parseStatus` | 保存原件的逻辑引用与哈希。重新选择或替换原件时按新的源身份派生结果。 |
| ParseJob | `jobId, caseId, materialId, sourceSha256, parseRevision, inputRef, outputSlot` | 由 Python 后端发起，Docling 执行。输入和产物目录由后端分配。 |
| ParseArtifact | `schemaVersion, jobId, materialId, sourceSha256, parseRevision, segments, coverage, warnings` | Docling 通过适配层输出的分段 JSON 文件。后端校验后发布区域。 |
| Region | `regionId, materialId, parseRevision, text, locator?, needsText, changeHistory` | 本机证据索引。人工文字或坐标差量与原分段可分别追溯。 |
| Document | `caseId, documentId, documentType, originalRef, workingRef, docVersion, coverageGaps` | 同类型文书分别拥有独立 ID。原件与当前工作稿分别持久化。 |
| DocumentBlock | `blockId, documentId, docVersion, blockRevision, paragraphId, cell?, range, sourcePage?` | 从文书正文归一化。改分界时维护新旧块映射。 |
| VerificationRun | `jobId, documentId, docVersion, materialVersion, ruleVersion, state, affectedBlockIds` | 固定本轮运行的输入版本及范围，结果绑定当前案件和文书。 |
| Finding & SourceLink | `findingId, kind, verdict, reason, anchor?, sourceLinks[], reviewRevision` | 文书缺失项可没有正文锚点。来源链接记录来源版本、可回查位置和实际摘录。 |
| ReviewAudit | `auditId, caseId, documentId?, findingId?, actor, action, before?, after?, at` | 人工确认和变更追加审计。记录来源差量、旧判定与新判定。 |
| ExportReceipt | `exportId, documentId, docVersion, verificationRevision, mode, result, fileRef?, sha256?` | 当前导出请求的确认结果。用户选择的绝对路径留在本机授权层。 |

桌面工作区保存 V1 案件快照。文书记录包含当前工作稿、`boxRevision`、`nextReviewNumber` 及核验项 `reviewNumber`。手工框以同一项 ID 记录 `box.original` 的首次框选版本、摘录及字符范围，以及 `box.current` 的当前范围。删除移除核验项及其批注、引用，下一序号保持递增。删除自动块时，可选字段 `deletedReviewBlocks` 记录已删除块的 ID、原文及当时对应的字符范围。重跑核验沿用已经人工调整的分块。旧数据缺少该字段时按空记录读取。文件引用保存 SHA-256 和还原文件属性所需的元数据，文件字节存于本机应用数据目录的受管文件库。

本次工作区以 Python 标准库保存去重文件和不可变案件快照。按预期版本发布下一快照，同一案件并发提交只接受一个版本。尚未接入 SQLite 的工作区直接使用这套文件版本，不对已有案卷做破坏性迁移。

材料可选保存 `evidenceScope`（`auto`、`include`、`exclude`，缺省 `auto`）、`evidenceScopeMatch`（确认疑似文书时的已登记正文范围 SHA-256）和 `evidenceExcludedPages`（1–500 的物理页号）。排除不修改原件、解析修订或人工补录。自动匹配及历史文书判定由本机后端执行，明确识别的起诉状、答辩状、证据清单、质证或代理意见等当事人陈述及获识别的物理续页不可经人工纳入普通证据索引；独立附件保留，疑似版本确认随文书范围变化失效。

「我的案件」名称按去除首尾空白后的文本做唯一校验。已有同名案卷可继续保存，只有登记或改名时检查唯一性。确认删除后，移除该案的全部快照和独占受管文件。仍被其他案件任意版本引用的文件继续可读。工作区保留无案件内容的删除标记以拒绝过期写入，未完成的清理在下次读取案件清单时重试。导入原件和下载目录中的 Word 副本继续保留。

SQLite 表组可由案例、材料、文书、解析任务、证据区域、核验结果、引用关系、审计、导出记录组成。原件、分段 JSON 和 Word 工作版本在受管文件库。数据库行引用可验证的文件对象。Cloud Server 的账户、会话、积分账本、网关请求和对账数据使用 PostgreSQL。

## 2. Docling 原材料产物

示例说明首版产物形状，标识和哈希使用合成值。Docling 原生结构经 Python worker 适配后形成项目自己的版本化 JSON。

```json
{
  "schemaVersion": 1,
  "jobId": "parse-example",
  "materialId": "material-example",
  "sourceSha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "parseRevision": 2,
  "segments": [
    {
      "id": "seg-001",
      "sequence": 1,
      "kind": "paragraph",
      "text": "收到款项一万元。",
      "locator": {"page": 1, "box": [0.13, 0.34, 0.72, 0.41]}
    }
  ],
  "coverage": {"pageCount": 2, "readablePages": [1], "gaps": [{"page": 2, "reason": "unreadable"}]},
  "warnings": []
}
```

`locator` 按格式提供页号、段号、表格行列或可用区域。无稳定页号的纯文本可只提供段落定位。空白页与不可读页分开记录。缺定位的片段仍可保存摘录及文字范围，并在界面提示位置不可用。R06 的校验包括产物属于任务分配的目录、JSON 格式及版本、源文件哈希和修订、分段 ID 及顺序、页码和坐标有效性。当前可用的分段入索引，坏段或缺页留明原因。完全不可用时记录失败或待补。

产物文件交回时只返回受控文件引用、对应修订和结果摘要。业务数据、索引和材料归属由 Python 后端写入。重跑后保存的原件身份、人工覆写及旧引用可以追溯。

## 3. 锚点、范围与版本

- 字符区间采用 UTF-16 半开区间 `[start,end)`，按所在文本的修订解释，桌面适配层在索引及切片边界显式换算。区间验证应覆盖中文和代理对字符。
- 页面框统一为左上角原点的归一化 `[left,top,right,bottom]`。原件有旋转、裁边或不同坐标原点时保留转换信息。一份来源可包含多段区域区间，页号与显示分页分别存储。
- 材料出处携带 `materialId, parseRevision, regionId, range, excerpt`。法条或案例出处携带 `sourceId, sourceKind, version, locator, excerpt`，有权威 URL 时保留。版本或锚点无法重对齐时，状态回到待核或缺源。
- 判断返回是否可写需要同时匹配任务 ID、所属对象和输入版本。文书正文用 `docVersion`、分块用 `blockRevision`，证据集合用 `materialVersion`，人工覆盖用 `reviewRevision`。R16、R28 和导出门禁在提交前再读一次当前版本。
- 相同内容哈希用于判断原件是否变化，材料与文书的业务身份独立。切块拆分或合并后仍需能定位到原文单元。命中多个同名材料或同一重复片段时，用稳定 ID 和范围定位。

## 4. 任务与持久化状态

| 任务 | 状态示例与提交规则 |
| --- | --- |
| 材料解析 | `queued → running → ready / needs_input / failed / cancelled`。每份任务只在仍匹配当前源修订时发布；批进度以已处理数为准。 |
| 初核或重核 | `queued → running → complete / failed / cancelled`。再用阶段事件区分原文切分、覆盖、出处和全文检查。保存切块后进入 `awaiting`，显式启动核验或采纳正文修订并完成本轮授权及准备后自动启动。 |
| 导出 | `prepared → writing → saved / failed / cancelled`。准备时冻结门禁通过的快照；核验状态改变后要求刷新旧导出请求。 |
| 云端网关 | 同一个请求 ID 关联一次业务调用、积分扣减和退款记录。进程重启后，已开始但未结束的账务按现版规则对账。 |

导出许可从当前文书及核验版本派生，提交导出请求时重新校验。已写盘回执必须关联当前保存结果。 [核验与导出红线](verification/02-核验Benchmark与达标判定.md)

Harness 核验项的人工通过绑定该项的运行 ID。重核保留批注与审计，按新回执重新判定。缺少本轮确认的待复核结果、未完成结果和未能映射到当前分块的风险均阻断导出。实时进度属于当前会话，案卷保存最终核验项。

V1 案卷的文书可以保存 `reviewContext`。其中 `sourceKey` 绑定当前工作稿哈希、材料索引输入及案卷基本信息，`confirmed` 标记页面确认，`confirmedAt`、`confirmedBy` 登记确认时间及操作人。`case`、`documentType`、`stage`、`scope` 和可选 `eventDate` 提供核验背景，`modelTransfer` 和 `legal` 保存独立外发许可，`materials` 保存律师确认的类型、主体、事项、账户、渠道及裁判归属，`checks` 按当前草案 ID 保存批准标志、UTF-16 原文锚点和必要来源要求。完整期间另需确认准确证据、账户、渠道及起止日。旧案卷无此可选字段时仍能恢复，文书或材料身份变化后的检查项、日期和许可须重新确认。限定核验范围的回执保留未覆盖说明，不满足全文覆盖门禁。

经用户批准，`reviewContext.claimConfirmationPending` 为可选布尔值，缺省等同 `false`。`true` 要求 `confirmed: true`，表示本份文书已确认核验设置、尚未完成主张确认。该状态下可生成及查看当前拆解、编辑主张结构，但不能执行 D7 或导出。主张最终确认后将此字段设为 `false` 并保存当前批准；D5 在所有实际拆解依赖一致时复用已发布的独立复核及审计，更新稿件快照、准备摘要和必要来源绑定。结构变化或原文范围变化时仅重发无法安全复用的模型批次，D6 及专项配置仍按当前权限和批准重新生成。旧案卷可按原规则读取。

动态信息确认扩展上述 V1 可选字段。`template` 为 `generic`、`sale` 或 `loan`，`caseDetails` 保存确认的案号、原审案号、仲裁案号、当事人与别名，以及 `documentPurpose`（`review`、`historical`、`opponent`）。后两类文书只用于专项对照。`materials.*` 可保存 `evidenceNo`、`proofPurpose`，`checks.*.facts` 可保存当前检查原文中经确认的事实值。`specialties` 按专项 ID 保存 `kind`、`checkId`、`requested`、`approved` 及适用的 `factRefs`、`requiredCheckIds`、`rule`、`parameters`、`comparison`。事实引用使用 `checkId` 与 `field`，来源引用使用 `evidenceId` 与 `quote`。准备结果 `document.upstream.specialtyStatus` 和最终回执的 `specialty_configuration` 提供逐项配置状态、原因及绑定标识，实际专项判断仍取引擎回执。详见 [动态信息确认规格](dynamic-review-context.md)。

DE-5 新主张候选的 `reviewContext.checks[candidateId].claimBinding` 是稳定的 SHA-256 摘要，绑定原文、案卷、索引、材料权限及必要来源。审批必须同时匹配当前 `sourceKey` 和 UTF-16 锚点。`review-plan.json` 可选 `decomposition` 和候选的 `claim` 元数据。首轮证据目录及片段证据 ID 可以包含 D6 已回查的候选，继续受整轮 500 项、每片段 20 项的约束。

文书回执可选 `claim_review` 版本 1。其 `binding` 绑定稿件哈希、索引代次和拆解/关联运行，`checks` 记录 `check_id`、`binding`、片段、原文锚点、陈述属性、批准和调度状态、核验状态、实际 `result_refs` 及 `source_results`，`groups`、`relations`、`diagnostics` 记录待核与依赖。工作区 `harnessReceipts[documentId].claimReview` 保存对应可读回执，`claimDecisions` 缓存按主张 ID 组织的有效追加审计记录（`decisionId`、`runId`、`claimBinding`、`decision`、`reason`）。复核审计新增可选 `targetType` 与 `claimBinding`。Word 导出须核对本轮主张及已有片段级门禁、当前运行和实际追加审计。旧回执缺省字段按原契约解释。

P2 工作区 V1 增加可选 `documents[].claimEdits`，包括 `schemaVersion: 1`、追加 `revision`、规范 JSON `digest`、`operations[]`（受既有工作区消息体上限约束）。每条记录保存 `editId`、操作枚举 `SPLIT`/`MERGE`/`ATTRIBUTION`、原文哈希、索引代次、原准备摘要和案卷修订、父主张绑定与锚点、输出选区、理由、复核人、创建时间、预览摘要及受影响 ID。记录只能通过本地编辑提交生成，普通工作区保存禁止更改审计或移除含审计文书。UTF-16 区间通过当前受管原文逐字检查。归属或结构尚无独立依据时保留 `UNRESOLVED`，历史编辑在稿件或索引变化后依当前身份决定适用性；同一原文范围重新确认可解除旧的挂起状态。`claim_review.binding` 增加可选 `edit_revision`/`edit_digest`，受影响 `checks[]` 增加 `manual_edit_id` 并纳入主张绑定。准备回执 `document.upstream.decomposition.planBinding` 含 `documentVersion`、`indexGeneration`、`planDigest` 及可选 `edit_revision`、`edit_digest`、`pending_edit_ids`。当前人工编辑身份及最终回执、逐主张审计和导出门禁须一致；未编辑历史案卷缺省兼容。`reuse.claimSelection` 可随当前工作区回执保存实际指定重核范围，历史原回执保持可读。

授权快照可选 `procedure_sources` 为专项文书来源独立数组，每条含 `evidence_id`、原件 `document_id`、`document_version`、`path`、专项文书 `kind`、`locator`、`text` 及可选范围字段。它由本机受管原件和解析区域生成，绑定原件版本及定位；仅由已批准的专项一致性配置引用，返回 CONTEXT 关系，不列入普通证据目录或检索索引。混合文件中原始证据页可继续沿用同一原件身份，专项页和缺页定位不得参与普通核验。旧快照缺省为空。页面批准的一审文书对照项可保存 `checks.*.procedureSourceIds`，其来源身份纳入 `sourceKey` 和准备版本依赖。

## 5. Docling 的证据候选

原材料分段产物继续使用版本 1。`locator.boxes` 可携带一个合并 OCR 区域的多条原始行框，各框与 `locator.box` 使用同一归一化坐标空间。旧产物可以只提供单个框或页码。

本机候选检索按分片返回 `chunk:{id,text,headings,start,end}` 与 `matches[]`。每个候选含 `source:{caseId,materialId,regionId,parseRevision,text}`、`similarity`、`basis`、`differences[]`。`start/end` 是从 1 开始、包含两端的句子编号，与本文 UTF-16 的文本区间用途不同。候选是一次检索的结果，用户确认后才按既有来源流程建立引用。

桌面案件快照的文书可含 `docVersion` 和 `chunks`。`legalSources` 以分片 ID 保存法条与类案两类状态及命中，`legalStatus` 记录整份文书的检索进度。命中记录保留供应商来源 ID、来源类型、版本及可用的定位字段，以便原文回查。早期 V1 案件快照可缺省这些字段。

显式法条检索结果可含 `legalSources[chunkId].statute.articles[]`。每项有 `key`、`regulation`、`article`、`references[]`、`state` 及可选的查询回执和 `sources[]`。条号的中文及阿拉伯数字等价形式使用相同查询键。关键词检索及旧案卷沿用分片级结果。旧快照在正文分片相符时，可复用能从历史查询确定法规和条号的结果。
