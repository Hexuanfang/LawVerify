import { AppError } from '../core/app-error.js'

type ObjectValue = Record<string, unknown>
type Rpc = { id?: string | number; method: string; params?: ObjectValue }
type Provider = 'yuandian' | 'pkulaw' | 'wk'
type Outcome = 'success' | 'rpc_error' | 'tool_error' | 'quota_exhausted' | 'business_error'

const maxBodyBytes = 2_000_000 // 与桌面 MCP 客户端的可消费响应上限一致。
const quota = /(?:积分|余额|额度|配额).{0,14}(?:不足|耗尽|用完|用尽|超出|为\s*0)|(?:超出|耗尽|用完)[^，。；]{0,14}(?:积分|余额|额度|配额)|(?:insufficient|out of)[ _-]+(?:api |account )?(?:credits?|quota|balance)|(?:credits?|quota|balance)[ _-]+(?:is )?(?:exhausted|exceeded|insufficient|depleted)/i
const wrappers = ['data', 'result', 'results', 'items', 'list', 'lst', 'cases', 'law_article_list', 'case_document_list', 'document', 'records', 'case_list', 'documents']

function object(value: unknown): ObjectValue | undefined {
  return value !== null && typeof value === 'object' && !Array.isArray(value) ? value as ObjectValue : undefined
}

function invalid(code = 'MCP_INVALID_RESPONSE'): never {
  throw new AppError('法源服务返回无效或不完整的结果，请稍后重试。', 502, code)
}

function parse(text: string): unknown {
  try { return JSON.parse(text) } catch { return invalid() }
}

export async function readMcpBody(response: Response): Promise<Buffer> {
  if (!response.body) return Buffer.alloc(0)
  const reader = response.body.getReader()
  const chunks: Uint8Array[] = []
  let length = 0
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) return Buffer.concat(chunks, length)
      length += value.byteLength
      if (length > maxBodyBytes) invalid('MCP_RESPONSE_TOO_LARGE')
      chunks.push(value)
    }
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}

function matchingReply(body: Buffer, mediaType: string, id: string | number): ObjectValue {
  let text: string
  try { text = new TextDecoder('utf-8', { fatal: true }).decode(body) } catch { return invalid() }
  if (mediaType.startsWith('text/event-stream')) {
    let matched: ObjectValue | undefined
    let data: string[] = []
    // SSE 只有以空行结束的事件才能用于结算，注释和其他 RPC ID 不参与当前请求。
    const lines = text.replace(/\r\n?/g, '\n').split('\n')
    for (const line of lines.slice(0, -1)) {
      if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''))
      else if (line === '' && data.length) {
        const value = data.join('\n')
        data = []
        if (!value.trim()) continue
        const event = object(parse(value))
        if (event?.id !== id) continue
        if (matched) invalid()
        matched = event
      }
    }
    if (!matched) invalid()
    return matched
  }
  const reply = object(parse(text))
  if (!reply || reply.id !== id) invalid()
  return reply
}

function quotaMessage(value: unknown): boolean {
  if (typeof value === 'string') return quota.test(value)
  const item = object(value)
  if (!item) return false
  return ['message', 'msg', 'error', 'detail', 'reason', 'description'].some(key => {
    const field = item[key]
    if (typeof field === 'string') return quota.test(field)
    const nested = object(field)
    return Boolean(nested && ['message', 'msg', 'reason', 'detail'].some(name =>
      typeof nested[name] === 'string' && quota.test(nested[name])))
  })
}

function businessFailure(value: ObjectValue, depth = 0): Outcome | undefined {
  if (depth > 4) invalid('MCP_INVALID_TOOL_CONTENT')
  const codes = [value.code, value.errorCode, value.error_code, value.statusCode, value.status_code, value.providerCode]
  if (quotaMessage(value) || codes.some(code => String(code) === '900001')) return 'quota_exhausted'
  if (value.isError === true || value.success === false || /^(?:error|failed|failure|denied|unauthorized)$/i.test(String(value.status))) return 'business_error'
  if (value.error !== undefined && value.error !== null && value.error !== false && value.error !== '' && value.error !== 0) return 'business_error'
  // 仅在业务包装层识别错误码，不把法条或案例行自己的 code 字段作为业务状态。
  const hasEnvelope = ['message', 'msg', 'error', 'success', 'status', 'data', 'result', 'results', 'items'].some(key => Object.hasOwn(value, key))
  const errorCode = codes.some(code => code !== undefined && code !== null && !/^(?:0+|200|ok|success)$/i.test(String(code)))
  const errorStatus = /^[45]\d\d$/.test(String(value.status))
  if ((errorCode && hasEnvelope) || errorStatus) return 'business_error'
  for (const key of ['data', 'result', 'results']) {
    const nested = object(value[key])
    if (!nested) continue
    const failure = businessFailure(nested, depth + 1)
    if (failure) return failure
  }
  return undefined
}

