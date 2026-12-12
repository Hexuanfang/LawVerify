# 桌面法源检索接入

桌面工作区在用户登录后，通过本机 Go sidecar 请求云端 MCP 网关。元典与北大法宝的法源查询由 Go 编排。服务端在云端保存供应商凭据，通过网关的工具白名单和访问权限控制调用。 [接口与调用约定](interfaces.md)

- 桌面法源编排位于 [legal.go](../server/cmd/lawverify-server/legal.go)，北大法宝响应适配位于 [legal_pkulaw.go](../server/cmd/lawverify-server/legal_pkulaw.go)。
- 云端供应商参数由 [云端环境模板](../cloud-server/.env.example) 定义。请求入口位于 [AI 网关](../cloud-server/src/routes/ai.ts)。
- 在 `server/` 运行 `go test ./...`，覆盖供应商响应、候选、会话和账务状态的回归。
