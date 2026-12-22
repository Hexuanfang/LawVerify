# Docling 测试资源

`docling-test-data.json` 记录当前资源包的来源提交、文件数量、未压缩大小和 SHA-256。资源包独立保存于本目录的 `docling/`，该目录不进入 Git。请随项目备份资源包，并在新机器上从该备份取得与清单匹配的 ZIP 文件。

资源包包含 `app/parsing/docling-cpu/tests/data/` 和 `app/parsing/docling-cpu/docs/examples/data/` 中的原始测试资料、预期结果及示例资料。资源包继续保留历史视觉模型的测试数据，供恢复历史版本使用。当前桌面和回归使用原生格式资料，桌面打包仅使用 Docling 原生读取源码、裁剪后的解释器和既有检索资源。

## 恢复与校验

从仓库根目录运行以下命令。Windows 可直接使用已准备的项目解释器。

```powershell
& .\app\parsing\docling-cpu\runtime\python.exe -I -B .\scripts\desktop\restore-docling-test-data.py
```

macOS 或其他单独配置了解释器的环境可使用 Python 3.13。

```sh
python3 -I -B scripts/desktop/restore-docling-test-data.py
```

资源包保存在其他目录时，使用 `--archive <ZIP 文件路径>` 指定来源。脚本会校验资源包及已有文件，恢复缺失文件到 Docling 原有路径。已有文件与资源包不一致时会报错，需核对本地修改后再运行。

恢复完成后，可以运行 Docling 保留的原生格式 pytest 用例。历史视觉推理示例需要对应版本的 Docling 源码和依赖。LawVerify 的验收命令见[桌面开发与验收](../../docs/development/桌面开发与验收.md)。

更新上游测试基线或示例资料时，应重新归档这两个目录中需要分发的文件，更新资源清单，并同时提交相应测试源码变更。历史资源包可按来源版本独立备份。
