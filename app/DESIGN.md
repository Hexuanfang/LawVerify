# 本地证据检索设计

本方案描述最终版从原始材料到可引用证据的完整链路。统一入口为 `retrieval/evidence.cmd`。系统在单机 CPU 上解析、建库和检索，交付原文片段、材料相对路径及页码、表格行或结构位置。结构化事实须通过核验才返回，证据不足或关键条件冲突时返回空结果。[项目规格](SPEC.md) · [最终版文件指纹](retrieval/reports/final-release.sha256)

## 1. 总体架构

```mermaid
flowchart TD
    A[原始 PDF / DOCX / XLSX / CSV] --> B[材料范围与来源校验]
    B --> C[Docling 结构解析]
    C --> D[段落切分 / 表格行 / 原文定位]
    D --> E[(SQLite v2 证据索引)]
    F[CLI 或本机 HTTP 查询] --> G[问句与约束解析]
    E --> H[FTS5 BM25 与 E5 向量召回]
    G --> H
    H --> I[RRF 融合候选]
    I -->|结构化 CLI| L[字段 / 来源 / 交易事实核验]
    I -->|HTTP| K[MiniLM 重排]
    K --> L
    E --> L
    L --> M[带出处的 Top-K 原文或空结果]
```

建库阶段完成结构解析、原文定位、向量编码和部分字段抽取。查询阶段只读打开 SQLite，先缩小候选范围，再读取同一索引的结构数据核验。`query`、`evaluate` 与 `serve` 复用检索和核验入口，按调用方式选择模型。[建库实现](retrieval/doclingrag/build.py) · [查询实现](retrieval/doclingrag/index.py)

## 2. 材料读取、解析与切分

| 环节 | 最终版行为 |
| --- | --- |
| 材料扫描 | 递归读取案卷目录下的 PDF、DOCX、XLSX、CSV。以 `/` 分隔的相对路径标识文件，跳过符号链接，检查解析后的路径仍在语料目录内。转换器单文件上限为 256 MiB。 |
| 案卷绑定 | 需要 HTTP 服务时，使用 `--manifest` 提供案卷 ID、快照 ID 和每份材料的相对路径、文档 ID、版本、SHA-256。清单须与实际入库文件集合一致，材料 ID 唯一。建库前和发布前均校验文件哈希。 |
| PDF | 默认采用混合 V3。随包 Docling 使用精度优先配置，RapidOCR 负责本地 OCR；类型及独立质量检查触发 GLM-OCR 区域补充，保留物理页号、表格行列和合并决策。待补录区域独立标记，已解析文字可继续建库。 |
| DOCX、XLSX、CSV | 使用各格式后端提取结构。DOCX 正文携带标题层级和 Docling 结构引用。XLSX 表格产出工作表及行号，CSV 表格产出记录号。 |
| 文本片段 | 逐 Docling 文本项处理，保留当前标题层级。长文本块上限 **650 字符**。截断时在尾部 200 字符窗口内优先选择最近句界，下一块回退 **48 字符**。标题和记录键用于上下文及归属核验，返回正文来自材料片段。 |
| 表格片段 | 按表内行和列顺序生成证据，单元格以制表符连接。根据表头的列覆盖范围保存列名、列号和片段字符范围。表格走独立切分逻辑。单页 PDF 遇到疑似合并行时，复用解析页上的文字框，满足数值列、标签列和几何对齐条件才恢复子行，否则保留解析所得的原行。 |

默认用 4 个建库推理线程和 4 个 PDF 解码线程。`--threads` 可在 1–16 范围内调整。建库使用随包模型和离线配置。待复核 PDF 或桌面投影无可入库词项时保留来源记录，其他材料继续建库。原生文件解析失败、版本清单或模型出错时整批建库失败。[解析配置](parsing/docling-cpu/开始使用.md) · [证据切分](parsing/adapter/evidence.py) · [PDF 子行](parsing/adapter/pdf_rows.py) · [来源清单](retrieval/doclingrag/provenance.py)

## 3. 索引组织与发布

同一 SQLite 保存原文、词项、向量和核验所需的结构。默认 `build` 写入 v2。读取时核对 SQLite 应用标识和格式版本，既有 v1 索引仍可用 CLI 查询。

