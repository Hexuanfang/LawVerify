# 接口与调用约定

本文件定义新项目的调用边界、请求回执和失败处理。桌面本机操作名为实现提案，发布前由调用方和服务端共同固定。现版云网关路径及认证字段以现行客户端兼容需求为准。

## 1. App、Tauri 与本地 Go Server

App 通过 Tauri 命令调用桌面桥接层，桥接层监督随应用启动的 Go sidecar。首版建议使用 stdin/stdout 的 UTF-8 JSON Lines 消息，stdout 留给协议，stderr 用于日志。请求和响应带 `protocolVersion`、`requestId` 与 `op`。请求超时只取消该任务，业务进程异常退出时由宿主报告不可用并按恢复规则重连。

文件选择和目标目录由桌面宿主授权。协议传递文件授权令牌或受管文件引用，避免把原件、DOCX 和整个解析产物塞进控制消息。服务端验证令牌属于当前会话、操作及案例。Go sidecar 和 Docling worker 均可由同一安装包分发。

| 语义操作 | 请求 | 回执与失败 |
| --- | --- | --- |
| `createCase` / `addMaterials` | 案件字段、文件引用和可选案件版本 | 案件 ID、材料 ID、批次 ID，或字段／文件错误。 |
| `getBatch` / `watchJob` | 案件及任务 ID、最近进度序号 | 当前快照或进度事件。事件断开后重读快照。 |
| `importDocuments` | 案件、文书类型和逐份受控文件引用 | 逐文件成功／失败、工作稿和原文映射。 |
| `saveDocumentProjection` | 文书 ID、预期版本、SuperDoc 正文结构和稿件引用 | 已提交版本、证据锚点映射及后续任务，或需重载的冲突。 |
| `startVerification` | 文书、预期修订和范围；切块重核附用户启动的范围 | 任务 ID、当前状态和目标版本。 |
| `saveReview` / `patchMaterialRegion` | 核验项或区域、预期审阅／解析版本、差量及操作者 | 更新的出处、审计及受影响任务，或版本冲突。 |
| `getReport` / `prepareExport` | 当前文书、核验版本、导出模式 | 报告投影、冻结快照或含问题定位的导出阻断。 |
| `commitExport` | 快照标识、SuperDoc 生成的产物引用、目标文件授权 | 已写入、取消或失败的回执。失败附可重试状态。 |

业务失败返回可机器区分的错误，例如 `VERSION_CONFLICT`、`COVERAGE_GAP`、`EXPORT_BLOCKED` 或 `WRITE_FAILED`，以及面向界面的说明和可定位对象。控制消息提案可在契约测试中演进。

## 2. Go Server 与 Python Docling

Go 启动 Python worker 并等待就绪，先协商 `protocolVersion` 和产物 `schemaVersion`。工作请求只含材料任务元数据、受控输入引用和分配的产物输出位置。worker 的进度附带 `jobId` 及事件序号，完成时回传产物文件引用或失败类别。大 JSON 文件由 R06 从本地读取并校验，业务状态由 Go 提交。

worker 意外退出或任务被取消后，由 Go 处理该任务及进度。相同任务的迟到回执按版本丢弃，避免重入成功状态。重试继续使用可追溯的源文件和当前修订。

## 3. 本地 Go Server 与云网关

| 路径 | 请求与权限 | 回执与状态 |
| --- | --- | --- |
| R13 模型网关 | HTTPS，按账户授权传入获准的片段、用途与请求标识。模型请求的现版形状作为兼容基线。 | 结构化候选或网关、上游错误。候选进入本机核对。 |
| R14 第一段 | 桌面本地 Go Server 请求 LawVerify-Node Cloud Server 的 `POST /api/ai/mcp/yuandian` 或 `POST /api/ai/mcp/pkulaw`。继续使用账户授权、`x-ai-request-id`、JSON-RPC `id/method/params` 和可选 `Mcp-Session-Id`。 | 网关返回法源结果、无命中、会话状态或错误；拒绝、超时都由本机任务接收。 |
| G14 第二段 | Cloud Server 按供应商白名单和租户会话转发 MCP，凭据取自云端配置。 | MCP 详情、无命中或供应商错误先回网关，再回 R14。 |
| 账户与计费 | 现有账户授权、账务及请求幂等语义保留。请求 ID 关联扣点、退款和对账。 | 账户状态或可回查的账务结果。异常中断后可检查待对账记录。 |

R14 不把案卷原件、完整稿件或本机路径发送给 MCP。提供可查法条名、条款、案号、时点等必要字段。未启用在线或发生上游故障时，保留本机核验的结果和相关缺源／待核状态。

北大法宝以 `PKULAW_API_KEY` 鉴权。Node 网关允许类案查询 `search_cases` 和法条查询 `search_law_articles`，并按查询类型分别管理会话。法条回退沿用账户授权和计费流程。 [桌面法源检索接入](legal-case-mcp.md)

