import type { DeclarationSource, EvidencePack } from './protocol.js'

type Candidate = {
  source: DeclarationSource
  kind: 'support' | 'conflict' | 'context'
  score: number
  sequence?: number
}

export function buildEvidencePack(candidates: Candidate[]): { sources: DeclarationSource[]; evidencePack: EvidencePack } {
  const byAnchor = new Map<string, Candidate>()
  for (const candidate of candidates) {
    const { source, kind } = candidate
    const key = JSON.stringify([source.id, source.locator, source.quote])
    const existing = byAnchor.get(key)
    if (!existing || kind === 'conflict' || (existing.kind !== 'conflict' && candidate.score > existing.score)) byAnchor.set(key, candidate)
  }

  const unique = [...byAnchor.values()]
  const byLocation = new Map<string, number[]>()
  const lastFragment = new Map<string, { sequence: number; group: number[] }>()
  const ordered = unique.map((candidate, index) => ({ ...candidate, index }))
    .sort((left, right) => (left.sequence ?? Infinity) - (right.sequence ?? Infinity) || left.index - right.index)
  for (const { source, kind, sequence, index } of ordered) {
    const materialKey = JSON.stringify([kind, source.id])
    const key = JSON.stringify([materialKey, source.page ?? source.locator])
    const last = lastFragment.get(materialKey)
    // 已知页码时以页为界。无页码的文本片段只在序号相邻时归并。
    const adjacent = source.page === undefined && sequence !== undefined && last && sequence === last.sequence + 1
    const group = byLocation.get(key) ?? (adjacent ? last.group : [])
    group.push(index)
    byLocation.set(key, group)
    if (source.page === undefined && sequence !== undefined) lastFragment.set(materialKey, { sequence, group })
    else lastFragment.delete(materialKey)
  }

  const rank = (left: number, right: number) => unique[right].score - unique[left].score || left - right
  const groups = [...new Set(byLocation.values())].map(group => group.sort(rank)).sort((left, right) => rank(left[0], right[0]))
  const supports = groups.filter(([index]) => unique[index].kind === 'support')
  const conflict = groups.filter(([index]) => unique[index].kind === 'conflict').flat()
  const covered = new Set<string>()
  const visible = new Set(supports.filter(([index]) => {
    const id = unique[index].source.id
    if (covered.has(id)) return false
    covered.add(id)
    return true
  }).slice(0, 3))
  const [primary, ...corroborate] = visible
  return { sources: unique.map(item => item.source), evidencePack: {
    ...(primary && { primary }), corroborate, ...(conflict.length && { conflict }),
    context: groups.filter(group => !visible.has(group) && unique[group[0]].kind !== 'conflict'),
  } }
}
