# 律师文书证据核验 Harness

本目录位于仓库 `app/harness/`。项目内案卷由[文书核验流程](../document_review/README.md)启动本地补检和 Harness。直接使用 Swagger、JSON 或 SSE 时，沿用本目录的独立服务启动方式。

输入案件轨道、程序阶段、文书片段和首轮证据。HTTP 服务逐条核验事实，对缺乏充分支持的主张补检一轮，通过元典或北大法宝核对明确引用的法条和案例，并统一返回结论及原文出处。核验 CLI 使用 Python 3.13 标准库，HTTP 服务使用 FastAPI 与 Uvicorn。默认模型为阿里云百炼 `qwen3.8-flash`。

## 本地配置

在 `app/harness/` 中编辑 `config.toml`。如果文件不存在，从 [config.example.toml](config.example.toml) 复制。创建 `case.catalog.json` 时可参考[合成案卷清单](examples/case.catalog.example.json)。

| 配置 | 填写内容 |
| --- | --- |
| `model.base_url` | 独立测试的兼容 Base URL。正式入口使用 `LAWVERIFY_CLOUD_URL` 的账户网关 |
| `model.name` | 默认 `qwen3.8-flash`，按工作空间可用的同协议模型 ID 设置 |
| `model.api_key_env` | 独立测试凭据环境变量名。正式入口使用 `LAWVERIFY_CLOUD_TOKEN` |
| `retrieval.url` | 本机 `app/retrieval` 检索服务的完整请求地址，默认 `http://127.0.0.1:8765/search` |
| `retrieval.api_key_env` | 存放本地检索 Bearer 令牌的环境变量名，默认 `LOCAL_SEARCH_TOKEN` |
| `case.catalog` | 可信案卷清单路径，以配置文件所在目录为基准；`documents[].path` 与本地索引返回路径逐字对应 |
| `case.allow_model_transfer` | 默认 `false`。验证工作空间和传输权限后设为 `true` |
| `service.review_profile` | 授权案卷的复核配置文件，`legal_egress` 定义法条、指导案例和外案案号的外发范围 |
| `service.index_generation` | 本次授权索引的代次，从 `app/retrieval/evidence.cmd build --manifest` 输出的 `scope.index_generation` 取得 |
| `model.timeout_seconds`、`retrieval.timeout_seconds`、`run.timeout_seconds` | 分别控制模型、检索和本次核验的等待预算 |

