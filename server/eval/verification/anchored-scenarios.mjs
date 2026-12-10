import { isDeepStrictEqual } from 'node:util'
import { createLegalStatuteAdapter } from '../../src/integrations/legal-statute.ts'
import { applyDeclarationDependencies } from '../../src/intelligence/verification/dependencies.ts'
import { verifyEvidenceDeclarations } from '../../src/intelligence/verification/evidence.ts'
import { extractDeclarations } from '../../src/intelligence/verification/extract.ts'
import { verifyLegalDeclarations } from '../../src/intelligence/verification/legal.ts'
import { mayConfirmDeclaration } from '../../src/intelligence/verification/review-status.ts'

const blocking = new Set(['fail', 'miss', 'pending'])
const names = value => value?.replace(/^中华人民共和国/u, '')
const tally = (numerator, denominator) => ({ numerator, denominator, value: denominator ? numerator / denominator : null })
const sourcesOf = item => [...new Set(item.sources.map(source => source.id))].sort()
const locatorsOf = item => item.sources.filter(source => source.locator).map(source => [source.id, source.locator]).sort()
const evidenceClaimTypes = new Set(['E-SUBJ', 'E-FACT', 'E-CALC', 'E-EVID', 'E-PURP', 'E-CROSS', 'E-ERR'])

function packCounts(item) {
  const { primary, corroborate = [], conflict } = item.evidencePack ?? {}
  const displayed = [
    ...(primary?.length ? [['support', item.sources[primary[0]]]] : []),
    ...corroborate.map(([index]) => ['support', item.sources[index]]),
    ...(conflict?.length ? [['conflict', item.sources[conflict[0]]]] : []),
  ].filter(([, source]) => source?.tier === 'l1' && source.locator)
  const locations = new Set(displayed.map(([kind, source]) => JSON.stringify([kind, source.id, source.page ?? source.locator])))
  return {
    attached: new Set(item.sources.filter(source => source.tier === 'l1').map(source => source.id)).size,
    displayed: new Set(displayed.map(([, source]) => source.id)).size,
    locations: displayed.length,
    redundant: displayed.length - locations.size,
  }
}

