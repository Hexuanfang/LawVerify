# 运行时架构

```mermaid
flowchart LR
    App["React + SuperDoc"] -->|Tauri IPC| Host["Tauri 桌面宿主"]
    Host -->|JSON Lines| Go["本机 Go sidecar"]
    Go -->|本机进程| Docling["Python Docling"]
    Go --> Files["workspace-v1 本机文件库"]
    Go -->|HTTPS| Cloud["Node 云端 API"]
    Web["官网与后台"] -->|HTTP API| Cloud
    Cloud --> Postgres["PostgreSQL"]
    Cloud --> Providers["模型和 MCP 供应商"]
```

材料解析、OCR 和工作区保存由桌面侧完成。在线法源查询按当前账号授权从本机 Go sidecar 访问云网关。浏览器开发入口可以用模拟数据，原生桌面用随包 Python 和模型完成真实解析。 [接口与调用约定](interfaces.md)
