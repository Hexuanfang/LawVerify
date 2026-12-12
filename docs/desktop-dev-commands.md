# 桌面开发与验收

使用 Node.js 22.12+、Go 1.25+、Rust stable、Tauri CLI 2.13 和 Python 3.11。Windows 构建需要 MSVC、Windows SDK 和 WebView2，macOS 构建需要 Xcode Command Line Tools。按 [Docling 环境](../parser/README.md) 配置本机 Python 和预置模型。

## Windows

从根目录安装 App 的锁定依赖。

```powershell
npm --prefix app ci --ignore-scripts
.\dev-workbench.cmd
.\dev-workbench.cmd -Desktop
```

分别运行浏览器模拟工作台和 Tauri 工作台。前者在 `http://127.0.0.1:1420` 提供界面。两者共用该端口，切换前使用 Ctrl+C 结束前一个开发进程。桌面命令会先构建本地 Go sidecar，再用 npm 运行固定版本的 Tauri CLI。若要接入本机 Node 账号服务，启动前设置 `$env:LAWVERIFY_ACCOUNT_URL = 'http://127.0.0.1:8788'`。

```powershell
.\build-desktop.cmd -RuntimeSource 'C:\path\to\runtime'
```

此命令构建 Windows 免安装调试目录，输出在 `.work/app/tauri-windows-*`。`-RuntimeSource` 指向已经准备好的同平台资源，包含 `python/` 与 `models/{docling,ocr,e5}`，可以同时包含原 Docling 分支的 `verification/`。省略此参数时，可在运行前用环境变量指定 Python 和模型。`lawverify-desktop.exe`、Go sidecar 与 `parser/` 需放在同一目录。此入口对应本机调试构建。正式安装包、签名和更新发布需要独立验收。

将免安装目录放到 `tests/LawVerify-Windows-portable/` 后，可直接启动 `lawverify-desktop.exe`。需要自定义账号服务、Go sidecar 或 Python 模型路径时，从 [桌面配置模板](../deploy/desktop/.env.example) 创建 `deploy/desktop/.env.local`，再执行 `./deploy/desktop/start-lawverify.ps1`。使用 `-ConfigPath` 可加载独立的联调配置。

## macOS

```sh
npm --prefix app ci --ignore-scripts
mkdir -p .work/bin
(cd server && go build -o ../.work/bin/lawverify-server ./cmd/lawverify-server)
(cd app && cargo tauri dev)
```

在 `app/` 中可执行 `cargo tauri build --no-bundle -- --locked` 检查原生构建。macOS 签名、公证和安装包流程按发布环境验收。

## 验收

```sh
npm --prefix app test
node --test 'tests/modules/app-ui/*.test.mjs' 'tests/modules/superdoc/*.test.mjs'
npm --prefix app run build
(cd server && go test ./...)
PYTHONPATH=parser python -m unittest discover -s tests/modules/docling
```

本机冒烟使用合成文件，检查材料入库与原文定位、文书分片、证据候选和工作区重开。旧工作区内容仍可由旧客户端访问，当前应用在自己的应用数据目录下保存 `workspace-v1`。