async function evaluateScenario(scenario, statutoryDetails, selectEvidence) {
  const { id, docKey, reviewed, paragraphs: body } = scenario
  const originals = scenario.evidence ?? []
  const evidenceFragments = originals.flatMap(({ id: evidenceId, segments }) => segments.map(segment => ({ evidenceId, ...segment })))
  const evidences = originals.map(({ id: evidenceId, name, segments }) => ({
    id: evidenceId, caseId: id, name, fileName: `${name}.txt`, type: 'text', ocrText: segments.map(item => item.text).join('\n'),
  }))
  const paragraphs = body.map((text, index) => ({ id: `${id}:${index}`, text, verified: reviewed === true,
    links: (scenario.links ?? []).filter(link => link.paragraph === index).map(link => {
      const segment = evidenceFragments.find(item => item.evidenceId === link.evidence && item.locator === link.locator)
      if (!segment?.text) throw new Error(`${id} 的证据定位在材料中不存在。`)
      return { evidenceId: segment.evidenceId, locator: segment.locator, quote: segment.text,
        sentenceIndex: link.sentence, relation: link.relation }
    }),
  }))
  const certificate = { id, caseId: id, docKey, paragraphs }
  const statutes = (scenario.statutes ?? []).map(key => {
    if (!statutoryDetails[key]) throw new Error(`${id} 的受控法源条目不存在。`)
    return statutoryDetails[key]
  })
  const adapter = statutes.length ? createLegalStatuteAdapter(async request => {
    if (request.action !== 'article_detail') return { items: [] }
    const matches = statutes.filter(item => request.id ? item.id === request.id : names(item.law_name) === names(request.law_name)
      && item.article_number === request.article_number)
    return matches.length ? { items: matches } : { outcome: 'unavailable' }
  }) : undefined
  const extracted = extractDeclarations(certificate)
  if (selectEvidence) {
    if (scenario.links?.length) throw new Error(`${id} 的检索场景不能预设证据挂接。`)
    await selectEvidence(certificate, extracted.declarations, originals)
  }
  const evidenceChecked = verifyEvidenceDeclarations(certificate, extracted.declarations, { evidences, evidenceFragments, evidenceInsights: [] })
  const evaluated = applyDeclarationDependencies(await verifyLegalDeclarations(certificate, evidenceChecked,
    { knowledgeStatutes: [], knowledgeCases: [] }, adapter))
  const matched = new Set()
  const labels = scenario.expected.map(expected => {
    const text = body[expected.paragraph] ?? ''
    const start = text.indexOf(expected.quote)
    if (start < 0 || text.indexOf(expected.quote, start + 1) >= 0) throw new Error(`${id} 的金标原文无法唯一定位。`)
    const end = start + expected.quote.length
    const exact = evaluated.find(item => !matched.has(item.id) && item.type === expected.type && item.quote === expected.quote
      && item.location.paragraphIndex === expected.paragraph && item.location.start === start && item.location.end === end)
    if (exact) matched.add(exact.id)
    const verdictMatches = exact?.verdict === expected.verdict
    const sourcesMatch = Boolean(exact && isDeepStrictEqual(sourcesOf(exact), [...expected.sources].sort())
      && (!expected.sourceLocators || isDeepStrictEqual(locatorsOf(exact), [...expected.sourceLocators].sort())))
    const checksMatch = Boolean(exact && Object.entries(expected.checks).every(([code, outcome]) => exact.checks[code]?.outcome === outcome)
      && (expected.reviewAllowed === undefined || mayConfirmDeclaration(exact) === expected.reviewAllowed))
    const overlaps = item => item.location.paragraphIndex === expected.paragraph
      && item.location.start < end && item.location.end > start
    const lawyerPrimary = expected.lawyerPrimarySource
    const primary = exact?.evidencePack?.primary ?? []
    return { expected, exactLocation: Boolean(exact), verdictMatches, sourcesMatch, checksMatch,
      ...(lawyerPrimary?.id && lawyerPrimary?.locator && { lawyerPrimaryMatches: primary.some(index => {
        const source = exact.sources[index]
        return source?.id === lawyerPrimary.id && source?.locator === lawyerPrimary.locator
      }) }),
      falseClearance: blocking.has(expected.verdict) && evaluated.some(item => overlaps(item) && !blocking.has(item.verdict)),
      missedBlockingAnchor: blocking.has(expected.verdict) && !exact,
      actual: exact ? { verdict: exact.verdict, sources: sourcesOf(exact), sourceLocators: locatorsOf(exact), checks: exact.checks,
        reviewAllowed: mayConfirmDeclaration(exact) } : null }
  })
  const unexpected = evaluated.filter(item => !matched.has(item.id)).map(({ type, quote, verdict, location }) => ({ type, quote, verdict, location }))
  const evidencePacks = docKey === 'zj' ? [] : evaluated.filter(item => evidenceClaimTypes.has(item.type)).map(packCounts)
  return { id, labels, unexpected, evidencePacks, passed: !unexpected.length && !extracted.offCandidates.length
    && labels.every(item => item.exactLocation && item.verdictMatches && item.sourcesMatch && item.checksMatch) }
}

export async function scoreAnchoredScenarios({ scope, scenarios }, statutoryDetails, selectEvidence) {
  const rows = await Promise.all(scenarios.map(scenario => evaluateScenario(scenario, statutoryDetails, selectEvidence)))
  const labels = rows.flatMap(row => row.labels)
  const packs = rows.flatMap(row => row.evidencePacks)
  const sum = key => packs.reduce((total, stats) => total + stats[key], 0)
  const lawyerLabels = labels.filter(label => typeof label.lawyerPrimaryMatches === 'boolean')
  return {
    scope, scenarios: rows.length, passed: rows.filter(row => row.passed).length,
    exactLocation: tally(labels.filter(item => item.exactLocation).length, labels.length),
    exactLocationAndVerdict: tally(labels.filter(item => item.verdictMatches).length, labels.length),
    sourceAndChecks: tally(labels.filter(item => item.sourcesMatch && item.checksMatch).length, labels.length),
    falseClearances: labels.filter(item => item.falseClearance).length,
    missedBlockingAnchors: labels.filter(item => item.missedBlockingAnchor).length,
    unexpected: rows.reduce((count, row) => count + row.unexpected.length, 0),
    evidencePack: {
      attachedMaterialsPerClaim: tally(sum('attached'), packs.length),
      displayedMaterialsPerClaim: tally(sum('displayed'), packs.length),
      redundantDisplayedLocationRate: tally(sum('redundant'), sum('locations')),
      lawyerPrimarySourceHitRate: tally(lawyerLabels.filter(label => label.lawyerPrimaryMatches).length, lawyerLabels.length),
    },
    rows,
  }
}
