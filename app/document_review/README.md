# 智能文书分块与核验

正式文书关联使用新建结构化索引的原文检索投影，每个所选核验片段直接以完整原文检索，并登记一条原文检查记录。检索使用180字正文块、360字同页连续原文回填、BM25/E5每视角前120及等权RRF，根据双路交集占并集比例按40/80分配，并在截断前对相同回填原文去重。每原文视角RRF前40位计算MiniLM，综合排序覆盖原段候选池的全部回填实体。多段大批量文书根据可用 CPU 线程数，使用最多四个独立 MiniLM 会话并行执行固定的每八对输入批次，维持原输入及评分合并顺序。逐事实支持评分使用局部原文、E5语义和词元匹配，在内部前10位保护已有事实并分配新增证据支持，最终仍按请求条数输出，默认Top5。新返回的回填引文可以按当前案卷的材料身份、位置及原文回查。旧索引的文书检索使用其原始证据行，重新建库后即可使用新投影。

在仓库的 `app/` 目录处理已授权的案卷。原材料使用项目现有 `--manifest` 清单，待核 DOCX 单独选择，运行目录放在材料目录外。首次运行需用 Python 3.13 创建 Harness 环境并安装现有锁定依赖。

```powershell
uv venv --python 3.13 .\harness\.venv
uv pip install --python .\harness\.venv\Scripts\python.exe --require-hashes -r .\harness\requirements-service.txt
```

```powershell
.\retrieval\evidence.cmd document build --corpus <原材料目录> --manifest <版本清单.json> --work <新运行目录>
.\retrieval\evidence.cmd document associate <待核文书.docx> --work <运行目录> --track litigation --stage first_instance
.\harness\.venv\Scripts\python.exe -B -m document_review.run_local --work <运行目录> --config <本案配置.toml>
```

Windows 使用随包 `evidence.cmd`。已经配置项目运行环境时，也可从 `app/` 运行 `python -B -X utf8 -m document_review`，后面接同样的子命令。单独看模型标记时用 `screen <待核文书.docx>`。模型默认 `qwen3.8-flash`，正式入口使用 `LAWVERIFY_CLOUD_URL` 的账户网关和 `LAWVERIFY_CLOUD_TOKEN` 登录令牌。桌面端在登录后自动传递这些数据。

## 本地产物

| 阶段 | 产物 | 行为 |
| --- | --- | --- |
| `build` | `parsed/`、`index.sqlite` | 校验清单中的材料哈希。将每份 Docling 结构输出写为 JSON，同一份解析结果进入版本化索引。成功构建后输出文件数、片段数和索引代次。建库失败时可检查已生成的解析输出，索引发布沿用原有原子机制 |
| `associate` | `associated/connections.json`、`case.catalog.json`、`case.snapshot.json` | 本地按 Word 段落定位，由 Qwen 标记待核原段。使用完整核验片段原文及项目的版本化索引召回。关联结果保留文书版本、段落位置、检索状态与候选原文。核验目录包含由该索引召回并绑定版本的首轮证据 |
| `run_local`、`document verify` | `final.json`，或 `--result` 指定的新文件 | 按每批至多四个片段调用 Harness 的 `POST /v2/verify`，校验快照和片段 ID，保留每项结论、事实核对与法源结果。批次调用失败时可以复查已完成的结果。App 从最终 JSON 接入 |

分块阶段为每处原文保留它在 DOCX 正文中的位置。超过 Harness 上限的长段按标点或长度切片，位置以原段偏移表达。相同文字在快照中出现多次时，原文和证据关联仍输出，二次核验记录定位歧义。无检索候选的片段仍可由 Harness 补查。最多传每项 20 条首轮证据，同案目录最多 500 条，超出部分仍可在关联结果查看。文书和材料哈希用于本地溯源。

## 启动二次核验

`run_local` 自动绑定 `<运行目录>/index.sqlite`、关联目录及对应快照，在本机临时端口启动检索与 Harness，分配独立随机令牌，核验结束后关闭服务。Windows 默认使用随包检索 Python。其他平台从已配置依赖的环境运行，并通过 `LOCAL_EVIDENCE_RETRIEVAL_PYTHON` 指定检索解释器的绝对路径；Harness 虚拟环境用 `.venv/bin/python` 启动。

把 [`harness/config.example.toml`](../harness/config.example.toml) 复制为本案配置。配置文件若置于运行目录，`case.catalog` 填 `associated/case.catalog.json`，`service.snapshot` 填 `associated/case.snapshot.json`；相对路径以配置文件所在目录为基准。补检地址、服务端口和两个本地令牌由流程管理，索引代次从 SQLite 读取。配置中显式填写了代次时，两者须一致。省略 `--config` 时模型外发关闭，适用于本地检查，需模型的片段会在结果中显示未完成。

