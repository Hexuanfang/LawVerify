import { createHash, randomUUID } from 'node:crypto'
import { mkdir, stat, unlink, writeFile } from 'node:fs/promises'
import path from 'node:path'
import type { Evidence, EvidenceParsing } from './domain.js'
import { AppError } from './core/app-error.js'
import { getParserStorageDirectory, getStorageRoot, getWorkspaceDataDir } from './config/paths.js'
import { getCurrentWorkspaceAccount, readWorkspace, rememberCaseFile, writeWorkspace } from './store.js'
import { runExclusiveWorkspaceMutation } from './infrastructure/workspace-lock.js'
import { readParsedArtifact, runDocumentParsing, supportsDocumentParsing, type ParsedArtifact } from './infrastructure/document-jobs.js'
import { createSemaphore } from './infrastructure/concurrency.js'
import { PARSE_ARTIFACT, parseInputName } from './infrastructure/workspace-case-files.js'

export type { ParsedArtifact } from './infrastructure/document-jobs.js'

const pending = new Map<string, Promise<Evidence | undefined>>()
const activeParsing = new Map<{ controller: AbortController; finished: Promise<void> }, string>()
const caseScope = (caseId: string) => JSON.stringify([getCurrentWorkspaceAccount(), caseId])
// 上传可继续登记，向本机解析进程提交任务前限制并发。
const admission = createSemaphore(8)
const hash = (value: string) => createHash('sha256').update(value).digest('hex')
const now = () => new Date().toISOString()

export function supportsLocalParsing(evidence: Evidence) {
  const supported = supportsDocumentParsing(evidence.fileName, evidence.sourceMimeType)
  return supported && Boolean(evidence.storageKey || evidence.sourceDataUrl || evidence.previewDataUrl)
}

function sourceKey(evidence: Evidence) {
  return hash(JSON.stringify([evidence.contentHash, evidence.sourceFingerprint, evidence.storageKey,
    evidence.sourceDataUrl, evidence.previewDataUrl, evidence.fileName]))
}

function accountDirectory() {
  return path.join(getWorkspaceDataDir(), getParserStorageDirectory(getCurrentWorkspaceAccount()))
}

function artifactPath(key: string) {
  if (!PARSE_ARTIFACT.test(key)) throw new AppError('解析结果定位无效。', 400, 'PARSE_RESULT_INVALID')
  return path.join(accountDirectory(), key)
}

async function readArtifact(evidence: Evidence): Promise<ParsedArtifact | null> {
  if (!evidence.parsing?.artifactKey) return null
  const location = artifactPath(evidence.parsing.artifactKey)
  try {
    return await readParsedArtifact(location)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
    throw error
  }
}

function storedInputPath(storageKey: string) {
  const root = path.resolve(getStorageRoot())
  const resolved = path.resolve(root, storageKey)
  const relative = path.relative(root, resolved)
  if (!relative || relative.startsWith('..') || path.isAbsolute(relative)) throw new Error('原件位置超出存储目录')
  return resolved
}

function inlineInput(evidence: Evidence) {
  return (evidence.sourceDataUrl || evidence.previewDataUrl || '').match(/^data:[^;,]+;base64,([\s\S]+)$/)?.[1]
}

async function inputSize(evidence: Evidence) {
  try {
    if (evidence.storageKey) {
      const file = await stat(storedInputPath(evidence.storageKey))
      if (file.isFile()) return file.size
    } else {
      const encoded = inlineInput(evidence)
      if (encoded) return Buffer.byteLength(encoded.replace(/\s/g, ''), 'base64')
    }
  } catch {
    // 仍由解析流程记录丢失或无法读取的原件。
  }
  return Infinity
}

export async function sortEvidenceParsingBatch(evidences: Evidence[]) {
  if (evidences.length < 2) return evidences
  const sized = await Promise.all(evidences.map(async evidence => ({ evidence, size: await inputSize(evidence) })))
  return sized.sort((left, right) => left.size - right.size).map(item => item.evidence)
}

async function inputPath(evidence: Evidence, staged: string | null, signal: AbortSignal) {
  if (evidence.storageKey) return storedInputPath(evidence.storageKey)
  const encoded = inlineInput(evidence)
  if (!encoded || !staged) throw new Error('当前材料没有可读取的本地原件')
  await mkdir(path.dirname(staged), { recursive: true })
  await writeFile(staged, Buffer.from(encoded, 'base64'), { signal })
  return staged
}

