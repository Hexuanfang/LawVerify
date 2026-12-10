import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { after, test } from 'node:test'
import { env } from '../src/config/env.ts'
import { fixturePython, useParserWorkerFixture } from './parser-test-fixtures.mjs'

const scratch = path.resolve(import.meta.dirname, '../../.work')
mkdirSync(scratch, { recursive: true })
const directory = mkdtempSync(path.join(scratch, 'case-memory-reuse-'))
Object.assign(env, { WORKSPACE_DATA_DIR: directory, KNOWLEDGE_RAG_MODE: 'local', DATABASE_URL: undefined,
  AI_GATEWAY_MODE: 'direct', LLM_BASE_URL: 'https://memory.test.invalid', CLOUD_API_BASE_URL: 'https://memory.test.invalid',
  LLM_API_KEY: 'test-only', LLM_MODEL: 'test-only', EMBEDDING_MODEL: undefined, DEBUG_EVENT_URL: undefined })
const { readWorkspace, writeWorkspace, runWithWorkspaceAccount } = await import('../src/store.ts')
const { autoLinkCertificate, rebuildCaseMemory, retryCaseAgent } = await import('../src/service.ts')
const { rememberCaseAgentCredential } = await import('../src/case-agent-billing.ts')
const { closeDocumentParser } = await import('../src/infrastructure/document-jobs.ts')
const account = 'case-memory-reuse@test.invalid'
const text = '原告于2024年3月15日向被告转账借款100000元。'
after(() => rmSync(directory, { recursive: true, force: true }))

async function waitFor(read) {
  const deadline = Date.now() + 10000
  for (;;) {
    const value = await read()
    if (value) return value
    assert.ok(Date.now() < deadline, '等待后台任务超时')
    await delay(20)
  }
}