经案卷授权后，保留 `name = "qwen3.8-flash"`，并启用 `case.allow_model_transfer`。正式入口将模型与 MCP 请求发往账户网关，供应商凭据由云端配置。模型单次调用最多 30 秒。需要法条和案例时按案配置已评审的 `service.review_profile`。详见 [Harness 服务说明](../harness/docs/service-api.md)。

已单独启动 Harness 的调用方仍可运行 `retrieval/evidence.cmd document verify --work <运行目录> --port <端口>`，令牌沿用 `HARNESS_SERVICE_TOKEN`。这一方式的检索和 Harness 服务生命周期由调用方管理。

可以给 `associate` 传 `--authority` 指定该案已确认的 Harness 快照，用于保留材料分类、期间等已授权信息。其案卷、快照、正文和材料 ID、版本须与本轮一致。省略时由本轮材料和文书生成快照，材料类型为“未分类”。可用 `--event-date` 传入已确认的法律事实日期。完成的核验中有风险或缺证须由律师复核，属正常结果。核验有批次失败或未完成项时仍写结果，退出码为 1。输入或启动配置错误时退出码为 2。

关联目录中的 `review-plan.json` 是未批准的检查项草案，保留 UTF-16 原文锚点、完整核验片段和建议材料类型。经案卷评审的正式检查项沿用服务端 `review_profile.direction_review` 和 `--authority`（桌面预批准模式采用策略中现有的 `service.snapshot`）。托管流程在启动服务前按当前案卷、快照、片段和证据目录准确定位批准项，并使用现有 `review_check_ids` 调用对应 Skill。未匹配或超限的批准项在 `final.json.review_plan.checks` 中保留原因，业务结论仍在 `items[].result.review`；未完成批准的草案候选在 `unreviewed_candidate_ids` 中保存。模型输出不能批准检查项。独立 `document verify --port` 沿用普通请求；需要由项目托管服务自动路由时使用 `document_review.run_local`。

桌面准备另生成 `associated/upstream-candidates.json`，给出文书分型、当事人、日期、结构、材料分类、案号、争点、计算字段及当前证据候选。页面批准记录绑定输入内容指纹及原文锚点后，由编排生成 `case_context`、材料范围、`direction_review` 及可选 `facts`、`case_events`。指定账户和渠道的完整期间须有当前证据 ID 与明确人工确认。已确认本案裁判优先绑定卷内索引原文。未配置经过专业评审的适用规则、计算口径及公开检索词时，专项分支保留待核，不从自动候选生成法律规则。外部已批准案卷策略优先。

`coverage-inventory.json` 登记全部可读正文、表格行、单元格位置、未处理部件和片段坐标，新关联结果通过 `fragment_anchor` 显式绑定当前快照位置。关键原文即使被模型跳过，也会按文书结构与明确事项规则进入核验。`final.json.coverage` 单独报告已检查、部分检查、已确认结构跳过、待核、解析受限和未处理范围。原有 `summary.complete` 仍表示实际执行是否完整。没有合法快照的空白或超限正文返回覆盖清单和未完成结果，停止启动核验服务。旧关联目录缺少覆盖清单时沿用旧定位行为。

### P1 全案与历史核验

托管 `document_review.run_local` 与桌面回执增加可选 `case_review`（版本 1），含当前 snapshot/scope、批准目录指纹、逐项原文及回查来源、事实、事件、冲突、争点、复算和限制。`case_review.status` 表示全案核验范围的完整程度，状态为 `COMPLETE`、`PARTIAL` 或 `INVALID`。普通模型主张和未经批准的草案仅登记候选；批准事件成员通过可选 `review_profile.case_events` 绑定已有批准检查项及 `facts`，经当前索引回查、来源类型、事项与字段核验后才能形成可信事件。款项等同额同日、不同事项的记录保持独立，重复交易编号和不同字段值保留冲突两侧。通过现有 `case_calculations` 配置选定已批准计算目标和独立必要来源，复用既有买卖余额、借款本金/利息及上诉期限公式。全案规则只能使用当前运行中的精确已核法源或已批准本地法源，取源缺失则保留待核。旧独立 HTTP/CLI 入口继续使用各自原有片段契约。