| 表 | 内容与用途 |
| --- | --- |
| `evidence` | 材料路径、结构位置、物理页列表、证据原文和供匹配的归一化文本。保留原文字段供返回和评测。 |
| `terms` | FTS5 正文词项与上下文词项，以证据 ID 关联原文。中文以二元词为主，建库也保留单字。英文、数字及带标点的完整编号按词项入索引，表头相关字段可参与匹配。 |
| `e5_vector`、`e5_meta` | 以证据 ID 保存归一化的 384 维向量，向量按小端 Float32 存储。模型权重为 INT8，模型和分词器合并指纹用于查询时校验。 |
| `evidence_record` | 记录键、标题、正文或表格类型、附件或修订等参考性质标记。跨段核验同时限定材料路径和记录键。 |
| `evidence_assertion` | 从正文抽取字段、归属对象、限定条件、取值和片段内的字符范围。用于精确查找编号、地点及其他受支持字段。 |
| `evidence_cell` | 表格列号、表头和单元格字符范围。核验从原文切取对应列值，确保同一行、同一字段归属。 |
| `index_scope`、`index_documents` | 授权建库时写入案卷 ID、快照 ID、索引代次及材料的 ID、版本、路径和 SHA-256。 |
| `rag_fragment`、`rag_terms`、`rag_vector`、`rag_meta` | 内部文书检索投影，存储180字正文检索块、原始表格行、同页360字或DOCX原段回填、回填出处及原始行字符区间，并保持词项、向量和模型指纹一致。正式文书关联通过原文视角的双路前120、RRF及同文去重候选配额使用该投影。 |

建库先在目标目录写临时 SQLite。逐份解析、插入词项、批量生成 E5 向量并完成来源复核后，才原子发布新索引。目标路径须尚不存在。失败时清理临时文件。现有索引可继续被只读使用，重建可发布到新路径并做双索引对照。[索引表和词项](retrieval/doclingrag/index.py) · [结构数据](retrieval/doclingrag/evidence_v2.py) · [模型与向量](retrieval/doclingrag/neural.py)

## 4. 候选召回

1. **解析问句。** 输入为 1–512 字符。统一中英文双引号和匹配文本，提取原文短语、完整编号、金额、字段、主体以及表格约束。CLI 的 `--source` 以相对路径限定材料。引号内短语作为归一化原文的硬条件。
2. **词法召回。** SQLite FTS5 按 BM25 取前 40 条。正文和上下文的列权重分别为 1.0 和 0.35。词法负责编号、数字及明确用词等精确锚点，查询值通过 SQL 参数传递。
3. **语义召回。** `multilingual-e5-small` 使用 `passage:` 编码片段、`query:` 编码问句。模型输出做按有效 token 的平均池化及 L2 归一化。查询按最多 256 个向量分批计算精确余弦相似度，保留前 40 条。材料来源、引号短语和适用的精确词项条件仍约束候选。
4. **融合。** 两路以等权 RRF 合并，每一路第 `rank` 位贡献 `1/(60 + rank)`，位次从 1 开始。融合保留最多 40 条。同分依据证据 ID 确定顺序。融合分数服务于候选排序，最终输出由核验决定。
5. **按入口选择重排。** v2 上的 CLI `query/evaluate` 直接使用融合候选进入核验。`serve` 加载 mMARCO 多语种 MiniLM，对前 20 条做问句与原文联合编码，每批最多 4 条。旧版 v1 的 CLI 保留 MiniLM 与原有词项核对。E5 与 MiniLM 在 CPU 上运行，ONNX Runtime 算子内 2 线程、算子间 1 线程。[统一入口](retrieval/doclingrag/__main__.py) · [召回和融合](retrieval/doclingrag/neural.py) · [HTTP 服务](retrieval/doclingrag/http_search.py)

文书关联的原文检索使用独立的候选投影。每个原文视角BM25和E5各取120位，等权RRF按两路交集占并集的比例使用40或80位，原段轮流合并并同文去重。每视角RRF前40位中属于候选池的证据参与MiniLM评分，六项综合排序覆盖全部去重候选。随后利用局部证据词面、E5余弦及词元支持评分，在内部前10位执行事实支持保护和多证据增量分配，按现有请求数量返回原文，默认5条。单文书批量关联共享词元统计，单原段查询使用相同排序算法。[文书候选池](retrieval/doclingrag/rag.py) · [综合重排序与事实分配](retrieval/doclingrag/rag_rank.py)

## 5. 证据核验与拒答

核验先按问法确定所需的证据类型和事实约束。普通关键词查询按词项覆盖及来源、短语等条件过滤。结构化问题按照对应规则读取候选原文、标题、记录断言和表格单元格。命中片段去重后按入口上限输出，默认最多 5 条，可设为 1–20。

