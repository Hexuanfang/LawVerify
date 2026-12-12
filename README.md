# LawVerify

[English](README.en.md) | 简体中文

LawVerify 是面向律师的材料解析、文书核验和人工复核工作台。本仓库包含 Windows 与 macOS 桌面端，以及官网、账户中心、运营后台和 Node 云端服务。

[官网](https://lawverify.zhijing.fun/) · [客户端下载](https://lawverify.zhijing.fun/download)

## 桌面工作台

`app/` 使用 React、SuperDoc 和 Tauri。`server/` 是本地 Go sidecar，经受控文件引用调用 `parser/` 中的 Python Docling。材料解析和 OCR 在本机运行，文书可分片并检索案卷内的证据候选。法源检索和账号使用 Node 云端接口。

```powershell
npm --prefix app ci --ignore-scripts
.\dev-workbench.cmd
```

浏览器在 `http://127.0.0.1:1420` 加载模拟工作台。桌面运行、离线模型配置、Go 构建和验收命令见 [桌面开发说明](docs/desktop-dev-commands.md) 和 [Docling 环境](parser/README.md)。跨进程调用见 [接口约定](docs/interfaces.md) 和 [数据契约](docs/data-contracts.md)。

桌面案卷保存在当前用户应用数据目录下的 `workspace-v1`。 [工作区存储](docs/workspace-storage.md)

## 官网与云端平台

`web/` 提供官网、账户中心和运营后台。`cloud-server/` 提供身份、积分和账务、下载、支付、发票及云端网关，使用 PostgreSQL。使用 Node.js 22.12 或更新的兼容版本，按模块安装依赖。

```powershell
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

[平台联调](docs/platform-dev-commands.md) · [云端部署](deploy/README.md) · [Docker 部署](docs/deployment-docker.md)
