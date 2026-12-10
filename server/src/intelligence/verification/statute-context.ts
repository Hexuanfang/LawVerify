import type { StatuteDetailResult } from '../../integrations/legal-statute.js'
import type { Declaration, ProofBurden, RequestBasis } from './protocol.js'
import { reviewedVerdict } from './review-status.js'
import { checkStatuteHierarchy } from './statute-hierarchy.js'

type Check = NonNullable<Declaration['checks']['B4']>
type Basis = RequestBasis['candidates'][number]['kind']
type Detail = Extract<StatuteDetailResult, { outcome: 'found' }>['item']

const basisName: Record<Basis, string> = { loan: '借款本金返还', sale: '买卖价款支付', interest: '利息', breach: '违约责任', appeal: '二审救济',
  tort: '过错侵权赔偿', 'invalid-contract': '合同效力争议', 'repayment-defense': '已偿还借款抗辩', 'waiver-defense': '免除利息抗辩' }

function groundsOfRequest(text: string): Basis[] {
  const bases: Basis[] = []
  if (/(?:返还|偿还|归还)[^，。；]{0,12}(?:借款|借贷)(?:本金)?/u.test(text)) bases.push('loan')
  if (/(?:支付|给付|清偿)[^，。；]{0,10}(?:货款|买卖价款)/u.test(text)) bases.push('sale')
  if (/(?:支付|给付|偿还|承担)[^，。；]{0,20}利息/u.test(text)) bases.push('interest')
  if (/(?:承担|赔偿|支付)[^，。；]{0,12}(?:违约责任|违约金|违约损失)/u.test(text)) bases.push('breach')
  if (/(?:撤销原判|撤销原裁定|发回重审|依法改判|并改判)/u.test(text)) bases.push('appeal')
  if (/(?:赔偿[^，。；]{0,12}侵权损失|因侵权[^，。；]{0,12}赔偿)/u.test(text)) bases.push('tort')
  if (/(?:请求|确认)[^，。；]{0,18}(?:合同|协议)无效/u.test(text)) bases.push('invalid-contract')
  return bases
}

function groundsOfProvision(text: string): Basis[] {
  const bases: Basis[] = []
  if (/借款人[^。；]{0,80}应当[^。；]{0,80}(?:返还|偿还|归还)借款/u.test(text)) bases.push('loan')
  if (/买受人[^。；]{0,90}支付(?:价款|货款)/u.test(text)) bases.push('sale')
  if (/借款人[^。；]{0,90}支付利息|借款的利息|借款合同[^。；]{0,40}利息/u.test(text)) bases.push('interest')
  if (/(?:不履行合同义务|履行合同义务不符合约定)[^。；]{0,100}(?:违约责任|赔偿损失)/u.test(text)) bases.push('breach')
  if (/^\s*第二审人民法院对上诉案件/u.test(text) && /(?:改判|发回重审|撤销)/u.test(text)) bases.push('appeal')
  if (/因过错侵害他人民事权益造成损害/u.test(text) && /承担侵权责任/u.test(text)) bases.push('tort')
  if (/民事法律行为无效/u.test(text)) bases.push('invalid-contract')
  if (/抗辩已经偿还借款/u.test(text) && /举证证明/u.test(text)) bases.push('repayment-defense')
  if (/债权人免除债务人部分或者全部债务/u.test(text)) bases.push('waiver-defense')
  return bases
}

export function supportsContractBreach(text: string) {
  return groundsOfProvision(text).includes('breach')
}

export function matchesProvisionGrounds(original: string, candidate: string) {
  const required = groundsOfProvision(original)
  const offered = groundsOfProvision(candidate)
  return required.length > 0 && required.length === offered.length && required.every(basis => offered.includes(basis))
}

const sameSentence = (left: Declaration, right: Declaration) => left.location.paragraphId === right.location.paragraphId
  && (left.location.sentenceIndex === undefined || right.location.sentenceIndex === undefined || left.location.sentenceIndex === right.location.sentenceIndex)
const trustedFact = (item: Declaration) => ['pass', 'note'].includes(reviewedVerdict(item)) && item.sources.some(source => source.tier === 'l1')
const sameParagraph = (left: Declaration, right: Declaration) => left.location.paragraphId === right.location.paragraphId

