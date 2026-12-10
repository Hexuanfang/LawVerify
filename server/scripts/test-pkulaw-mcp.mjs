import assert from 'node:assert/strict'
import { test } from 'node:test'
import { env } from '../src/config/env.ts'

test('北大法宝语义检索合并权威和普通案例，并保留裁判理由及结果', async (t) => {
  const url = 'https://pkulaw.test.invalid/mcp'
  const query = '健身房预付费 停业 退款'
  const overrides = { AI_GATEWAY_MODE: 'direct', PKULAW_MCP_URL: url, PKULAW_API_KEY: 'test-key' }
  const previous = Object.fromEntries(Object.keys(overrides).map(key => [key, env[key]]))
  Object.assign(env, overrides)
  t.after(() => Object.assign(env, previous))
  const { searchPkulawCases } = await import('../src/integrations/pkulaw-mcp.ts')
  const groups = {
    authoritative_cases: [{ gid: 'reference', title: '预付式消费典型案例', url: 'https://pkulaw.test.invalid/reference' }],
    ordinary_cases: [{
      gid: 'ordinary', title: '健身服务合同纠纷', case_number: '（2025）京0105民初123号',
      courthouse_name: '北京市朝阳区人民法院', identified: '本院认为，应退还未消费的费用。',
      referee_result: '退还未消费的费用。', url: 'https://pkulaw.test.invalid/ordinary',
    }],
  }
  let includeStructuredContent = true
  t.mock.method(globalThis, 'fetch', async (input, init) => {
    assert.equal(String(input), url)
    const request = JSON.parse(init.body)
    if (request.method === 'notifications/initialized') return new Response(null, { status: 202 })
    let result = {}
    if (request.method === 'tools/list') {
      result = { tools: [{ name: 'search_cases', inputSchema: { properties: { text: { type: 'string' }, size: { type: 'number' } } } }] }
    }
    if (request.method === 'tools/call') {
      assert.deepEqual(request.params, { name: 'search_cases', arguments: { text: query, size: 4 } })
      result = {
        ...(includeStructuredContent ? { structuredContent: groups } : {}),
        content: [{ type: 'text', text: JSON.stringify(groups) }],
      }
    }
    return Response.json({ jsonrpc: '2.0', id: request.id, result })
  })

  for (const structured of [true, false]) {
    includeStructuredContent = structured
    const cases = await searchPkulawCases(query, 4)
    assert.deepEqual(cases.map(item => item.title), ['预付式消费典型案例', '健身服务合同纠纷'])
    assert.equal(cases[1].caseNumber, '（2025）京0105民初123号')
    assert.equal(cases[1].courtName, '北京市朝阳区人民法院')
    assert.equal(cases[1].sourceUrl, 'https://pkulaw.test.invalid/ordinary')
    assert.equal(cases[1].reasoningSummary, '本院认为，应退还未消费的费用。')
    assert.equal(cases[1].resultSummary, '退还未消费的费用。')
  }
})