| 问法 | 放行条件 | 应拒答的典型情况 |
| --- | --- | --- |
| 编号对应地点或字段 | 编号能唯一归到一份材料的一条记录，回答片段可在同一记录的另一段。字段值须唯一，并保留来源和原文核对。 | 正文与附录引用混淆，编号归属冲突，或同一记录有互相矛盾的字段。 |
| 表格金额、状态或角色 | 同一表格行的正确列同时支持编号、阶段、金额或状态等要求。 | 从另一行或表头文本拼接结论，列归属错误，或状态存在冲突。 |
| 诉请、判项、法院事实、银行流水 | 材料类型、文书标题和叙述语境能支持题目限定的来源和动作。 | 用当事人诉称回答法院认定，用裁判叙述冒充银行流水，或用拟议、指令、否定描述证明已执行。 |
| 付款、收款、赔偿、账户或领款角色 | 同一笔交易的局部证据能支持动作、参与方、方向以及题目要求的金额、用途和时间。相邻分句可提供补充信息，代词归属须有明确先行词。 | 混淆指示人、付款人、账户持有人及实际领款人，或把不同交易的分句连成一笔。 |
| 同额多笔放款 | 问句未限定单笔日期或次序，并且同一材料能分别证明各笔的放款人、金额、收款人及实际放款，日期或日期区间可区分且互不重叠。 | 同一笔的收款人互相冲突，时间缺失或重叠，或问题已锁定某一笔。 |

核验可在编号唯一归属等受限场景内补回普通候选遗漏的答案段。它也能拒绝已经进入前 40 的相似片段。真实案例中的一道角色留出题要求确认实际领款人，现有依据只支持银行取款行为，最终输出空数组。原始 CJRC 题标保留作对照，法院认定口径将该题标为无答案。[结构化核验](retrieval/doclingrag/evidence_v2.py) · [裁判事实核验](retrieval/doclingrag/judgment_facts.py) · [交易绑定](retrieval/doclingrag/transaction_facts.py) · [案例与题标](retrieval/reports/cjrc-current-replay.md)

## 6. 接口与案卷范围

| 入口 | 输入 | 输出 |
| --- | --- | --- |
| `build` | 原材料目录、新 SQLite 路径，可选 `--manifest`、`--threads` | 文件量、片段量，授权建库还返回 `scope`。 |
| `query` | SQLite、单条问句或按行输入，可选来源及返回上限 | `--json` 或逐行模式返回证据数组，字段为 `source`、`position`、`pages`、`text`。无证据时为 `[]`。 |
| `evaluate` | SQLite、UTF-8 JSONL 题集 | 候选 Recall、最终 Recall、命中率、片段精确率、无答案误召回及逐题结果。 |
| `serve` | 授权索引及 `LOCAL_SEARCH_TOKEN`，在 `127.0.0.1` 提供 `POST /search`，请求含 `query` 与可选 `top_k` | `scope` 包括案卷、快照、索引代次。`results` 包括文档 ID、版本、路径、原文及定位。无证据时 `results` 为空数组，`scope` 仍返回。 |

每个 HTTP 服务实例绑定一份索引。通过 Bearer 校验后，从同一个 SQLite 读事务取得索引代次与证据结果。输入非法、未授权、索引错误和成功拒答有各自的协议状态。SQLite 包含原文和案卷信息，按原材料的访问范围管理。版本切换时，调用方使用同一次建库返回的 `index_generation` 绑定结果。[本机协议](retrieval/doclingrag/http_search.py) · [版本绑定](retrieval/doclingrag/provenance.py)

待核 DOCX 工作流可在独立运行目录消费这条链路。`document build` 保留原材料结构 JSON 并建库，`document associate` 把模型标记的待核段落与案卷证据关联，`document verify` 把授权片段交给 Harness 做二次核验。核心证据检索本身由本地模型和确定性核验规则完成。[文书核验工作流](document_review/README.md)

## 7. 验收、延迟与问题定位

| 指标 | 定义 | 四组真实文书门槛 |
| --- | --- | --- |
| 最终 Recall@5 | 对有答案题，按题计算已命中金标引文数除以该题金标数，再对正题取宏平均。命中需匹配材料、完整归一化引文及已标注的 PDF 页码。 | 严格大于 95% |
| 片段精确率 | 正确返回片段数除以全部返回片段数。 | 至少 95% |
| 无答案误召回 | `relevant` 为空的题，只要返回任一片段就计一次误召回。 | 0 |
| P95 | 模型预热后，在单进程、单并发、按案限定来源的 CLI 检索上逐题测墙钟耗时，使用最近秩分位数。两套题标共用同一次检索计时。 | 总体与各组均不超过 20 ms |