function requestForCitation(law: Declaration, requests: Declaration[]) {
  const direct = requests.filter(item => sameSentence(law, item))
  if (direct.length) return direct.length === 1 ? direct[0] : undefined
  const local = requests.filter(item => sameParagraph(law, item))
  if (local.length) return local.length === 1 ? local[0] : undefined
  return requests.length === 1 ? requests[0] : undefined
}

function scopedFacts(law: Declaration, request: Declaration | undefined, declarations: Declaration[]) {
  const facts = declarations.filter(item => item.type === 'E-FACT' && !/另案|其他案件/u.test(item.quote))
  if (!request) return facts.filter(item => sameSentence(law, item))
  const local = facts.filter(item => sameParagraph(law, item) || sameParagraph(request, item))
  const requests = declarations.filter(item => item.type === 'E-CLAIM')
  return requests.length === 1 ? facts : local.filter(fact => (sameSentence(request, fact) || sameSentence(law, fact))
    || requests.filter(item => sameParagraph(fact, item)).every(item => item.id === request.id))
}

function scopedRequestGrounds(request: Declaration, declarations: Declaration[]): Basis[] {
  const grounds = groundsOfRequest(request.quote)
  if (!/^(?:请求(?:判令)?|判令)[^。；]{0,8}(?:支付|给付)(?:剩余)?欠款及逾期付款损失/u.test(request.quote)
    || declarations.filter(item => item.type === 'E-CLAIM').length !== 1) return grounds
  const purchase = /买卖合同|购销合同/u
  const outsideRequest = /另案|其他案件|另一份|其他合同/u
  const hasPurchase = declarations.some(item => item.type === 'E-FACT' && trustedFact(item)
    && !outsideRequest.test(item.quote) && purchase.test(item.quote)
    && item.sources.some(source => source.tier === 'l1' && source.locator?.trim() && source.quote
      && purchase.test(source.quote) && !outsideRequest.test(source.quote)))
  return hasPurchase ? [...new Set<Basis>([...grounds, 'sale', 'breach'])] : grounds
}

const contract = /借款合同|借款协议|买卖合同|合同约定|签订合同/u
const defaulted = /(?:到期|期满)[^。；]{0,12}未(?:履行|偿还|归还|返还|支付)|未按(?:合同|约定)[^。；]{0,12}履行/u

export function hasVerifiedContractBreach(law: Declaration, declarations: Declaration[]) {
  const requests = declarations.filter(item => item.type === 'E-CLAIM')
  const request = requestForCitation(law, requests)
  if (requests.length && (!request || !groundsOfRequest(request.quote).includes('breach'))) return false
  return scopedFacts(law, request, declarations).some(fact => trustedFact(fact) && contract.test(fact.quote) && defaulted.test(fact.quote))
}

