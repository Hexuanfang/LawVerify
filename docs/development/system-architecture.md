# 运行时架构

```mermaid
flowchart LR
    Host -->|JSON Lines| Python["app/desktop_backend Python 后端"]
    Python -->|本机进程| Docling["Python Docling"]
    Python --> Files["workspace-v1 本机文件库"]
    Python -->|HTTPS| Cloud["Node 云端 API"]
    Web["官网与后台"] -->|HTTP API| Cloud
    Cloud --> Postgres["PostgreSQL"]
    Cloud --> Providers["模型和 MCP 供应商"]
```

材料解析、OCR 和工作区保存由本机 Python 后端完成。在线法源查询按当前账号授权从本机 Python 后端访问云网关。Tauri 宿主提供进程桥接与原生文件操作。 [接口与调用约定](interfaces.md)
