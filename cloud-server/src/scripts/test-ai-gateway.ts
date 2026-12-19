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
  YUANDIAN_MCP_URL: 'https://model.test.invalid/mcp', YUANDIAN_API_KEY: 'test-secret',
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
  if (url === ocrEndpoint) {
    assert.equal(body.model, 'glm-ocr')
    assert.match(body.file, /^data:image\/png;base64,/)
    assert.equal(body.return_crop_images, false)
    assert.equal(body.need_layout_visualization, false)
    return Response.json({ layout_details: [[]], data_info: { num_pages: 1, pages: [{}] } })
  }
  if (yuan) {
    yuanCalls.push(url)
    assert.equal(body.params?._meta?.['lawverify/source'], undefined)
    return Response.json({ jsonrpc: '2.0', id: body.id, result: {} })
  }
  if (primaryUnavailable && body.model === 'test-model') return new Response('primary busy', { status: 503 })
  if (pkulaw) {
    const statute = url === statuteEndpoint
    pkulawCalls.push({ url, session: headers.get('mcp-session-id'), body })
    if (body.method === 'initialize') {
      return Response.json({ jsonrpc: '2.0', id: body.id, result: {} },
        { headers: { 'mcp-session-id': statute ? 'statute-session' : 'case-session' } })
    }
    if (body.method === 'notifications/initialized') return new Response(null, { status: 202 })
    const result = statute ? { result: [{ gid: 'law-577', law_title: '中华人民共和国民法典', article_label: '577.0' }] }
      : { authoritative_cases: [{ gid: 'case-1', title: '民间借贷案例' }], ordinary_cases: [] }
    const reply = { jsonrpc: '2.0', id: body.id, result: { structuredContent: result } }
    return statute ? new Response(`data: ${JSON.stringify(reply)}\n\n`, { headers: { 'content-type': 'text/event-stream' } }) : Response.json(reply)
  }
  if (String(input).endsWith('/mcp')) return new Response('{"jsonrpc":"2.0","id":1,"result":{}}',
    { headers: { 'content-type': 'not-a-media-type' } })
  if (String(input).endsWith('/embeddings')) return Response.json({
    data: body.input.map((_: string, index: number) => ({ index, embedding: Array(1024).fill(0.1) })),
  })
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
  const request = (path: string, payload: unknown, token = session.token, id = randomUUID(), extra: Record<string, string> = {}) => originalFetch(
    `http://127.0.0.1:${port}/api/ai/${path}`, {
      method: 'POST', headers: { Authorization: `Bearer ${token}`, 'x-ai-request-id': id, 'Content-Type': 'application/json', ...extra },
      body: JSON.stringify(payload),
    })
  const chat = { messages: [{ role: 'user', content: 'test' }] }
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
  assert.deepEqual((await mcp.json() as { result: unknown }).result, {})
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
  const refunds = await query<{ count: string }>("SELECT count(*) FROM point_ledger_entries WHERE entry_type='refund'")
  assert.equal(Number(refunds.rows[0].count), 1)
  failed = false
  await query('UPDATE point_accounts SET balance_points=0 WHERE user_id=$1', [session.user.id])
  assert.equal((await request('mcp/pkulaw', { jsonrpc: '2.0', id: 1, method: 'tools/list' })).status, 200)
  const beforeUnfundedMcp = upstreamCalls
  assert.equal((await callMcp('pkulaw', 'search_cases')).status, 400)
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
