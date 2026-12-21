# 桌面开发与验收

使用 Node.js 22.12 或更新兼容版本、Rust stable、`app/src-tauri/Cargo.lock` 锁定的 Tauri 依赖和本项目的 Python 3.13 运行环境。Windows 构建需要 MSVC、Windows SDK 和 WebView2，macOS 构建需要 Xcode Command Line Tools。Tauri 主窗口加载 `app/law-view/dist`。

新检出仓库后，需要另外准备本地离线解析、检索模型及运行时。资源目录与清单见 [本地证据查询](../../app/README.md)。

## Windows

从根目录启动原生宿主。

```powershell
npm --prefix app/law-view ci
.\dev-workbench.cmd
```

该命令先构建 law-view，再在 `app/src-tauri/` 中执行 `cargo run --locked`。Tauri 通过本机标准输入和输出的 JSON Lines 直接调用 Python。若要接入本机 Node 账号服务，启动前设置 `$env:LAWVERIFY_ACCOUNT_URL = 'http://127.0.0.1:8788'`。登录后同一账户服务的 origin 作为 AI 网关。

桌面开发默认读取本仓库的 `app/`。在 `app/harness/.venv` 安装 `requirements-service.txt` 中的锁定依赖。Windows 通常使用 `app/parsing/docling-cpu/runtime/python.exe`。旧版 DOC 和 RTF 需要在系统 PATH 中提供 LibreOffice。需要覆盖解释器时，在启动桌面前分别设置 `LOCAL_EVIDENCE_RETRIEVAL_PYTHON` 和 `LAWVERIFY_EVIDENCE_HARNESS_PYTHON`。

从 `app/` 执行以下命令，补齐内置 Docling 的 PPTX 和 OpenDocument 组件。已配置的外置解释器需要安装 Docling 的相同 Office 组件。

```powershell
uv pip install --target .\parsing\docling-cpu\runtime\Lib\site-packages --only-binary ':all:' --no-deps --require-hashes -r .\desktop_backend\requirements-office.txt
```

Python 后端从本机案卷的已保存版本调度 Docling、SQLite 索引、分块关联和 Harness。登录后，用户在页面明确授权本轮在线核验。模型和明确法源查询经同一云网关，供应商凭据由云端保存。`LAWVERIFY_EVIDENCE_POLICY_DIR` 可配置受管案卷的专项审批，优先采用已存在的案卷配置。核验产物的引用绑定本轮工作稿的哈希、案卷快照和索引代次。

```powershell
.\build-desktop.cmd
# 需要完整随包运行时的免安装目录时，准备好 Harness 可重定位解释器后执行
.\build-desktop.cmd -EvidenceSource 'C:\path\to\prepared-evidence-runtime'
```

此命令通过 `cargo build --release --locked --features tauri/custom-protocol` 构建 Windows 免安装调试目录，输出在 `.work/app/tauri-windows-*`。省略参数时，生成的 `evidence-local.env` 指向本仓库 `app/`。指定 `-EvidenceSource` 时从该目录取得 `harness/runtime/` 中装有锁定依赖的可重定位解释器，将下述编译产物、解析引擎和离线模型组装到可执行程序同级的 `local-evidence-cpu/`。正式安装包、签名和更新发布需要独立验收。

### 随包 Python 字节码

安装包和完整免安装验收目录使用 `scripts/desktop/compile-python-release.py` 生成业务运行时。它将 `desktop_backend`、`document_review`、`retrieval/doclingrag`、`harness/evidence_harness`、`parsing/adapter` 和两个 Python CLI 入口编译为同目录的 `.pyc`，保留运行资源。Docling、内置 GLM SDK、Python 标准库及第三方依赖沿用原始分发形式。开发目录继续支持源码。字节码可被逆向分析，主要用于避免直接分发源码。

Windows 完整随包构建自动调用该脚本。macOS 组装安装包时也须先用目标架构的检索解释器运行同一脚本，再将目标平台的 Docling、解释器、模型及 Harness 运行时复制到生成的空白运行时目录。下例的路径须替换为已准备的本机解释器和新的发布暂存目录。

```sh
/path/to/retrieval/python3 -I -B scripts/desktop/compile-python-release.py app .work/app/mac-release/local-evidence-cpu --harness-python /path/to/harness/python3
```

