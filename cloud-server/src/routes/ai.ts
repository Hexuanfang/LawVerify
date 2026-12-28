import { Router, raw } from 'express'
import { z } from 'zod'
import { randomUUID } from 'node:crypto'
import { MIMEType } from 'node:util'
import { config } from '../config.js'
import { AppError } from '../core/app-error.js'
import { authenticate, requirePermission } from '../middleware/authenticate.js'
import type { AuthenticatedActor } from '../commercial/types.js'
import { getAiCharge, beginAiRequest, completeAiRequest, failAiRequest, touchAiRequest, finishAiReview } from '../ai-request-store.js'
import { requestChatProvider } from '../integrations/chat-provider.js'
import { inspectMcpResult, readMcpBody } from '../integrations/mcp-result.js'

class McpBusinessFailure extends Error {
  constructor(readonly body: Buffer, readonly contentType: string) {
    super('MCP business failure')
  }
}

const pending = new Map<string, number>()
const maxConcurrentRequestsPerActor = 6
const mcpSessions = new Map<string, string[]>()
const pkulawCaseEndpoint = 'https://apim-gateway.pkulaw.com/mcp-case-search-service'
const pkulawStatuteEndpoint = 'https://apim-gateway.pkulaw.com/mcp-law-search-service'
const pkulawBranches: Record<string, string> = {
  statute: pkulawStatuteEndpoint,
  'statute-history': 'https://apim-gateway.pkulaw.com/pkulaw-statute-history/mcp',
  'article-detail': 'https://apim-gateway.pkulaw.com/mcp-fatiao',
  'case-keyword': 'https://apim-gateway.pkulaw.com/mcp-case',
}
const yuandianBranches: Record<string, string> = {
  statute: 'https://open.chineselaw.com/mcp/law/stream',
  case: 'https://open.chineselaw.com/mcp/case/stream',
}
const legalSourceMetadata = 'lawverify/source'
const text = z.string().max(150000)
const image = z.string().max(18000000).regex(/^data:image\/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/=\r\n]+$/)
const message = z.object({
  role: z.enum(['system', 'user', 'assistant']),
  content: z.union([text, z.array(z.union([
    z.object({ type: z.literal('text'), text }),
    z.object({ type: z.literal('image_url'), image_url: z.object({ url: image }) }),
  ])).max(8)]),
})
const chatSchema = z.object({
  messages: z.array(message).min(1).max(40),
  mode: z.enum(['text', 'vision']).default('text'),
  temperature: z.number().min(0).max(1).default(0.1),
  max_tokens: z.number().int().min(1).max(12000).default(3000),
  response_format: z.union([
    z.object({ type: z.enum(['json_object', 'text']) }),
    z.object({ type: z.literal('json_schema'), json_schema: z.object({
      name: z.string().regex(/^[A-Za-z0-9_-]{1,64}$/),
      strict: z.boolean().optional(),
      schema: z.record(z.string(), z.unknown()).refine(value => JSON.stringify(value).length <= 150000),
    }) }),
  ]).optional(),
  enable_thinking: z.boolean().optional(),
  stream: z.boolean().default(false),
  model: z.string().trim().min(1).max(200).optional(),
})

function chatModels() {
  return config.LLM_BASE_URL && config.LLM_API_KEY
    ? [...new Set([config.LLM_MODEL, ...(config.LLM_CHAT_MODELS ?? '').split(',')]
      .map(s => s?.trim()).filter((s): s is string => Boolean(s)))] : []
}