## 4. 需要先测的兼容边界

- MCP 的 JSON 和事件流内容类型、会话头、请求 ID、权限、无命中、超时、退款与对账，在同一模拟上游中验证。
- 本机 IPC 测试覆盖多个任务消息、进度断连重订阅、子进程退出、超时后的迟到结果和 UTF-8 路径。文书锚点与材料分段按 [数据契约](data-contracts.md) 验证。

## 5. Docling 桌面接入

Tauri 主窗口通过 `process_docling_file` 交付用户已选文件的二进制内容。桌面宿主在会话私有目录暂存文件，传给 Go 的控制消息只含生成的文件标识、操作类型、材料 ID、解析修订。Go 校验暂存位置与大小及 SHA-256，Python 使用同一源哈希。解析产物在同目录原子交付，Go 校验后返回给 App。Go 和 worker 协商协议及分段产物版本 1。

| 操作 | 入口数据 | 返回 |
| --- | --- | --- |
| `parse` | 暂存材料、材料 ID、解析修订，及是否为主动补充识别 | 分段产物 V1、页级覆盖、告警与状态。 |
| `word` | 暂存的 Word 原件 | 有序语句和标题路径。 |
| `segment` | 暂存的 DOCX 文书，文本稿由桌面现有 SuperDoc 生成用于解析的 DOCX | 整份文书的有序分片数组，含原句编号范围、标题路径及文本。 |
| `match` | 当前案卷 ID、已生成分片、已解析证据段及所属案卷和解析修订 | 每个分片与 0–3 条候选。候选附材料和区域引用、摘录、相似度、匹配依据及差异提示。 |
| `render` | 暂存 PDF、从 1 开始的页码 | 单页预览和总页数，用于不能调用现有 Windows PDF 预览桥接的桌面环境。 |

Go 通过本机 HTTP 调用 Docling 分支的 `/api/semantic/analyze`（`include_layout=false`）和 `/api/provenance/match`。后者接收按序排列的 `queries` 和 `segments`，返回按查询排列的候选及证据索引。Go 用同一次请求的材料元数据还原候选来源。分片与检索算法随 Docling 分支交付。案件或文书在运行期间发生变动时，App 丢弃过时回执，回到待复核。独立浏览器沿用模拟入口。

随包核验等待实际结果，并通过进程退出信号和本机健康检查判断服务是否中断。连续探测失败时，Go 回收随包进程，后续请求可重新启动服务。

桌面收到 `segment` 回执后分别提交 `match` 和 `startLegalSearch`。本地工作区进程承接云网关通信，通过 `readLegalJob` 返回分片和来源类型对应的增量状态，通过 `cancelLegalJob` 回收任务。详情请求走 `startLegalDetail` 和同一回执机制。分片状态与命中引用通过案件快照保存。

显式法条引用按分片返回 `articles[]` 清单，含查询键、法规名、条号及原引用写法。逐条回执通过 `articleKey` 关联清单，携带当前状态和候选。重新检索可提交 `completedArticles[]`，其中列出已保存的已命中、无命中及账务状态未知的查询键。清单的可选 `reuseKey` 指向其中一项，桌面复用该项回执。同一条的不同款项共用条级查询。读取回执时以 `after` 继续，`more` 表示已有后续回执待取。

## 6. 桌面工作稿提交与恢复

新建案件先用 `saveDocumentProjection` 登记名称，再提交材料。文书正文、拆并段、框选和审阅操作沿用同一保存接口。Tauri 仅向主窗口开放此入口，使用同一 Go 二进制的工作区模式，保存和恢复独立于 Python 解析。浏览器入口继续使用会话状态。

| 操作 | 输入 | 回执 |
| --- | --- | --- |
| `storeWorkspaceBlob` / `stageWorkspaceBlob` | 会话暂存标识，写入时可带案件 ID，读取时带 SHA-256 | 文件标识或明确的读取错误。文件字节走本地暂存。 |
| `saveDocumentProjection` | 案件 ID、预期保存版本、V1 案件快照 | 已提交版本。案件名冲突返回 `DUPLICATE_CASE_NAME`。版本冲突保留未提交变更。 |
| `listWorkspaceCases` / `loadWorkspaceCase` | 查询或案件 ID | 已保存案件清单或最新完整快照。 |
| `deleteWorkspaceCase` | 案件 ID、预期保存版本 | 清理完成后返回 `true`。版本变化时返回 `VERSION_CONFLICT`。可重试同一删除请求。 |

收到成功回执后界面才更新为已保存。文件发布先于快照发布，快照版本与文件引用一起生效。关闭进程后从应用数据目录恢复工作稿、已保存框的当前范围和首次摘录，以及文书级下一序号。存储读取失败时展示错误并提供重试。待运行的临时核验状态在重开时回到待启动。