function checkAdaptation(law: Declaration, item: Detail, declarations: Declaration[], docKey?: string) {
  const scope = groundsOfProvision(item.text)
  const claim = requestForCitation(law, declarations.filter(entry => entry.type === 'E-CLAIM'))
  const requested = claim ? scopedRequestGrounds(claim, declarations) : []
  const applicable = scope.filter(basis => requested.includes(basis))
  const signals: Record<Basis, RegExp> = { loan: /借款|借贷|出借|转账|还款/u, sale: /买卖|货物|交货|收货|货款|价款/u,
    interest: /借款|利息|利率|还款/u, breach: /合同|履行|违约/u, appeal: /原判|原审|一审|判决|裁定/u,
    tort: /侵害|损害|因果|过错/u, 'invalid-contract': /合同|协议|强制性规定|公序良俗/u,
    'repayment-defense': /偿还|清偿|归还/u, 'waiver-defense': /免除|免息/u }
  // 请求没有覆盖条文所涉要件时，仍跟踪该条文相关事实，后续据此重开 B4。
  const relevantBases = applicable.length ? applicable : scope
  const facts = scopedFacts(law, claim, declarations).filter(fact => relevantBases.some(basis => signals[basis].test(fact.quote)))
  const result = (outcome: Check['outcome'], reason: string, dependencies = facts) => ({ check: { outcome, reason },
    dependencies: dependencies.map(fact => ({ id: fact.id, check: 'B4' as const })) })
  if (docKey === 'ss' && requested.includes('appeal') && /^[^。；]{0,35}第一审人民法院/u.test(item.text)
    && !/第二审人民法院/u.test(item.text)) return result('fail', '本项上诉请求引用了只约束第一审的程序条文。')
  if ((scope.includes('loan') && requested.includes('sale') && !requested.includes('loan'))
    || (scope.includes('sale') && requested.includes('loan') && !requested.includes('sale'))) {
    return result('fail', '条文针对的法律关系与本项请求不一致。')
  }
  if (facts.some(fact => ['fail', 'miss', 'pending'].includes(reviewedVerdict(fact)))) return result('pending', '相关依赖事实仍待核验。')
  if (applicable.length) {
    const available = facts.filter(trustedFact)
    const supported = applicable.map(basis => available.find(fact => supportsRequirements(basis, fact.quote)))
    if (supported.every(fact => fact !== undefined)) return result('pass', '已核事实支持本项请求所引条文的适用要件。', [...new Set(supported)])
    const missing = applicable.filter((_, index) => !supported[index])
    return result('warn', `条文与请求类型相符，尚需核实${missing.map(basis => basisName[basis]).join('、')}的具体适用要件。`)
  }
  return result('pending', '尚需结合已核事实复核构成要件和适用范围。')
}

function supportsRequirements(basis: Basis, fact: string) {
  if (basis === 'breach') return contract.test(fact) && defaulted.test(fact)
  const affirmed = fact.split(/[，,。；;]/u).map(clause => clause.replace(/\s/gu, ''))
    .filter(clause => !/(?:未|没有|不曾|否认)[^。；]{0,8}(?:交付|支付|转账|到账|收到|签收|届满|到期)/u.test(clause)).join('；')
  const loanPaid = /(?:交付|支付|转账|收到)[^。；]{0,12}借款|借款[^。；]{0,12}(?:已交付|已到账)/u.test(affirmed)
  const maturity = /(?:还款期|还款期限|还款日)[^。；]{0,8}(?:已届满|已到期|届满|到期)/u.test(affirmed)
  if (basis === 'loan') return loanPaid && maturity
  if (basis === 'interest') return loanPaid && /约定[^。；]{0,16}(?:利息|利率)/u.test(affirmed) && /(?:利息|付息)[^。；]{0,16}(?:已到期|已届满)/u.test(affirmed)
  if (basis === 'sale') return /(?:已交付|交付了|已收到|签收)[^。；]{0,12}(?:货物|货品)|货物[^。；]{0,10}(?:已签收|已交付)/u.test(affirmed)
    && /约定[^。；]{0,12}(?:货款|价款)|(?:货款|价款)约定/u.test(affirmed)
  return false
}

export function assessStatuteContext(law: Declaration, paragraph: string, item: Detail, declarations: Declaration[], docKey?: string) {
  const { check, dependencies } = checkAdaptation(law, item, declarations, docKey)
  const request = requestForCitation(law, declarations.filter(entry => entry.type === 'E-CLAIM'))
  const regionalFacts = scopedFacts(law, request, declarations).filter(trustedFact).map(fact => fact.quote)
  return { B4: check, B5: checkStatuteHierarchy(law, paragraph, item, regionalFacts), dependencies }
}

