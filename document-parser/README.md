# 本机材料解析

桌面端通过常驻 Python 进程离线解析 PDF、图片、Word 和文本。Textualization 负责 PDF、图片 OCR 和文本编码。LawVerify 保留聊天气泡重建、DOCX 图文与表格顺序、旧 DOC 读取、账号隔离和审核。引擎结果通过现有工作区产物协议交给业务服务。

## 准备资源

使用 uv 管理的 Python 3.13，在仓库根目录执行：

```text
uv run --no-project --managed-python --python 3.13 server/scripts/prepare-parser-runtime.py --download-models
```

默认运行环境为 `.work/textualization-runtime`，模型写入旁边的 `textualization-models`。已有模型时可用 `--models <模型目录>`。无网络时使用已校验模型与本地依赖缓存运行 `--offline`。准备脚本校验四个模型的 SHA-256。模型和 Python 运行时随安装包分发，解析不下载模型。

本机开发可用 `LAWVERIFY_PYTHON` 或 `LAWVERIFY_TEXTUALIZATION_MODELS` 覆盖默认路径。`PARSER_WORKERS` 和 `PARSER_TIMEOUT_MS` 控制并发上限和超时。

桌面解析的每个 worker 固定使用 1 个推理线程。桌面端预热 1 个 worker。批量任务达到 4 份后，按 `PARSER_WORKERS`、CPU 和内存预算增至最多 4 个，备用 worker 空闲后回收。以 16、24、32 GiB 总内存为例，资源充足时分别最多运行 2、3、4 个。32 GiB 的机器首次启动 4 个普通 worker 时，至少需要约 10 GiB 可用内存，其中 4 GiB 留给系统。

资源不足时减少并发，必要时使用单 worker 落盘模式。大 PDF 在内存超限时拆段，已落盘的相同引擎版本分段可续跑。引擎版本变化时会重新开始未完成的旧断点。磁盘用于暂存分段与断点，OCR 模型和推理仍需要内存。

## 桌面打包

Windows x64 使用 `build-desktop.cmd`。macOS 分别在 Apple 芯片和 Intel 环境运行 `npm --prefix app run build:mac -- --arch arm64` 或 `--arch x64`。构建可通过 `LAWVERIFY_PARSER_RUNTIME_SOURCE` 和 `LAWVERIFY_PARSER_MODELS_SOURCE` 指定已准备的资源。Mac 的原生构建、签名和安装验收见 [Mac 构建与发行](../docs/mac-desktop-build.md)。

## 已知缺陷

- **扫描表格**。可提取文字与坐标，未恢复可靠的表格单元格和行列关系。四页扫描夹具第 3 页的 `64000 元 / 成功` 和 `6400 元 / 失败` 会拆成独立文字块，涉及金额、状态的证据需对照原件核对。复杂多栏 PDF 的阅读顺序、错误文字层和公式排版也缺少等价验证。[扫描夹具](../server/eval/v2/assets/scan-four-pages.pdf)
- **OCR 和格式边界**。低分文字、数字和方向告警由审核界面展示。聊天自动识别主要覆盖浅色白绿气泡，非支持布局和极端长宽比可能需要人工处理。GIF 只识别首帧，非 UTF 编码推断可能出错；二进制 DOC 提供正文抽取，复杂对象与排版需查原件。
- **加速与平台**。当前解析使用 CPU，Windows DirectML GPU 路径已移除。Windows x64 已验证本机和 Electron 解析资源，正式安装包尚待复验。Apple 芯片和 Intel Mac 的依赖已解析，源码含双架构构建和 OCR 成品检查，原生运行、签名和最低系统版本尚待验收。
