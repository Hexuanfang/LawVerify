# 专项核验能力与取源参考

**当前 HTTP 调用统一使用 POST /v2/verify。** 以下内容保留为历史专项契约、法源状态和取源边界的参考。旧业务路由、专项分发与跨请求结果缓存已退役，前端按[统一接口](service-api.md)提交轨道、阶段、文书片段和证据。元典及北大法宝由 Harness 在识别到明确引用时内部调用。

## 历史专项接口说明

本节记录原内部专项的封装。下方 v1 请求、响应及脚本示例供查档。操作者通过 `[service].review_profile` 配置已评审规则、已核事实锚点、案例标注及外发许可。现行 HTTP 核验由服务端绑定案卷快照。[公共接口约定](service-api.md#请求字段) · [专项配置示例](../examples/review-profile.example.json)

## 通用封装和调用顺序

请求固定为 `schema_version`、`snapshot`、`input` 三个字段。路径中的操作名决定 `input` 的字段。响应返回 `schema_version`、`snapshot`、`operation`、`result`。HTTP `200` 的业务拒绝、缺配置和不完整结论在 `result` 内表达。

下面使用随项目提供的合成快照，展示未触发类案比较时的完整请求和响应。

请求 `POST /v1/review/case-comparison`

```json
{
  "schema_version": 1,
  "snapshot": {
    "case_id": "synthetic-payment",
    "snapshot_id": "payment-demo",
    "document_version": "draft-v1",
    "parse_version": "parse-v1",
    "rule_version": "requirements-v1"
  },
  "input": {"trigger": "none"}
}
```

响应 HTTP `200`

```json
{
  "schema_version": 1,
  "snapshot": {
    "case_id": "synthetic-payment",
    "snapshot_id": "payment-demo",
    "document_version": "draft-v1",
    "parse_version": "parse-v1",
    "rule_version": "requirements-v1"
  },
  "operation": "case-comparison",
  "result": {
    "status": "NOT_REQUESTED",
    "coverage": {"performed": false},
    "candidates": []
  }
}
```

旧专项中的 `statute` 和 `case-citation` 使用各自的明确引用输入。`reasoning`、`recalculate`、`applicability` 和已触发的 `case-comparison` 曾使用同一上下文中已复核案卷结果的 `run_id`，旧缓存按写入顺序保留最近 64 条记录。现行核验在同一次 `/v2/verify` 请求内完成编排，调用方直接从响应获取完整结果。

以下 PowerShell 命令记录旧调用方式。当前服务对该路径返回 HTTP 404。

```powershell
$body = @{
  schema_version = 1
  snapshot = $verify.snapshot
  input = @{ argument_id = 'payment-argument'; run_id = $verify.run_id }
} | ConvertTo-Json -Depth 8 -Compress
Invoke-RestMethod -Uri 'http://127.0.0.1:8766/v1/review/reasoning' -Method Post `
  -Headers $headers -ContentType 'application/json' -Body $body
```

## 各操作的请求与响应

下列示例只展示 `input`，调用时放在通用封装内。除另有说明，ID 和版本字符串最长 160 字符。

二审卷宗承继与材料版本生成由上游案卷系统负责。当前 Harness 的上诉期限检查读取已交接的授权原判和送达回证。[上诉期限复算试点](service-api.md#上诉期限复算试点)

### `POST /v1/review/statute`

```json
{"law_id":"contract-law","name":"中华人民共和国合同法","provision":"第一百零七条","mode":"quote","text":"当事人一方不履行合同义务或者履行合同义务不符合约定的，应当承担继续履行、采取补救措施或者赔偿损失等违约责任。","event_date":"2019-06-01"}
```
必填 `law_id`、`name`、`provision`、`mode`、`text`。`name` 最长 256 字符，`provision` 最长 96 字符，`text` 最长 4000 字符。`mode` 为 `quote`、`excerpt` 或 `paraphrase`。`version` 和 `YYYY-MM-DD` 格式的 `event_date` 可选，历史核验建议提供已确认的事实日期，有明确版本时也可提供版本标识。

读取 `result.source_status`、`result.citation.status` 和 `result.temporal_status`，分别判断材料定位、引文一致性及日期区间状态。定位成功为 `LOCATED`，另有 `NOT_CONFIGURED`、`ACCESS_DENIED`、`TIMEOUT`、`RATE_LIMITED`、`SOURCE_UNAVAILABLE`、`NOT_FOUND`、`IDENTITY_MISMATCH`、`PROVISION_NOT_FOUND`、`VERSION_NOT_AVAILABLE`、`AMBIGUOUS_VERSION`、`AUTHORITATIVE_DETAIL_REQUIRED` 等状态。MCP 调用结果可含 `providers`，每项记录 `provider`（`yuandian` 或 `pkulaw`）和 `status`。

定位成功时还返回 `law_id`、`name`、`provision`、`source` 和 `citation`。`source` 含 `authority`、`url`、`version`、`locator`、`effective_from`、`effective_until`；实时来源可附 `provider` 和 `source_id`。日期字段为 ISO 日期或 `null`。已确认区间包含施行日，失效日或新版替换日为右开边界。结束日期为 `null` 时结合 `temporal_status` 判断是否缺乏已证实的时间窗口。

| `temporal_status` | 含义 |
| --- | --- |
| `EVENT_DATE_UNKNOWN` | 请求未给事实日期 |
| `HISTORICAL_WINDOW_UNKNOWN` | 可引用来源的效力日期仍无法完整确认 |
| `OUTSIDE_DOCUMENTED_WINDOW` | 所给日期超出已确认区间 |
| `TRANSITION_REVIEW_REQUIRED` | 日期落入区间，且版本标有过渡审查要求 |
| `WITHIN_DOCUMENTED_WINDOW` | 日期落入已确认区间；个案规则条件另见 `applicability` |

引用判定共用 `citation.status` 和 `citation.spans`。状态包括 `VERIFIED_QUOTE`、`VERIFIED_PARAPHRASE`、`REVIEW_PARAPHRASE`、`REVIEW_EXCERPT`、`QUALIFIER_OMITTED`、`AMBIGUOUS_LOCATION`、`QUOTE_MISMATCH`。已引类案还可返回 `DISPOSITION_MISMATCH`。`spans` 每项包含 `start`、`end`、`quote`、`unit`，偏移相对于所定位的正文段，按 Unicode 码点计数，零起点、左闭右开。`quote` 比较忽略空白字符。节引须保留已登记限定词，多段引文使用 `…` 或三个以上连续英文句点分隔。转述须匹配已核准表述，`VERIFIED_PARAPHRASE` 返回作为依据的原文段。

### `POST /v1/review/case-citation`

```json
{"case_number":"（2024）京01民终123号","mode":"quote","text":"驳回上诉，维持原判。","part":"disposition"}
```
案号在这里用于演示请求格式。`case_number`、`mode`、`text`、`part` 必填，`court` 和 `version` 可选。`mode`、`text` 规则同法条引证。`part` 为 `reasoning`（裁判理由）或 `disposition`（判项）。外部案例的 `source_type` 为 `EXTERNAL_CASE`，同时返回 `case_number` 和 `source_status`。可核到所需段落时附 `court`、`case_status`、`source`、`part`、`citation`、`comparability`，当前 `comparability` 为 `NOT_ASSESSED`。有来源但缺指定段落时为 `REQUESTED_PART_NOT_AVAILABLE`。配置为本案裁判时返回 `CASE_FILE`，并以 `CASE_FILE_CHECK_REQUIRED` 或 `CASE_FILE_NOT_AVAILABLE` 表达本案材料状态，`citation` 为授权证据片段或 `null`。

### `POST /v1/review/reasoning`

```json
{"argument_id":"payment-argument","run_id":"example-run-id"}
```
`argument_id`、`run_id` 必填，服务读取 `arguments` 及 `facts`。result 含 `argument_id` 和状态 `NOT_CONFIGURED`、`REVIEW_REQUIRED` 或 `NO_CONFIGURED_GAP_FOUND`。已配置时还返 `facts` 及 `issues`，问题含 `node_id`、`reason`，以及相关依赖或事实。常见 `reason` 为 `MISSING_PREMISE`、`FACT_NOT_SUPPORTED`、`CYCLE_REVIEW_REQUIRED`、`PREMISE_NOT_READY`。事实记录以 `fact_id` 和 `status` 为核心，并可附 `check_id`、`anchors` 或 `value`。事实状态为 `VERIFIED`、`FACT_NOT_CONFIGURED`、`CHECK_NOT_RUN`、`ANCHOR_MISMATCH`、`CONFLICT` 或 `EVIDENCE_INSUFFICIENT`。

### `POST /v1/review/recalculate`

```json
{"calculation_id":"interest-1","run_id":"example-run-id"}
```
`calculation_id`、`run_id` 必填。服务使用已审核的 `calculations` 口径及 `facts` 绑定的 `principal`、`annual_rate`、`starts_on`、`ends_on`、`currency`、`asserted`。已加载口径时返回 `calculation_id`、`rule_version`、`facts`、`missing`。相关结果状态为 `NOT_CONFIGURED`、`REVIEWED_RULE_REQUIRED`、`INPUT_REQUIRED`、`CURRENCY_MISMATCH`、`INVALID_PERIOD`、`MATCH` 或 `DIFFERENCE`。

已完成的结果含 `currency`、`method`、`interval`、`days`、`day_basis`、`rounding`、`minor_units`、`computed`、`asserted`、`difference`。`method` 为 `simple_interest_actual_days`，按实际天数单利计算，起日包含、止日排除；`day_basis` 可为 360、365 或 366。年率 5% 在事实配置中以 0.05 表达。`computed`、`asserted`、`difference` 为十进制字符串，差额等于复算值减文书主张值。

### `POST /v1/review/applicability`

```json
{"rule_id":"rule-1","run_id":"example-run-id"}
```
`rule_id`、`run_id` 必填。服务用 `applicability` 和 `facts` 核对已审核规则版本、事件日期事实、要件、例外、唯一适用区间及同版法条出处。审查需要过渡依据时也会返回其校验结果。

| `result.status` | 调用方关注的信息 |
| --- | --- |
| `RULE_NOT_COVERED`、`RULE_NOT_APPROVED` | 检查服务端覆盖范围、评审状态及快照规则版本 |
| `PREREQUISITES_REQUIRED`、`FACT_DATE_NOT_VERIFIED`、`INVALID_EVENT_PERIOD` | 读取 `facts`、`blocked_facts`（如有）和日期事实 |
| `AMBIGUOUS_RULE_WINDOW`、`NO_APPROVED_RULE_WINDOW` | 检查批准的时间区间是否唯一覆盖整个事件 |
| `CITATION_REQUIRED`、`TRANSITION_AUTHORITY_REQUIRED` | 读取 `citation`、`transition_authority`（如有）以定位原文与过渡依据缺口 |
| `REVIEWED_EXCEPTION_TRIGGERED`、`RULE_CONDITIONS_NOT_MET`、`REVIEWED_RULE_MATCH` | 本次受控规则的结果，可附 `exception_facts` 或 `mismatched_facts` |

进入已审核规则后，响应带 `rule_id`、`rule_version`、`facts`；时间或来源核对阶段可附 `period`（`first`、`last`）、`citation` 和 `transition_authority`。

### `POST /v1/review/case-comparison`

```json
{"trigger":"requested","issue_id":"issue-1","run_id":"example-run-id"}
```
`trigger` 为 `none`、`requested` 或 `document_assertion`。后两种须提供 `issue_id` 和 `run_id`；`document_assertion` 还要求经配置的正文锚点可回切。服务使用 `comparisons` 中批准的正向与反向公开查询词，且关联的事实和规则须先通过核验。

`result.status` 为 `NOT_REQUESTED`、`ISSUE_NOT_CONFIGURED`、`ASSERTION_NOT_VERIFIED`、`FORMAL_PREREQUISITES_REQUIRED`，或正式 MCP 比较的 `PARTIAL`、`DETAIL_COMPARISON_REQUIRED`、`COMPARED_IN_REVIEWED_SCOPE`。已发起法源查询时可见 `issue_id`、`rule_id`、`coverage`、`search_leads`、`candidates`。`coverage.directions` 分别报告 `supporting`、`adverse` 的状态和供应商结果；`coverage.detail_checks` 记录详情回查。`search_leads` 中 `CANDIDATE_ONLY` 表示搜索线索，字段可含案号、法院、链接及方向。实际对照的 `candidates` 列出 `same`、`differences`、`undetermined`、`limitations`，并可回查裁判理由及出处。

## 元典与北大法宝 MCP

在 `[legal_mcp]` 下可分别配置两家供应商的 `*_law_url` 和 `*_case_url`。元典两个字段均支持统一入口 `https://open.chineselaw.com/mcp`，也可各自使用专用入口。北大法宝法条走 `mcp-law-search-service`，案例走 `mcp-case-search-service`。服务只接受对应供应商的受支持 HTTPS 入口。

正式启动的服务通过两家 MCP 取回法条和裁判文书。默认先查元典；超时、未命中或没有足以复核的正文时，在预算内尝试北大法宝。可在 `[legal_mcp]` 将 `primary` 改为 `pkulaw`。凭据分别通过 `YUANDIAN_MCP_TOKEN` 和 `PKULAW_MCP_TOKEN` 注入，正式服务的缺凭据和失败结果不会转用测试快照。法条发名称和条号，已引类案发案号，争点检索只用操作者在 `comparisons.public_queries` 预置并核准外发的公开词，不拼接案卷正文。查询返回的候选与版本、法条或判项原文分别核实，只有摘要时保留为候选。

元典用法名和条号直查法条详情，可附参考日期。直查版本与显式请求不符时，再按候选 ID 回查详情。北大法宝的已引用类案走官方 `mcp-case` 精确案号检索，类案线索仍走配置的语义案例入口。已引用类案须匹配案号、所要求的法院与版本，并能回查来源链接和所需裁判段落。缺段、标记为截断或只有搜索摘要时转入缺详情或供应商回退。响应 `providers` 记录供应商和状态，出处附供应商及来源 ID。精确法条、指定版本、北大法宝精确案号、摘要与截断边界由 `test_legal_mcp.py` 覆盖。[元典法条详情](https://open.chineselaw.com/api-square/13/) · [北大法宝案例关键词检索](https://mcp.pkulaw.com/apis/1953322019781218304)。

## 二审卷宗

`operation=appeal`，输入 `document_type`（`appeal` 或 `appeal_response`）、`requests`（每项含 `request_id`、`decision_id`）和 `party_ids`。读取 `appeal` 配置中的一审同案材料、当前新增材料、原审判项证据和送达凭证。复用须匹配当前授权材料 ID 及版本。存在过期、撤权、无锚点或缺送达的项时分别返回原因，已完成的独立项仍返回。服务记录每一方的确认送达日期；确定截止日需要经评审的期限规则，当前入口不推算。

## 法条引证

`operation=statute` 接收 `law_id`、`name`、`provision`、`mode`（`quote`、`excerpt`、`paraphrase`）和 `text`，可加 `version`、`event_date`。服务按身份、精确条款及版本使用 MCP 取源，`statutes` 快照用于固定测试。只有已核准正文可形成引文；转述限已审定表述，节引限保留限定词的逐段原文。返回引用判定、定位和历史版本查核状态；版本覆盖只是时间线证据，个案适用另行审查。[最高人民法院关于民法典时间效力的规定](https://www.court.gov.cn/shenpan/xiangqing/282051.html)

元典条文详情显示失效或已被修改且缺结束日期时，在现有 MCP 时限内补查历史索引。补查只使用已命中的公开法条名称、条号和供应商正文。法条 ID 和法规版本 ID 都一致、日期有效且无冲突时，才将区间写入现有 `effective_from` 和 `effective_until` 字段。区间包含施行日，失效当天已在区间外。补查未命中、超时或时间字段冲突时，引文仍可独立核对，历史窗口维持待确认。`test_legal_mcp.py` 覆盖生效日、失效日前一日、失效日以及版本不匹配、字段冲突和超时。[元典法条语义检索字段](https://open.chineselaw.com/api-docs/law_vector_search.html)

请求仅填写法规基本名称时，允许元典全名末尾带年份及“修正”或“修订”字样，具体版本仍以供应商返回的 ID 和已核实日期区间为准。请求中写明的版本标签仍须匹配。`test_legal_mcp.py` 覆盖基本名称、年份修订标签、明确指定的不同年份和“试行”后缀。

### 北大法宝历史法条补查

对带事实日期或版本的整条法条请求，既有北大法宝检索缺少所需的原文、版本或完整日期时，在同一请求预算内用现有北大法宝凭据调用官方 `pkulaw-statute-history/mcp`。无日期或指定版本时，仅在既有检索已命中缺效力区间的历史法条时补查。两家供应商按原配置排序。有事实日期且第一来源仅核到原文、历史窗口未知时，继续尝试另一来源并保留可回查的初次结果作为降级结果。

整法版本链和条文快照以同一 `gid` 关联，并核对法规名称、版本引用和该版本实际条号。显式版本可使用已返回的版本标识或沿革工具的唯一版本引用。日期取版本的施行日和明确记载的取代日，或该版本有明确废止依据时的废止日。新版施行日不计入旧版本区间。法规库单卡、只有后继法、施行日未知、时间字段冲突、条文缺失或合并截断均不用于证明完整历史窗口。条号变更时，可核使用方引用的当版条号；历史条号反查只采纳所指版本的独立快照。

沿革工具确认该版缺少条文快照时，如果同名版本链能唯一定位请求日期或指定版本，则在同一时限内经北大法宝 `mcp-fatiao` 精准回查一次。仅在回包的法规名称、当版条号和 `gid` 一致，且回包施行日与版本链无冲突时，使用其原文和版本链的日期。没有唯一版本、已经超出请求日期所对应的区间，或精确工具返回其他版本时，继续按原有缺证规则处理。`test_legal_mcp.py` 覆盖历史快照缺失、精准回查的版本匹配和日期冲突。[北大法宝 MCP 接入指南](https://mcp.pkulaw.com/docs?doc=mcp-integration)

沿革不可用时保留既有原文及其可核状态，缺原文继续回退。此次只扩充既有 `/v1/review/statute` 的法条取源，沿用现有日期、版本字段和状态。固定回包由 `test_legal_mcp.py` 覆盖换版与日期边界、历史条号、显式版本、缺字段和供应商失败。北大法宝已通过公开法条的真实 MCP 日期及版本复验，样本和超时边界见[验收记录](extension-acceptance.md#北大法宝真实-mcp-联调结果)。[北大法宝 MCP 服务参考](https://mcp.pkulaw.com/docs)

## 已引用类案核对

`operation=case-citation` 接收 `case_number`、`mode`、`text`、`part`（`reasoning` 或 `disposition`），可带 `court`、`version`。服务经 MCP 精确回查身份与相应原文段，`cases` 快照用于固定测试。仅有摘要时保存寻址状态；裁判理由不能替代判项原文。`case_file_citations` 里的本案裁判交给本案材料核验。引文核对的结论与类案可比性保持独立。

## 论证与数额复算

`operation=reasoning` 接收 `argument_id`、`run_id`，按服务端 `arguments` 中的节点及依赖列出缺前提、事实缺支持和循环引用。输出检查项和锚点，价值评价节点可作为背景保留。

`operation=recalculate` 接收 `calculation_id`、`run_id`。在服务端 `calculations` 里找到已评审的数值口径，通过 `facts` 取得同次 E01 已核并绑定原文的金额、年率、起止日、币种和文书主张值。仅实现经配置的实际天数单利复算，返回输入、版本、舍入和差异，缺任何必要输入时仅返回缺口。本计算不选择法定利率或期限。

## 个案规则试点

`operation=applicability` 接收 `rule_id`、`run_id`。服务只执行 `applicability` 中版本匹配且经评审的规则。事实日期、要件及例外均须来自绑定当前快照的核验结果。按事实起止匹配唯一批准窗口，并复核对应法条引文。跨版本或需要过渡审查的情况必须有该窗口的专门过渡依据。匹配结果仅限当前复核规则、要件与快照。

## 按争点比较类案

`operation=case-comparison` 接收 `trigger`（`none`、`requested`、`document_assertion`）；发起时还须给 `issue_id`、`run_id`。未触发直接结束。正文触发须能从服务端快照回切相关主张。服务按 `comparisons` 中的授权案例范围做正反向查询，使用已核事实、法条和具体裁判段落分别列出相同、不同与待确认之处。缺命中只说明配置范围内未发现，权限错误、超时和详情不足继续显示为局部未覆盖。检索到的候选不覆盖文书已引案例的核对结果。[最高人民法院类案检索指导意见](https://www.court.gov.cn/fabu/xiangqing/243981.html)

正式 MCP 模式使用 `comparisons.public_queries.supporting` 和 `comparisons.public_queries.adverse` 搜索。具备 `case_annotations` 时，用匹配案号、法院和版本的已审标注配合实时取得的裁判理由做对照。标注以案号为键，包含 `court`、`version` 和 `issues`，每个争点写明 `direction`、`facts` 及可选 `limitations`。每次最多复查一条正向和一条反向候选的详情，其他命中仅显示为待核线索。

每家供应商每次检索最多向类案比较返回 3 条带案号的候选。元典语义检索读取 `results.document`，北大法宝同时读取权威和普通候选；跳过空案号和重复案号，并保留供人工回查的链接。供应商明确报告工具失败时保留失败状态。以 `test_legal_mcp.py` 的协议回包覆盖嵌套候选、无案号、重复案号与工具失败。


