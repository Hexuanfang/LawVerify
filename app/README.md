# 本地证据查询

从本地文档定位可引用的原文。PDF 和图片默认通过 GLM-OCR 按整文件或分批解析，办公原生格式继续使用 Docling 原生结构读取。默认命令行在结构化索引上用 BM25、E5 与 RRF 召回候选，核验后返回原文。HTTP 服务流程使用 MiniLM 重排。详见[默认查询召回复测](retrieval/reports/默认命令行检索召回复测.md)和[历史分组实测与资源开销](retrieval/reports/完整流程CPU实测.md)。

Git 仓库保留源码、测试与资源清单。Windows 离线 Python 运行时、Docling 原生格式读取组件、检索模型和离线 wheel 由本机单独准备，并按下文目录放置。

Docling 上游测试数据与文档示例数据使用独立资源包。新检出仓库后，如需运行上游测试或示例，请按[测试资源恢复说明](../tests/resources/README.md)校验并恢复数据。桌面运行、打包及 LawVerify 自身的解析和检索回归仍使用原有入口。

## 目录

```text
app/
  parsing/                        GLM-OCR 与办公原生格式解析
    parse.cmd                     单文件默认解析入口
    docling-cpu/           Docling 原生读取源码、共享 Python 运行环境和原版测试
    adapter/                     转换器接入、证据切分与 PDF 表格子行
    tests/                       解析适配层测试
  retrieval/                      建库索引与检索召回
    evidence.cmd                  项目总入口
    doclingrag/                  索引、检索、核验、CLI 和本机服务
    models/                      E5 和 MiniLM 权重及分词器
    tests/                       主程序回归测试
    deploy/query/                查询端离线依赖和 wheel
    reports/                     验收报告和发布记录
    example/                     示例原件、查询索引和题集
  document_review/              文书分块、证据关联与 Harness 二次核验编排
  desktop_backend/              LawVerify 桌面后端、案卷存储、账号、PDF 预览与法源任务
  harness/                       FastAPI 核验服务、8 个 Skill、配置及测试
```

## 文书核验流程

从案卷原材料开始，经 GLM-OCR 或办公原生解析、建库，再对待核 DOCX 分块和关联证据。`document_review.run_local` 启动同一工作目录的检索与 [项目内 Harness](harness/README.md)，调用 `/v2/verify` 写出带原文位置和引用的 `final.json`。运行命令和案卷授权配置见 [智能文书分块与核验](document_review/README.md)。

新建结构化索引会同时生成文书原文检索投影。文书关联将完整核验片段原文直接传入 `search_document_index`，以180字正文块和原始表格行建立词项及向量，命中后允许在同一来源、物理页内回填最多360字的连续正文和表格记录，无页码DOCX按原段回填。每个原文视角分别召回BM25和E5前120，等权RRF融合后在截断前去除相同来源、页码、回填原文的重复候选；两路交集占并集至少50%时取40位，否则取80位，再按原段合并。沿用既有MiniLM重排与返回上限。传统精确问答及补检仍支持既有核验规则；旧索引的文书检索使用原始证据行，重新建库后即可使用新投影。

产品定位、核心竞争力、竞品对标及后续建设优先级见 [LawVerify 核心竞争力与未来发展方向](harness/docs/核心竞争力与未来发展方向.md)。

## LawVerify 桌面接入

Tauri 直接启动本项目的 Python 后端，用标准输入和输出交换 UTF-8 JSON Lines。`desktop_backend` 提供 `workspace`、`materials` 和 `account` 入口，处理案卷读写、原件预览、解析、核验、账号和法源调用。案卷快照兼容 `workspace-v1`。选中文件在桌面宿主的私有目录暂存。Harness 内部使用回环 HTTP，账号和云端法源使用现有平台网关。

桌面后端回归使用包含 PDFium 的 Python 环境，命令见[桌面开发与验收](../docs/development/桌面开发与验收.md)。

## 查询和建库

在 Windows x64 PowerShell 中，从仓库的 `app/` 目录运行。项目内置 Python 和检索模型。统一入口是 `retrieval/evidence.cmd`。

~~~powershell
.\retrieval\evidence.cmd query --index retrieval/example/demo.sqlite --json '这笔勘测费究竟是谁汇给霁明中心的？'
.\retrieval\evidence.cmd query --index retrieval/example/demo.sqlite --json '接机记录原件中的经办人是谁？'
.\retrieval\evidence.cmd build --corpus 'D:\资料\待索引案卷' --index collection.sqlite
~~~

查询返回可引用的原文及出处。省略查询文本可逐行输入，按 Ctrl+Z 后回车结束。使用 `--source` 可按建库目录内的相对路径筛选。