桌面先通过 `startEvidencePreparation` 持久化材料索引、文书筛选与关联，`getEvidencePreparation` 查询当前输入的准备状态。核验信息确认后，若文书、索引代次、核验范围和筛选模式与已完成准备一致，可复用筛选结果及全部普通证据关联。每条候选须从当前索引回查，通过后再生成当前快照、专项来源、核验草案和批准配置。真实范围或文书版本变化、失败或不匹配的关联走现有准备流程。旧准备缓存按现行版本重新生成一次。`startEvidenceReview` 需要已准备的对应版本，直接运行 Harness，并自动尝试复用当前可核历史，`review.forceFull: true` 强制全量。仅明确批准、必要证据身份和事项闭合、无开放补检及法律取源的已成功片段具备复用资格，当前原文、位置、材料哈希、规则、审批、运行配置及引用全部重新核对。输出 `reuse` 登记来源运行、复用及重核片段和原因。增量结果仍重新生成全案聚合及覆盖回执。历史仅记录于同一工作区案卷的 `reviews/<run_id>.json`，外部法源只保留核验状态及来源身份等摘要。正常运行通过 `history_run_id` 关联历史；过期任务只可登记其原修订的历史。旧格式无需迁移。

桌面整篇核验预算根据已准备的片段数计算。每批最多四项，托管核验同时最多两个批次，且受 Harness 服务并发上限约束。每批返回后独立发布进度与检查点，最终回执仍按原文顺序汇总。整篇预算至少 275 秒，并为每批保留 120 秒及 60 秒准备、汇总时间。外层进程另留 60 秒退出和回执交付时间。单次模型调用上限保持 30 秒，用户可以取消运行。

最新历史为未完成回执时，工作台的「继续核验」使用既有 `review.forceFull: false` 入口。只有文书、程序、当前材料及人工补录投影、索引代次、授权配置、运行指纹、片段及候选完全匹配时，才复用执行已完成且不涉及专项和明确法源的普通事实片段。复用前逐字回查全部引用，其他片段重新执行；无法验证历史输入时执行全量核验。回执仍按当前案卷版本生成，原历史保留。用户可选择「全量重核」。

现有桌面 JSON Lines 协议版本 1 增加以下操作，均需当前案卷授权（`caseId`）。

| `op` | `review` 入参 | 结果 |
| --- | --- | --- |
| `listEvidenceReviews` | 可选 `documentId` | 按修订与时间排序的历史摘要 |
| `getEvidenceReview` | `runId` | 当前授权的历史回执、依赖和追加复核记录 |
| `appendEvidenceReviewDecision` | `runId`、`decision` 对象（`checkId`、`decision`、`reviewer`、`reason`、可选 `value`） | 追加复核记录，`decision` 为 `CONFIRMED`、`CORRECTED` 或 `NEEDS_REVIEW`。身份为操作者自报，原核验与批准配置不受更改。 |

## 验收

- 用合成 DOCX 原材料跑 Docling 输出与版本化建库，检查索引代次和材料定位。
- 用模型测试替身完成待核文书筛选与关联。核对段落原文、同一交易的证据、案卷版本和生成的授权引用。
- 用真实 Harness 服务和合成核验回应检查批量输入、原文和证据回切、输出关联，以及快照不匹配时的处理。
- 验证原有检索与 Harness 回归，并分别记录 Windows 和 macOS 结果。

Windows 上，分块与核验流程 8 项、原检索 69 项和 Harness 177 项回归均通过。合成案卷用真实 Docling、CPU 检索和 Harness HTTP 服务验证了从解析输出到最终证据引用的链路，两阶段模型使用测试替身。macOS 实机与正式模型联调待完成。

### 项目内迁移与接入验收

`harness/` 交付 FastAPI 服务、8 个 Skill、锁定依赖、配置和示例。原独立目录保留为回滚副本。Windows 上，文书流程 11 项、Harness 230 项、检索 81 项回归通过，随包示例和 CJRC 双口径门禁均通过。Ubuntu 上，文书流程 11 项、Harness 230 项回归通过。真实检索及模型联调用 Windows 执行。

| 合成案卷场景 | 实际结果 |
| --- | --- |
| 建库 → 关联 → 核验 | 真实 Docling 建库 7.852 秒，关联 3.668 秒，真实 Qwen 二次核验及本地补检 12.597 秒，共 24.117 秒。文书筛选使用固定测试回包。三段均写入 `final.json`，一段证据支持、一段证据缺失需复核、一段法源未完成 |
| 首轮只给 A-110 回单 | 16.329 秒内写出结果。本地补检召回 B-420 回单 v2，复判引用支持，保留 A-110 回单 v1 的支持。法源未完成使本次退出 1 |
| 省略本案配置 | 三段分别返回 `MODEL_TRANSFER_NOT_ALLOWED`，法源返回 `MCP_EGRESS_NOT_AUTHORIZED`，结果可回查。两项自动启动的服务随运行退出 |
| 错配和 30 秒限制 | 自动测试覆盖错案目录、旧索引代次、旧关联结果和模型超时配置高于 30 秒的输入 |

两家 MCP 已完成会话初始化和工具调用。法条、案例及历史版本工具的回包显示额度类错误，北大法宝的 JSON-RPC 错误码为 `900001`。独立原目录对同一合成引证的对照复现该问题。供应商额度恢复后还需补验有效法条版本与案例来源。