export function cancelCaseEvidenceParsing(caseId: string) {
  const scope = caseScope(caseId)
  const stopping: Promise<void>[] = []
  for (const [task, owner] of activeParsing) {
    if (owner !== scope) continue
    task.controller.abort()
    stopping.push(task.finished)
  }
  return Promise.all(stopping)
}

async function mutateCurrent(evidenceId: string, revision: string, action: (evidence: Evidence) => void) {
  return runExclusiveWorkspaceMutation(async () => {
    const workspace = await readWorkspace()
    const current = workspace.evidences.find(item => item.id === evidenceId)
    if (!current || current.parsing?.revision !== revision || current.parsing.sourceKey !== sourceKey(current)) return undefined
    action(current)
    await writeWorkspace(workspace)
    return current
  })
}

interface EvidenceParsingOptions {
  force?: boolean
  mode?: EvidenceParsing['mode']
  batchSize?: number
}

export async function ensureEvidenceParsed(evidenceId: string, options: EvidenceParsingOptions = {}) {
  const snapshot = await readWorkspace()
  const source = snapshot.evidences.find(item => item.id === evidenceId)
  if (!source) return undefined
  // 同一证据 ID 的原件替换后必须得到新任务，不能复用旧原件尚未完成的 Promise。
  const keyParts = [getCurrentWorkspaceAccount(), evidenceId, sourceKey(source)]
  const pdf = /\.pdf$/i.test(source.fileName)
  if (pdf) keyParts.push(options.mode ?? source.parsing?.mode ?? 'auto')
  const key = JSON.stringify(keyParts)
  const existing = pending.get(key)
  if (existing && (!options.force || pdf)) return existing
  const task = performParsing(evidenceId, options).finally(() => { if (pending.get(key) === task) pending.delete(key) })
  pending.set(key, task)
  return task
}

async function performParsing(evidenceId: string, options: EvidenceParsingOptions) {
  const revision = randomUUID()
  const captured = await runExclusiveWorkspaceMutation(async () => {
    const workspace = await readWorkspace()
    const evidence = workspace.evidences.find(item => item.id === evidenceId)
    if (!evidence || !supportsLocalParsing(evidence)) return { evidence, run: false }
    if (!options.force && evidence.parsing?.sourceKey === sourceKey(evidence)) {
      if (['review_required', 'failed'].includes(evidence.parsing.status)) return { evidence, run: false }
      if (evidence.parsing.status === 'ready' && (evidence.parsing.reviewedAt || await readArtifact(evidence))) return { evidence, run: false }
    }
    evidence.parsing = { status: 'queued', revision, sourceKey: sourceKey(evidence), mode: options.mode ?? evidence.parsing?.mode ?? 'auto', updatedAt: now() }
    await writeWorkspace(workspace)
    return { evidence, run: true }
  })
  if (!captured.run || !captured.evidence) return captured.evidence
  const evidence = captured.evidence
  return admission.run(async () => {
    const controller = new AbortController()
    let finish!: () => void
    const finished = new Promise<void>(resolve => { finish = resolve })
    const task = { controller, finished }
    const artifactKey = `${revision}.json`
    const output = artifactPath(artifactKey)
    const checkpointKey = /\.pdf$/i.test(evidence.fileName)
      ? `${hash(JSON.stringify(['pdf-segments-v1', evidence.id, evidence.parsing!.sourceKey, evidence.parsing!.mode]))}.json`
      : undefined
    const checkpoint = checkpointKey ? artifactPath(checkpointKey) : undefined
    const inputName = evidence.storageKey ? null : parseInputName(revision, evidence.fileName)
    const staged = inputName ? path.join(accountDirectory(), 'inputs', inputName) : null
    let saved = false
    try {
      const current = await mutateCurrent(evidenceId, revision, item => {
        // 在创建任何文件前登记归属，并在同一工作区锁内登记正在运行的任务。
        rememberCaseFile(item.caseId, `parse:${artifactKey}`)
        if (checkpointKey) rememberCaseFile(item.caseId, `parse:${checkpointKey}`)
        if (inputName) rememberCaseFile(item.caseId, `parse-input:${inputName}`)
        activeParsing.set(task, caseScope(item.caseId))
        item.parsing!.status = 'processing'
        item.parsing!.updatedAt = now()
      })
      if (!current) return undefined
      controller.signal.throwIfAborted()
      const artifact = await runDocumentParsing(await inputPath(evidence, staged, controller.signal), output,
        evidence.fileName, evidence.sourceMimeType, evidence.parsing!.mode, controller.signal, options.batchSize,
        checkpoint)
      const parsed = await mutateCurrent(evidenceId, revision, item => {
        item.parsing = { ...item.parsing!, artifactKey, engineVersion: artifact.engineVersion,
          warnings: artifact.warnings, status: artifact.reviewRequired ? 'review_required' : 'ready', updatedAt: now() }
        item.ocrText = artifact.text
        item.pages = artifact.pages || undefined
        item.summaryText = undefined
        item.summaryCacheKey = undefined
        item.summaryStatus = artifact.reviewRequired ? 'idle' : 'processing'
        item.summaryError = undefined
      })
      saved = Boolean(parsed)
      return parsed
    } catch (error) {
      if (controller.signal.aborted) return undefined
      return await mutateCurrent(evidenceId, revision, item => {
        item.parsing = { ...item.parsing!, status: 'failed', error: error instanceof Error ? error.message : '材料解析失败，请人工审核', updatedAt: now() }
        item.summaryStatus = 'idle'
      })
    } finally {
      const temporary = [staged, saved ? checkpoint : output].filter((file): file is string => Boolean(file))
      await Promise.allSettled(temporary.map(file => unlink(file)))
      activeParsing.delete(task)
      finish()
    }
  })
}