const loanDelivery = /(?:交付|支付|转账|收到)[^。；]{0,12}借款|借款[^。；]{0,12}(?:已交付|已到账)/u
const maturity = /(?:还款期|还款期限|还款日)[^。；]{0,8}(?:已届满|已到期|届满|到期)/u
const repayment = /(?:已(?:经)?|实际)(?:偿还|清偿|归还)[^。；，]{0,12}借款|借款[^。；，]{0,12}(?:已结清|已还清)/u
const waiver = /(?:原告|出借人|债权人)[^。；，]{0,12}(?:同意免除|明确免除|同意免收)[^。；，]{0,10}利息/u
const noDefensiveAssertion = /否认|并未|并非|没有|未(?:能证明|同意|明确|清偿|偿还|归还)|(?:原告|对方|被告)(?:主张|声称|称)/u
const requirementsByBasis: Record<Basis, Array<[string, string, RegExp, RegExp?]>> = {
  loan: [
    ['agreement', '借贷合意', /(?:签订|订立|签署)[^。；]{0,12}借款(?:合同|协议)|约定借款本金/u],
    ['delivery', '借款交付', loanDelivery],
    ['maturity', '返还期限届满', maturity],
    ['unpaid', '未清偿的事实及范围', /未(?:按期)?(?:清偿|归还|返还|偿还)借款|尚欠借款/u],
  ],
  sale: [
    ['agreement', '买卖关系', /(?:签订|订立|签署)[^。；]{0,12}买卖合同|约定买卖/u],
    ['delivery', '交付履行', /(?:已(?:经)?交付|交付了|已(?:经)?收到|签收)[^。；]{0,12}(?:货物|货品)|货物[^。；]{0,10}(?:已签收|已交付)/u],
    ['price', '价款约定', /约定[^。；]{0,12}(?:货款|价款)|(?:货款|价款)约定/u],
    ['unpaid', '未付价款及范围', /未(?:按期)?支付(?:货款|价款)|尚欠(?:货款|价款)/u],
  ],
  interest: [
    ['delivery', '借款交付', loanDelivery],
    ['rate', '利息约定或逾期计息事由', /约定[^。；]{0,16}(?:利息|利率)|逾期未(?:还款|偿还借款)/u],
    ['maturity', '应付利息及期间', /(?:利息|付息)[^。；]{0,16}(?:已到期|已届满)/u],
  ],
  breach: [
    ['agreement', '合同及义务', contract],
    ['breach', '未履行或不符合约定', defaulted],
  ],
  appeal: [],
  tort: [
    ['act', '侵害行为', /实施[^。；]{0,12}侵害|侵害[^。；]{0,12}(?:人身|财产)权益/u],
    ['loss', '损害及范围', /造成[^。；]{0,16}(?:损伤|损害|损失)|(?:医疗费|财产损失)[^。；]{0,10}\d/u],
    ['causation', '行为与损害的因果关系', /(?:存在|具有)[^。；]{0,8}因果关系/u, /不(?:存在|具有)|不能|未能/u],
    ['fault', '过错', /(?:存在|具有)[^。；]{0,8}(?:主观)?过错/u],
  ],
  'invalid-contract': [
    ['agreement', '争议合同及条款', /(?:签订|签署|订立)[^。；]{0,12}(?:合同|协议)/u],
    ['invalidity', '主张的无效事由', /(?:违反[^。；]{0,12}强制性规定|违背公序良俗|虚假意思表示|恶意串通)/u],
  ],
  'repayment-defense': [['repayment', '实际还款及对应债务', repayment, noDefensiveAssertion]],
  'waiver-defense': [['waiver', '债权人免除意思及利息范围', waiver, noDefensiveAssertion]],
}

function matchesRequirement(text: string, pattern: RegExp, exclusion = /否认|不曾|没有|未(?:实际)?(?:交付|签订|订立|签署|收到|签收|到账|到期|届满)/u) {
  return text.split(/[，,。；;]/u).some(clause => {
    const matched = pattern.exec(clause)
    return matched && !exclusion.test(clause)
      && !/(?:可能|假设|如若|主张|称)[^。；]{0,8}$/u.test(clause.slice(0, matched.index))
  })
}

function requestRequirements(basis: Basis, facts: Declaration[], docKey?: string): RequestBasis['candidates'][number]['requirements'] {
  return requirementsByBasis[basis].map(([key, label, pattern, exclusion]) => {
    const matching = facts.filter(fact => matchesRequirement(fact.crossGroup?.ourSide.quote ?? fact.quote, pattern, exclusion))
    const evidence = matching.filter(trustedFact).flatMap(fact => {
      const pack = fact.evidencePack
      const sources = pack ? [...(pack.primary ?? []), ...pack.corroborate.flat()].map(index => fact.sources[index]) : fact.sources
      return sources.filter(source => source?.tier === 'l1' && source.locator?.trim() && source.quote
        && matchesRequirement(source.quote, pattern, exclusion))
    })
    const burden = initialProofBurden(basis, key, docKey)
    return { key, label, status: evidence.length ? 'supported' : matching.length ? 'pending' : 'missing',
      factIds: matching.map(fact => fact.id), evidence, ...(burden && { burden }) }
  })
}

