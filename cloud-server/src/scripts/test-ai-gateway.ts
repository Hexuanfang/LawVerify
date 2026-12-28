import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import jwt from 'jsonwebtoken'
import { Pool } from 'pg'
import { config } from '../config.js'
import { createApp } from '../app.js'
import { runMigrations } from '../infrastructure/migrations.js'
import { getPool, query } from '../infrastructure/postgres.js'
import { registerAccount } from '../commercial/auth-service.js'
import { reconcileAiRequests } from '../ai-request-store.js'

if (!config.DATABASE_URL) throw new Error('Gateway integration test requires PostgreSQL.')
const administrative = new Pool({ connectionString: config.DATABASE_URL })
const schema = `ai_test_${randomUUID().replace(/-/g, '')}`
const databaseUrl = new URL(config.DATABASE_URL)
databaseUrl.searchParams.set('options', `-c search_path=${schema},public`)
config.DATABASE_URL = databaseUrl.toString()
const originalFetch = globalThis.fetch
let failed = false
let primaryUnavailable = false
let upstreamCalls = 0
let mcpReply: ((id: number | string) => Response) | undefined
let streamMode: 'normal' | 'split' | 'interrupted' = 'normal'
let chatGate: Promise<void> | undefined
const caseEndpoint = 'https://apim-gateway.pkulaw.com/mcp-case-search-service'
const statuteEndpoint = 'https://apim-gateway.pkulaw.com/mcp-law-search-service'
const historyEndpoint = 'https://apim-gateway.pkulaw.com/pkulaw-statute-history/mcp'
const articleEndpoint = 'https://apim-gateway.pkulaw.com/mcp-fatiao'
const keywordEndpoint = 'https://apim-gateway.pkulaw.com/mcp-case'
const ocrEndpoint = 'https://model.test.invalid/layout_parsing'
const yuanLawEndpoint = 'https://open.chineselaw.com/mcp/law/stream'
const yuanCaseEndpoint = 'https://open.chineselaw.com/mcp/case/stream'
const yuanCalls: string[] = []
const pkulawCalls: Array<{ url: string; session: string | null; body: Record<string, unknown> }> = []
Object.assign(config, {
  AI_GATEWAY_ENABLED: true,
  LLM_BASE_URL: 'https://model.test.invalid/v1', LLM_API_KEY: 'test-secret', LLM_MODEL: 'test-model',
  LLM_TEXT_FALLBACK_ENABLED: false,
  LLM_VISION_BASE_URL: 'https://secondary.test.invalid/v1', LLM_VISION_API_KEY: 'secondary-test-secret', LLM_VISION_MODEL: 'fallback-model',
  EMBEDDING_BASE_URL: 'https://model.test.invalid/v1', EMBEDDING_API_KEY: 'test-secret', EMBEDDING_MODEL: 'test-embedding',
  LAWVERIFY_MCP_PROVIDERS: 'all',
  YUANDIAN_MCP_URL: 'https://model.test.invalid/mcp', YUANDIAN_API_KEY: 'test-secret',
  WK_MCP_URL: 'https://model.test.invalid/wk/mcp', WK_API_KEY: 'test-secret',
  PKULAW_MCP_URL: caseEndpoint, PKULAW_API_KEY: 'test-secret',
  GLM_OCR_URL: ocrEndpoint, GLM_OCR_API_KEY: 'test-secret',
})
globalThis.fetch = async (input, init) => {
  const url = String(input)
  const pkulaw = [caseEndpoint, statuteEndpoint, historyEndpoint, articleEndpoint, keywordEndpoint].includes(url)
  const yuan = [yuanLawEndpoint, yuanCaseEndpoint].includes(url)
  const secondary = url === 'https://secondary.test.invalid/v1/chat/completions'
  assert.ok(pkulaw || yuan || secondary || url.startsWith('https://model.test.invalid/'), 'only mocked providers may receive requests')
  upstreamCalls += 1
  const headers = new Headers(init?.headers)
  assert.equal(headers.get('authorization'), secondary ? 'Bearer secondary-test-secret' : 'Bearer test-secret')
  if (String(input).endsWith('/audio/transcriptions')) {
    assert.ok(init?.body instanceof FormData)
    assert.equal(init.body.get('model'), 'test-speech')
    return Response.json({ text: '我代理被告。' })
  }
  const body = JSON.parse(String(init?.body))
  if (body.model === 'fallback-model') assert.ok(secondary)
  if (failed) return new Response('upstream failed', { status: 503 })
  if (mcpReply && body.jsonrpc === '2.0') return mcpReply(body.id)
  const protocolResult = body.method === 'initialize' ? { protocolVersion: '2024-11-05', capabilities: {}, serverInfo: { name: 'test', version: '1' } }
    : body.method === 'tools/list' ? { tools: [] } : undefined
  const toolResult = { structuredContent: body.params?.name?.includes('detail')
    ? { data: { gid: 'test-detail', content: '测试详情' } } : { result: [] } }
  if (url === ocrEndpoint) {
    assert.equal(body.model, 'glm-ocr')
    assert.match(body.file, /^data:(?:image\/png|application\/pdf);base64,/)
    assert.equal(body.return_crop_images, false)
    assert.equal(body.need_layout_visualization, false)
    if (chatGate) await chatGate
    const count = body.file.startsWith('data:application/pdf;') ? 2 : 1
    return Response.json({ layout_details: Array.from({length:count},()=>[]), data_info: { num_pages: count, pages: Array.from({length:count},()=>({})) } })
  }
  if (yuan) {
    yuanCalls.push(url)
    assert.equal(body.params?._meta?.['lawverify/source'], undefined)
    return Response.json({ jsonrpc: '2.0', id: body.id, result: protocolResult ?? toolResult })
  }
  if (primaryUnavailable && body.model === 'test-model') return new Response('primary busy', { status: 503 })
  if (pkulaw) {
    const statute = url === statuteEndpoint
    pkulawCalls.push({ url, session: headers.get('mcp-session-id'), body })
    if (body.method === 'initialize') {
      return Response.json({ jsonrpc: '2.0', id: body.id, result: protocolResult },
        { headers: { 'mcp-session-id': statute ? 'statute-session' : 'case-session' } })
    }
    if (body.method === 'notifications/initialized') return new Response(null, { status: 202 })
    const result = statute ? { result: [{ gid: 'law-577', law_title: '中华人民共和国民法典', article_label: '577.0' }] }
      : url === historyEndpoint ? { [body.params.name === 'list_law_versions' ? 'versions' : 'timeline']: [] }
      : url === articleEndpoint || body.params?.name?.includes('detail') ? { gid: 'detail-1', content: '详情' }
      : url === keywordEndpoint ? { items: [] } : { authoritative_cases: [{ gid: 'case-1', title: '民间借贷案例' }], ordinary_cases: [] }
    const reply = { jsonrpc: '2.0', id: body.id, result: protocolResult ?? { structuredContent: result } }
    return statute ? new Response(`data: ${JSON.stringify(reply)}\n\n`, { headers: { 'content-type': 'text/event-stream' } }) : Response.json(reply)
  }
  if (String(input).endsWith('/mcp')) {
    if (body.method === 'notifications/initialized') return new Response(null, { status: 202 })
    return new Response(JSON.stringify({ jsonrpc: '2.0', id: body.id, result: protocolResult ?? toolResult }),
      { headers: { 'content-type': 'not-a-media-type' } })
  }
  if (String(input).endsWith('/embeddings')) return Response.json({
    data: body.input.map((_: string, index: number) => ({ index, embedding: Array(1024).fill(0.1) })),
  })
  if (chatGate) await chatGate
  if (body.stream && streamMode !== 'normal') {
    const chunks = streamMode === 'split'
      ? ['data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DO', 'NE]', '\n\n']
      : ['data: {"choices":[{"delta":{"content":"[DONE]"}}]}\n\n']
    return new Response(new ReadableStream({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(new TextEncoder().encode(chunk))
        controller.close()
      },
    }), { headers: { 'content-type': 'text/event-stream' } })
  }
  if (body.stream) return new Response('data: {"choices":[{"delta":{"content":"ok"}}]}\r\n\r\ndata: [DONE]\r\n\r\n',
    { headers: { 'content-type': 'text/event-stream' } })
  assert.ok(['test-model', 'approved-model', 'fallback-model'].includes(body.model), 'only approved models reach provider')
  if (body.response_format?.type === 'json_schema') {
    assert.equal(body.response_format.json_schema.name, 'evidence_test')
    assert.equal(body.response_format.json_schema.strict, true)
    assert.equal(body.enable_thinking, false)
  }
  return Response.json({ choices: [{ message: { content: 'ok' } }] })
}
let server: ReturnType<ReturnType<typeof createApp>['listen']> | undefined
try {
  await administrative.query(`CREATE SCHEMA ${schema}`)
  await runMigrations()
  const session = await registerAccount({
    email: `gateway-${randomUUID()}@test.invalid`, password: 'test-password-123',
    ownerName: '测试律师', organizationName: '测试机构',
  })
  await query('UPDATE point_accounts SET balance_points=300 WHERE user_id=$1', [session.user.id])
  const app = createApp()
  server = app.listen(0, '127.0.0.1')
  await new Promise<void>(resolve => server!.once('listening', resolve))
  const port = (server.address() as { port: number }).port
  const accountRequest = (path: string, token: string, body?: unknown) => originalFetch(
    `http://127.0.0.1:${port}/api/account/${path}`, {
      method: body === undefined ? 'GET' : 'POST',
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  const login = async () => {
    const response = await accountRequest('login', '', { email: session.user.email, password: 'test-password-123' })
    assert.equal(response.status, 200)
    return (await response.json() as { data: { token: string } }).data.token
  }
  const webToken = await login()
  const desktopToken = await login()
  for (const token of [session.token, webToken, desktopToken]) {
    assert.equal((await accountRequest('profile', token)).status, 200, 'new login must not evict existing sessions')
  }
  const webBalance = await (await accountRequest('me', webToken)).json() as { data: { pointsBalance: number } }
  const desktopBalance = await (await accountRequest('me', desktopToken)).json() as { data: { pointsBalance: number } }
  assert.equal(webBalance.data.pointsBalance, desktopBalance.data.pointsBalance)
  assert.equal((await accountRequest('logout', webToken, {})).status, 200)
  assert.equal((await accountRequest('profile', webToken)).status, 401, 'logout revokes only the supplied session')
  assert.equal((await accountRequest('profile', desktopToken)).status, 200)
  const expiringToken = await login()
  const claims = jwt.decode(expiringToken) as { sessionId: string }
  await query("UPDATE account_sessions SET expires_at=NOW()-INTERVAL '1 second' WHERE id=$1", [claims.sessionId])
  assert.equal((await accountRequest('profile', expiringToken)).status, 401)
  const unregisteredToken = jwt.sign({
    ...jwt.decode(desktopToken) as Record<string, unknown>, sessionId: randomUUID(),
  }, config.JWT_SECRET)
  assert.equal((await accountRequest('profile', unregisteredToken)).status, 401)
  console.log('PASS: web/desktop simultaneous login, shared balance, independent logout, expiry and unknown-session rejection')
  const request = (path: string, payload: unknown, token = session.token, id: string = randomUUID(), extra: Record<string, string> = {}) => originalFetch(
    `http://127.0.0.1:${port}/api/ai/${path}`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}`, 'x-ai-request-id': id, 'Content-Type': 'application/json', ...extra },
      body: JSON.stringify(payload),
    })
  const charge = (id: string, token = session.token) => originalFetch(
    `http://127.0.0.1:${port}/api/ai/requests/${id}/charge`, { headers: { Authorization: `Bearer ${token}` } })
  const chat = { messages: [{ role: 'user', content: 'test' }] }
  config.LAWVERIFY_MCP_PROVIDERS = 'pkulaw'
  const beforeDisabled = upstreamCalls
  const availability = await originalFetch(`http://127.0.0.1:${port}/api/ai/status`, {
    headers: { Authorization: `Bearer ${session.token}` },
  })
  assert.deepEqual((await availability.json() as { cases: unknown }).cases, { yuandian: false, wk: false, pkulaw: true })
  for (const provider of ['yuandian', 'wk']) {
    for (const method of ['initialize', 'tools/call']) {
      const response = await request(`mcp/${provider}`, { jsonrpc: '2.0', id: 1, method })
      assert.equal(response.status, 503)
    }
  }
  assert.equal(upstreamCalls, beforeDisabled)
  config.LAWVERIFY_MCP_PROVIDERS = 'all'
  assert.equal((await request('chat/completions', chat, '')).status, 401)
  const beforeRejected = upstreamCalls
  assert.equal((await request('chat/completions', { ...chat, model: 'attacker-model' })).status, 400)
  assert.equal((await request('chat/completions', { ...chat, model: 'fallback-model' })).status, 400)
  assert.equal(upstreamCalls, beforeRejected, 'unapproved models must not reach provider')
  config.LLM_CHAT_MODELS = 'approved-model,fallback-model'
  assert.equal((await request('chat/completions', { ...chat, model: 'approved-model' })).status, 200)
  assert.equal((await request('chat/completions', { ...chat, model: 'fallback-model', enable_thinking: false, response_format: {
    type: 'json_schema', json_schema: { name: 'evidence_test', strict: true, schema: { type: 'object' } },
  } })).status, 200)
  const ocr = await request('ocr/layout-parsing', { file: 'data:image/png;base64,aGVsbG8=' })
  assert.equal(ocr.status, 200)
  assert.deepEqual((await ocr.json() as {layout_details:unknown}).layout_details, [[]])
  assert.equal((await request('ocr/layout-parsing', { file: 'http://127.0.0.1/private' })).status, 400)
  const documentRequest = { file: `data:application/pdf;base64,${Buffer.from('%PDF-test').toString('base64')}`, expectedPages: 2 }
  const documentOcr = await request('ocr/document-parsing', documentRequest)
  assert.equal(documentOcr.status, 200, await documentOcr.clone().text())
  assert.equal((await documentOcr.json() as {layout_details:unknown[]}).layout_details.length, 2)
  const beforeInvalidPdf = upstreamCalls
  assert.equal((await request('ocr/document-parsing', {...documentRequest,expectedPages:31})).status,400)
  assert.equal((await request('ocr/document-parsing', {file:'data:application/pdf;base64,aGVsbG8=',expectedPages:2})).status,400)
  assert.equal(upstreamCalls,beforeInvalidPdf)
  const capabilitiesUrl = `http://127.0.0.1:${port}/api/ai/assistant/capabilities`
  const capabilities = await originalFetch(capabilitiesUrl, { headers: { Authorization: `Bearer ${session.token}` } })
  assert.deepEqual((await capabilities.json() as { models: Array<{ id: string }> }).models.map(m => m.id), ['test-model', 'approved-model', 'fallback-model'])
  Object.assign(config, { ASR_BASE_URL: 'https://model.test.invalid/v1', ASR_API_KEY: 'test-secret', ASR_MODEL: 'test-speech' })
  const speech = await originalFetch(`http://127.0.0.1:${port}/api/ai/audio/transcriptions`, {
    method: 'POST', headers: { Authorization: `Bearer ${session.token}`, 'x-ai-request-id': randomUUID(), 'Content-Type': 'audio/webm' },
    body: Buffer.from('test-audio'),
  })
  assert.equal(speech.status, 200, await speech.clone().text())
  assert.deepEqual(await speech.json(), { text: '我代理被告。' })
  const id = randomUUID()
  const ok = await request('chat/completions', chat, session.token, id)
  assert.equal(ok.status, 200, await ok.clone().text())
  assert.match(await ok.text(), /ok/)
  const previous = upstreamCalls
  assert.equal((await request('chat/completions', chat, session.token, id)).status, 409)
  const other = await registerAccount({
    email: `other-${randomUUID()}@test.invalid`, password: 'test-password-123',
    ownerName: '另一律师', organizationName: '另一机构',
  })
  assert.equal((await charge(id, other.token)).status, 404)
  assert.equal((await charge(id, '')).status, 401)
  assert.equal((await charge(randomUUID())).status, 404)
  const paid = await charge(id)
  assert.equal(paid.status, 200)
  assert.deepEqual(await paid.json(), { requestId: id, status: 'succeeded', actionType: 'evidence_summary', points: 2 })
  assert.equal(upstreamCalls, previous, 'duplicate request must not invoke provider')
  const stream = await request('chat/completions', { ...chat, stream: true })
  assert.match(await stream.text(), /\[DONE\]/)
  primaryUnavailable = true
  config.LLM_TEXT_FALLBACK_ENABLED = true
  const failoverId = randomUUID()
  const beforeFailover = upstreamCalls
  const failover = await request('chat/completions', chat, session.token, failoverId)
  assert.equal(failover.status, 200, await failover.clone().text())
  assert.equal(upstreamCalls - beforeFailover, 2, 'one primary attempt and one fallback')
  const failoverCharges = await query<{ count: string }>(
    'SELECT count(*) FROM point_ledger_entries WHERE operation_key=$1', [`ai:${failoverId}`])
  assert.equal(Number(failoverCharges.rows[0].count), 1, 'failover must not charge twice')
  const failoverStream = await request('chat/completions', { ...chat, stream: true })
  assert.equal(failoverStream.status, 200)
  assert.match(await failoverStream.text(), /\[DONE\]/)
  primaryUnavailable = false
  config.LLM_TEXT_FALLBACK_ENABLED = false
  const embedding = await request('embeddings', { input: ['test'] })
  assert.equal((await embedding.json() as { data: Array<{ embedding: number[] }> }).data[0].embedding.length, 1024)
  const protocolIds: string[] = []
  for (const method of ['initialize', 'notifications/initialized', 'tools/list']) {
    const id = randomUUID()
    protocolIds.push(id)
    const payload = { jsonrpc: '2.0', method, ...(method.startsWith('notifications/') ? {} : { id: 1 }) }
    assert.equal((await request('mcp/yuandian', payload, session.token, id)).status, 200)
    assert.equal((await request('mcp/yuandian', payload, session.token, id)).status, 409)
  }
  const lookupId = randomUUID()
  assert.equal((await request('mcp/yuandian', { jsonrpc: '2.0', id: 1, method: 'tools/call',
    params: { name: 'yuandian_get_legal_article_detail', arguments: {} } }, session.token, lookupId)).status, 200)
  const mcpCharges = await query<{ operation_key: string }>(
    'SELECT operation_key FROM point_ledger_entries WHERE operation_key = ANY($1)',
    [[...protocolIds, lookupId].map(id => `ai:${id}`)])
  assert.deepEqual(mcpCharges.rows.map(row => row.operation_key), [`ai:${lookupId}`])
  const mcp = await request('mcp/yuandian', { jsonrpc: '2.0', id: 1, method: 'tools/list' })
  assert.equal(mcp.status, 200)
  assert.match(mcp.headers.get('content-type')!, /application\/json/)
  assert.deepEqual((await mcp.json() as { result: unknown }).result, { tools: [] })
  const callMcp = (provider: string, name: string) => request(`mcp/${provider}`, { jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name, arguments: {} } })
  for (const name of ['yuandian_get_legal_article_detail', 'yuandian_get_case_detail', 'yuandian_search_judicial_cases']) {
    assert.equal((await callMcp('yuandian', name)).status, 200)
  }
  assert.equal((await callMcp('pkulaw', 'search_cases')).status, 200)
  assert.equal((await callMcp('pkulaw', 'search_law_articles')).status, 200, '北大法宝法条工具应通过网关白名单')
  const statuteMeta = { 'lawverify/source': 'statute' }
  const beforePk = pkulawCalls.length
  const pkRequest = (method: string, params?: Record<string, unknown>, sessionId?: string) => request('mcp/pkulaw',
    { jsonrpc: '2.0', method, ...(method.startsWith('notifications/') ? {} : { id: 1 }), params },
    session.token, randomUUID(), sessionId ? { 'Mcp-Session-Id': sessionId } : {})
  const caseInit = await pkRequest('initialize', { protocolVersion: '2024-11-05' })
  const statuteInit = await pkRequest('initialize', { protocolVersion: '2024-11-05', _meta: { ...statuteMeta, feature: 'test' } })
  assert.equal(caseInit.status, 200)
  assert.equal(statuteInit.status, 200)
  assert.equal(caseInit.headers.get('mcp-session-id'), 'case-session')
  assert.equal(statuteInit.headers.get('mcp-session-id'), 'statute-session')
  assert.equal((await pkRequest('notifications/initialized', undefined, 'case-session')).status, 200)
  assert.equal((await pkRequest('notifications/initialized', { _meta: statuteMeta }, 'statute-session')).status, 200)
  const statute = await pkRequest('tools/call', { name: 'search_law_articles', arguments: { query_text: '《中华人民共和国民法典》第五百七十七条', size: 3 } }, 'statute-session')
  assert.equal(statute.status, 200)
  assert.match(statute.headers.get('content-type')!, /text\/event-stream/)
  assert.match(await statute.text(), /law-577/)
  const cases = await pkRequest('tools/call', { name: 'search_cases', arguments: { text: '民间借贷', size: 3 } })
  assert.equal(cases.status, 200)
  assert.match(await cases.text(), /case-1/)
  const forged = await pkRequest('tools/call', { name: 'search_law_articles', _meta: statuteMeta }, 'case-session')
  assert.equal(forged.status, 200)
  assert.deepEqual(pkulawCalls.slice(beforePk).map(({ url, session, body }) => [url, session, body.method]), [
    [caseEndpoint, null, 'initialize'],
    [statuteEndpoint, null, 'initialize'],
    [caseEndpoint, 'case-session', 'notifications/initialized'],
    [statuteEndpoint, 'statute-session', 'notifications/initialized'],
    [statuteEndpoint, 'statute-session', 'tools/call'],
    [caseEndpoint, 'case-session', 'tools/call'],
    [statuteEndpoint, null, 'tools/call'],
  ])
  assert.deepEqual(pkulawCalls[beforePk + 1].body.params, { protocolVersion: '2024-11-05', _meta: { feature: 'test' } })
  assert.deepEqual(pkulawCalls[beforePk + 3].body.params, {})
  assert.deepEqual(pkulawCalls[beforePk + 6].body.params, { name: 'search_law_articles' })
  const beforeBlockedTools = upstreamCalls
  assert.equal((await callMcp('yuandian', 'search_cases')).status, 403)
  assert.equal((await callMcp('wk', 'search_cases')).status, 403)
  assert.equal((await callMcp('pkulaw', 'yuandian_get_case_detail')).status, 403)
  assert.equal((await callMcp('yuandian', 'search_law_articles')).status, 403)
  assert.equal((await callMcp('wk', 'search_law_articles')).status, 403)
  assert.equal((await pkRequest('tools/call', { name: 'search_cases', _meta: statuteMeta })).status, 403)
  assert.equal((await callMcp('yuandian', 'yuandian_authorize_cli')).status, 403)
  assert.equal(upstreamCalls, beforeBlockedTools)
  for (const [branch, tool, endpoint] of [
    ['statute-history', 'list_law_versions', historyEndpoint],
    ['statute-history', 'get_law_article_history', historyEndpoint],
    ['article-detail', 'get_law_article', articleEndpoint],
    ['case-keyword', 'search_cases_by_keyword', keywordEndpoint],
    ['case-keyword', 'get_case_detail', keywordEndpoint],
  ]) {
    const response = await pkRequest('tools/call', { name: tool, _meta: { 'lawverify/source': branch }, arguments: {} })
    assert.equal(response.status, 200)
    assert.equal(pkulawCalls.at(-1)?.url, endpoint)
    assert.deepEqual(pkulawCalls.at(-1)?.body.params, { name: tool, arguments: {} })
  }
  config.YUANDIAN_MCP_URL='https://open.chineselaw.com/mcp'
  for (const [branch, tool] of [['statute','yuandian_search_legal_articles'], ['case','yuandian_search_judicial_cases']]) {
    assert.equal((await request('mcp/yuandian', { jsonrpc:'2.0', id:1, method:'tools/call',
      params:{name:tool,arguments:{},_meta:{'lawverify/source':branch}}})).status, 200)
  }
  assert.deepEqual(yuanCalls,[yuanLawEndpoint,yuanCaseEndpoint])
  console.log('PASS: PKULaw statute and case routes, separate sessions, sanitized metadata and upstream result formats')
  assert.equal((await request('chat/completions', { messages: [{ role: 'user', content: [
    { type: 'image_url', image_url: { url: 'http://127.0.0.1/private' } },
  ] }] })).status >= 400, true)
  failed = true
  assert.equal((await request('chat/completions', chat)).status, 502)
  await reconcileAiRequests()
  const refunds = await query<{ count: string }>("SELECT count(*) FROM point_ledger_entries WHERE entry_type='refund'")
  assert.equal(Number(refunds.rows[0].count), 1)
  failed = false
  const billingFor = async (ids: string[]) => (await query<{ operation_key: string; change_points: number; entry_type: string }>(
    'SELECT operation_key,change_points,entry_type FROM point_ledger_entries WHERE operation_key=ANY($1)',
    [ids.flatMap(id => ['ai:' + id, 'ai-refund:' + id])])).rows
  const currentBalance = async () => (await query<{ balance_points: number }>(
    'SELECT balance_points FROM point_accounts WHERE user_id=$1', [session.user.id])).rows[0].balance_points
  const state = async (id: string) => (await query<{ status: string }>('SELECT status FROM ai_gateway_requests WHERE id=$1', [id])).rows[0]?.status

  const reviewId = randomUUID()
  const reviewHeader = { 'x-ai-review-run-id': reviewId }
  const failures = [randomUUID(), randomUUID()]
  const successful = randomUUID()
  const balanceBeforeReview = await currentBalance()
  failed = true
  for (const id of failures) {
    assert.equal((await request('chat/completions', chat, session.token, id, reviewHeader)).status, 502)
    assert.equal(await state(id), 'refund_pending')
  }
  failed = false
  assert.equal((await request('chat/completions', chat, session.token, successful, reviewHeader)).status, 200)
  await reconcileAiRequests()
  assert.equal(await currentBalance(), balanceBeforeReview - 6)
  assert.equal((await charge(failures[0])).status, 404)
  const deferred = await originalFetch(`http://127.0.0.1:${port}/api/ai/requests/${failures[0]}/charge`, {
    headers: { Authorization: 'Bearer ' + session.token, ...reviewHeader },
  })
  assert.deepEqual(await deferred.json(), { requestId: failures[0], reviewId, status: 'refund_pending', actionType: 'evidence_summary', points: 2 })
  const finish = () => request(`reviews/${reviewId}/finish`, {})
  const settled = await Promise.all([finish(), finish()])
  for (const reply of settled) {
    assert.equal(reply.status, 200)
    const data = await reply.json() as { refunded: string[]; running: number }
    assert.deepEqual(data.refunded.sort(), failures.slice().sort())
    assert.equal(data.running, 0)
  }
  assert.equal(await currentBalance(), balanceBeforeReview - 2)
  assert.equal(await state(successful), 'succeeded')
  assert.equal((await billingFor(failures)).length, 4)
  assert.equal((await request('chat/completions', chat, session.token, randomUUID(), reviewHeader)).status, 409)
  const abandoned = randomUUID()
  const abandonedId = randomUUID()
  failed = true
  assert.equal((await request('chat/completions', chat, session.token, abandonedId, {'x-ai-review-run-id': abandoned})).status, 502)
  failed = false
  await reconcileAiRequests()
  assert.equal(await state(abandonedId), 'refund_pending')
  await query("UPDATE ai_review_runs SET updated_at=NOW()-INTERVAL '16 minutes' WHERE id=$1", [abandoned])
  await Promise.all([reconcileAiRequests(), reconcileAiRequests()])
  assert.equal(await state(abandonedId), 'refunded')
  assert.equal((await billingFor([abandonedId])).length, 2)
  assert.equal(await currentBalance(), balanceBeforeReview - 2)
  console.log('PASS: review-wide refunds, repeated finish, immutable settled batch')

  // A37/A38：三家供应商同一账本口径、错误和零余额协议回归。
  config.YUANDIAN_MCP_URL = 'https://model.test.invalid/mcp'
  const providers = [['yuandian', 'yuandian_get_legal_article_detail'], ['pkulaw', 'search_cases'], ['wk', 'search_case']] as const
  const protocolBefore = await currentBalance()
  const allProtocolIds = []
  for (const [provider, tool] of providers) {
    for (const method of ['initialize', 'notifications/initialized', 'tools/list']) {
      const protocolId = randomUUID()
      allProtocolIds.push(protocolId)
      const payload = { jsonrpc: '2.0', method, ...(method.startsWith('notifications/') ? {} : { id: 1 }) }
      const before = upstreamCalls
      assert.equal((await request('mcp/' + provider, payload, session.token, protocolId)).status, 200)
      assert.equal((await request('mcp/' + provider, payload, session.token, protocolId.toUpperCase())).status, 409)
      assert.equal((await request('mcp/' + provider, payload, '', randomUUID())).status, 401)
      assert.equal((await request('mcp/' + provider, payload, session.token, 'invalid')).status, 400)
      assert.equal(upstreamCalls - before, 1)
    }
    const errorId = randomUUID()
    allProtocolIds.push(errorId)
    failed = true
    assert.equal((await request('mcp/' + provider, { jsonrpc: '2.0', id: 1, method: 'tools/list' }, session.token, errorId)).status, 502)
    failed = false
    await reconcileAiRequests()
    assert.equal(await state(errorId), 'refunded')
  }
  assert.deepEqual(await billingFor(allProtocolIds), [])
  assert.equal(await currentBalance(), protocolBefore)
  for (const [provider, tool] of providers) {
    const payload = { jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name: tool, arguments: {} } }
    const paidId = randomUUID()
    const errorId = randomUUID()
    const before = upstreamCalls
    const balance = await currentBalance()
    assert.equal((await request('mcp/' + provider, payload, session.token, paidId)).status, 200)
    assert.equal(await state(paidId), 'succeeded')
    assert.equal((await request('mcp/' + provider, payload, session.token, paidId)).status, 409)
    failed = true
    assert.equal((await request('mcp/' + provider, payload, session.token, errorId)).status, 502)
    failed = false
    assert.equal((await request('mcp/' + provider, payload, session.token, errorId)).status, 409)
    assert.equal(upstreamCalls - before, 2)
    await reconcileAiRequests()
    const entries = await billingFor([paidId, errorId])
    assert.equal(entries.length, 3)
    assert.deepEqual(entries.map(e => e.change_points).sort(), [-5, -5, 5])
    assert.equal(await currentBalance(), balance - 5)
  }
  console.log('PASS: A37/A38 three MCP providers, nine protocol operations, duplicate/case/authorization/invalid UUID, free protocol failures and paid charge/refund')

  const yuanFailure = { success: false, message: '您当前账户可用余额不足，请及时充值后重试。', requestId: null }
  const casesByOutcome = [
    { label: 'real quota failure', fields: { result: { isError: true, structuredContent: yuanFailure, content: [{ type: 'text', text: JSON.stringify(yuanFailure) }] } }, status: 200, charge: false },
    { label: 'RPC error', fields: { error: { code: -32603, message: 'upstream error' } }, status: 200, charge: false },
    { label: 'isError only', fields: { result: { isError: true, content: [{ type: 'text', text: 'failed' }] } }, status: 200, charge: false },
    { label: 'structured business error', fields: { result: { structuredContent: { success: false, result: [] } } }, status: 200, charge: false },
    { label: 'text business error', fields: { result: { content: [{ type: 'text', text: '{"success":false,"message":"failed"}' }] } }, status: 200, charge: false },
    { label: 'nested business error', fields: { result: { structuredContent: { data: { success: false, items: [] } } } }, status: 200, charge: false },
    { label: 'provider quota code', fields: { result: { structuredContent: { code: 900001, message: '余额不足', result: [] } } }, status: 200, charge: false },
    { label: 'provider non-success code', fields: { result: { structuredContent: { status_code: 403, result: [] } } }, status: 200, charge: false },
    { label: 'provider error status', fields: { result: { structuredContent: { status: 'error', result: [] } } }, status: 200, charge: false },
    { label: 'contradictory content', fields: { result: { structuredContent: { result: [] }, content: [{ type: 'text', text: '{"success":false}' }] } }, status: 200, charge: false },
    { label: 'no business data', fields: { result: { structuredContent: { success: true } } }, status: 502, charge: false },
    { label: 'empty result', fields: { result: {} }, status: 502, charge: false },
    { label: 'wrong id', fields: { id: 'wrong', result: { structuredContent: { result: [] } } }, status: 502, charge: false },
    { label: 'wrong version', fields: { jsonrpc: '1.0', result: { structuredContent: { result: [] } } }, status: 502, charge: false },
    { label: 'invalid rows', fields: { result: { structuredContent: { result: [null] } } }, status: 502, charge: false },
    { label: 'valid no-hit', fields: { result: { structuredContent: { result: [] } } }, status: 200, charge: true },
    { label: 'valid text-only search', fields: { result: { content: [{ type: 'text', text: '{"code":"0000","result":[{"gid":"case-1","code":"900001","content":"当事人主张余额不足"}]}' }] } }, status: 200, charge: true },
  ]
  for (const [provider] of providers) {
    const tool = provider === 'yuandian' ? 'yuandian_search_legal_articles' : provider === 'pkulaw' ? 'search_cases' : 'search_case'
    for (const format of ['json', 'sse']) {
      for (const example of casesByOutcome) {
        const id = randomUUID()
        const balance = await currentBalance()
        const before = upstreamCalls
        const rpc = { jsonrpc: '2.0', id: 1, ...example.fields }
        const encoded = format === 'json' ? JSON.stringify(rpc) : `: keepalive\r\n\r\ndata: ${JSON.stringify(rpc)}\r\n\r\n`
        mcpReply = () => new Response(encoded, { headers: { 'content-type': format === 'json' ? 'application/json' : 'text/event-stream' } })
        const payload = { jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name: tool } }
        const reply = await request('mcp/' + provider, payload, session.token, id)
        assert.equal(reply.status, example.status, `${provider}/${format}/${example.label} HTTP`)
        if (reply.status === 200) assert.equal(await reply.text(), encoded)
        if (!example.charge) await reconcileAiRequests()
        assert.equal(await state(id), example.charge ? 'succeeded' : 'refunded', `${provider}/${format}/${example.label} ledger state`)
        assert.deepEqual((await billingFor([id])).map(e => e.change_points).sort(), example.charge ? [-5] : [-5, 5])
        assert.equal(await currentBalance(), balance - (example.charge ? 5 : 0))
        assert.equal((await request('mcp/' + provider, payload, session.token, id)).status, 409)
        assert.equal(upstreamCalls - before, 1)
      }
    }
  }
  console.log(`PASS: three-provider JSON/SSE outcomes, ${providers.length * 2 * casesByOutcome.length} ledger and replay cases`)

  for (const [provider, tool, payload] of [
    ['yuandian', 'yuandian_semantic_search_legal_articles', { success: true, results: { law_article_list: [] } }],
    ['yuandian', 'yuandian_semantic_search_cases', { success: true, results: { document: [{ scid: 'case-id', title: '案例' }] } }],
    ['yuandian', 'yuandian_get_legal_article_detail', { success: true, data: { article_id: 'article-id', regulation_name: '民法典', content: '条文' } }],
    ['yuandian', 'yuandian_get_case_detail', { success: true, data: [{ case_id: 'case-id', content: '案例正文' }] }],
    ['pkulaw', 'search_cases', { authoritative_cases: [], ordinary_cases: [{ gid: 'case-id', title: '案例' }] }],
    ['pkulaw', 'get_law_article', { gid: 'law-id', article_content: '条文' }],
    ['pkulaw', 'list_law_versions', { law_title: '民法典', versions: [{ gid: 'law-id', version_ref: '2021' }] }],
    ['pkulaw', 'get_law_article_history', { law_title: '民法典', timeline: [{ gid: 'law-id', article_number: '577' }] }],
    ['wk', 'search_case_keyword', { code: 0, data: { list: [{ case_number: '案号', title: '案例' }] } }],
  ] as const) {
    const id = randomUUID()
    mcpReply = rpcId => Response.json({ jsonrpc: '2.0', id: rpcId, result: { structuredContent: payload } })
    assert.equal((await request(`mcp/${provider}`, { jsonrpc: '2.0', id: 'string-id', method: 'tools/call', params: { name: tool } }, session.token, id)).status, 200)
    assert.equal(await state(id), 'succeeded')
    assert.deepEqual((await billingFor([id])).map(e => e.change_points), [-5])
  }
  console.log('PASS: provider-specific legal search, case/detail/history shapes and string RPC IDs')

  const mcpPayload = { jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name: 'search_cases' } }
  const goodEvent = '{"jsonrpc":"2.0","id":1,"result":{"structuredContent":{"ordinary_cases":[],"authoritative_cases":[]}}}'
  for (const [label, body, type, expectedStatus] of [
    ['malformed JSON', '{', 'application/json', 502],
    ['empty body', '', 'application/json', 502],
    ['SSE truncated', `data: ${goodEvent}\n`, 'text/event-stream', 502],
    ['SSE conflicting duplicate', `data: ${goodEvent}\n\ndata: ${goodEvent}\n\n`, 'text/event-stream', 502],
    ['oversized body', ' '.repeat(2_000_001), 'application/json', 502],
    ['SSE multiline and unrelated notification', `data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\ndata: {"jsonrpc":"2.0",\ndata: "id":1,"result":{"structuredContent":{"ordinary_cases":[],"authoritative_cases":[]}}}\n\n`, 'text/event-stream', 200],
  ] as const) {
    const id = randomUUID()
    mcpReply = () => new Response(body, { headers: { 'content-type': type } })
    const balance = await currentBalance()
    assert.equal((await request('mcp/pkulaw', mcpPayload, session.token, id)).status, expectedStatus, label)
    if (expectedStatus !== 200) await reconcileAiRequests()
    assert.equal(await state(id), expectedStatus === 200 ? 'succeeded' : 'refunded')
    assert.deepEqual((await billingFor([id])).map(e => e.change_points).sort(), expectedStatus === 200 ? [-5] : [-5, 5])
    assert.equal(await currentBalance(), balance - (expectedStatus === 200 ? 5 : 0))
  }
  const missingRpcId = randomUUID()
  const beforeMissingRpc = upstreamCalls
  assert.equal((await request('mcp/pkulaw', { ...mcpPayload, id: undefined }, session.token, missingRpcId)).status, 400)
  assert.equal(upstreamCalls, beforeMissingRpc)
  assert.deepEqual(await billingFor([missingRpcId]), [])

  mcpReply = id => Response.json({ jsonrpc: '2.0', id, error: { code: -32603, message: 'upstream failed' } })
  for (const [provider] of providers) {
    const id = randomUUID()
    const balance = await currentBalance()
    assert.equal((await request(`mcp/${provider}`, { jsonrpc: '2.0', id: 1, method: 'tools/list' }, session.token, id)).status, 200)
    await reconcileAiRequests()
    assert.equal(await state(id), 'refunded')
    assert.deepEqual(await billingFor([id]), [])
    assert.equal(await currentBalance(), balance)
  }

  mcpReply = id => Response.json({ jsonrpc: '2.0', id, result: { isError: true, structuredContent: yuanFailure } })
  const parallelMcpId = randomUUID()
  const beforeParallelMcp = upstreamCalls
  const balanceBeforeParallelMcp = await currentBalance()
  const parallelMcp = await Promise.all(Array.from({ length: 3 }, () => request('mcp/pkulaw', mcpPayload, session.token, parallelMcpId)))
  assert.deepEqual(parallelMcp.map(response => response.status).sort(), [200, 409, 409])
  assert.equal(upstreamCalls - beforeParallelMcp, 1)
  await reconcileAiRequests()
  assert.equal(await state(parallelMcpId), 'refunded')
  assert.deepEqual((await billingFor([parallelMcpId])).map(e => e.change_points).sort(), [-5, 5])
  assert.equal(await currentBalance(), balanceBeforeParallelMcp)

  const pendingMcp = randomUUID()
  const beforePendingMcp = await currentBalance()
  await query(`CREATE FUNCTION reject_mcp_refund() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
    IF NEW.status='refunded' THEN RAISE EXCEPTION 'injected MCP refund fault'; END IF; RETURN NEW; END $$`)
  await query('CREATE TRIGGER test_mcp_refund BEFORE UPDATE ON ai_gateway_requests FOR EACH ROW EXECUTE FUNCTION reject_mcp_refund()')
  try {
    const response = await request('mcp/pkulaw', mcpPayload, session.token, pendingMcp)
    assert.equal(response.status, 200)
    assert.equal(await state(pendingMcp), 'refund_pending')
    assert.equal((await charge(pendingMcp)).status, 404)
    assert.deepEqual((await billingFor([pendingMcp])).map(e => e.change_points), [-5])
    assert.equal(await currentBalance(), beforePendingMcp - 5)
    assert.equal((await request('mcp/pkulaw', mcpPayload, session.token, pendingMcp)).status, 409)
  } finally {
    await query('DROP TRIGGER test_mcp_refund ON ai_gateway_requests')
    await query('DROP FUNCTION reject_mcp_refund()')
  }
  await Promise.all([reconcileAiRequests(), reconcileAiRequests(), reconcileAiRequests()])
  assert.equal(await state(pendingMcp), 'refunded')
  assert.deepEqual(await (await charge(pendingMcp)).json(),
    { requestId: pendingMcp, status: 'refunded', actionType: 'case_reference', points: 5 })
  console.log('PASS: actor-scoped charge lookup, unknown, pending, succeeded and refunded')
  assert.deepEqual((await billingFor([pendingMcp])).map(e => e.change_points).sort(), [-5, 5])
  assert.equal(await currentBalance(), beforePendingMcp)
  mcpReply = undefined
  console.log('PASS: MCP malformed, truncated, oversized and multiline responses; missing RPC ID; failed refund and concurrent reconciliation')

  const splitId = randomUUID()
  streamMode = 'split'
  assert.match(await (await request('chat/completions', { ...chat, stream: true }, session.token, splitId)).text(), /\[DONE\]/)
  assert.equal(await state(splitId), 'succeeded')
  assert.deepEqual((await billingFor([splitId])).map(e => e.change_points), [-2])
  const interruptedId = randomUUID()
  streamMode = 'interrupted'
  const interrupted = await request('chat/completions', { ...chat, stream: true }, session.token, interruptedId)
  await assert.rejects(interrupted.text())
  await reconcileAiRequests()
  assert.equal(await state(interruptedId), 'refunded')
  assert.deepEqual((await billingFor([interruptedId])).map(e => e.change_points).sort(), [-2, 2])
  streamMode = 'normal'
  console.log('PASS: A26 split SSE terminal event and interrupted stream with literal [DONE] in content')

  const faultId = randomUUID()
  await query(`CREATE FUNCTION reject_gateway_success() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
    IF NEW.status='succeeded' THEN RAISE EXCEPTION 'injected success fault'; END IF; RETURN NEW; END $$`)
  await query('CREATE TRIGGER test_success BEFORE UPDATE ON ai_gateway_requests FOR EACH ROW EXECUTE FUNCTION reject_gateway_success()')
  try { assert.equal((await request('chat/completions', chat, session.token, faultId)).status, 500) }
  finally { await query('DROP TRIGGER test_success ON ai_gateway_requests'); await query('DROP FUNCTION reject_gateway_success()') }
  await reconcileAiRequests()
  assert.equal(await state(faultId), 'refunded')
  assert.deepEqual((await billingFor([faultId])).map(e => e.change_points).sort(), [-2, 2])

  let releaseChat!: () => void
  chatGate = new Promise(resolve => { releaseChat = resolve })
  const beforeParallel = upstreamCalls
  const parallelIds = Array.from({ length: 6 }, () => randomUUID())
  const concurrent = parallelIds.map((id, index) => index < 4
    ? request('ocr/document-parsing', documentRequest, session.token, id)
    : request('chat/completions', chat, session.token, id))
  const overLimitId = randomUUID()
  try {
    for (let i = 0; i < 200 && upstreamCalls < beforeParallel + 6; i++) await new Promise(resolve => setTimeout(resolve, 10))
    assert.equal(upstreamCalls - beforeParallel, 6)
    const limited = await request('ocr/document-parsing', documentRequest, session.token, overLimitId)
    assert.equal(limited.status, 429)
    assert.equal((await limited.json() as { error: { code: string } }).error.code, 'AI_CONCURRENCY_LIMIT')
    assert.equal(upstreamCalls - beforeParallel, 6)
  } finally { releaseChat(); chatGate = undefined }
  assert.deepEqual((await Promise.all(concurrent)).map(res => res.status), Array(6).fill(200))
  assert.deepEqual((await billingFor(parallelIds)).map(row => row.change_points), Array(6).fill(-2))
  assert.deepEqual(await billingFor([overLimitId]), [])
  assert.equal(await state(overLimitId), undefined)
  for (const id of parallelIds) assert.equal(await state(id), 'succeeded')
  assert.equal((await request('ocr/document-parsing', documentRequest, session.token, overLimitId)).status, 200)
  assert.equal(await state(overLimitId), 'succeeded')
  console.log('PASS: A19 six shared slots, seventh rejected before billing, released slot accepted and A24 failed success persistence')

  // 请求已进入供应商后客户端断连，供应商迟到结果只触发恢复。
  chatGate = new Promise(resolve => { releaseChat = resolve })
  const disconnectId = randomUUID()
  const abort = new AbortController()
  const beforeDisconnect = upstreamCalls
  const disconnected = originalFetch(`http://127.0.0.1:${port}/api/ai/chat/completions`, {
    method: 'POST', headers: { Authorization: 'Bearer ' + session.token, 'x-ai-request-id': disconnectId, 'Content-Type': 'application/json' },
    body: JSON.stringify(chat), signal: abort.signal,
  })
  const rejected = assert.rejects(disconnected, { name: 'AbortError' })
  try {
    for (let i = 0; i < 200 && upstreamCalls === beforeDisconnect; i++) await new Promise(resolve => setTimeout(resolve, 10))
    assert.equal(upstreamCalls, beforeDisconnect + 1)
    abort.abort()
    await rejected
    // 等待本机 HTTP 连接关闭事件传递到服务端后再返回供应商结果。
    await new Promise(resolve => setTimeout(resolve, 50))
  } finally { abort.abort(); releaseChat(); chatGate = undefined }
  for (let i = 0; i < 200 && await state(disconnectId) !== 'refund_pending'; i++) await new Promise(resolve => setTimeout(resolve, 10))
  await reconcileAiRequests()
  for (let i = 0; i < 200 && await state(disconnectId) !== 'refunded'; i++) await new Promise(resolve => setTimeout(resolve, 10))
  assert.equal(await state(disconnectId), 'refunded')
  assert.deepEqual((await billingFor([disconnectId])).map(e => e.change_points).sort(), [-2, 2])
  console.log('PASS: A26 client disconnect before provider result, full refund')
  await query('UPDATE point_accounts SET balance_points=1 WHERE user_id=$1', [session.user.id])
  const beforePositiveInsufficient = upstreamCalls
  const insufficientIds = Array.from({ length: providers.length + 1 }, () => randomUUID())
  assert.equal((await request('chat/completions', chat, session.token, insufficientIds[0])).status, 400)
  for (const [[provider, tool], id] of providers.map((value, index) => [value, insufficientIds[index + 1]] as const)) {
    assert.equal((await request('mcp/' + provider, { jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name: tool } }, session.token, id)).status, 400)
  }
  assert.equal(upstreamCalls, beforePositiveInsufficient)
  assert.deepEqual(await billingFor(insufficientIds), [])
  assert.equal(await currentBalance(), 1)
  await query('UPDATE point_accounts SET balance_points=0 WHERE user_id=$1', [session.user.id])
  const zeroProtocolIds = []
  for (const [provider] of providers) {
    const id = randomUUID()
    zeroProtocolIds.push(id)
    assert.equal((await request('mcp/' + provider, { jsonrpc: '2.0', id: 1, method: 'tools/list' }, session.token, id)).status, 200)
  }
  assert.deepEqual(await billingFor(zeroProtocolIds), [])
  assert.equal(await currentBalance(), 0)
  const beforeUnfundedMcp = upstreamCalls
  assert.equal((await callMcp('pkulaw', 'search_cases')).status, 400)
  assert.equal((await callMcp('yuandian', 'yuandian_get_legal_article_detail')).status, 400)
  assert.equal(upstreamCalls, beforeUnfundedMcp)
  const beforeDenied = upstreamCalls
  assert.equal((await request('chat/completions', chat)).status, 400)
  assert.equal(upstreamCalls, beforeDenied)
  await reconcileAiRequests()
  const stale = await query<{ count: string }>("SELECT count(*) FROM ai_gateway_requests WHERE status='refund_pending'")
  assert.equal(Number(stale.rows[0].count), 0)
  console.log('PASS: PostgreSQL-isolated gateway auth, billing, duplicate rejection, stream, embeddings, URL validation and refund recovery')
} finally {
  globalThis.fetch = originalFetch
  if (server) await new Promise<void>(resolve => server!.close(() => resolve()))
  await getPool().end()
  await administrative.query(`DROP SCHEMA IF EXISTS ${schema} CASCADE`)
  await administrative.end()
}
