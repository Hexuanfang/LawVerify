# 元典与北大法宝 MCP 返回字段

本文记录供应商 MCP 的原始响应字段。字段依据为既有实测样本、官方工具的 `outputSchema` 和产品文档。同一工具的字段值可能为空，案例的结构化裁判段落也会随文书而变化。

两家供应商均提供 MCP 接入说明。[元典 MCP](https://open.chineselaw.com/mcp-config/) · [北大法宝 MCP](https://mcp.pkulaw.com/docs)

## 法条查询

| 供应商与工具 | 返回结构与字段 | 官方文档 |
| --- | --- | --- |
| **元典 · 语义检索** `yuandian_semantic_search_legal_articles` | `results.law_article_list[]`。法条 ID `article_id`、法规 ID `regulation_id`、法规名 `regulation_name`、条号 `article_number`、条文 `content`、时效 `validity_status`、一二级效力 `primary_effect_level` / `secondary_effect_level`、实施日期 `effective_date`、失效日期 `end`、地域 `region` / `location`、文档类型 `document_type`、相关度 `score`、链接 `url`。 | [法条语义检索](https://open.chineselaw.com/api-docs/law_vector_search.html) |
| **元典 · 关键词检索** `yuandian_search_legal_articles` | `results[]`。法条及法规 ID、法规名、条号、法条标题 `article_title`、条文 `content`、格式化条文 `llm_content`、时效、一二级效力、地域、发布日期 `publication_date`、实施日期 `effective_date`、发布机关 `issuing_authority`、发文字号 `document_number`、相关度 `_score`、链接 `url`。 | [法条关键词检索](https://open.chineselaw.com/api-square/11/) |
| **元典 · 单条详情** `yuandian_get_legal_article_detail` | `data`。法条及法规 ID、法规名、法条标题、条号、条文正文、时效、一二级效力、发布日期、实施日期、发布部门 `fbbm`、发文字号 `fwzh`、链接 `url`、分享权限 `share_access` 和过期时间 `share_expires_at`。可按参考日期查询对应版本。 | [法条详情](https://open.chineselaw.com/api-square/13/) |
| **北大法宝 · 语义检索** `search_law_articles` | `result[]`。法规 ID `gid`、法规名 `law_title`、条号 `article_number`、中文条号 `article_label`、条文原文 `article_content`、发文字号 `doc_no`、时效 `timeliness`、效力 `effectiveness`、制定机关 `issue_department`、公布日期 `issue_date`、施行日期 `implementation_date`、法规库 `library`、法宝链接 `citation`。 | [法规与法条语义检索](https://mcp.pkulaw.com/docs?doc=3836b0ee-676a-43bb-b2a0-89826017910a) |
| **北大法宝 · 关键词检索** `search_law_articles_by_keyword` | `items[]`。法规名、条号、中文条号、完整条文 `article_content`、关键词命中片段 `fulltext_snippet`、文号 `document_no`、时效、效力、制定机关、法规类别 `category`、公布日、施行日 `implement_date`、中央或地方库别 `scope`、法规版本 `gid`、结构化引注 `citation`。另有 `total_count`、`has_more`、`next_cursor`。 | [法规与法条关键词检索](https://mcp.pkulaw.com/docs?doc=df85f5c9-5bca-43d1-ad55-0a52017db1ae) |
| **北大法宝 · 精准取条** `get_law_article` / `get_law_articles_by_range` | 单条返回法规名、条号、中文条号、完整条文、文号、时效、效力、制定机关、法规类别、公布日、施行日、库别、版本 `gid` 和 `citation`。连续取条还返回 `items[]` 和未命中的 `missing_article_numbers`。 | [精准查找法条](https://mcp.pkulaw.com/docs?doc=8204b7ff-1a08-4f22-91dd-acb99ae58c04) |

法宝关键词检索和精准取条的 `citation` 对象可包含修订版本标签 `version_label`、条文锚点 `anchor_id`、定位链接 `url` 和规范中文引注 `format_chinese`。法条语义检索的 `citation` 是链接字符串。[关键词检索](https://mcp.pkulaw.com/docs?doc=df85f5c9-5bca-43d1-ad55-0a52017db1ae) · [精准查找法条](https://mcp.pkulaw.com/docs?doc=8204b7ff-1a08-4f22-91dd-acb99ae58c04)

## 案例查询

| 供应商与工具 | 返回结构与字段 | 官方文档 |
| --- | --- | --- |
| **元典 · 语义检索** `yuandian_semantic_search_cases` | `results.document[]`。案例 ID `scid`、标题 `title`、案号 `case_number`、法院 `court_name`、法院层级 `court_level`、省市 `province` / `city`、案由 `cause_of_action` / `anyou`、案件类别 `case_category`、文书类型 `document_type`、审判程序 `trial_procedure`、裁判日期及年份 `decision_date` / `decision_year`、案例库 `db`、权威来源 `authority`、段落名 `para_name`、整理内容 `content`、相似度 `score`、链接 `url`。 | [案例语义检索](https://open.chineselaw.com/api-docs/case_vector_search.html) |
| **元典 · 关键词检索** | 命中数和案例列表。可返回案例标识、标题、案号、法院、地域、案由、案件类别、文书类型、裁判日期，以及命中片段或裁判要旨。普通案例和权威案例分别提供返回格式。 | [普通案例关键词检索](https://open.chineselaw.com/api-docs/rh_ptal_search.html) · [权威案例关键词检索](https://open.chineselaw.com/api-docs/rh_qwal_search.html) |
| **元典 · 案例详情** `yuandian_get_case_detail` | `data[]`。除案例 ID `case_id`、案号、法院、案由、日期等题录外，可返回文书正文 `content`、当事人 `parties`、诉讼记录 `litigation_record`、基本案情 `case_basic_facts`、查明事实 `established_facts`、证据摘要 `evidence_summary`、辩护摘要 `defense_summary`、争议焦点 `focus` / `issues`、法院说理 `court_reasoning`、裁判结果 `judgment_result`、援引法条 `applied_laws`、法官 `judge[]`、律师及律所 `lawyer[]`，以及结构化段落 `section` 和关联案号 `related_case_numbers`。 | [案例详情](https://open.chineselaw.com/api-docs/rh_case_details.html) |
| **北大法宝 · 语义检索** `search_cases` | 分成 `authoritative_cases[]` 和 `ordinary_cases[]`。两组都可返回标题 `title`、案号 `case_number`、案例 ID `gid`、链接 `url`、文书类型 `doc_type`、案件类型 `case_type`、法院 `courthouse_name`、日期 `decision_date`、案由 `cause_of_action`、本院查明 `ascertain`、本院认为 `identified`、裁判结果 `referee_result`、参照级别 `case_grade` 和案例内容 `content`。 | [司法案例语义检索](https://mcp.pkulaw.com/docs?doc=6c681f58-4f11-4e0c-98ec-cd6252dfe486) |
| **北大法宝 · 关键词检索** `search_cases_by_keyword` | `items[]` 加 `total_count`、`has_more`、`next_cursor`。案例项可含标题、案号、法院及层级、审结日期、案由路径、审理程序、文书类型、参照级别、当事人、法官、代理人、诉讼请求、辩方观点、争议焦点、审理经过、本院查明、本院认为、裁判依据 `referee_basis`、裁判主文 `judgment_result`，以及罪名、刑罚、标的额、指导案例编号、`gid` 和 `citation.url`。整篇裁判文书通过链接查看。 | [司法案例关键词检索](https://mcp.pkulaw.com/apis/1953322019781218304) |

## 核对依据

- **实测响应**覆盖元典的法条语义检索、法条详情、案例语义检索和案例详情，以及北大法宝的案例语义检索。
- **字段定义**来自两家官方 MCP 的 `tools/list` 返回的 `outputSchema` 和产品文档。元典官网部分文档展示开放 API 的字段名，例如 `ftid`、`fgid`。上表中已标明的元典英文键名以项目连接的 MCP 响应和工具定义为准。[元典接口目录](https://open.chineselaw.com/api-square/?categoryId=13)
