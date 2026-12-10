import { rankLinkageEvidence } from '../../src/intelligence/linkage-evidence-ranking.ts'
import { scoreAnchoredScenarios } from './anchored-scenarios.mjs'

async function selectRankedPaymentEvidence(certificate, declarations, materials) {
  const claims = declarations.filter(item => item.type === 'E-FACT')
  const queries = claims.map(item => ({ id: item.id, sentences: [
    { sentenceText: item.quote, sentenceIndex: item.location.sentenceIndex ?? 0, priority: 'high' },
  ] }))
  const candidates = await rankLinkageEvidence(queries, materials.map(({ id, name, segments }, index) => ({
    id, name, number: `E${index + 1}`, fragments: segments,
  })))
  for (const claim of claims) {
    const paragraph = certificate.paragraphs[claim.location.paragraphIndex]
    const [candidate] = candidates.get(claim.id) ?? []
    const fragment = candidate?.fragments[0]
    if (!fragment?.text) continue
    // 用首条排序候选模拟一个过于积极的模型挂接。判定器仍须独立核对原文。
    paragraph.links.push({ propositionId: claim.id, propositionQuote: claim.quote, evidenceId: candidate.evidenceId,
      locator: fragment.locator, quote: fragment.text, relation: 'support' })
  }
}

export function scoreRetrievalScenarios(data) {
  return scoreAnchoredScenarios(data, {}, selectRankedPaymentEvidence)
}