function authoritySourcesFor(item: Declaration, basis: Basis) {
  return item.sources.filter(source => source.tier === 'l2' && source.locator?.trim() && source.version?.trim()
    && source.quote && groundsOfProvision(source.quote).includes(basis)).map(source => ({ declarationId: item.id, source }))
}

function initialProofBurden(kind: Basis, key: string, docKey?: string): ProofBurden | undefined {
  const origin = docKey === 'qs' && kind === 'loan' && (key === 'agreement' || key === 'delivery')
  const defense = docKey === 'db' && (kind === 'repayment-defense' || kind === 'waiver-defense')
  if (!origin && !defense) return undefined
  const authority = { version: '2022 年修正', url: 'https://www.court.gov.cn/zixun/xiangqing/353651.html' }
  return {
    party: origin ? 'plaintiff' : 'defendant',
    issue: origin ? '主张借贷关系成立的一方承担基本事实的举证责任。' : '主张债务已清偿或被免除的一方承担该抗辩事实的举证责任。',
    basis: { ...authority, article: origin ? '民诉法解释第九十一条第一项' : '民诉法解释第九十一条第二项' },
    standard: { ...authority, article: '民诉法解释第一百零八条', label: '民事一般证明标准 · 高度可能性' },
  }
}

export function requestBasisChecks(declarations: Declaration[], docKey?: string) {
  const byDeclaration = new Map<string, Check>()
  const dependencies = new Map<string, NonNullable<Declaration['dependencies']>>()
  const tables = new Map<string, RequestBasis>()
  const claims = declarations.filter(item => item.type === 'E-CLAIM')
  const requests = claims.map(item => ({ item, required: scopedRequestGrounds(item, declarations) }))
  const laws = declarations.filter(item => item.type === 'E-LAW').map(item => ({ item,
    request: requestForCitation(item, claims),
    covered: groundsOfProvision(item.sources.find(source => source.tier === 'l2')?.quote ?? ''),
    usable: item.checks.B1?.outcome === 'pass' && item.checks.B2?.outcome === 'pass'
      && [item.checks.B3, item.checks.B4, item.checks.B5].every(check => check?.outcome === 'pass' || check?.outcome === 'warn'),
    viable: ![item.checks.B1, item.checks.B2, item.checks.B3, item.checks.B4, item.checks.B5]
      .some(check => check?.outcome === 'fail' || check?.outcome === 'miss'),
  }))
  for (const request of requests) {
    const relatedLaws = laws.filter(law => law.request?.id === request.item.id)
    const possibleLaws = laws.filter(law => !law.request || law.request.id === request.item.id)
    const facts = declarations.filter(item => item.type === 'E-FACT' && !/另案|其他案件/u.test(item.quote)
      && (claims.length === 1 || (sameParagraph(request.item, item)
        && claims.filter(claim => sameParagraph(claim, item)).length === 1)))
    const candidates = request.required.map((kind): RequestBasis['candidates'][number] => {
      const authorities = relatedLaws.filter(law => law.usable && law.covered.includes(kind)).flatMap(({ item }) =>
        authoritySourcesFor(item, kind))
      const awaiting = possibleLaws.some(law => law.viable && (law.covered.includes(kind) || law.item.checks.B1?.outcome === 'pending'))
      return { kind, label: basisName[kind], authorities, authorityStatus: authorities.length ? 'located' : awaiting ? 'pending' : 'missing',
        requirements: requestRequirements(kind, facts, docKey) }
    })
    const order = /(?:^|[、）)])\s*(主位|备位)(?:诉讼)?请求/u.exec(request.item.quote)?.[1]
    tables.set(request.item.id, { requestId: request.item.id, purpose: 'claim', candidates,
      ...(order && { order: order === '主位' ? 'primary' : 'alternative' }) })
    const factIds = new Set(candidates.flatMap(candidate => candidate.requirements.flatMap(requirement => requirement.factIds)))
    dependencies.set(request.item.id, [...possibleLaws.map(({ item }) => item.id), ...factIds].map(id => ({ id, check: 'B6' })))
    if (!request.required.length) {
      byDeclaration.set(request.item.id, laws.some(law => law.viable && (!law.request || law.request.id === request.item.id))
        ? { outcome: 'pending', reason: '已识别请求和法条，尚需核对该项请求的具体法律依据。' }
        : { outcome: 'miss', reason: '正文未发现该项请求的法条依据。' })
      continue
    }
    const covered = new Set(relatedLaws.filter(law => law.usable).flatMap(law => law.covered))
    const missing = request.required.filter(basis => !covered.has(basis))
    const awaiting = laws.some(law => law.viable && (!law.request || law.request.id === request.item.id)
      && (law.item.checks.B1?.outcome === 'pending' || (law.covered.some(basis => missing.includes(basis)) && (!law.request || !law.usable))))
    const requiresIndividualReview = request.required.some(basis => basis === 'tort' || basis === 'invalid-contract')
    const check: Check = missing.length && awaiting
      ? { outcome: 'pending', reason: '关联法条详情仍待核验，请求依据暂无法确认。' }
      : missing.length ? { outcome: missing.length === request.required.length ? 'miss' : 'warn',
      reason: `该项请求尚缺可核对的${missing.map(basis => basisName[basis]).join('、')}依据。` }
      : requiresIndividualReview ? { outcome: 'pending', reason: '已定位条文，请结合具体侵权要件或合同效力事由复核适用依据。' }
      : { outcome: 'pass', reason: '该项请求的条文依据已核对，构成要件和证据见要件表。' }
    byDeclaration.set(request.item.id, check)
    for (const law of relatedLaws) {
      byDeclaration.set(law.item.id, check)
      dependencies.set(law.item.id, possibleLaws.flatMap(({ item }) =>
        item.id === law.item.id ? [] : [{ id: item.id, check: 'B6' as const }]))
    }
  }
  if (docKey === 'db') for (const item of declarations) {
    if (item.type !== 'E-FACT' && item.type !== 'E-CROSS') continue
    const candidates = (['repayment-defense', 'waiver-defense'] as const).flatMap(kind => {
      const [requirement] = requestRequirements(kind, [item], docKey)
      if (!requirement.factIds.length) return []
      const authorities = laws.filter(law => sameSentence(item, law.item) && law.covered.includes(kind)
        && law.item.checks.B1?.outcome === 'pass' && law.item.checks.B2?.outcome === 'pass' && law.item.checks.B3?.outcome === 'pass')
        .flatMap(law => authoritySourcesFor(law.item, kind))
      return [{ kind, label: basisName[kind], authorities, authorityStatus: authorities.length ? 'located' as const : 'missing' as const,
        requirements: [requirement] }]
    })
    if (!candidates.length) continue
    tables.set(item.id, { requestId: item.id, purpose: 'defense', candidates })
    const cited = new Set(candidates.flatMap(candidate => candidate.authorities.map(authority => authority.declarationId)))
    dependencies.set(item.id, [...cited].map(id => ({ id, check: 'B6' })))
  }
  if (requests.length === 0) {
    for (const law of laws) if (law.item.checks.B1?.outcome === 'pass') {
      byDeclaration.set(law.item.id, { outcome: 'not-applicable', reason: '本次核验范围内未抽取到可关联的请求。' })
    }
  }
  const proofBurden = new Map<string, ProofBurden[]>()
  for (const table of tables.values()) for (const candidate of table.candidates) for (const requirement of candidate.requirements) {
    const { burden } = requirement
    if (!burden) continue
    for (const id of requirement.factIds) {
      const items = proofBurden.get(id) ?? []
      if (!items.some(item => item.party === burden.party && item.basis.article === burden.basis.article)) items.push(burden)
      proofBurden.set(id, items)
    }
  }
  return { checks: byDeclaration, dependencies, tables, proofBurden }
}