async function upstream(url: string, key: string, body: unknown, extra: Record<string, string> = {}) {
  if (!/^https:\/\//.test(url) && !/^http:\/\/(?:127\.0\.0\.1|localhost)(?:[:/])/.test(url)) {
    throw new AppError('模型服务地址必须使用 HTTPS。', 503, 'AI_CONFIG_INVALID')
  }
  const response = await fetch(url, {
    method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${key}`, ...extra },
    body: JSON.stringify(body), signal: AbortSignal.timeout(config.LLM_TIMEOUT_MS), redirect: 'error',
  })
  if (!response.ok) {
    console.error('AI provider request failed:', new URL(url).hostname, response.status)
    await response.body?.cancel()
    throw new AppError('智能分析服务暂不可用，请稍后重试。', 502, 'AI_UPSTREAM_FAILED')
  }
  return response
}

export async function billedAiRequest<T>(
  actor: AuthenticatedActor, actionType: 'evidence_summary' | 'document_parse' | 'case_reference' | null,
  task: (commitSuccess: () => Promise<void>) => Promise<T>, requestId: string = randomUUID(), reviewId?: string,
) {
  requestId = requestId.toLowerCase()
  const key = `${actor.organizationId}:${actor.userId}`
  if ((pending.get(key) ?? 0) >= maxConcurrentRequestsPerActor) throw new AppError('当前分析任务较多，请稍后再试。', 429, 'AI_CONCURRENCY_LIMIT')
  pending.set(key, (pending.get(key) ?? 0) + 1)
  let started = false
  let committed = false
  let heartbeat: ReturnType<typeof setInterval> | undefined
  const commitSuccess = async () => {
    if (committed) return
    await completeAiRequest(requestId)
    committed = true
  }
  try {
    await beginAiRequest(requestId, actor, actionType, reviewId)
    started = true
    heartbeat = setInterval(() => {
      void touchAiRequest(requestId).catch(() => console.error('AI lease renewal failed:', requestId))
    }, 60_000)
    heartbeat.unref()
    const result = await task(commitSuccess)
    await commitSuccess()
    return result
  } catch (error) {
    if (started && !committed) {
      try { await failAiRequest(requestId) }
      catch { console.error('AI failure requires reconciliation:', requestId) }
    }
    throw error
  } finally {
    if (heartbeat) clearInterval(heartbeat)
    const next = (pending.get(key) ?? 1) - 1
    if (next) pending.set(key, next)
    else pending.delete(key)
  }
}
export const aiRouter = Router()
aiRouter.use(authenticate, requirePermission('account.read'))
aiRouter.use((_request, _response, next) => {
  if (!config.AI_GATEWAY_ENABLED) {
    next(new AppError('智能分析服务正在准备中，请稍后重试。', 503, 'AI_GATEWAY_DISABLED'))
    return
  }
  next()
})
aiRouter.use((request, _response, next) => {
  if (request.method === 'POST' && !request.path.startsWith('/reviews/')) {
    const result = z.string().uuid().safeParse(request.header('x-ai-request-id'))
    if (!result.success) { next(new AppError('缺少有效的分析请求编号。', 400, 'AI_REQUEST_ID_REQUIRED')); return }
  }
  next()
})
aiRouter.get('/status', (_request, response) => response.json({
  maxConcurrentRequestsPerActor,
  chat: Boolean(config.LLM_BASE_URL && config.LLM_API_KEY && config.LLM_MODEL),
  embedding: Boolean(config.EMBEDDING_BASE_URL && config.EMBEDDING_API_KEY && config.EMBEDDING_MODEL),
  ocr: Boolean(config.GLM_OCR_API_KEY),
  cases: { yuandian: config.LAWVERIFY_MCP_PROVIDERS === 'all' && Boolean(config.YUANDIAN_API_KEY),
    wk: config.LAWVERIFY_MCP_PROVIDERS === 'all' && Boolean(config.WK_API_KEY),
    pkulaw: Boolean(config.PKULAW_API_KEY) },
}))

function reviewIdFor(request: import('express').Request) {
  return z.string().uuid().optional().parse(request.header('x-ai-review-run-id'))?.toLowerCase()
}

aiRouter.post('/reviews/:reviewId/finish', async (request, response) => {
  const reviewId = z.string().uuid().parse(request.params.reviewId).toLowerCase()
  response.set('Cache-Control', 'no-store')
  response.json(await finishAiReview(reviewId, request.actor!))
})

// 只读对账，拒绝返回其他账号的请求信息或供应商响应。
aiRouter.get('/requests/:requestId/charge', async (request, response) => {
  const requestId = z.string().uuid().parse(request.params.requestId).toLowerCase()
  const reviewId = reviewIdFor(request)
  const charge = await getAiCharge(requestId, request.actor!, reviewId)
  response.set('Cache-Control', 'no-store')
  if (!charge) throw new AppError('未找到可确认的请求账务。', 404, 'AI_CHARGE_UNAVAILABLE')
  response.json({ requestId, ...charge, ...(charge.status === 'refund_pending' ? { reviewId } : {}) })
})

aiRouter.get('/assistant/capabilities', (_request, response) => response.json({
  models: chatModels().map(id => ({ id, label: id })),
  voice: Boolean(config.ASR_BASE_URL && config.ASR_API_KEY && config.ASR_MODEL),
}))

aiRouter.post('/audio/transcriptions', raw({ type: ['audio/webm', 'audio/mp4', 'audio/ogg', 'audio/wav'], limit: '8mb' }), async (request, response) => {
  if (!Buffer.isBuffer(request.body) || !request.body.length) throw new AppError('语音文件无效。', 400, 'INVALID_AUDIO')
  if (!config.ASR_BASE_URL || !config.ASR_API_KEY || !config.ASR_MODEL) throw new AppError('语音输入尚未启用。', 503, 'ASR_NOT_CONFIGURED')
  const url = `${config.ASR_BASE_URL.replace(/\/$/, '')}/audio/transcriptions`
  if (!/^https:\/\//.test(url) && !/^http:\/\/(?:127\.0\.0\.1|localhost)(?:[:/])/.test(url)) {
    throw new AppError('语音服务地址必须使用 HTTPS。', 503, 'ASR_CONFIG_INVALID')
  }
  await billedAiRequest(request.actor!, 'document_parse', async commitSuccess => {
    const form = new FormData()
    const mime = request.get('content-type')?.split(';')[0] || 'audio/webm'
    form.set('file', new Blob([new Uint8Array(request.body)], { type: mime }), mime === 'audio/mp4' ? 'speech.m4a' : 'speech.webm')
    form.set('model', config.ASR_MODEL!)
    form.set('language', 'zh')
    const result = await fetch(url, {
      method: 'POST', headers: { Authorization: `Bearer ${config.ASR_API_KEY}` }, body: form,
      signal: AbortSignal.timeout(config.LLM_TIMEOUT_MS), redirect: 'error',
    })
    if (!result.ok) throw new AppError('语音识别失败，请重试。', 502, 'ASR_FAILED')
    const data = await result.json() as { text?: string }
    if (!data.text?.trim()) throw new AppError('未识别到语音，请重试。', 502, 'ASR_EMPTY')
    if (response.destroyed) throw new Error('Client disconnected')
    await commitSuccess()
    response.json({ text: data.text.trim().slice(0, 6000) })
  }, z.string().uuid().parse(request.header('x-ai-request-id')), reviewIdFor(request))
})

aiRouter.post('/chat/completions', async (request, response) => {
  const parsed = chatSchema.parse(request.body)
  const vision = parsed.mode === 'vision'
  const base = vision ? config.LLM_VISION_BASE_URL || config.LLM_BASE_URL : config.LLM_BASE_URL
  const key = vision ? config.LLM_VISION_API_KEY || config.LLM_API_KEY : config.LLM_API_KEY
  if (parsed.model && (vision || !chatModels().includes(parsed.model))) {
    throw new AppError('所选模型不可用。', 400, 'AI_MODEL_NOT_ALLOWED')
  }
  const model = vision ? config.LLM_VISION_MODEL || config.LLM_MODEL : parsed.model || config.LLM_MODEL
  if (!base || !key || !model) throw new AppError('智能分析服务尚未配置。', 503, 'AI_NOT_CONFIGURED')
  const requestId = z.string().uuid().parse(request.header('x-ai-request-id')).toLowerCase()
  const disconnected = new AbortController()
  const started = Date.now()
  let stage = 'admission'
  const onClose = () => {
    if (response.writableFinished) return
    disconnected.abort()
    console.warn('AI chat client disconnected:', { requestId, stage, elapsedMs: Date.now() - started })
  }
  response.once('close', onClose)
  try {
    await billedAiRequest(request.actor!, 'evidence_summary', async commitSuccess => {
      const { mode: _mode, ...payload } = parsed
      if (disconnected.signal.aborted) throw new AppError('客户端已断开连接。', 499, 'AI_CLIENT_DISCONNECTED')
      stage = 'provider_headers'
      const upstreamResponse = await requestChatProvider(payload, vision, parsed.model, disconnected.signal)
      stage = 'provider_body'
      if (!parsed.stream) {
        const result = await upstreamResponse.json() as { choices?: Array<{ message?: { content?: string } }> }
        if (!result.choices?.[0]?.message?.content?.trim()) throw new AppError('分析未返回有效内容。', 502, 'AI_EMPTY_RESPONSE')
        if (response.destroyed) throw new Error('Client disconnected')
        stage = 'settlement'
        await commitSuccess()
        stage = 'delivery'
        response.json({ choices: result.choices })
        return
      }
      if (!upstreamResponse.body) throw new AppError('分析未返回内容。', 502, 'AI_EMPTY_RESPONSE')
      response.status(200).set({
        'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no',
      })
      const reader = upstreamResponse.body.getReader()
      // 只在完整 SSE 行之间发注释，避免在分片数据中插入字节。
      const keepAlive = setInterval(() => {
        if (!response.destroyed && !response.writableEnded && stage === 'provider_body') {
          response.write(': keep-alive\n')
          response.flush?.()
        }
      }, 5000)
      keepAlive.unref()
      const decoder = new TextDecoder()
      let tail = ''
      let completed = false
      try {
        while (!completed) {
          const { done, value } = await reader.read()
          if (done) break
          if (response.destroyed) throw new Error('Client disconnected')
          tail += decoder.decode(value, { stream: true })
          let newline = tail.indexOf('\n')
          while (newline >= 0) {
            const line = tail.slice(0, newline + 1)
            tail = tail.slice(newline + 1)
            if (/^data:[ \t]*\[DONE\][ \t]*\r?\n$/.test(line)) {
              // 在成功状态持久化后，才允许客户端收到完整终止事件。
              if (disconnected.signal.aborted) throw new AppError('客户端已断开连接。', 499, 'AI_CLIENT_DISCONNECTED')
              stage = 'settlement'
              await commitSuccess()
              stage = 'delivery'
              response.write(line + '\n')
              completed = true
              break
            }
            response.write(line)
            newline = tail.indexOf('\n')
          }
          response.flush?.()
        }
        if (!completed) throw new AppError('分析输出中断，请重试。', 502, 'AI_STREAM_INTERRUPTED')
        response.end()
      } finally {
        clearInterval(keepAlive)
        await reader.cancel().catch(() => {})
      }
    }, requestId, reviewIdFor(request))
  } catch (error) {
    const code = error instanceof AppError ? error.code : error instanceof Error ? error.name : 'UNKNOWN'
    console.warn('AI chat failed:', { requestId, stage, code, elapsedMs: Date.now() - started })
    throw error
  } finally {
    if (response.writableFinished || response.destroyed) response.off('close', onClose)
  }
})

aiRouter.post('/embeddings', async (request, response) => {
  const payload = z.object({ input: z.array(z.string().min(1).max(20000)).min(1).max(32) }).parse(request.body)
  if (!config.EMBEDDING_BASE_URL || !config.EMBEDDING_API_KEY || !config.EMBEDDING_MODEL) {
    throw new AppError('材料检索服务尚未配置。', 503, 'EMBEDDING_NOT_CONFIGURED')
  }
  await billedAiRequest(request.actor!, 'document_parse', async commitSuccess => {
    const result = await upstream(`${config.EMBEDDING_BASE_URL!.replace(/\/$/, '')}/embeddings`, config.EMBEDDING_API_KEY!, {
      input: payload.input, model: config.EMBEDDING_MODEL, dimensions: config.EMBEDDING_DIMENSION, encoding_format: 'float',
    })
    const vectors = await result.json() as { data?: unknown[] }
    if (!vectors.data || vectors.data.length !== payload.input.length) throw new AppError('检索结果不完整。', 502, 'EMBEDDING_INVALID_RESPONSE')
    if (response.destroyed) throw new Error('Client disconnected')
    await commitSuccess()
    response.json({ data: vectors.data })
  }, z.string().uuid().parse(request.header('x-ai-request-id')), reviewIdFor(request))
})

aiRouter.post('/ocr/layout-parsing', async (request, response) => {
  const { file } = z.object({ file: image.refine(value => /^data:image\/(?:png|jpeg|webp);base64,/.test(value)) }).parse(request.body)
  if (!config.GLM_OCR_API_KEY) throw new AppError('区域补充识别服务尚未配置。', 503, 'OCR_NOT_CONFIGURED')
  const requestId = z.string().uuid().parse(request.header('x-ai-request-id'))
  await billedAiRequest(request.actor!, 'document_parse', async commitSuccess => {
    const upstreamResponse = await upstream(config.GLM_OCR_URL, config.GLM_OCR_API_KEY!, {
      model: 'glm-ocr', file, request_id: `hybrid-${requestId.replace(/-/g, '')}`, return_crop_images: false,
      need_layout_visualization: false,
    })
    const result = await upstreamResponse.json() as { layout_details?: unknown[]; data_info?: { pages?: unknown[] } }
    if (!Array.isArray(result.layout_details) || result.layout_details.length !== 1 ||
        !Array.isArray(result.data_info?.pages) || result.data_info.pages.length !== 1) {
      throw new AppError('区域识别结果格式无效。', 502, 'OCR_INVALID_RESPONSE')
    }
    if (response.destroyed) throw new Error('Client disconnected')
    await commitSuccess()
    response.json(result)
  }, requestId, reviewIdFor(request))
})

aiRouter.post('/ocr/document-parsing', async (request, response) => {
  const { file, expectedPages } = z.object({
    file: z.string().max(18_000_000).regex(/^data:(?:application\/pdf|image\/(?:png|jpeg));base64,[A-Za-z0-9+/=]+$/),
    expectedPages: z.number().int().min(1).max(30),
  }).refine(value => value.file.startsWith('data:application/pdf;') || value.expectedPages === 1).parse(request.body)
  const separator = file.indexOf(',')
  const raw = Buffer.from(file.slice(separator + 1), 'base64')
  const pdf = file.startsWith('data:application/pdf;')
  const png = file.startsWith('data:image/png;')
  const valid = pdf ? raw.subarray(0, 5).equals(Buffer.from('%PDF-'))
    : png ? raw.subarray(0, 8).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]))
      : raw.subarray(0, 3).equals(Buffer.from([255, 216, 255]))
  if (!valid || raw.length > (pdf ? 12 * 1024 ** 2 : 9_900_000)) {
    throw new AppError('材料分段格式或大小无效。', 400, 'OCR_INVALID_FILE')
  }
  if (!config.GLM_OCR_API_KEY) throw new AppError('材料识别服务尚未配置。', 503, 'OCR_NOT_CONFIGURED')
  const requestId = z.string().uuid().parse(request.header('x-ai-request-id'))
  await billedAiRequest(request.actor!, 'document_parse', async commitSuccess => {
    const upstreamResponse = await upstream(config.GLM_OCR_URL, config.GLM_OCR_API_KEY!, {
      model: 'glm-ocr', file, request_id: `hybrid-${requestId.replace(/-/g, '')}`, return_crop_images: false,
      need_layout_visualization: false,
    })
    const result = await upstreamResponse.json() as { layout_details?: unknown[]; data_info?: { num_pages?: number; pages?: unknown[] } }
    if (!Array.isArray(result.layout_details) || result.layout_details.length !== expectedPages ||
        result.data_info?.num_pages !== expectedPages || !Array.isArray(result.data_info.pages) ||
        result.data_info.pages.length !== expectedPages) {
      throw new AppError('材料识别结果页数或格式无效。', 502, 'OCR_INVALID_RESPONSE')
    }
    if (response.destroyed) throw new Error('Client disconnected')
    await commitSuccess()
    response.json(result)
  }, requestId, reviewIdFor(request))
})

aiRouter.post('/mcp/:provider', async (request, response) => {
  const provider = z.enum(['yuandian', 'wk', 'pkulaw']).parse(request.params.provider)
  if (provider !== 'pkulaw' && config.LAWVERIFY_MCP_PROVIDERS !== 'all') {
    throw new AppError('当前只启用北大法宝。', 503, 'MCP_NOT_CONFIGURED')
  }
  const rpc = z.object({
    jsonrpc: z.literal('2.0'), id: z.union([z.string(), z.number()]).optional(),
    method: z.enum(['initialize', 'notifications/initialized', 'tools/list', 'tools/call']),
    params: z.record(z.string(), z.unknown()).optional(),
  }).parse(request.body)
  if (rpc.method !== 'notifications/initialized' && rpc.id === undefined) {
    throw new AppError('缺少有效的 MCP 请求编号。', 400, 'MCP_REQUEST_ID_REQUIRED')
  }
  const allowedTools = ['search_case', 'search_case_keyword', 'yuandian_semantic_search_cases',
    'yuandian_case_vector_search__v2', 'yuandian_rh_qwal_search__v3', 'yuandian_search_authoritative_cases']
  if (provider === 'yuandian') allowedTools.push('yuandian_semantic_search_legal_articles', 'yuandian_search_legal_articles',
    'yuandian_get_legal_article_detail', 'yuandian_search_judicial_cases', 'yuandian_get_case_detail')
  const tool = String(rpc.params?.name ?? '')
  const suppliedMeta = rpc.params?._meta
  const meta = suppliedMeta && typeof suppliedMeta === 'object' && !Array.isArray(suppliedMeta)
    ? suppliedMeta as Record<string, unknown> : undefined
  const requestedBranch = meta?.[legalSourceMetadata]
  const pkulawTools: Record<string, string[]> = {
    statute: ['search_law_articles'],
    'statute-history': ['list_law_versions', 'get_law_article_history'],
    'article-detail': ['get_law_article'],
    'case-keyword': ['search_cases_by_keyword', 'get_case_detail', 'get_judicial_case_detail', 'get_case_fulltext'],
  }
  const inferred = Object.entries(pkulawTools).find(([, tools]) => tools.includes(tool))?.[0]
  let branch = ''
  if (provider === 'pkulaw') {
    branch = typeof requestedBranch === 'string' && Object.hasOwn(pkulawBranches, requestedBranch)
      ? requestedBranch : inferred ?? ''
    allowedTools.push('search_cases', ...Object.values(pkulawTools).flat())
  } else if (provider === 'yuandian' && typeof requestedBranch === 'string' && Object.hasOwn(yuandianBranches, requestedBranch)) {
    branch = requestedBranch
  }
  if (rpc.method === 'tools/call' && (!allowedTools.includes(tool) ||
    (provider === 'pkulaw' && branch && !pkulawTools[branch]?.includes(tool)))) {
    throw new AppError('仅允许已配置的法源检索和详情操作。', 403, 'MCP_TOOL_FORBIDDEN')
  }
  const credentials = {
    yuandian: [config.YUANDIAN_MCP_URL, config.YUANDIAN_API_KEY],
    wk: [config.WK_MCP_URL, config.WK_API_KEY], pkulaw: [config.PKULAW_MCP_URL, config.PKULAW_API_KEY],
  }[provider]
  const [configuredUrl, apiKey] = credentials
  if (!configuredUrl || !apiKey) throw new AppError('法源检索服务未配置。', 503, 'MCP_NOT_CONFIGURED')
  const configured = configuredUrl.replace(/\/$/, '')
  const endpoint = provider === 'pkulaw' && configured === pkulawCaseEndpoint
    ? pkulawBranches[branch] ?? configuredUrl
    : provider === 'yuandian' && configured === 'https://open.chineselaw.com/mcp'
      ? yuandianBranches[branch] ?? configuredUrl : configuredUrl
  if (rpc.params && meta && Object.hasOwn(meta, legalSourceMetadata)) {
    const upstreamMeta = { ...meta }
    delete upstreamMeta[legalSourceMetadata]
    if (Object.keys(upstreamMeta).length) rpc.params._meta = upstreamMeta
    else delete rpc.params._meta
  }
  // 协议协商及工具目录不执行法源检索，仍保留鉴权、并发限制和请求去重。
  try {
    await billedAiRequest(request.actor!, rpc.method === 'tools/call' ? 'case_reference' : null, async commitSuccess => {
      const headers: Record<string, string> = { Accept: 'application/json, text/event-stream', 'MCP-Protocol-Version': '2024-11-05' }
      const sessionKey = `${request.actor!.organizationId}:${request.actor!.userId}:${provider}${branch ? ':' + branch : ''}`
      const sessions = mcpSessions.get(sessionKey) ?? []
      const requestedSession = request.header('mcp-session-id')
      const session = requestedSession ? sessions.find(value => value === requestedSession) : sessions.at(-1)
      if (rpc.method !== 'initialize' && session) headers['Mcp-Session-Id'] = session
      const result = await upstream(endpoint, apiKey, rpc, headers)
      const contentType = result.headers.get('content-type') || 'application/json'
      let safeContentType = 'application/json'
      try {
        const parsed = new MIMEType(contentType)
        if (parsed.essence === 'application/json' || parsed.essence === 'text/event-stream') {
          safeContentType = parsed.toString()
        }
      } catch {
        console.error('MCP invalid response media type:', provider, request.header('x-ai-request-id'))
      }
      const body = await readMcpBody(result)
      if (response.destroyed) throw new Error('Client disconnected')
      const outcome = inspectMcpResult(rpc, provider, body, safeContentType)
      if (outcome !== 'success') {
        console.warn('MCP business failure:', provider, request.header('x-ai-request-id'), outcome)
        // 先登记待退，再将合法的业务错误回包交给调用方。
        throw new McpBusinessFailure(body, safeContentType)
      }
      await commitSuccess()
      const sessionId = result.headers.get('mcp-session-id')
      if (sessionId) {
        const current = mcpSessions.get(sessionKey) ?? []
        mcpSessions.set(sessionKey, [...current.filter(value => value !== sessionId), sessionId].slice(-8))
        response.setHeader('mcp-session-id', sessionId)
      }
      response.setHeader('content-type', safeContentType)
      response.send(body)
    }, z.string().uuid().parse(request.header('x-ai-request-id')), rpc.method === 'tools/call' ? reviewIdFor(request) : undefined)
  } catch (error) {
    if (!(error instanceof McpBusinessFailure)) throw error
    if (!response.destroyed) {
      response.setHeader('content-type', error.contentType)
      response.send(error.body)
    }
  }
})
