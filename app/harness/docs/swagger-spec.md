# Swagger 在线调试规格与验收

## 接口和权限

服务提供 `GET /docs` 和支撑该页面的 OpenAPI 描述与静态资源。OpenAPI 展示 `POST /v2/verify` 和 `GET /healthz`，均提供响应示例，统一核验另有可编辑的 JSON 请求示例。探活可直接执行，POST 继续使用现有 `Authorization: Bearer` 鉴权。Swagger 的 `Authorize` 输入服务令牌本身，页面自动添加 `Bearer` 前缀。页面刷新后须重新授权。

文档与示例是合成数据。未授权访问文档只可看到接口和合成示例；服务端的实际案卷内容、配置或令牌由原有权限控制。手动调试时使用当前实例授权的文书与证据。页面、样式、脚本、接口说明及请求均从服务同源地址加载。复用 FastAPI 并随项目保存用户要求的 Swagger UI 静态发布文件，不需要为运行服务安装 npm 包。启动、端口、HTTP 错误和案卷权限沿用[主接口约定](service-api.md)。

## 实施与验收

| 顺序 | 验收条件 |
| --- | --- |
| 1 | `GET /docs` 返回可加载的 Swagger 页面、固定版本的本地脚本和样式。`GET /openapi.json` 只列统一核验与探活，均有 `200` 示例，POST 有 JSON 请求示例 |
| 2 | Swagger 只对统一核验显示 Bearer 授权。有合成令牌的 POST 成功，缺令牌仍返回 `401`，探活无需令牌。页面与 OpenAPI 无实际配置、案卷文本或凭据，授权不写入浏览器持久存储 |
| 3 | 用合成案卷回放统一请求示例，核对证据引用和法源关联。适用的回归测试见[统一核验规格](unified-verification-spec.md) |

Swagger 静态资源的自托管方式见 [FastAPI 官方文档](https://fastapi.tiangolo.com/how-to/custom-docs-ui-assets/)，认证格式见 [OpenAPI Bearer 说明](https://swagger.io/docs/specification/v3_0/authentication/bearer-authentication/)。

## 静态资源来源

`evidence_harness/swagger_assets` 使用 `swagger-ui-dist` 5.36.0 的 JavaScript、CSS、图标及许可证声明，保留发布文件内容。npm 归档的 SHA-512 完整性值为 `sha512-Lt6/Kb0gXmLdiabLhvso4VdJP9V7qJWB0zh0gzeXUV3+CMOTzMmvpJRSXN7EAjfwixwmoi9ezDbLHiexC7lA9A==`。更新资源时，先核对官方发布归档的版本和完整性，再替换相应文件及许可证并运行浏览器验收。运行服务时无需获取远程静态文件。[Swagger UI 5.36.0 发布包](https://www.npmjs.com/package/swagger-ui-dist/v/5.36.0)

## 验收记录

首次启用 Swagger 时，自动化 Chrome 以合成案卷验证 `Authorize` 和 `Try it out`。页面调试请求均为同源，刷新后授权状态清除。
