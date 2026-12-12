# 数据、分段与持久化契约

本文件定义模块交换的业务对象、版本和定位约定。字段为重写首版设计，后续的 JSON Schema 与合成样例放在 `contracts/`，契约变更应同时更新接口文档和验收用例。

## 1. 实体与归属

| 对象 | 首版关键字段 | 所有者及约束 |
| --- | --- | --- |
| Case | `caseId, name, plaintiff, defendant, ourSide, court?, caseVersion` | 本机 Go Server。一个案卷下有多份证据材料、文书和任务。 |
| Material | `caseId, materialId, originalRef, sourceSha256, relativePath?, parseRevision, parseStatus` | 保存原件的逻辑引用与哈希。重新选择或替换原件时按新的源身份派生结果。 |
| ParseJob | `jobId, caseId, materialId, sourceSha256, parseRevision, inputRef, outputSlot` | Go 发起，Docling 执行。输入和产物目录由 Go 分配。 |
| ParseArtifact | `schemaVersion, jobId, materialId, sourceSha256, parseRevision, segments, coverage, warnings` | Docling 通过适配层输出的分段 JSON 文件。Go 校验后发布区域。 |
| Region | `regionId, materialId, parseRevision, text, locator?, needsText, changeHistory` | 本机证据索引。人工文字或坐标差量与原分段可分别追溯。 |
| Document | `caseId, documentId, documentType, originalRef, workingRef, docVersion, coverageGaps` | 同类型文书分别拥有独立 ID。原件与当前工作稿分别持久化。 |
| DocumentBlock | `blockId, documentId, docVersion, blockRevision, paragraphId, cell?, range, sourcePage?` | 从 SuperDoc 的正文投影归一化。改分界时维护新旧块映射。 |
| VerificationRun | `jobId, documentId, docVersion, materialVersion, ruleVersion, state, affectedBlockIds` | 固定本轮运行的输入版本及范围，结果绑定当前案件和文书。 |
| Finding & SourceLink | `findingId, kind, verdict, reason, anchor?, sourceLinks[], reviewRevision` | 文书缺失项可没有正文锚点。来源链接记录来源版本、可回查位置和实际摘录。 |
| ReviewAudit | `auditId, caseId, documentId?, findingId?, actor, action, before?, after?, at` | 人工确认和变更追加审计。记录来源差量、旧判定与新判定。 |
| ExportReceipt | `exportId, documentId, docVersion, verificationRevision, mode, result, fileRef?, sha256?` | 当前导出请求的确认结果。用户选择的绝对路径留在本机授权层。 |

桌面工作区保存 V1 案件快照。文书记录包含当前工作稿、`boxRevision`、`nextReviewNumber` 及核验项 `reviewNumber`。手工框以同一项 ID 记录 `box.original` 的首次框选版本、摘录及字符范围，以及 `box.current` 的当前范围。删除移除核验项及其批注、引用，下一序号保持递增。删除自动块时，可选字段 `deletedReviewBlocks` 记录已删除块的 ID、原文及当时对应的字符范围。重跑核验沿用已经人工调整的分块。旧数据缺少该字段时按空记录读取。文件引用保存 SHA-256 和还原文件属性所需的元数据，文件字节存于本机应用数据目录的受管文件库。

本次工作区以 Go 标准库保存去重文件和不可变案件快照。按预期版本发布下一快照，同一案件并发提交只接受一个版本。尚未接入 SQLite 的工作区直接使用这套文件版本，不对已有案卷做破坏性迁移。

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

产物文件交回时只返回受控文件引用、对应修订和结果摘要。业务数据、索引和材料归属由 Go 写入。重跑后保存的原件身份、人工覆写及旧引用可以追溯。

## 3. 锚点、范围与版本

- 字符区间采用 UTF-16 半开区间 `[start,end)`，按所在文本的修订解释，Go 在索引及切片边界显式换算。区间验证应覆盖中文和代理对字符，渲染位置随大小变化重新投影。
- 页面框统一为左上角原点的归一化 `[left,top,right,bottom]`。原件有旋转、裁边或不同坐标原点时保留转换信息。一份来源可包含多段区域区间，页号与显示分页分别存储。
- 材料出处携带 `materialId, parseRevision, regionId, range, excerpt`。法条或案例出处携带 `sourceId, sourceKind, version, locator, excerpt`，有权威 URL 时保留。版本或锚点无法重对齐时，状态回到待核或缺源。
- 判断返回是否可写需要同时匹配任务 ID、所属对象和输入版本。文书正文用 `docVersion`、分块用 `blockRevision`，证据集合用 `materialVersion`，人工覆盖用 `reviewRevision`。R16、R28 和导出门禁在提交前再读一次当前版本。
- 相同内容哈希用于判断原件是否变化，材料与文书的业务身份独立。切块拆分或合并后仍需能定位到原文单元。命中多个同名材料或同一重复片段时，用稳定 ID 和范围定位。

## 4. 任务与持久化状态

| 任务 | 状态示例与提交规则 |
| --- | --- |
| 材料解析 | `queued → running → ready / needs_input / failed / cancelled`。每份任务只在仍匹配当前源修订时发布；批进度以已处理数为准。 |
| 初核或重核 | `queued → running → complete / failed / cancelled`。再用阶段事件区分原文切分、覆盖、出处和全文检查。切块保存单独进入 `awaiting`，点击 AI 核验后才入队。 |
| 导出 | `prepared → writing → saved / failed / cancelled`。准备时冻结门禁通过的快照；核验状态改变后要求刷新旧导出请求。 |
| 云端网关 | 同一个请求 ID 关联一次业务调用、积分扣减和退款记录。进程重启后，已开始但未结束的账务按现版规则对账。 |

导出许可从当前文书及核验版本派生，点击导出时重新校验。已写盘回执必须关联当前保存结果。 [核验与导出设计](prd开发交付/10-AI智能证据联动-前端-design.md)

## 5. Docling 的证据候选

原材料分段产物继续使用版本 1。`locator.boxes` 可携带一个合并 OCR 区域的多条原始行框，各框与 `locator.box` 使用同一归一化坐标空间。旧产物可以只提供单个框或页码。

本机候选检索按分片返回 `chunk:{id,text,headings,start,end}` 与 `matches[]`。每个候选含 `source:{caseId,materialId,regionId,parseRevision,text}`、`similarity`、`basis`、`differences[]`。`start/end` 是从 1 开始、包含两端的句子编号，与本文 UTF-16 的文本区间用途不同。候选是一次检索的结果，用户确认后才按既有来源流程建立引用。

桌面案件快照的文书可含 `docVersion` 和 `chunks`。`legalSources` 以分片 ID 保存法条与类案两类状态及命中，`legalStatus` 记录整份文书的检索进度。命中记录保留供应商来源 ID、来源类型、版本及可用的定位字段，以便原文回查。早期 V1 案件快照可缺省这些字段。

显式法条检索结果可含 `legalSources[chunkId].statute.articles[]`。每项有 `key`、`regulation`、`article`、`references[]`、`state` 及可选的查询回执和 `sources[]`。条号的中文及阿拉伯数字等价形式使用相同查询键。关键词检索及旧案卷沿用分片级结果。旧快照在正文分片相符时，可复用能从历史查询确定法规和条号的结果。