test('后台和核验共用同一代案件记忆，策略完成前即可读取，取消核验保留后台请求', async t => {
  const oldFetch = globalThis.fetch
  const memoryGate = Promise.withResolvers()
  const strategyGate = Promise.withResolvers()
  let memoryCalls = 0
  let strategyStarted = false
  let providerSignal
  let nextMemoryGate
  const embeddingRequests = []
  const complete = data => Response.json({ choices: [{ message: { content: JSON.stringify(data) } }] })
  globalThis.fetch = async (input, init) => {
    const url = String(input)
    if (url.endsWith('/profile')) return Response.json({ data: { user: { email: account } } })
    if (url.endsWith('/points/consume')) return Response.json({ data: { entry: { id: 'test-charge' }, pointsBalance: 900 } })
    if (url.endsWith('/points/refund')) return Response.json({ data: {} })
    if (url.endsWith('/embeddings')) {
      const { input: inputs } = JSON.parse(init.body)
      embeddingRequests.push(inputs)
      return Response.json({ data: inputs.map((_text, index) => ({ index, embedding: [1, 0] })) })
    }
    assert.ok(url.endsWith('/chat/completions'))
    const messages = JSON.parse(init.body).messages
    const prompt = messages[0].content
    if (prompt.includes('客观案件记忆')) {
      memoryCalls++
      providerSignal = init.signal
      await memoryGate.promise
      await nextMemoryGate?.promise
      const quote = JSON.parse(messages[1].content).evidences[0].parsedTextExcerpt
      return complete({ summary: quote === text ? '借款交付事实' : quote, keyPersons: ['原告'], disputedFacts: [quote], supportMatrix: [] })
    }
    if (prompt.includes('法律文书整体理解助手') || prompt.includes('法律文书关联编排助手')) {
      const { paragraphs } = JSON.parse(messages[1].content)
      return complete({ paragraphs: paragraphs.map(({ paragraphId }) => ({ paragraphId, sentenceFocus: [], evidenceLinks: [], statuteIntents: [], caseIntents: [] })) })
    }
    assert.ok(prompt.includes('主张或抗辩'))
    strategyStarted = true
    await strategyGate.promise
    return complete({ summary: '准备举证', claims: [], nextSteps: [], warnings: [] })
  }
  t.after(() => { globalThis.fetch = oldFetch })

  await runWithWorkspaceAccount(account, async () => {
    rememberCaseAgentCredential('test-only')
    const workspace = await readWorkspace()
    workspace.cases = [{ id: 'case', name: '案件记忆复用', description: '', status: 'draft', createdAt: '2026-11-28', agent: {
      autoAnalyze: true, position: { version: 1, party: '原告', role: 'plaintiff', goals: ['追回本金'], admissions: [], disputes: [], boundaries: [], confirmedAt: '2026-11-28' },
    } }]
    workspace.evidences = [{ id: 'e', caseId: 'case', type: 'text', fileName: 'borrow.txt', name: '借款凭证', number: 'E01',
      ocrText: text, uploadedAt: '2026-11-28', summaryStatus: 'ready', contentHash: 'borrow-hash' }]
    workspace.evidenceInsights = []
    workspace.caseContextMemories = []
    workspace.certificates = [{ id: 'doc', caseId: 'case', title: '起诉状', docKey: 'qs', focus: '', createdAt: '2026-11-28',
      paragraphs: [{ id: 'p', text, verified: false }] }]
    await writeWorkspace(workspace)

    await rebuildCaseMemory('case')
    await waitFor(() => memoryCalls === 1)
    const controller = new AbortController()
    const progressed = Promise.withResolvers()
    const verification = assert.rejects(autoLinkCertificate('doc', message => {
      if (message.includes('正在梳理案件背景')) progressed.resolve()
    }, { signal: controller.signal }), { name: 'AbortError' })
    try {
      await progressed.promise
      await delay(40)
      assert.equal(memoryCalls, 1, '后台和核验只应产生一次案件记忆请求')
      controller.abort()
      await verification
      assert.equal(providerSignal.aborted, false, '核验取消不应中断仍在等待的后台')
      memoryGate.resolve()
      await waitFor(() => strategyStarted)
      const stored = await readWorkspace()
      assert.equal(stored.caseContextMemories[0]?.summary, '借款交付事实', '策略生成前应已保存记忆')
      assert.equal(stored.cases[0].agent.task.status, 'processing')
    } finally {
      controller.abort()
      memoryGate.resolve()
      strategyGate.resolve()
      await verification.catch(() => {})
      await waitFor(async () => ['ready', 'failed'].includes((await readWorkspace()).cases[0]?.agent?.task?.status))
    }
    assert.equal((await readWorkspace()).cases[0].agent.task.status, 'ready')

    const correctParsedText = async amount => {
      const current = await readWorkspace()
      current.evidences[0].ocrText = text.replace('100000', amount)
      await writeWorkspace(current)
      return current.evidences[0].ocrText
    }
    // 人工校正解析文字，原件哈希不变。先拦住生成，再修改一次，验证旧结果无法写回。
    await correctParsedText('120000')
    nextMemoryGate = Promise.withResolvers()
    const outdated = assert.rejects(autoLinkCertificate('doc'), /材料在核验期间已更新/)
    void outdated.catch(() => {})
    try {
      await waitFor(() => memoryCalls === 2)
      const corrected = await correctParsedText('130000')
      nextMemoryGate.resolve()
      await outdated
      assert.equal((await readWorkspace()).caseContextMemories[0].summary, '借款交付事实')
      await autoLinkCertificate('doc')
      assert.equal(memoryCalls, 3)
      assert.equal((await readWorkspace()).caseContextMemories[0].summary, corrected)
    } finally {
      nextMemoryGate.resolve()
      await outdated.catch(() => {})
    }

    const coldFixture = await readWorkspace()
    coldFixture.caseContextMemories = []
    coldFixture.evidences[0].ocrText = text.replace('100000', '140000')
    await writeWorkspace(coldFixture)
    Object.assign(env, { EMBEDDING_BASE_URL: 'https://memory.test.invalid', EMBEDDING_MODEL: 'test-embedding', EMBEDDING_DIMENSION: 2 })
    await autoLinkCertificate('doc')
    assert.equal(embeddingRequests.length, 2)
    assert.ok(embeddingRequests.flat().some(input => input.includes('＊＊')))
    assert.ok(embeddingRequests.flat().every(input => !input.includes('原告')), '首轮即使用刚生成的记忆脱敏')
    await autoLinkCertificate('doc')
    assert.equal(embeddingRequests.length, 3, '复跑只调用查询向量，材料向量可复用')
  })
})

