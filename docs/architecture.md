# 项目架构

| 目录 | 职责 |
| --- | --- |
| `app/` | React 和 SuperDoc 工作台。`app/src-tauri/` 提供原生窗口、文件对话框和进程桥接。 |
| `server/` | 本机 Go sidecar。处理工作区持久化、解析编排和在线法源查询。 |
| `parser/` | 本机 Python Docling worker 和离线解析依赖。 |
| `cloud-server/` | Node 云端 API，提供账号、账务、官网发布和模型及法源网关。 |
| `web/` | 官网、账户中心和运营后台。 |

桌面调用链、开发命令和数据格式见 [运行时架构](system-architecture.md)、[桌面开发与验收](desktop-dev-commands.md) 和 [数据契约](data-contracts.md)。
