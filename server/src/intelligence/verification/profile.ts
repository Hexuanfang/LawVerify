import resource from './doc-element-profile.json' with { type: 'json' }
import { evidenceNameHeader, evidencePurposeHeader } from './evidence-table.js'
import type { CheckCode, DocKey, DocumentClassification, ElementType } from './protocol.js'

export const docKeys = ['qs', 'db', 'zj', 'zz', 'dlc', 'ss', 'zs', 'lsh', 'flyj', 'proc'] as const satisfies readonly DocKey[]
export const elementTypes = ['E-SUBJ', 'E-CLAIM', 'E-FACT', 'E-CALC', 'E-EVID', 'E-PURP', 'E-LAW', 'E-CASE', 'E-FOCUS', 'E-PROC', 'E-CROSS', 'E-ERR'] as const satisfies readonly ElementType[]
const checks = ['A1', 'A2', 'A3', 'A4', 'A5', 'B1', 'B2', 'B3', 'B4', 'B5', 'B6', 'C1', 'C2', 'C3', 'C4', 'C5', 'C6', 'C7'] as const satisfies readonly CheckCode[]
type ElementRule = { level: 'required' | 'optional' | 'off'; checks: CheckCode[]; hint: string }
const mergeWindows = ['action', 'cross', 'paragraph', 'row', 'error'] as const
type SplitHints = { mergeWindow: typeof mergeWindows[number]; granularity?: { ideal: [number, number]; max?: number } }
type Recognition = { title: string[]; filename: string[]; structure: string[] }
type Profile = {
  version: string
  profiles: Record<DocKey, { name: string; elements: Record<ElementType, ElementRule>; identityElements: ElementType[]; minExpect: Partial<Record<ElementType, number>>; recognition?: Recognition; splitHints?: SplitHints }>
  elementTypes: Record<ElementType, string>
  dimensionChecks: Record<CheckCode, string>
  docKeyAlias: Record<DocKey | 'cx', DocKey>
}

const sameKeys = (record: object, keys: readonly string[]) => Object.keys(record).length === keys.length && keys.every(key => Object.hasOwn(record, key))

export function validateProfile(value: unknown): asserts value is Profile {
  const config = value as Profile
  if (!config || !config.version || !sameKeys(config.profiles, docKeys) || !sameKeys(config.elementTypes, elementTypes) || !sameKeys(config.dimensionChecks, checks)
    || config.docKeyAlias.cx !== 'proc' || docKeys.some(key => config.docKeyAlias[key] !== key)) throw new Error('文书 profile 维度或别名错误。')
  for (const key of docKeys) {
    const doc = config.profiles[key]
    if (!doc.name || !sameKeys(doc.elements, elementTypes)) throw new Error(`文书 ${key} 元素配置错误。`)
    const { recognition, splitHints } = doc
    const budget = splitHints?.granularity
    if ((recognition && ![recognition.title, recognition.filename, recognition.structure].every(group =>
      Array.isArray(group) && group.length > 0 && group.every(term => typeof term === 'string' && term.trim())))
      || (splitHints && !mergeWindows.includes(splitHints.mergeWindow))
      || (budget && (!Array.isArray(budget.ideal) || budget.ideal.length !== 2 || !budget.ideal.every(n => Number.isInteger(n) && n > 0)
        || budget.ideal[1] < budget.ideal[0] || (budget.max !== undefined && (!Number.isInteger(budget.max) || budget.max < budget.ideal[1]))))) {
      throw new Error(`文书 ${key} 识别或拆解配置错误。`)
    }
    const required = elementTypes.filter(type => doc.elements[type].level === 'required')
    if (new Set(doc.identityElements).size !== required.length || doc.identityElements.length !== required.length || !required.every(type => doc.identityElements.includes(type))
      || !Object.entries(doc.minExpect).every(([type, count]) => required.includes(type as ElementType) && Number.isInteger(count) && count > 0)) {
      throw new Error(`文书 ${key} 身份及必拆配置错误。`)
    }
    for (const type of elementTypes) {
      const rule = doc.elements[type]
      if (!['required', 'optional', 'off'].includes(rule.level) || !rule.checks.every(code => checks.includes(code)) || (rule.level === 'off' && rule.checks.length)) {
        throw new Error(`文书 ${key} ${type} 检查配置错误（含 off 约束）。`)
      }
    }
  }
}

const publication: unknown = resource
validateProfile(publication)
export const profile = publication

