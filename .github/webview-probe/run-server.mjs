import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import http from 'node:http'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { createHash } from 'node:crypto'

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(here, '../../..')
const build = path.join(root, 'server/.work/webview-validation/dist')
const output = path.resolve(process.argv[2] || path.join(here, 'windows'))
const account = 'webview-probe@test.invalid'
const origin = 'http://127.0.0.1:38087'
const headers = { 'x-workspace-account': account }
const docxType = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
const require = createRequire(path.join(root, 'app/package.json'))
const { Document, Packer, Paragraph, TextRun, Table, TableCell, TableRow, Header, Footer, PageNumber, AlignmentType } = require('docx')
const fixtures = path.join(here, 'fixtures')
await fs.mkdir(fixtures, { recursive: true })
await fs.mkdir(output, { recursive: true })

const title = text => new Paragraph({ heading: 'Heading1', children: [new TextRun({ text, bold: true, font: 'SimSun' })] })
const para = text => new Paragraph({ spacing: { after: 180 }, children: [new TextRun({ text, font: 'SimSun', size: 24 })] })
const table = new Table({ rows: [
  new TableRow({ tableHeader: true, children: ['材料编号', '证据名称', '对账金额'].map(text => new TableCell({ children: [para(text)] })) }),
  ...Array.from({ length: 8 }, (_, i) => new TableRow({ children: [
    new TableCell({ children: [para(String(i + 1))] }),
    new TableCell({ children: [para('银行回单及付款凭证')] }),
    new TableCell({ children: [para('人民币 12,345.67 元')] }),
  ] })),
] })
const names = ['合同履行核验', '证据目录审阅']
const manifest = []
for (const [i, name] of names.entries()) {
  const file = path.join(fixtures, name + '.docx')
  let bytes
  try { bytes = await fs.readFile(file) } catch (error) {
    if (error.code !== 'ENOENT') throw error
    const document = new Document({ sections: [{
      headers: { default: new Header({ children: [para('合成案卷 · 跨平台验收')] }) },
      footers: { default: new Footer({ children: [new Paragraph({ alignment: AlignmentType.CENTER, children: ['第 ', PageNumber.CURRENT, ' 页'] })] }) },
      children: [
        title(name),
        para('输入定位标记：双方于二〇二六年四月签订合同。金额包含千位分隔符与小数位。'),
        new Paragraph({ children: [new TextRun({ text: '重点金额 12,345.67 元', bold: true, underline: {} }), new TextRun('，引用《合同》附件。')] }),
        ...Array.from({ length: 36 + i * 6 }, (_, j) => para(`第 ${j + 1} 条　案卷材料显示双方已完成交付、付款和书面确认。需要逐项核对日期、份数、证据关联和金额。转账凭证应与合同条款交叉核对。`)),
        new Paragraph({ pageBreakBefore: true, text: '分页定位标记：附录及分项表格' }),
        table,
        para('文末定位标记：以上为人工合成的测试材料。'),
      ],
    }] })
    bytes = await Packer.toBuffer(document)
    await fs.writeFile(file, bytes, { flag: 'wx' })
  }
  manifest.push({ name, bytes: bytes.length, sha256: createHash('sha256').update(bytes).digest('hex') })
}

const load = name => import(pathToFileURL(path.join(build, name)).href)
const { env } = await load('config/env.js')
Object.assign(env, { WORKSPACE_DATA_DIR: path.join(output, 'data'), APP_DATA_ROOT: output,
  STORAGE_LOCAL_ROOT: path.join(output, 'storage'), FRONTEND_DIST_DIR: path.join(here, 'frontend'),
  AI_GATEWAY_MODE: 'direct', KNOWLEDGE_RAG_MODE: 'local', CLOUD_API_BASE_URL: undefined,
  DATABASE_URL: undefined, YUANDIAN_API_KEY: undefined, LLM_BASE_URL: undefined, LLM_API_KEY: undefined,
  corsOrigins: [origin] })