两个随包解释器的字节码版本必须一致。编译出错、有业务源码残留或目标目录非空时脚本失败。业务缓存指纹会纳入实际运行的源码或字节码，首次切换分发形式时会重新计算准备和解析缓存的有效性。验收须检查自研目录没有 `.py` 文件，并在完整运行时下检查桌面 IPC、独立解析、建库检索和 Harness 内置技能加载。

原生验收使用构建输出下的 `lawverify-desktop.exe`。连接已安装的证据项目时，可在程序同目录的 `evidence-local.env` 中设置 `LAWVERIFY_EVIDENCE_DIR` 为证据项目的绝对路径。启动前设置的同名环境变量优先，其次使用随包的证据运行时，再读取同目录配置。后台 Python 进程在宿主窗口外静默运行。

从已有终端联调自定义账号服务、Python 后端或模型时，可按 [桌面配置模板](../../deploy/desktop/.env.example) 创建 `deploy/desktop/.env.local`，再执行 `./deploy/desktop/start-lawverify.ps1`。使用 `-ConfigPath` 可加载独立的联调配置。

## macOS

```sh
npm --prefix app/law-view ci
npm --prefix app/law-view run build
(cd app/src-tauri && cargo run --locked)
```

在 `app/src-tauri/` 中可执行 `cargo build --release --locked --features tauri/custom-protocol` 检查原生构建。macOS 签名、公证和安装包流程按发布环境验收。

macOS 的证据检索解释器从 `LOCAL_EVIDENCE_RETRIEVAL_PYTHON` 读取，需在目标架构配置兼容的 Docling 与检索原生依赖。Harness 使用本项目 `harness/.venv/bin/python` 或 `LAWVERIFY_EVIDENCE_HARNESS_PYTHON`。按两种架构验证原生构建、Python 进程及桥接后方可验收。

Intel 随包 Conda Python 迁移到安装目录后，OpenSSL 默认 CA 路径可能仍指向构建机。桌面后端启动时在默认 CA 路径不可用且未指定 `SSL_CERT_FILE` 或 `SSL_CERT_DIR` 的情况下，读取当前运行时内的 `ssl/cacert.pem`。Mac 账号连接在 TLS 握手提前中断时尝试一次 X25519 兼容握手，仍执行证书与主机名校验。

两种架构的 DMG 均须从实际安装目录运行账号联网验收。以下命令从仓库根目录执行，使用安装包自身的 Python，验证无凭据资料请求返回 HTTP 401、空登录请求返回 HTTP 400。对 0.4.0 的 OpenSSL 握手兼容修复可追加 `--simulate-handshake-eof`，核对握手中断后的回退行为。

```sh
bundle='/Applications/LawVerify.app/Contents/Resources/local-evidence-cpu'
"$bundle/parsing/docling-cpu/runtime/bin/python3" -I -B tests/modules/desktop-packaging/check_mac_account.py "$bundle"
```

## 验收

```sh
npm --prefix app/law-view test
npm --prefix app/law-view run build
cargo test --locked --manifest-path app/src-tauri/Cargo.toml
cargo build --release --locked --features tauri/custom-protocol --manifest-path app/src-tauri/Cargo.toml
(cd app && python -m unittest discover -s desktop_backend/tests)
```

Windows 随包 Python 的隔离模式需要显式指定导入路径。从仓库根目录执行以下命令验证解析、检索、文书分块和 Harness。

```powershell
Push-Location app
try {
    & .\parsing\docling-cpu\runtime\python.exe -B -c "import sys, unittest; sys.path.insert(0,'.'); unittest.main(module=None, argv=['unittest','discover','-s','parsing/tests','-q'])"
    & .\parsing\docling-cpu\runtime\python.exe -B -c "import sys, unittest; sys.path.insert(0,'.'); unittest.main(module=None, argv=['unittest','discover','-s','desktop_backend/tests','-q'])"
    & .\parsing\docling-cpu\runtime\python.exe -B .\retrieval\tests\run_regression.py
    & .\harness\.venv\Scripts\python.exe -B -m unittest discover -s document_review/tests
    Push-Location harness
    try { & .\.venv\Scripts\python.exe -B -m unittest discover -s tests } finally { Pop-Location }
} finally { Pop-Location }
```

Rust 单元测试覆盖账号网关地址校验和工作区会话状态。Python 后端的测试使用合成文件核对材料入库、文书分片、证据候选和工作区重开。当前原生宿主在自己的应用数据目录下保存 `workspace-v1`。工作台使用同一真实接口提交和恢复案卷。