const extendedAliases: Readonly<Record<string, DocKey>> = {
  反诉状: 'db', 答辩意见: 'db', 辩护词: 'dlc', 辩护意见: 'dlc', 申诉状: 'zs', 执行申请书: 'proc',
  催告函: 'lsh', 律师声明: 'lsh', 敦促函: 'lsh', 管辖权异议申请书: 'proc', 保全申请书: 'proc', 回避申请书: 'proc',
}

export function normalizeDocKey(value: unknown): DocKey | undefined {
  if (typeof value !== 'string') return undefined
  const key = value.trim()
  if (Object.hasOwn(extendedAliases, key)) return extendedAliases[key]
  if (key === 'cx') return 'proc'
  return docKeys.find(candidate => candidate === key)
}

export function classifyDocument(input: {
  fileName?: string; title?: string; firstNParagraphs?: string[]; hasTable?: boolean; headings?: string[]
}): DocumentClassification {
  const normalized = (value: string) => value.replace(/^\s*(?:#+\s*)?/u, '').replace(/\s+/gu, '').replace(/[：:]$/u, '')
  const titleText = (value: string) => normalized(value).replace(/[（(](?:对方文书|副本|初稿|草稿|修订稿)[）)]$/u, '')
  const matchesTitle = (key: DocKey, value: string) => value.length <= 48
    && (normalizeDocKey(value) === key || profile.profiles[key].recognition?.title.some(term => value.endsWith(term)))
  const filename = normalized((input.fileName ?? '').replace(/\.[^.]+$/u, ''))
  const paragraphs = (input.firstNParagraphs ?? []).slice(0, 12).map(titleText)
  const declared = titleText(input.title ?? '')
  const titles = [...(declared && declared !== filename ? [declared] : []), ...paragraphs.slice(0, 2).filter(line =>
    docKeys.some(key => matchesTitle(key, line)))]
  const bodyLines = [...paragraphs.filter(line => !titles.includes(line)), ...(input.headings ?? [])]
  const body = bodyLines.join('\n')
  const hasEvidenceHeaders = input.hasTable && bodyLines.some(line => evidenceNameHeader.test(line))
    && bodyLines.some(line => evidencePurposeHeader.test(line))
  const ranked = docKeys.flatMap(docKey => {
    const rule = profile.profiles[docKey].recognition
    if (!rule) return []
    const title = titles.some(line => matchesTitle(docKey, line))
    const filenameHit = matchesTitle(docKey, titleText(filename)) || rule.filename.some(term => filename.includes(term))
    const signals = rule.structure.filter(term => body.includes(term)).length
      + Number(docKey === 'zj' && input.hasTable && /证据名称|证明目的|拟证明事实/u.test(body))
    const structural = docKey === 'zj' && hasEvidenceHeaders ? Math.max(signals, 2) : signals
    return [{ docKey, title, structural, filename: filenameHit }]
  }).sort((a, b) => Number(b.title) - Number(a.title) || b.structural - a.structural || Number(b.filename) - Number(a.filename))
    .filter(item => item.title || item.structural || item.filename)
  const candidates = ranked.map(item => item.docKey)
  const first = ranked[0]
  const next = ranked[1]
  if (!first) return { confidence: 'low', reason: '文书标题和正文缺少可用的定型特征。', candidates }
  const conflictingBody = ranked.find(item => item.docKey !== first.docKey && item.structural >= 3 && item.structural > first.structural + 1)
  const conflictingFile = ranked.find(item => item.docKey !== first.docKey && item.filename && !first.filename)
  if ((first.title && (next?.title || (conflictingBody && first.structural < 2)))
    || (!first.title && ((next && next.structural >= 2 && first.structural === next.structural)
      || (first.structural >= 2 && conflictingFile) || (first.filename && conflictingBody)
      || (first.structural < 2 && ranked.filter(item => item.filename).length > 1)))) {
    return { confidence: 'low', reason: '标题、正文结构或文件名指向不同文书类型，请人工确认。', candidates }
  }
  if (first.title || first.structural >= 3) return { docKey: first.docKey, confidence: 'high', candidates,
    reason: first.title ? '文书标题命中。' : '多项正文结构特征一致。' }
  if (first.structural >= 2 || first.filename) return { docKey: first.docKey, confidence: 'medium', candidates,
    reason: '已按正文结构或文件名预选类型，可手动调整。' }
  return { confidence: 'low', reason: '文书类型特征不足，请人工确认。', candidates }
}

export function verificationChecks(docKey: DocKey | undefined, type: ElementType): CheckCode[] {
  if (!docKey) return type === 'E-LAW' ? ['B1', 'B2'] : []
  return profile.profiles[docKey].elements[type].checks
}