四组题集为 v17、v18、v19 和 v19 角色留出组，共 116 题。原始口径为 62 道有答案题和 54 道无答案题，法院认定口径为 61 道有答案题和 55 道无答案题。门禁核对题标、索引与模型指纹。任一口径有指标超限，退出 1。数据或运行错误退出 2，通过退出 0。`evaluate` 还提供候选阶段指标，用于区分候选覆盖和最终核验损失。[评分实现](retrieval/doclingrag/evaluate.py) · [双口径门禁](retrieval/tests/cjrc_acceptance.py)

| 运行记录 | 原始 CJRC Recall@5 | 法院认定 Recall@5 | 无答案误召回（原始 / 法院） | 总体 P95 |
| --- | ---: | ---: | ---: | ---: |
| 最终版连续 12 轮正式门禁 | 98.39% | 100% | 合计 0/648、0/660 | 8.04–11.02 ms |
| 默认建库端到端验收，现有索引 | 98.39% | 100% | 0/54、0/55 | 8.49 ms |
| 默认建库端到端验收，从 98 份 DOCX 重建 | 98.39% | 100% | 0/54、0/55 | 5.54 ms |

两套索引各有 535 个片段。连续验收的最高分组 P95 为 12.88 ms，角色留出组范围为 7.03–10.77 ms。历史有一轮角色留出组为 24.48 ms。固定 CPU 的对照实验验证了竞争负载可触发同类超限。20 ms 门槛及实测只对应上述 CLI 条件。HTTP 重排、进程冷启动、更大语料和并发场景需要各自的测量数据。精确向量扫描成本随扫描片段量增加。[连续验收](.work/regression/cjrc-stability-b7xb7tgn/combined-summary.json) · [DOCX 重建报告](.work/regression/cjrc-rebuild-75m33bwr/cjrc-rebuild-acceptance.json) · [CPU 对照](.work/regression/cjrc-latency-trace-rjluywab/conditions.json)

| 异常 | 先核对的证据 |
| --- | --- |
| 完整引文未形成片段 | 原件、解析页、表格行或文本边界、出处信息。优先用原件重建与现有索引对照。 |
| 候选中找不到金标 | 检查来源、完整编号或引号限制，再分别看词法、语义及融合候选。编号跨段还需检查记录归属。 |
| 候选含金标，最终结果缺失或出现误召回 | 按题核对来源类型、角色、金额、日期、否定状态和冲突处理。存在题标口径争议时，保留原始题标与另定口径，分别评分。 |
| 精确率和召回稳定，只有 P95 超限 | 保留当轮结果，查看总体与分组 P95，按候选、E5 推理和核验分段记录墙钟时间，并结合 CPU 竞争对照。每轮独立计分。 |

## 8. 运行命令

在项目根目录的 Windows PowerShell 中执行。将材料路径和新索引路径替换为实际位置。

```powershell
.\retrieval\evidence.cmd build --corpus 'D:\资料\案卷' --index .\case.sqlite
.\retrieval\evidence.cmd query --index .\case.sqlite --json '这笔勘测费是谁实际支付的？'
.\retrieval\evidence.cmd evaluate --index retrieval/example/demo.sqlite --dataset retrieval/example/cases.jsonl
```

需要 HTTP 检索时，将符合案卷范围的清单传给 `build --manifest`，从受控环境注入 `LOCAL_SEARCH_TOKEN`，然后运行 `serve`。[建库与 HTTP 调用说明](README.md#查询和建库)

```powershell
.\retrieval\evidence.cmd serve --index .\case-versioned.sqlite --port 8765
```

下面三条命令分别运行单独的四组门禁、项目回归，以及从原始 DOCX 默认重建的端到端回归。项目回归和端到端回归分别保留执行目录内的 JSON 报告。重建回归还保留分组建库日志，并校验现有对照索引的指纹。[回归入口](retrieval/tests/run_regression.py) · [重建入口](retrieval/tests/cjrc_rebuild_acceptance.py)

```powershell
& .\parsing\docling-cpu\runtime\python.exe -B .\retrieval\tests\cjrc_acceptance.py
& .\parsing\docling-cpu\runtime\python.exe -B .\retrieval\tests\run_regression.py
& .\parsing\docling-cpu\runtime\python.exe -B .\retrieval\tests\cjrc_rebuild_acceptance.py
```