async function withClosingBatch(t, { lastFile }, run) {
  const owner = `closing-${lastFile ?? 'parsed'}@test.invalid`
  const oldFetch = globalThis.fetch
  const memoryInputs = []
  t.after(() => { globalThis.fetch = oldFetch })
  globalThis.fetch = async (input, init) => {
    const url = String(input)
    if (url.endsWith('/profile')) return Response.json({ data: { user: { email: owner } } })
    if (url.endsWith('/points/consume')) return Response.json({ data: { entry: { id: 'test-charge' }, pointsBalance: 900 } })
    if (url.endsWith('/points/refund')) return Response.json({ data: {} })
    assert.ok(url.endsWith('/chat/completions'))
    const messages = JSON.parse(init.body).messages
    if (messages[0].content.includes('律师证据理解与记忆抽取助手')) {
      return Response.json({ choices: [{ message: { content: JSON.stringify({ summary: '合同金额待核对', keyFacts: ['核对合同金额'] }) } }] })
    }
    assert.match(messages[0].content, /客观案件记忆/)
    memoryInputs.push(JSON.parse(messages[1].content).evidences.map(item => item.number))
    return Response.json({ choices: [{ message: { content: JSON.stringify({ summary: '借款交付事实', supportMatrix: [] }) } }] })
  }
  await runWithWorkspaceAccount(owner, async () => {
    rememberCaseAgentCredential('test-only')
    const workspace = await readWorkspace()
    workspace.cases = [{ id: 'closing', name: '材料收尾', description: '', status: 'draft', createdAt: '2026-11-28' }]
    workspace.evidences = [{ id: 'first', caseId: 'closing', type: 'text', fileName: 'borrow.txt', name: '借款凭证', number: 'E01',
      ocrText: text, uploadedAt: '2026-11-28', summaryStatus: 'ready', contentHash: 'first' }]
    if (lastFile) workspace.evidences.push({ id: 'last', caseId: 'closing', type: 'text', fileName: lastFile, name: '扫描件', number: 'E02',
      ocrText: '', uploadedAt: '2026-11-28', summaryStatus: 'idle', sourceDataUrl: 'data:text/plain;base64,dGVzdA==' })
    workspace.caseContextMemories = []
    await writeWorkspace(workspace)
    await run(memoryInputs)
  })
}

test('已齐的最后一批材料跳过记忆合并等待', async t => {
  await withClosingBatch(t, {}, async memoryInputs => {
    const start = performance.now()
    await retryCaseAgent('closing')
    await waitFor(async () => (await readWorkspace()).cases[0].agent.task.status === 'ready')
    const elapsed = performance.now() - start
    console.log(`已解析材料收尾到记忆就绪 ${elapsed.toFixed(0)} ms`)
    assert.ok(elapsed < 3400, `最后一批不应多等 2.5 秒，实际 ${elapsed.toFixed(0)} ms`)
    assert.deepEqual(memoryInputs, [['E01']])
  })
})

for (const { status, sources, suffix } of [
  { status: 'review_required', sources: ['E01'], suffix: 'review' },
  { status: 'ready', sources: ['E01', 'E02'], suffix: 'ready' },
]) test(`最后一份解析结束为 ${status} 后只生成一次可用材料的记忆`, { skip: !fixturePython(), timeout: 15000 }, async t => {
  useParserWorkerFixture(env, directory)
  const worker = path.join(directory, 'document-parser/worker.py')
  const released = `test-worker-release-${suffix}`
  const release = path.join(directory, 'parsing', released)
  const running = `test-worker-running-${suffix}`
  const fileName = `hold-parsing-${suffix}.txt`
  writeFileSync(worker, readFileSync(worker, 'utf8')
    .replace('hold-parsing.txt', fileName).replace('test-worker-running', running)
    .replace('time.sleep(30)', `while not Path(os.environ["LAWVERIFY_PARSER_ROOT"], "${released}").exists():\n                time.sleep(0.02)`)
    .replace('"reviewRequired": True', `"reviewRequired": ${status === 'ready' ? 'False' : 'True'}`))
  t.after(() => closeDocumentParser())

  await withClosingBatch(t, { lastFile: fileName }, async memoryInputs => {
    await retryCaseAgent('closing')
    try {
      await waitFor(() => existsSync(path.join(directory, 'parsing', running)))
      // 保持解析运行超过原来的合并窗口，检查后台有无抢跑。
      await delay(3100)
      assert.equal(memoryInputs.length, 0, '最后一份仍在解析，不应生成半批记忆')
    } finally {
      writeFileSync(release, '')
    }
    await waitFor(async () => (await readWorkspace()).cases[0].agent.task.status === 'ready')
    const workspace = await readWorkspace()
    const last = workspace.evidences.find(item => item.id === 'last')
    assert.equal(last.parsing.status, status)
    assert.deepEqual(memoryInputs, [sources])
    if (status === 'ready') assert.equal(last.summaryStatus, 'ready')
    else assert.match(workspace.cases[0].agent.task.stage, /1 份材料仍待解析或审核/)
  })
})
