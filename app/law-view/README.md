# LawVerify · 文书核验工作台

独立 React / Radix UI / Vite / SuperDoc 前端工程。当前流程见[网页端引导式核验规格](网页端引导式核验规格.md)和[LawVerify 全流程交互原型](../../docs/design/LawVerify-全流程交互原型.html)。采用 LawVerify 深蓝目录、品牌蓝主操作、浅色文书区域以及每步一个主要动作。所有案件共用同一个三栏引导式工作台。登录页使用 LawVerify 原始字标与小核桃插画，保留邮箱、手机号及离线工作台入口。首次开启只预置青屿设备示例案，浏览器已有案卷和附件继续使用原有存储。

## 启动

需要 Node.js 22.12+（Windows 和 macOS 共用同一源码）。

```sh
npm ci
npm run dev
```

打开 http://127.0.0.1:1435/，选择「使用离线工作台」，进入青屿设备示例案。

```sh
npm test
npm run build
npm run preview
```

`dist/` 为静态构建产物，不需要 Node.js 后端。生产构建应通过 HTTP(S) 提供，浏览器打开本地 `file://` 路径可能无法加载模块、Worker 及 IndexedDB。

## 源码结构

| 目录 | 职责 |
| --- | --- |
| `src/features/` | 案件库、账号、三栏核验、补证、原材料及报告 |
| `src/components/` | Radix UI 基础组件、原格式文书和材料预览 |
| `src/lib/word.js` | SuperDoc 原生定位、隔离工作稿修改、Word 导出 |
| `src/lib/files.js` | 原件及工作稿分离存储、原文件下载及 SHA-256 |
| `src/lib/review.js` | 关联事实、日期候选和复核状态规则 |
| `src/lib/harness.js` | 将真实 `final.json` 回执投影至核验界面 |
| `src/data/`、`public/fixtures/` | 虚构案卷及可直接预览的 DOCX、PDF 原文件 |
| `tests/`、`tools/` | 状态回归、浏览器验收、合成原件生成 |

## 原件与工作稿

导入时保留原始 `File` 字节及 SHA-256，存放在浏览器 IndexedDB；新增修订写入新的工作稿记录。原材料页面的解析原文可独立修改和保存，原始文件不参与解析文本保存。

- DOCX：SuperDoc 使用 `viewing` 模式载入源文件，用户确认修订时在隔离工作稿执行原位 OOXML 操作。文书标签是界面覆盖层，不写入原始 DOCX。
- PDF：SuperDoc PDF 模块配合本地 PDF.js Worker、CMap 和字体资源打开原文件，引用可定位页码与文本层。图片使用原文件显示，文本使用原始文件内容读取；其他暂不具备原生预览的格式可以下载原件。
- 实际显示的分页、字形和复杂表格还取决于本机字体及 SuperDoc 对相应 OOXML 特性的支持情况。文件字节保留与屏幕像素级一致是两个独立验收条件。
- 本地预览已关闭 SuperDoc 的默认使用遥测。无配置的云端核验、账号和法源服务不会由本前端示例启动。

## Harness 接入边界

虚构案例用于演示已通过、待补证、集中复核、关联修订及保留限制的完整交互。该示例的合同期限为人工确认候选。

Tauri 主窗口使用本项目页面。原生模式通过 `desktop_backend` 创建并恢复案卷、导入和解析材料、保存工作稿、启动和取消 Harness 核验、消费当前版本的实际回执，并导出 Word。登录后模型、OCR 和 MCP 统一通过 LawVerify 云网关，未匹配的材料显示待核。独立浏览器开发模式仍支持导入 `document_review` 生成的 `final.json`。

统一解析与核验运行页的「核验信息」接收后端自动候选，允许确认案件背景、文书类型、程序阶段、核验范围、事实日期、材料范围、外发许可及专项检查项。材料解析与智能深度核验使用同一运行页，确认后直接启动核验。确认全部待核文书后按顺序执行；暂停或中断后可从已保存的材料与回执继续，当前未保存片段可能重核。文书类型对应的应核验元素由 `src/data/doc-element-profile.json` 提供，沿用 [设计配置](../../docs/design/verification/doc-element-profile.json) 的同版副本，后端返回的原文识别计数仅用于定位待复核元素。

## 依赖与授权

采用本机现有 LawVerify 已使用的版本组合：React 19.3.0、Radix UI 1.8.1、Vite 8.3.0、SuperDoc 2.34.0；PDF.js 5.7.284 使用 SuperDoc 已锁定的兼容版本，供获批准的 PDF 模块注入。版本由 `package-lock.json` 锁定。SuperDoc 使用 AGPLv3／商业双许可，闭源商业发布应核对官方授权条件。参见 [SuperDoc](https://www.superdoc.dev/) 和 [原生文书引擎说明](https://docs.superdoc.dev/resources/how-superdoc-works/)。

## 验证

`npm test` 运行纯业务状态测试。生产构建后，`tools/browser-check.mjs` 可使用已安装的 Playwright Core 和 Edge 从独立静态服务器验证原件加载、定位、修订、补证及导出。验证截图和日志默认写入项目外层 `.work/law-view-verification/`，亦可通过第四个命令行参数指定。附带的旧示例原件夹具仅用于已有浏览器案卷的兼容读取。

本机运行示例：

```powershell
node tools/browser-check.mjs . 'C:\path\to\playwright-test-project\package.json'
```

如需重新生成虚构的原件文件，使用仓库已有支持 `python-docx` 的解析环境运行 `tools/generate-fixtures.py`。已生成夹具随源码提供，应用运行不依赖 Python。
