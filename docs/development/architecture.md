# 项目架构

| 目录 | 职责 |
| --- | --- |
| `app/src-tauri/` | Tauri 原生窗口、Windows 文件对话框、文件读写和 Python 进程桥接。 |
| `app/law-view/` | Tauri 工作台页面，调用本机案卷、解析、核验及账号入口。 |
| `app/`（开发后端，发布包使用 `local-evidence-cpu` 运行时目录） | Tauri 直接调用 `desktop_backend/`。它处理工作区、账号转发、预览、核验和在线法源查询。项目同时提供 Docling 解析、离线模型及核验流程。 |
| `cloud-server/` | Node 云端 API，提供账号、账务、官网发布和模型及法源网关。 |
| `web/` | 官网、账户中心和运营后台。 |

完整资料见 [文档索引](../README.md)。桌面调用链、开发命令和数据格式见 [运行时架构](system-architecture.md)、[桌面开发与验收](desktop-dev-commands.md) 和 [数据契约](data-contracts.md)。