const { runWithWorkspaceAccount, readWorkspace, writeWorkspace } = await load('store.js')
const { linkageMaterialFingerprint } = await load('intelligence/case-agent.js')
const cases = names.map((name, i) => ({ id: `webview-case-${i}`, name, description: '合成案卷', status: 'draft', createdAt: '2026-12-04' }))
await runWithWorkspaceAccount(account, async () => {
  const state = await readWorkspace()
  assert.equal(state.cases.length, 0, '每次测试使用独立的空工作区')
  state.cases = cases
  await writeWorkspace(state)
})
const backend = (await load('app.js')).createApp().app
const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, origin)
    if (url.pathname === '/qa/status') {
      res.setHeader('content-type', 'application/json')
      return res.end(JSON.stringify({ pid: process.pid, cases, fixtures: manifest }))
    }
    if (url.pathname === '/qa/driver.js') {
      res.setHeader('content-type', 'application/javascript; charset=utf-8')
      return res.end(await fs.readFile(path.join(here, 'driver.js')))
    }
    if (url.pathname === '/qa/export-ready' && req.method === 'POST') {
      const item = cases.find(testCase => testCase.certificateId === url.searchParams.get('id'))
      assert(item, 'Only a synthetic fixture can be marked reviewed')
      await runWithWorkspaceAccount(account, async () => {
        const state = await readWorkspace()
        const certificate = state.certificates.find(document => document.id === item.certificateId)
        const evidenceId = 'synthetic-review-' + item.id
        state.evidences.push({ id: evidenceId, caseId: item.id, name: '合成审阅记录',
          fileName: '合成审阅记录.txt', number: 'QA', type: 'text', ocrText: '合成审阅摘要',
          uploadedAt: '2026-12-04T00:00:00.000Z' })
        certificate.paragraphs = certificate.paragraphs.map(paragraph => ({ ...paragraph, verified: true,
          note: '合成样本已审阅', links: [{ evidenceId, relation: 'support', locator: '合成记录' }] }))
        certificate.linkageInputKey = linkageMaterialFingerprint(
          state.evidences.filter(evidence => evidence.caseId === item.id),
          state.evidenceInsights.filter(insight => insight.caseId === item.id),
        )
        certificate.linkageStale = false
        certificate.verification = undefined
        await writeWorkspace(state)
      })
      res.setHeader('content-type', 'application/json')
      return res.end('{"ok":true}')
    }
    if (url.pathname === '/qa/result' && req.method === 'POST') {
      const text = await new Response(ReadableStreamFromRequest(req)).text()
      const report = JSON.parse(text)
      await fs.writeFile(path.join(output, 'browser.json'), JSON.stringify(report, null, 2))
      return res.end('ok')
    }
    if (url.pathname.startsWith('/api/cloud/')) {
      res.setHeader('content-type', 'application/json')
      return res.end(JSON.stringify({ success: true, data: { user: { email: account, name: '测试律师' },
        organization: { id: 'test', name: '测试组织', membershipId: 'test', role: 'owner' }, enabled: false } }))
    }
    if (url.pathname === '/' && req.method === 'GET') {
      const html = await fs.readFile(path.join(here, 'frontend/index.html'), 'utf8')
      res.setHeader('content-type', 'text/html; charset=utf-8')
      return res.end(html.replace('<head>', `<head><script>sessionStorage.setItem('lawverify-auth-session','local-test');sessionStorage.setItem('lawverify-login-account',${JSON.stringify(account)});</script><script defer src="/qa/driver.js"></script>`))
    }
    backend(req, res)
  } catch (error) {
    console.error(error)
    res.writeHead(500).end('local test error')
  }
})
function ReadableStreamFromRequest(request) {
  return new ReadableStream({
    async start(controller) {
      for await (const chunk of request) controller.enqueue(chunk)
      controller.close()
    },
  })
}
await new Promise((resolve, reject) => {
  server.once('error', reject)
  server.listen(38087, '127.0.0.1', resolve)
})
try {
  for (const [i, name] of names.entries()) {
    const body = new FormData()
    body.set('caseId', cases[i].id)
    body.set('docKey', 'qs')
    body.set('file', new Blob([await fs.readFile(path.join(fixtures, name + '.docx'))], { type: docxType }), name + '.docx')
    const response = await fetch(origin + '/api/documents/import', { method: 'POST', headers, body })
    assert(response.ok, await response.clone().text())
    cases[i].certificateId = (await response.json()).certificate.id
  }
  console.log(JSON.stringify({ ready: true, pid: process.pid, output, cases, manifest }))
} catch (error) {
  server.close()
  throw error
}