export async function getEvidenceParsing(evidenceId: string) {
  const workspace = await readWorkspace()
  const evidence = workspace.evidences.find(item => item.id === evidenceId)
  if (!evidence) throw new AppError('材料不存在。', 404, 'EVIDENCE_NOT_FOUND')
  const result = await readArtifact(evidence)
  const continuityCandidates: Array<{ evidenceId: string; name: string; position: 'before' | 'after'; overlapMessages: number }> = []
  if (result?.chat) {
    for (const other of workspace.evidences) {
      if (other.id === evidenceId || other.caseId !== evidence.caseId || other.type !== 'image' || other.parsing?.status !== 'ready') continue
      let peer: ParsedArtifact | null
      try { peer = await readArtifact(other) } catch { continue }
      const before = chatOverlap(peer?.chat, result.chat)
      const after = chatOverlap(result.chat, peer?.chat)
      if (before) continuityCandidates.push({ evidenceId: other.id, name: other.name, position: 'before', overlapMessages: before })
      if (after) continuityCandidates.push({ evidenceId: other.id, name: other.name, position: 'after', overlapMessages: after })
    }
  }
  return { parsing: evidence.parsing, result, text: evidence.ocrText, continuityCandidates }
}

function chatOverlap(first: ParsedArtifact['chat'], second: ParsedArtifact['chat']) {
  if (!first || !second || !first.title || first.title !== second.title || first.group !== second.group) return 0
  const normalized = (text: string) => text.replace(/\s+/g, '')
  let found = 0
  for (let size = 2; size <= Math.min(first.messages.length, second.messages.length); size++) {
    const tail = first.messages.slice(-size)
    const head = second.messages.slice(0, size)
    if (tail.every((message, index) => message.sender === head[index].sender && normalized(message.text) === normalized(head[index].text))
      && tail.reduce((total, message) => total + normalized(message.text).length, 0) >= 16) found = size
  }
  return found
}

export async function approveEvidenceParsing(evidenceId: string, revision: string, text: string) {
  return runExclusiveWorkspaceMutation(async () => {
    const workspace = await readWorkspace()
    const evidence = workspace.evidences.find(item => item.id === evidenceId)
    if (!evidence) throw new AppError('材料不存在。', 404, 'EVIDENCE_NOT_FOUND')
    if (!evidence.parsing || evidence.parsing.revision !== revision || evidence.parsing.sourceKey !== sourceKey(evidence)) {
      throw new AppError('材料或解析结果已变化，请刷新后重新审核。', 409, 'PARSE_REVIEW_CONFLICT')
    }
    if (['queued', 'processing'].includes(evidence.parsing.status)) throw new AppError('解析正在进行，请完成后审核。', 409, 'PARSE_IN_PROGRESS')
    if (!text.trim() || text.length > 8_000_000) throw new AppError('请填写有效的材料正文。', 400, 'PARSE_TEXT_REQUIRED')
    evidence.ocrText = text.trim()
    evidence.parsing = { ...evidence.parsing, revision: randomUUID(), status: 'ready', reviewedAt: now(), updatedAt: now(), error: undefined }
    evidence.summaryStatus = 'idle'
    evidence.summaryCacheKey = undefined
    evidence.summaryText = undefined
    workspace.evidenceInsights = workspace.evidenceInsights.filter(item => item.evidenceId !== evidenceId)
    await writeWorkspace(workspace)
    return { workspace, caseId: evidence.caseId }
  })
}
