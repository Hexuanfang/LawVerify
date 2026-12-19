# Harness HTTP 接口

业务入口为 **POST /v2/verify**。调用方一次提交案件轨道、程序阶段、文书片段和首轮证据。Harness 自动完成事实核对、按缺口最多三轮补检及法条和案例核对，然后返回总结果和可回查的引用关联。默认同步返回 JSON，也可按同一请求读取流式进度。每个实例绑定一个授权案卷快照。

## 启动和调试

在项目根目录用 Python 3.13 安装[锁定的服务依赖](../requirements-service.txt)，将服务令牌注入操作系统环境，然后执行：

```powershell
.\.venv\Scripts\python.exe -m evidence_harness serve --config config.toml
```

默认监听 127.0.0.1:8766。打开 [Swagger UI](http://127.0.0.1:8766/docs)，点击 **Authorize** 并输入 HARNESS_SERVICE_TOKEN 的值。Swagger 自动添加 Bearer 前缀。展开 **POST /v2/verify**，用 **Try it out** 修改示例后点击 **Execute**。GET /healthz 无需鉴权，用于进程探活。跨主机调用经受控 HTTPS 网关转发。

POST 使用 Authorization: Bearer <token>、Content-Type: application/json 和 Content-Length。正文为 UTF-8 JSON，最大 1 MiB。服务令牌与模型及检索凭据分开管理。[配置模板](../config.example.toml)

## 流式进度

在同一个 `POST /v2/verify` 请求中设置 `Accept: text/event-stream`，并继续发送现有 Bearer Token 和 JSON 请求体。普通调用和 `text/event-stream;q=0` 返回 JSON。页面用 Fetch 发起 POST，通过 `response.body` 逐段读取，按空行拆分 SSE 帧。浏览器收到终态前连接就结束时，标记该次进度中断。可使用以下方式在终端观察。[Fetch 流式读取](https://developer.mozilla.org/en-US/docs/Web/API/Fetch_API/Using_Fetch#streaming_the_response_body) · [SSE 事件格式](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events#event_stream_format)

```powershell
curl.exe --no-buffer http://127.0.0.1:8766/v2/verify `
  -H "Authorization: Bearer $env:HARNESS_SERVICE_TOKEN" `
  -H "Content-Type: application/json" -H "Accept: text/event-stream" `
  --data-binary '@examples/verify-document.json'
```

每条 SSE 的 `data` 是一个 JSON 对象。以下三类事件都提供 `seq`（从 1 递增）、`run_id`、`elapsed_ms`（从本次流式处理开始计时）。

| 事件 | 展示含义 |
| --- | --- |
| `progress` | `stage` 和 `state` 表示受理、片段、模型拆解、首判、复判、补检或法源核对。批量事件可附 `fragment_id`，共享模型调用附 `fragment_count`。 |
| `result` | `result` 为同一次核验的完整 JSON。业务 `INCOMPLETE` 及批量单项失败也在此事件返回。 |
| `error` | 开流后发生整单异常，附 `http_status` 和 `error`。开始传输时的 HTTP 状态为 200。 |

首条进度为 `accepted/completed`。片段阶段是 `fragment`，可报告 `started`、`completed` 或 `invalid`。模型调用对应 `model_split`、`model_initial`、`model_reassess`，可报告 `started`、`completed` 或 `failed`。补检 `recall` 按 `scope`（`facts` 或 `reviewed`）分别记录轮次。开始事件的 `query_count` 是该分支当轮逻辑检索词数量，包含可复用回包的查询。完成事件给出 `new_evidence_count`、`affected_claim_count`。法源阶段 `legal_sources` 的 `reference_count` 记录明确引证数量，具体法源异常见终态。阶段完成事件适用时附 `duration_ms`。并行阶段耗时可以重叠。

需要实时查看模型内容时，同时发送 `X-Harness-Model-Output: 1`。该订阅沿用本案模型传输授权，将模型调用改为 SSE，并增加 `progress` 事件的 `stage: model_output`。每次模型调用尝试独立分配 `call_id`，提供 `model_id`、`model_stage`、适用的 `fragment_id` 及 `offset`。`started` 表示发起，`streaming` 提供本次增量 `text`（最多 512 个 Unicode 码点），`completed`、`failed` 表示本次模型响应终止。`offset` 为本次增量的起始码点位置，终止事件为已发出字符总数。客户端可用偏移检测内容缺口。只转发模型实际输出的 `content`，模型输入、系统提示、授权凭据及 `reasoning_content` 不进入进度流。模型输出需完整接收并经原有结构及业务核验后才能形成最终回执。未订阅模型内容时，仍使用既有模型请求模式和只含状态与计数的进度。

鉴权、整单参数、请求限流等早期失败仍使用既有 HTTP JSON 错误。正常连接收到一个终态。挂起期间每 15 秒可收到 SSE 注释保活。慢客户端的进度缓冲有界，终态保留。订阅模型输出时，缓冲发生丢失还会返回 `stream_gap/completed`，其 `dropped_count` 表示丢失的事件数量，接收方也可用模型字符偏移发现丢失的增量。断线后服务继续按当前预算结束核验，届时释放核验并发名额。当前版本无续传或回放。HTTP 客户端及网关部署需保持逐段转发，服务已发送 `X-Accel-Buffering: no`。

## 请求字段

| 字段 | 规则 |
| --- | --- |
| schema_version | 必填，整数 2 |
| track | 必填，litigation 表示诉讼，arbitration 表示仲裁 |
| stage | 必填。诉讼取 first_instance（一审）或 second_instance（二审），仲裁取 final_award（一裁终局） |
| fragment | 必填，文书片段，最多 4000 个 Unicode 码点。在服务实例绑定的授权快照内逐字、唯一回切，偏移相对于该片段 |
| initial_evidence | 必填，最多 20 条，可为空。每条可只给 evidence_id，或提交包含文档 ID、版本、定位及文字的完整片段。服务须能在当前案卷目录回查并核验 |
| snapshot | 可选。给出时须包含 case_id、snapshot_id、document_version、parse_version 和 rule_version，并逐项匹配服务快照。省略时使用实例绑定的快照 |
| event_date | 可选，YYYY-MM-DD 格式的事实日期，用于核对所引法规对应的历史版本和效力窗口 |
| review_check_ids | 可选，单片段顶层或批量元素内的 1–10 个互异检查项 ID。只从当前案卷的已评审目录选择，各检查项原文须完整落在当前片段内 |
| fragment_anchor | 可选，单片段顶层或 `items[]` 元素内 `{ "start": 0, "end": 16 }`，为当前授权快照全文的 Unicode 码点左闭右开坐标。必须显式提供当前 `snapshot`，且区间原文逐字等于 `fragment`。合法重复原句可由坐标区分；指定位置不符时拒绝。省略时继续要求全文唯一命中。 |

[完整请求示例](../examples/verify-document.json)使用合成案卷。单独调试其他案卷时，请换成当前实例授权的文本、证据和快照。

受信 `review_profile` 可提供可选 `case_context`，结构为 `{"case": {"type": "买卖合同纠纷", "side": "被告", "document_type": "答辩状"}, "scope": "full"}`。案件背景还可含 `plaintiff`、`defendant`、`court`、`range`、`stage`、`document_roles`，每项最多 500 字符。`scope` 可为 `full`、`facts` 或 `requests`。该上下文供获准的核验模型理解原文角色、归属和范围，事实支持仍需经过对应证据判断；片段及核验请求继续使用既有字段。

### 版本化补检与独立外发许可

在 `[service].index_generation` 配置授权索引代次。使用 `app/retrieval/evidence.cmd build --manifest` 构建案卷索引时，建库程序校验材料哈希，将索引内容和版本证明一并发布。采用构建结果中 `scope.index_generation` 的值绑定相应实例。`/search` 回包顶层包含 `scope`，其 `case_id`、`snapshot_id` 和 `index_generation` 与绑定值一致。每个 `results[]` 项提供该候选实际的 `case_id`、`document_id`、`document_version`、`path`、`text` 及原有定位字段。证明缺失或不匹配时将对应补检记为失败，保留已完成的证据判断。旧索引需按授权清单重建；没有配置代次时，对需要补检的项直接返回来源证明缺口。

`[case].allow_model_transfer` 只控制 Qwen。`[service].review_profile` 的 `legal_egress` 单独授权 MCP，`statutes` 控制法规，`guiding_cases` 控制公开号指导案例，`external_case_numbers` 列出批准外发的准确案号。默认无外发许可。登记在 `case_file_citations` 的本案案号仍走授权卷内取证。拒绝外发时引证保留 `MCP_EGRESS_NOT_AUTHORIZED` 和对应 `citation_id`。

### 上诉期限复算试点

服务端在 `review_profile` 中配置 `appeal_deadline`，并绑定已确认的上诉状快照。前端继续发送 `track: litigation`、`stage: second_instance` 和现有证据 ID。用 `fragment` 提交快照内唯一、完整的 `上诉期限：待核验`、`上诉期限：待复算` 或 `上诉期限：YYYY-MM-DD` 单行。`initial_evidence` 提供原审裁判及对应受送达人的签收回证，程序从授权原文取值。`event_date` 仍用于法条时点核对。

在 `evidence.claims[]` 中读取 `statement` 为“上诉期限复算”的结果。可复算时，`reason` 给出起算、期满和顺延，`references` 指向原判及回证。缺有效回证时，`missing` 及 `reason` 只提示缺口，`verdict` 为 `INDETERMINATE`。该单行也可作为一个批量 `items[]` 元素。期限项由程序计算，其他模型核验照常使用配置的 30 秒调用上限。[适用范围、字段及用例](unified-verification-spec.md#最小字段和上诉期限试点规格)

### 借款利息复算试点

前端沿用现有请求字段，在 `fragment` 中提交当前授权借款文书中唯一、完整的 `利息合计：待复算`、`利息合计：待核验` 或 `利息合计：1755.62元` 单行，也可作为 `items[]` 的一个元素。`initial_evidence` 提供同一借款的合同及放款还款流水 ID。服务端从授权证据提取本金、固定年利率、实际放款日和已分配的逐笔本金还款，通过 `review_profile.loan_interest` 选取对应快照的计息规则。

在 `evidence.claims[]` 中读取 `statement` 为“借款利息复算”的结果。材料齐备时 `reason` 包含各段本金和天数、复算结果与文书差额。金额有差异时 `verdict` 为 `CONTRADICTED`。缺必要输入时 `reason` 与 `missing` 只报告缺口，`verdict` 为 `INDETERMINATE`。程序复算不调用模型，普通核验的单次模型上限仍为 30 秒。[具体证据字段、范围和验收用例](unified-verification-spec.md#借款利息复算试点)

### 批量核验

同一个 `POST /v2/verify` 也接受 `items`。轨道、阶段、快照和事实日期放在请求顶层，整个批次共用。将顶层 `fragment` 和 `initial_evidence` 换成 `items` 数组，数组支持 1–4 项，每项提供 `fragment_id`、`fragment` 和 `initial_evidence`。`fragment_id` 在同批唯一，最长 160 字符。混用单片段字段和 `items`、空批、超限或重复 ID 时返回 HTTP `400`。[批量请求示例](../examples/verify-batch.json)

批量响应在顶层返回 `summary.total`、`summary.counts`、本次 `run_id` 和共用上下文。`items` 按原顺序返回每个 `fragment_id` 的 `conclusion`、`evidence` 和 `legal_references`。单项输入不合法时，该项标为 `INVALID_INPUT`，并返回 `error`。其他合规项继续处理。

同批片段共用一次 Qwen 首轮调用，取得新增证据的片段在每一轮合用一次复判。对于首轮未通过原文或证据范围校验的片段，服务最多集中补做一次首轮判断。多个批次可同时调用，受 `max_concurrent_requests` 限制。Swagger 的请求及响应下拉菜单可切换「单片段核验」和「同案卷批量核验」。

```powershell
$headers = @{ Authorization = "Bearer $env:HARNESS_SERVICE_TOKEN" }
$result = Invoke-RestMethod -Uri 'http://127.0.0.1:8766/v2/verify' -Method Post `
  -Headers $headers -ContentType 'application/json' -InFile 'examples/verify-document.json'
$result.conclusion
$result.evidence.claims
$result.legal_references.items
```

### 已评审的结构化核验

把[合成案卷的评审配置](../examples/verify-direction-profile.example.json)放入服务端 `[service].review_profile` 路径。该例配套使用 `examples/case.snapshot.example.json` 与 `examples/case.catalog.example.json`。[配套请求](../examples/verify-direction-request.json)或 Swagger 的“已评审检查项”示例都只需提交检查项 ID。评审目录中的快照五个字段必须与服务实例一致，且检查项锚点为已确认的 UTF-16 原文位置。

传入 ID 后，结果中的 `review.checks` 逐项返回文书锚点、来源要求、证据引用和缺口。`review.issues` 可包含已核事实、法源适用和冲突、论证四联表、关联类案及覆盖范围。`review.coverage` 分别汇总四个方向，并单列明确案号的核对状态。`review.diagnostics` 保留结构化证据与工具诊断。调用方可通过同一条记录看到已取得的证据、已核实反证和未完成分支。

已选择检查项的原文锚点须能在授权正文唯一回切，并完整落在提交的片段内。检查项未知、快照不符、原文歧义或越片段时，在该项外部调用前拒绝。批量入口继续处理独立合规项。省略 ID 的调用沿用原有字段、顺序与状态优先级。

通用 `event_date` 继续用于明确法条引证。已评审争点的时效判断另使用能以证据回查的事实时点。类案争点检索只发送已审定的公开检索词，需要 `legal_egress.issue_case_search` 明确列出允许的争点 ID，并与明确引证共享每片段最多 8 个不同逻辑法源查询预算。Qwen 单次调用上限为 30 秒，剩余请求时限更短时取较小值。 [配置字段与核验范围](verification-direction-spec.md#结构化核验运行配置)

## 核验响应

| 字段 | 含义 |
| --- | --- |
| run_id、procedure、snapshot | 本次请求标识、所用轨道及阶段和授权快照 |
| conclusion | 总结论、按证据判断统计的主张数、识别并列出的法源引用数 |
| evidence | 事实核验状态、主张、证据引文、原因、缺项及排除或未处理的原文区间 |
| legal_references | 法源核对状态、逐条关联和未处理原因 |

conclusion.status 可能为 ALL_CHECKED_SUPPORTED（已执行项目获支持或来源已核定）、REVIEW_REQUIRED（有证据缺口、反证或引证待复核）、INCOMPLETE（存在调用、权限或预算限制）、NO_VERIFIABLE_CONTENT（片段没有可核验的事实或明确引证）。

evidence.claims[] 含主张原文和偏移、判断 verdict、检索状态 search_status、缺失项 missing 和 references。references 中有证据 ID、文档 ID、版本、定位、原文及 SUPPORT、OPPOSE 或 CONTEXT 关系。首判覆盖不足或有待核冲突时，服务在剩余预算内按缺口补检，最多三轮。去重后有新增有效证据时，仅复判可能受影响的主张，保留已核支持和反证。查无新证据和检索调用失败分别报告。

legal_references.items[] 每条含 kind、identity、anchor、claim_ids、link_basis、status 和 verification。anchor 在文书片段中定位引证，同句存在事实主张时以 claim_ids 建立关联，其余引证关联到片段。verification 给出来源状态、来源链接、版本和供应商，法条可附生效、失效日期，直接引文另给出核对结果。仅提及法源时核对来源身份。有指导案例编号但缺确切案号时，命中项显示为候选。取源故障记录在 `legal_references.issues[]` 并带对应 `citation_id`，事实风险继续从 `evidence.claims[]` 读取。顶层 `INCOMPLETE` 表示核验范围未完成。偏移均按 Unicode 码点计数，零起点、左闭右开。

`verification.effective_status` 可选，记录已通过来源核对的外部裁判效力。优先采用供应商的独立效力字段，也可依据权威主文中明确写明的终审结论返回 `FINAL`。`verification.source.target_text` 可选，最多 72 个 Unicode 码点，供客户端在该版本的 `source.url` 上定位法条或裁判段落。它取自法源原文，即使正文引文不符也可以返回；引用比对结论和匹配范围仍读取 `verification.citation`。

### 一审请求与答辩专项

P1 的全案事实、跨片段规则及增量回执通过 [文书托管工作流](../../document_review/README.md#p1-全案与历史核验) 交付。目前 `/v2/verify` 请求、单片段/批量响应与 SSE 的公共语义仍沿用本规格。`case_review`、`reuse` 和历史运行标识属于托管文书及桌面回执；在线法源复用限当前托管运行与受信配置。

`litigation / first_instance` 选中 `review_profile.first_instance` 的已评审检查项时，单片段或其批量元素可返回 `review.first_instance`。其中 `checks[]` 含 `check_id`、`anchor`、`filing_type`、`actor`、`role`、`opponent`、`matter`、`verdict`、`code`、`references` 和已确定类型的 `missing_sources`。可确定的类型为 `COMPLAINT`、`DEFENSE`、`COUNTERCLAIM`。角色或处置动作歧义时返回 `ROLE_ACTION_UNCONFIRMED` 并附原文定位。反诉材料未齐时以 `COUNTERCLAIM_MATERIAL_MISSING` 标明缺口。结果粒度为核验项。

买卖货款余额与借款本金余额继续放在 `evidence.claims[]`，可用独立行「货款余额：待核验」或「借款本金余额：待核验」触发。片段中的明确金额可以用同一行格式提交。买卖与借款的要件检查继续读取 `review.issues[].reasoning`，沿用四联表及 `reasons`。配置示例和适用范围见[首版规格](civil-commercial-v1-spec.md#买卖与借款通用规则)。

### 二审与商事仲裁程序专项

单片段的 `review`、批量中对应元素的 `review` 可返回 `appeal_comparison` 或 `arbitration`。请求沿用 `review_check_ids` 选择当前快照内已批准的检查项。专项材料通过现有 `initial_evidence` 提交，并由服务端配置绑定其文档版本、原文和用法。默认按快照及所选检查项决定是否运行。

| 结果 | 字段 |
| --- | --- |
| 两套专项结果 | `status` 为 `COMPLETE` 或 `REVIEW_REQUIRED`。每条 `checks[]` 含 `check_id`、`anchor`、`verdict`、`code`、`references[]`。`anchor` 使用完整文书的 Unicode 码点位置，与现有 `review.checks[].anchors[].codepoints` 对应。材料引文用证据片段内的 Unicode 码点位置。 |
| `appeal_comparison` | `relations[]` 给出原审判项 ID、原文、逐项关系及差异。已核补正带 `superseded` 引文，新请求保留复核条件。上诉期限继续读取 `evidence.claims[]` 的现有专项结果。 |
| `arbitration` | 协议对照输出机构、当事人、约定事项及请求类型。复算输出通知事件日期、规则版本、天数和截止日。异议核对记录可证实的提交、首次开庭顺序，留给律师确认其法律效果。 |

例如，准确转述原判输出 `MATCH`，转述和原审主文方向相反时输出 `MISSTATEMENT`，作者要求改判则输出 `CHANGE_REQUESTED`。已核仲裁范围一致输出 `AGREEMENT_MATCH`，缺协议证据输出 `AGREEMENT_MISSING`，申请与协议中的机构不一致输出 `INSTITUTION_MISMATCH`。缺口与冲突按现有汇总语义进入复核。

服务端配置字段及可验收的合成材料见[首版技术规格](civil-commercial-v1-spec.md#专项配置和输入边界)和[AP、AR 金标](../examples/civil-v1-gold.json)。

### 可选的援引规则结论

当前案卷启用经评审的援引规则时，单片段和批量中成功解析的元素均可返回 `legal_references.citation_policy`。请求继续使用现有字段，`event_date` 填经核实的法律事实发生日。启用方式和验收条件见[法条与案例援引核验规格](citation-policy-spec.md)，可在 `/docs` 查看含援引规则的响应示例。

| 字段 | 含义 |
| --- | --- |
| `rule_version`、`status` | 案卷规则版本和本次援引规则结论，`COMPLETE` 或 `REVIEW_REQUIRED` |
| `items[]` | 以 `citation_id` 关联原文引证，返回 `category`、可用 `role`、`asserted_usage`、逐项状态、`temporal` 时间核对、`reasons`，以及可核实的分类来源和评审理由 |
| `conflicts[]` | 已评审的争点、对应两条引证和依据。优先关系可确定时返回 `PRIORITY_CONFIRMED` 与 `preferred_citation_id`，其余标为 `REVIEW_REQUIRED` |
| `display_order` | 建议展示的引证 ID 顺序，`legal_references.items[]` 继续沿用原文顺序 |

`temporal.status` 记录当前事实时点是否落在给定版本窗口。应用过渡规则时附 `basis` 和 `url`，原法源元数据保留版本及效力日期。未明确事实时点、过渡要件或法律适用范围时提示复核。Qwen 和 MCP 的调用失败继续由 `INCOMPLETE` 反映。

## 错误和兼容性

请求已处理时返回 HTTP 200，使用 `conclusion.status` 和逐项结果识别完成度与风险。HTTP 400 覆盖无效请求、未经授权的证据和原文回切失败。片段未命中快照返回 `FRAGMENT_NOT_IN_SNAPSHOT`，定位不唯一返回 `AMBIGUOUS_SNAPSHOT_FRAGMENT`，批内仅标记对应元素。401 表示令牌缺失或错误，409 表示快照不匹配，413 表示正文超限，415 表示媒体类型错误，503 表示核验并发已满。请求错误返回 `error`。

旧 /v1/verify、/v1/verify-fragment 与 /v1/review/* 已停用。外部调用改为 POST /v2/verify，授权令牌与服务启动方式沿用原配置。独立片段 CLI 仍可使用。 [统一核验规格](unified-verification-spec.md)
