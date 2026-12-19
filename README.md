# LawVerify

[English](README.en.md) | 简体中文

LawVerify 是面向律师的材料解析、文书核验和人工复核工作台。本仓库包含 Windows 与 macOS 桌面端，以及官网、账户中心、运营后台和 Node 云端服务。

[官网](https://lawverify.zhijing.fun/) · [客户端下载](https://lawverify.zhijing.fun/download)

## 项目目录

| 目录 | 内容 |
| --- | --- |
| [app/](app/) | Python 桌面后端、解析、文书核验、检索及工作台前端 |
| [app/src-tauri/](app/src-tauri/) | Tauri 原生宿主、Windows 文件选择器与 Python 后端桥接 |
| [cloud-server/](cloud-server/) | Node 云端 API 与 PostgreSQL 迁移 |
| [web/](web/) | 官网、账户中心和运营后台 |
| [deploy/](deploy/) | 部署配置、桌面启动、签名资料和正式发布包 |
| [scripts/](scripts/) | 本地开发、构建和平台运维脚本 |
| [tests/](tests/) | 跨模块回归和桌面验收 |
| [docs/](docs/README.md) | 架构、接口、开发和部署文档 |

桌面开发默认使用仓库 `app/` 中的 Python 后端、材料解析、文书核验、检索及离线模型。发布包沿用 `local-evidence-cpu` 运行时目录。桌面构建脚本在 [scripts/desktop/](scripts/desktop/)。

## Tauri 原生工程

Tauri 原生宿主加载 `app/law-view` 工作台，直接启动 Python 桌面后端，处理案卷存储、预览、材料解析、版本化建库、分块关联和 Harness 核验。案卷和原件保存在本机。文本模型、GLM-OCR 补充识别和 MCP 法源查询统一通过登录账户授权的 Node 云端网关。

```powershell
npm --prefix app/law-view ci
npm --prefix app/law-view run build
cargo test --locked --manifest-path app/src-tauri/Cargo.toml
.\dev-workbench.cmd
```

桌面原生构建、后端配置和验收命令见 [桌面开发说明](docs/development/desktop-dev-commands.md)。跨进程调用见 [接口约定](docs/development/interfaces.md) 和 [数据契约](docs/development/data-contracts.md)。

桌面案卷保存在当前用户应用数据目录下的 `workspace-v1`。 [工作区存储](docs/development/workspace-storage.md)

## 官网与云端平台

`web/` 提供官网、账户中心和运营后台。`cloud-server/` 提供身份、积分和账务、下载、支付、发票及云端网关，使用 PostgreSQL。使用 Node.js 22.12 或更新的兼容版本，按模块安装依赖。

```powershell
npm --prefix app/law-view ci
npm --prefix cloud-server ci
npm --prefix web ci
```

首次联调可由各模块的 `.env.example` 建立 `.env.local`。云端需配置 PostgreSQL `DATABASE_URL`、独立 `JWT_SECRET`、网站来源及回调 URL。可用 `docker compose -f docker-compose.cloud-postgres.yml up -d` 启动隔离的 PostgreSQL 16，主机端口 `54329`、数据库 `lawverify_cloud`。

```powershell
npm --prefix cloud-server run migrate
.\platform-dev.cmd start -Rebuild
.\platform-dev.cmd status
```

平台脚本管理官网 `http://127.0.0.1:4273` 和接口 `http://127.0.0.1:8788`。脚本会停止占用这两个端口的进程，运行前请确认端口归属。使用 `platform-dev.cmd stop` 停止。桌面接入本机账号服务时设置 `LAWVERIFY_ACCOUNT_URL=http://127.0.0.1:8788`。

[平台联调](docs/development/platform-dev-commands.md) · [云端部署](deploy/README.md) · [Docker 部署](docs/deployment/deployment-docker.md)