function rows(value: unknown): boolean {
  return Array.isArray(value) && value.every(item => {
    const row = object(item)
    return Boolean(row && Object.keys(row).length)
  })
}

const detailFields = ['gid', 'id', 'article_id', 'regulation_id', 'case_id', 'scid', 'doc_id', 'law_title', 'regulation_name',
  'article_number', 'article_content', 'case_number', 'title', 'content', 'fulltext', 'court_reasoning', 'judgment_result']

function validPayload(value: ObjectValue, provider: Provider, tool: string, depth = 0): boolean {
  if (depth > 4) return false
  if (tool === 'list_law_versions') return rows(value.versions)
  if (tool === 'get_law_article_history') return rows(value.timeline)
  const detail = /(?:get_.*(?:detail|fulltext)|get_law_article$)/.test(tool)
  if (detail && detailFields.some(field => typeof value[field] === 'string' && String(value[field]).trim())) return true
  if (provider === 'pkulaw' && tool === 'search_cases' && ('authoritative_cases' in value || 'ordinary_cases' in value)) {
    return ['authoritative_cases', 'ordinary_cases'].filter(key => key in value).every(key => rows(value[key]))
  }
  return wrappers.some(key => {
    const nested = value[key]
    if (rows(nested)) return true // 明确的空数组也是有效的未命中结果。
    const wrapper = object(nested)
    return Boolean(wrapper && validPayload(wrapper, provider, tool, depth + 1))
  })
}

export function inspectMcpResult(rpc: Rpc, provider: Provider, body: Buffer, mediaType: string): Outcome {
  if (rpc.method === 'notifications/initialized' && rpc.id === undefined) return 'success'
  if (rpc.id === undefined) invalid()
  const reply = matchingReply(body, mediaType, rpc.id)
  if (reply.jsonrpc !== '2.0' || Object.hasOwn(reply, 'error') === Object.hasOwn(reply, 'result')) invalid()
  if ('error' in reply) {
    const error = object(reply.error)
    if (!error || typeof error.message !== 'string' || typeof error.code !== 'number') invalid()
    return quotaMessage(error) ? 'quota_exhausted' : 'rpc_error'
  }
  const result = object(reply.result)
  if (!result) invalid()
  if (rpc.method === 'initialize') {
    if (typeof result.protocolVersion !== 'string' || !object(result.capabilities)) invalid()
    return 'success'
  }
  if (rpc.method === 'tools/list') {
    if (!Array.isArray(result.tools)) invalid()
    return 'success'
  }
  const structured = object(result.structuredContent)
  const texts = Array.isArray(result.content) ? result.content.flatMap(item => {
    const block = object(item)
    return block?.type === 'text' && typeof block.text === 'string' ? [block.text] : []
  }) : []
  const contentObjects = texts.flatMap(text => {
    try { const parsed = object(JSON.parse(text)); return parsed ? [parsed] : [] } catch { return [] }
  })
  if (result.isError === true) {
    return quotaMessage(structured) || texts.some(quotaMessage) ? 'quota_exhausted' : 'tool_error'
  }
  if (result.isError !== undefined && typeof result.isError !== 'boolean') invalid('MCP_INVALID_TOOL_CONTENT')
  const outerFailure = businessFailure(result)
  if (outerFailure) return outerFailure
  for (const candidate of [...(structured ? [structured] : []), ...contentObjects]) {
    const failure = businessFailure(candidate)
    if (failure) return failure
  }
  // 和调用方相同，优先使用 structuredContent，否则使用第一项可解析 JSON 文本。
  const primary = structured ?? contentObjects[0]
  if (!primary) {
    if (texts.some(quotaMessage)) return 'quota_exhausted'
    invalid('MCP_INVALID_TOOL_CONTENT')
  }
  if (!validPayload(primary, provider, String(rpc.params?.name ?? ''))) invalid('MCP_INVALID_TOOL_CONTENT')
  return 'success'
}
