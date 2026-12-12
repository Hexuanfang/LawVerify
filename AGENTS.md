# LawVerify 项目约定

## 构建与发布产物

- 正式桌面安装包统一归档到 [deploy/releases/](deploy/releases/)，适用于 Windows、macOS、联网版和离线版。记录版本、平台、架构和 SHA-256，遇到同名文件时使用可区分的版本或构建名称，保留已有产物。Docker 部署使用配置的发行目录，默认指向 `deploy/releases/`。本地云端下载和现行 Windows 发布脚本读取 `app/release/`。部署路径见 [Docker 部署说明](docs/deployment-docker.md)。
- Windows 免安装调试构建输出到 `.work/app/`。验收用免安装目录统一放在 [tests/LawVerify-Windows-portable/](tests/LawVerify-Windows-portable/)，只保留一套最新版本，入口为 `lawverify-desktop.exe`。更新时替换整套目录，保持桌面程序、Go sidecar、解析进程和运行时配套。 [桌面开发与验收](docs/desktop-dev-commands.md)

## 开发与验收

- **Docling 修改边界**。Docling 解析实现及 `parser/` 中的同步源码只在独立维护分支修改。本仓库负责桌面桥接、随包运行时组装和集成验收。 [Docling 环境与启动](parser/README.md)
- 实现前查看 [项目 README](README.md)、[项目架构](docs/architecture.md) 和对应模块的需求、设计与验收规范。桌面交互和视觉以已确认的固定原型为准。 [桌面实现与验收入口](app/README.md)
- 跨模块调用遵循 [接口约定](docs/interfaces.md) 和 [数据契约](docs/data-contracts.md)。
- **跨平台兼容性**。桌面功能的设计与实现须考虑 Windows 和 macOS。涉及路径、权限、快捷键或系统 API 差异时，分别验证两端行为，并在交付时说明未验证的平台与受影响的功能。
- 项目内的一次性脚本、临时测试数据、日志、评测产物、实施计划草稿和规格草稿统一放在仓库根目录的 `.work/`，并在首次写入时创建所需目录。
- 桌面界面和核验原型的验收产物放在 `.work/app/`。开发用 Go sidecar 构建到 `.work/bin/`，Node 云端服务的隔离构建使用 `cloud-server/.work/`。
- 可重复运行的正式用例放在 `tests/modules/`、`tests/e2e/` 或对应模块已有的测试目录。
