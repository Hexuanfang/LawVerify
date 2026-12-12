# LawVerify 桌面工作台

按 源项目固定原型 实现。十余个状态复用 shadcn/ui 的 Radix 组件组合和原型令牌。模拟服务位于 `src/services/local-api/`，SuperDoc 适配、文书加载及两种 Word 产物位于 `src/features/document-editor/`。

## 运行

在本目录用 Node.js 22.12+ 执行。

```sh
npm ci
npm test
npm run dev
```

浏览器开发入口为 `http://127.0.0.1:1420`。已装 Tauri 2 CLI 和对应系统构建工具链时，在本目录执行 `cargo tauri dev` 启动桌面宿主。浏览器入口和桌面样例案卷使用模拟状态。Tauri 中新导入的材料和文书通过本机后端解析。浏览器导出触发下载。Tauri 宿主由受限命令写入系统下载目录，遇到同名 DOCX 加序号。

## 模拟版范围

案件、任务和复核状态驻留内存。本轮覆盖文本原材料解析及读不到文字的补录流程，支持 DOCX、TXT、Markdown 作为待核验文书。DOCX 保留原始文书，文本和内置样例经 SuperDoc 映射为工作稿。模拟版的法源、核验和账户使用本地演示数据。

SuperDoc 同时负责显示及 DOCX 编排。带批注版使用 Word 原生批注，清洁版由 SuperDoc 插入另起页的核验报告。未能加载的文书、导出门禁与保存异常在用户界面反馈。

## 桌面账号与联调

桌面启动支持 LawVerify 账号的邮箱密码、手机验证码登录和注册。账号页显示当前账号资料，提供官网账户中心和退出登录。选择「使用离线工作台」可直接使用本机功能。案卷保存在当前系统用户的本机工作区，云端账号用于登录与账户资料。

原生桌面用随包的同版本 `lawverify-server` 访问账号服务，默认地址为 `https://lawverify.zhijing.fun`。本地联调时，在启动 Tauri 的环境设置 `LAWVERIFY_ACCOUNT_URL=http://127.0.0.1:8788`。开发用 Go sidecar 放在 `.work/bin/`，也可通过 `LAWVERIFY_GO_SERVER` 指定同版本二进制。

按 [Node 平台联调说明](../docs/platform-dev-commands.md) 启动带独立 PostgreSQL 的测试实例后，在本目录执行 `VITE_LAWVERIFY_ACCOUNT_DEV=1 npm run dev` 可用浏览器联调同一登录入口。开发代理默认访问 `http://127.0.0.1:8788`，可用 `LAWVERIFY_ACCOUNT_URL` 指定测试服务。不设置 `VITE_LAWVERIFY_ACCOUNT_DEV` 时，浏览器进入现有演示工作台。真实短信收发需要测试实例配置短信供应商。

## 验收

- [操作验收脚本](../tests/e2e/acceptance_flow.js) 使用合成案件跑到两种 Word 导出。
- [WebKit 截图入口](../tests/e2e/webkit_capture.py) 接受视口宽度、HTML 文件及输出目录三个参数。依赖具有图形会话的 Linux WebKitGTK 4.1。传入第四个参数 `flow` 时执行操作验收与下载。

## 桌面 Docling 后端

真实材料解析和候选检索在 Tauri 桌面入口使用本机 Go 与 Python。按 [Docling 环境与启动](../parser/README.md) 准备 sidecar 和模型后启动。已有示例案卷及独立浏览器入口继续使用演示数据。
