# LawVerify 本地 Docling worker

原材料解析、OCR、Word 切分及候选检索在本机运行。桌面工作台经 Tauri 与 Go sidecar 调用，独立浏览器继续使用模拟服务。

## 开发运行

准备 Python 3.11（64 位）、Go 1.25+ 和现有 App 所需的 Node.js、Tauri 工具链。在项目根目录创建独立环境并安装 [锁定的直接依赖](requirements.txt)。PyTorch 应按目标平台选择来源受控的 CPU wheel。旧版 `.doc` 转换还需要能从 PATH 找到 LibreOffice。

预置模型后设置以下环境变量，再从同一环境启动 Tauri。运行时不下载权重。

| 变量 | 用途 |
| --- | --- |
| `LAWVERIFY_PARSER_PYTHON` | Python 环境的可执行文件。开发时建议填绝对路径。 |
| `LAWVERIFY_DOCLING_MODEL_DIR` | Docling 版面和表格模型目录，由同版本 `docling-tools models download` 预置。PDF 文本层解析使用。 |
| `LAWVERIFY_OCR_MODEL_DIR` | `docling-tools models download rapidocr --rapidocr-backend-lang torch:ch -o <目录>` 生成的模型目录。 |
| `LAWVERIFY_E5_MODEL_DIR` | 本地 `intfloat/multilingual-e5-small`，固定 revision `614241f622f53c4eeff9890bdc4f31cfecc418b3`。预取 `config.json`、`tokenizer_config.json`、`tokenizer.json`、`model.safetensors`。 |
| `LAWVERIFY_GO_SERVER` | Go sidecar 的绝对路径。开发默认从项目 `.work/bin/` 查找，打包运行时从 Tauri 资源目录查找。 |
| `LAWVERIFY_PARSER_DIR` | 包含 `worker/` 的目录。开发默认用仓库内 `parser/`，打包运行时从 Tauri 资源目录查找。 |

在项目根目录构建 Go 进程。Windows 将输出文件名改为 `lawverify-server.exe`。

```sh
mkdir -p .work/bin
(cd server && go build -o ../.work/bin/lawverify-server ./cmd/lawverify-server)
(cd app && cargo tauri dev)
```

运行验收单测时，在项目根目录用配置好的 Python 执行 `PYTHONPATH=parser python -m unittest discover -s tests/modules/docling`。Go 侧在 `server/` 执行 `go test ./...`。

## 桌面运行

App 启动时在后台启动 Go 和 Python，并在后续请求中复用这两个进程。App 退出时关闭解析连接，Go 结束 Python。Windows 后台进程使用无控制台窗口模式。

Windows 免安装版从桌面程序同目录读取 `lawverify-server.exe`、`parser/`、`runtime/python/python.exe` 和 `runtime/models/{docling,e5,ocr}`。macOS 从 Tauri 资源目录读取对应路径，Python 路径为 `runtime/python/bin/python3`。表中的环境变量可以覆盖这些默认路径。

## 行为与数据

- 一份文件最多 100 MiB。PDF 优先提取结构及带页码的文本，对未产出文字的页面尝试 OCR。每份 PDF 上限 500 页。PNG、JPEG 和 WebP 图片首次导入即在本机执行 OCR。空白、无法识别或超出 2,400 万像素的图片会提示原因，用户可以重试或手动补录。
- 材料解析结果保留原文、顺序、页级覆盖和可用坐标。OCR 合并续行后保留所有原始行框。只有文本的格式可使用段号。无可用模型、文字或定位时返回错误或覆盖警告，原件仍可回查。
- Word 分片默认使用 0.84 的合并阈值和 600 字符的合并目标。每轮检索上限 400 个分片及 3,000 个证据段，单段匹配文本上限 4,000 字符。候选相似度门槛为 0.80。每个分片在本案材料中最多返回三条候选。App 用当前材料修订及原文核对引用，并由用户确认后保存关联。
- 交互、复核操作和导出由现有 App 处理。当前案卷状态仍由 App 管理。安装包内的资源组装及全量案卷持久化由项目对应模块负责。

Word 切分、OCR 行合并、候选排序和匹配规则改编自 [Docling PR #5773 的 9f2425e](https://github.com/docling-project/docling/pull/5773/commits/9f2425ea0ad334ddb5f1e1272feaf9ce3f2ccedb)。发布改编代码时随附 [Docling MIT 许可](worker/LICENSE.docling)。