为 Harness 提供补检时，以授权案卷清单建库。清单包含 `case_id`、`snapshot_id` 和 `documents[]`，每条材料提供相对路径 `path`、`document_id`、`document_version` 和原文件字节的 `sha256`。

~~~powershell
.\retrieval\evidence.cmd build --corpus <材料目录> --manifest <版本清单.json> --index <版本化索引.sqlite>
.\retrieval\evidence.cmd serve --index <版本化索引.sqlite> --port 8765
~~~

启动前从环境注入 `LOCAL_SEARCH_TOKEN`。请求 `POST http://127.0.0.1:8765/search` 携带 Bearer 令牌，JSON 使用 `query` 和可选的 `top_k`。用建库输出的 `scope.index_generation` 配置 Harness；切换索引时同步更新绑定。响应中的代次、材料版本和原文定位由实际读取的 SQLite 返回。

建库读取 PDF、图片、DOCX、XLSX 和 CSV。桌面导入和建库复用 GLM-OCR 文件级入口。登录并授权后，通过 LawVerify 云网关提交原件或有界分段；遗漏的可见边缘文字按批补识。保留物理页、坐标、表格行列及合并单元格。已确认冗余的重复页眉页脚保存审计记录，实质或不确定的原文保留。微信聊天的解析原文通过现有页码、头像坐标和消息分组，在本机显示对应的头像原图及左右消息；点击头像或消息可回查原件。存储、文本编辑和检索继续使用头像占位与定位字段，展示不产生额外模型请求。云端异常时保留待补录状态及可用缓存。正式命令行入口可使用 `LAWVERIFY_CLOUD_URL` 和 `LAWVERIFY_CLOUD_TOKEN` 调用相同网关。解析所得文字直接进入材料分段和建库，待补录区域的定位和原因保存在 `pending-regions.json`，用户可自行选择补录。待复核 PDF 即使没有可检索文字，也会保留来源和解析记录，其他材料继续建库。原生办公、文本格式仍使用原有本地解析。本地建库默认 4 个推理线程，可使用 `--threads` 设置 1 到 16 个线程。已有索引可直接查询，重建时指定新文件名。

单文件解析使用 `parsing/parse.cmd`，支持 PDF、PNG、JPEG 和 WEBP。页区域、合并结果、待补录标记和本次缓存审计保存在新输出目录。解析执行完毕时返回成功，部分内容待补录时同时返回 `needs_review` 状态。需要本次离线解析时指定 `--local-only`。

~~~powershell
.\parsing\parse.cmd 'D:\资料\材料.pdf' --output '..\.work\ocr-v3\material'
~~~

单文件解析、桌面材料导入和 PDF 建库共享原件级 GLM-OCR 缓存。Windows 默认位置为当前用户的 `%LOCALAPPDATA%\LawVerify\ocr-v3-cache`，也可通过绝对路径环境变量 `LOCAL_EVIDENCE_OCR_CACHE_DIR` 指定。原件 SHA-256 与解析版本、格式及解析模式相同即可复用，重命名文件会重新绑定当前材料名称。命中时直接恢复结构化解析结果，待核验区域仍保留原状态。每次解析目录中的 `cache.json` 记录命中、耗时、本次新增 SDK 请求及已知费用；历史原始回执统一保存在该缓存键的请求目录。显式补充识别使用独立缓存配置；`--local-only` 只读取已有缓存。

Docling 内置运行时仅承担 DOCX、XLSX、PPTX、CSV、OpenDocument 等原生结构读取。PDF 和图片使用 `parsing/parse.cmd` 调用 GLM-OCR。通用视觉 OCR、布局、表格模型以及音视频推理已退役，历史发布源码和验收记录可从 Git 历史查询。内嵌图像读取、PDFium 预览和 ONNX 检索依赖仍用于现行功能。

## 在资源有限的机器上离线部署查询

查询机在同一目录下需要 `run.py`、`doclingrag/`、`models/` 和 `deploy/query/`，并能访问现有索引。下列命令适用于已有 64 位 CPython 3.13 的 Windows 查询机。在 `retrieval/` 下执行。

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --no-index --find-links deploy/query/wheels-win-x64-py313 -r deploy/query/requirements.txt
.\.venv\Scripts\python.exe -B .\run.py query --index example/demo.sqlite --json '霁明中心打的勘测费，收款人是谁？'
~~~

查询模型要求目标机支持随包的 x64 AVX2 权重。SQLite 包含原文，按原件权限管理并分发。

## 本机 HTTP 服务的检索与拒答