凭据由当前终端或系统凭据注入流程设置为环境变量。配置只存变量名。`config.toml`、`case.catalog.json` 和 `.env` 已列入 Git 忽略规则。清单及其引用的服务必须由操作者控制。现有检索 API 以整个索引为查询范围，请为当前案卷启动只包含该案卷的索引，清单还会逐项拒绝未经授权的检索结果。模型配置要求 HTTPS，检索配置只接受本机回环地址。[百炼 Chat Completions 接口](https://docs.modelstudio.console.alibabacloud.com/zh/model-studio/qwen-api-via-openai-chat-completions)

## 运行

```sh
python -m evidence_harness verify --config config.example.toml --input examples/payment.json
```

Windows 可使用 `py -3.13`，macOS 和 Linux 可使用 Python 3.13 对应的 `python3`。CLI 把 UTF-8 JSON 写到 stdout。退出码 `0` 表示执行完整，`1` 表示核验未完成，`2` 表示输入或启动配置有误。查不到证据属于业务结论，成功完成检索时可随退出码 `0` 返回。未批准外发的默认配置可以验证 CLI 和配置读取，并返回 `MODEL_TRANSFER_NOT_ALLOWED`。

完整测试包含真实回环 HTTP。安装下节的服务依赖后运行 `python -m unittest discover -s tests -v`。测试用合成材料和固定响应覆盖核验、本地检索和专项入口。真实百炼和真实单案索引需要在授权环境联调。

## 作为独立服务运行

在 Python 3.13 虚拟环境中安装[锁定的服务依赖](requirements-service.txt)，给当前进程设置独立的 `HARNESS_SERVICE_TOKEN`，再启动服务。默认地址为 `http://127.0.0.1:8766`。

```sh
python -m pip install --require-hashes --only-binary=:all: -r requirements-service.txt
python -m evidence_harness serve --config config.toml
```

前端统一调用 `POST /v2/verify`，可提交单个片段，或用 `items` 批量提交同案卷的 1–4 个片段。轨道和阶段支持诉讼一审、诉讼二审与仲裁一裁终局。服务内完成证据核对、补检及法源查询，批量结果按 `fragment_id` 对应原请求。前端需展示核验过程时，可用同一入口[订阅流式进度](docs/service-api.md#流式进度)。参见[请求和响应说明](docs/service-api.md)及[统一核验规格](docs/unified-verification-spec.md)。

查看[当前运行流程图](docs/unified-verification-spec.md#当前运行流程)，对照入口校验、事实补检、法源查询和结论汇总的实现。

### 合成案卷联调

本机 `config.toml` 指向 `examples/synthetic-e2e`，仅对该合成案卷启用 Qwen 和样本所需的法源许可。通用配置模板默认关闭模型外发。已生成的索引位于 `.work/synthetic-e2e.sqlite`，可在 `app/` 用 `retrieval/evidence.cmd serve --index <该索引的完整路径> --port 8765` 启动。先为两个进程注入同一个 `LOCAL_SEARCH_TOKEN`。Harness 按此配置启动在 `18766`，可在该端口的 Swagger 提交 `examples/synthetic-e2e/request.json`。

需要重建时，在 `app/` 执行 `retrieval/evidence.cmd build --corpus <examples/synthetic-e2e/materials 的完整路径> --manifest <examples/synthetic-e2e/index-manifest.json 的完整路径> --index <新的 SQLite 路径>`，将输出的代次写入 `[service].index_generation` 后再启动两端。

启动后打开 [Swagger UI](http://127.0.0.1:8766/docs) 查看请求和响应示例。点击 **Authorize** 填入服务令牌，再用 **Try it out** 调试业务接口。参见[在线调试步骤](docs/service-api.md#swagger-在线调试)。

运维用 `GET /healthz` 探活。法源取源凭据来自元典和北大法宝各自的环境变量，前端只用服务令牌。历史专项和法源状态见[内部能力与取源参考](docs/service-review.md)。

详见[技术规格](docs/technical-spec.md)与[实施计划](docs/implementation-plan.md)。

民商事核验 V1 的 8 个 Skill、3 套程序配置及验收用例见[首版技术规格](docs/civil-commercial-v1-spec.md)和[首版实施计划](docs/civil-commercial-v1-plan.md)。

八项 Skill 的责任范围、输入输出、固定判定规则和同输入结果复用约定见[核验边界及结果一致性](docs/skill-contracts.md)。

Harness 启动时从 [evidence_harness/skills](evidence_harness/skills) 加载 S1 至 S8 的独立 Skill 包，使用现有 `/v2/verify` 请求触发。各包包含 `SKILL.md`、`scripts/`、`references/`、`assets/` 和 `evals/`。在项目的 Python 3.13 环境下运行 `python evidence_harness/skills/harness-verify-evidence/scripts/run.py --eval` 可单独验收事实与证据核对。传入 UTF-8 的 JSON 请求文件可走现有服务，启动服务及配置令牌见[接口说明](docs/service-api.md)。详见[设计规格](docs/civil-commercial-v1-spec.md#harness-原生核验-skill-包)与[验收记录](docs/civil-commercial-v1-plan.md#harness-原生-skill-封装验收)。


## 项目目录

[打开项目目录与核验调用树](docs/diagrams/harness-project-tree.html)。目录可展开，点选 Skill 可高亮其调用分支和对应目录。

- [服务与公共核验入口](evidence_harness/) 包含 `python -m evidence_harness`、HTTP 服务和兼容核验入口。
- [api/](evidence_harness/api/) 管理 Swagger 和 SSE。[verification/](evidence_harness/verification/) 管理单片段、批量与结构化核验编排。
- [legal/](evidence_harness/legal/) 管理法源与引文。[runtime/](evidence_harness/runtime/) 管理配置、调用预算和 Skill 装载。[core/](evidence_harness/core/) 管理授权案卷与证据契约。
- [adapters/](evidence_harness/adapters/) 对接 Qwen、本地证据及 MCP。[skills/](evidence_harness/skills/) 保留 8 套核验包。[swagger_assets/](evidence_harness/swagger_assets/) 提供本地 Swagger 资源。
- [docs/](docs/) 保存规格与验收记录，[tests/](tests/) 保存回归用例，[examples/](examples/) 保存合成示例。配置文件和依赖清单位于 `app/harness/`。

入口兼容范围和目录验收见[统一核验技术规格](docs/unified-verification-spec.md#源码目录与兼容边界)。