1. 解析适配层保留章节、段落、表格行与表头。长段按句界附近切分，块上限 650 字符，相邻长块重叠 48 字符。PDF 保留物理页及结构位置，表格保留行位置。
2. SQLite FTS5 存储中文二元词及英文、数字和编号。多语种 E5-small 按 passage/query 前缀编码，归一化后的 384 维向量存入同一 SQLite。建库记录模型与分词器指纹。
3. BM25 及 E5 余弦检索各取前 40 条。向量分批精确扫描，每批至多 256 块。两路按等权 RRF（常数 60）合并，保留 40 条。小案卷可免去索引服务和 HNSW 图的常驻开销，向量检索时间随片段数增长。
4. mMARCO 多语种 MiniLM 对前 20 条进行问句与原文联合编码，每批至多 4 条。随后按问法核对出处、完整编号、字段值、表内归属、交易方向等。普通关键词查询采用词项匹配，结构化事实使用对应核验规则。
5. 默认最多返回 5 条原文及出处。核验无法确认时返回空。此版本交付可引用的证据片段，无生成式 LLM。[模型清单](retrieval/models/本地模型来源.md)

## 验收

~~~powershell
& ./parsing/docling-cpu/runtime/python.exe -B ./retrieval/tests/run_regression.py
~~~

回归顺序执行检索测试、随包示例评测和 CJRC 双口径门禁。命令打印本轮的 `.work/regression/run-*/cjrc-acceptance.json` 路径。JSON 包含两套口径的总体和分组指标。每条失败检查列明口径所对应的分组、指标、实测值和门槛。两套口径中任一套未达标，整轮回归退出 1。运行错误退出 2，所有检查通过退出 0。

单独评测一份题集可执行 `retrieval/evidence.cmd evaluate --index retrieval/example/demo.sqlite --dataset retrieval/example/cases.jsonl`。验收集使用 UTF-8 JSONL。每行写 query、relevant，可附 source 限制本题的检索范围。每项金标由 source、quote 和可选的 PDF 页码 page 组成。保留 relevant 为空数组的无答案题。单份题集验收要求最终 Recall@5 ≥95%、片段精确率 ≥95%、无答案误返回数为 0。[规格](本地证据查询与内置解析引擎规格.md)

### 四组真实裁判文书双口径回归

也可以从仓库的 `app/` 目录单独运行 CJRC 门禁。

~~~powershell
& ./parsing/docling-cpu/runtime/python.exe -B ./retrieval/tests/cjrc_acceptance.py
~~~

命令读取随项目保留的四个 SQLite 索引和 116 道题，使用原始 CJRC 与法院认定两套题标评分。法院认定版仅将角色留出组第 6 题标为无答案。标准输出是 JSON，包含两套口径的总体和分组指标、超限检查及通过状态。P95 以毫秒计，使用同一批单进程、单并发预热查询。

两套口径均须满足总体 Recall@5 严格大于 95%、片段精确率至少 95%、无答案零误召回、总体及各组 P95 不超过 20 毫秒。两套均通过退出 0，任一口径未达标退出 1，数据或运行错误退出 2。[验收数据](retrieval/tests/fixtures/cjrc/) · [验收记录](retrieval/reports/真实CJRC裁判摘录新版检索复测.md#四组真实裁判文书双题标整体验收)


### 四组裁判文书默认建库端到端回归

~~~powershell
& ./parsing/docling-cpu/runtime/python.exe -B ./retrieval/tests/cjrc_rebuild_acceptance.py
~~~

命令验证随项目封存的 98 份原入库 DOCX（脱敏裁判摘录），经默认 `evidence.cmd build` 重新建四组索引，再用同一批题标对现有索引和新索引进行双口径验收。每次运行在 `.work/regression/cjrc-rebuild-*/` 保留新索引、分组建库日志和 `cjrc-rebuild-acceptance.json`，同时向标准输出写对比报告。现有索引通过只读连接作为基线。报告包括分组和合计片段数，以及两套索引各自的 Recall@5、无答案误召回、片段精确率、总体与分组 P95。

两套索引的两套口径均达标退出 0，任一未达标退出 1，归档、建库、验收运行或报告写入出错退出 2。门槛沿用双口径回归。[规格](本地证据查询与内置解析引擎规格.md)

## 历史发布记录

统一入口是 `retrieval/evidence.cmd`。历史发布指纹记录当时的默认程序、离线部署文件、检索模型、验收数据与回归命令。当前视觉解析版本见 `parsing/adapter/GLM_VERSION.json`。[历史版本 SHA-256](retrieval/reports/final-release.sha256)

早期 Top 5 冻结包的独立程序已退役。[历史发布锁](retrieval/reports/zh-top5-stable-recall/release-lock.json) · [历史联合验收](retrieval/reports/zh-top5-stable-recall/前五结果联合验收.md)
