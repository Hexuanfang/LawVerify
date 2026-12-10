import type { Certificate, Evidence, EvidenceLink, WorkspaceState } from '../../domain.js'
import { articleIndex } from '../legal-verification.js'
import { getLinkageSentences, resolveExactLinkageSentence } from '../linkage-policy.js'
import { paymentReceiptAmount, paymentReceiptStatus, paymentReferences } from '../payment-evidence.js'
import { buildEvidencePack } from './evidence-pack.js'
import type { CheckOutcome, Declaration, DeclarationSource, DocumentDiagnostic } from './protocol.js'

const compact = (value: string) => value.normalize('NFKC').replace(/[\s，,。；;：:“”"‘’]/gu, '')
function textBound(text: string | undefined, quote: string) {
  const needle = compact(quote)
  if (!text || !needle) return false
  const source = compact(text)
  const startsWithDigit = /^\d/u.test(needle)
  const endsWithDigit = /\d$/u.test(needle)
  for (let start = source.indexOf(needle); start >= 0; start = source.indexOf(needle, start + 1)) {
    const end = start + needle.length
    const clippedStart = startsWithDigit && /(?:\d\.?|[+−-])$/u.test(source.slice(Math.max(0, start - 2), start))
    const clippedEnd = endsWithDigit && /^\.?\d/u.test(source.slice(end, end + 2))
    if (!clippedStart && !clippedEnd) return true
  }
  return false
}
const evidenceName = (value: string) => compact(value.replace(/^(?:证据(?:名称)?\s*[\d一二三四五六七八九十]*\s*[:：]|(?:第\s*)?[\d一二三四五六七八九十]+\s*[项、.．)）]\s*[:：]?)/u, '').replace(/[\s|｜]+$/gu, '')).replace(/\.[a-z0-9]{1,5}$/iu, '')
const datePattern = /(\d{4})[年./-](\d{1,2})[月./-](\d{1,2})日?/u
const amountPattern = /(\d[\d,，]*(?:\.\d+)?)\s*(万)?元/u
const factShape = (value: string) => compact(value.replace(datePattern, '〈日期〉').replace(amountPattern, '〈金额〉'))
const party = /^(原告|被告|答辩人|上诉人|被上诉人)(?=于|在|自|已|实际|向|未|支付|偿还|转账|付款)/u
const laterPayment = /^(原告|被告|答辩人|上诉人|被上诉人)(?:已)?(?:于|在)(\d{4}年\d{1,2}月\d{1,2}日)(?:已|实际)?(?:向([^。；，\n]{1,20}?))?(?:支付|偿还|转账|付款)(.*)$/u
const noLaterPayment = /^(原告|被告|答辩人|上诉人|被上诉人)(?:自|于)(\d{4}年\d{1,2}月\d{1,2}日)(?:起|之后|以后|后)?\s*(?:未再|再未)(?:向([^。；，\n]{1,20}?))?(?:支付|付款|付)(.*)$/u
const separatePaymentDenial = /^(?:此后|其后)\s*[，,]?\s*(?:(?:截至|至)(\d{4}年\d{1,2}月\d{1,2}日)\s*[，,]?\s*)?(?:未再|再未)(?:向([^。；，\n]{1,20}?))?(?:支付|偿还|付款|付)(.*)$/u
const deniedPayment = /未成功|失败|未完成|已撤销|被退回|未到账/u
const scopedPaymentKind = /本金|利息|违约金|货款|租金|押金|工程款/u
const receiptPayer = /(?:付款方|付款人|汇款人)\s*[:：]\s*(原告|被告|答辩人|上诉人|被上诉人|第三人)(?=\s*(?:$|[。；;，,\n\r]))/u
const receiptPayee = /(?:收款方|收款人)\s*[:：]\s*(原告|被告|答辩人|上诉人|被上诉人|第三人)(?=\s*(?:$|[。；;，,\n\r]))/u
const negativePaymentVerb = /(?:并未|尚未|从未|未能|没有|未)(?=(?:向[^。；，\n]{1,20}?)?(?:支付|偿还|转账|付款))/u
const receiptDate = /(?:交易日期|交易时间|付款日期|付款时间)\s*[:：]\s*([^。；;，,\n\r]+)/u
const recipientAfterPayment = /(?:给|转入)([^\d\s。；，、]{1,20})(?:[。；，、]|$)/u
const paymentKind = /本金|利息|违约金|货款/u
const installment = /第\s*([\d一二三四五六七八九十]+)\s*期/u
const statementMonth = /(\d{4})\s*年\s*(\d{1,2})\s*月(?=\s*(?:流水|账期|期))/u
const priorLocator = /本院(?:认为|查明)|判项|裁判主文|第\s*\d+\s*(?:页|段)/u
const priorMaterial = /(?:一审|二审|原审|前审)[^\n]{0,12}(?:判决|裁定)|(?:民事|刑事|行政)判决书|裁判文书/u
const priorSection = /本院(?:认为|查明)|判项|(?:裁判)?主文/u
const priorPaymentParty = /(?:原告|被告)(?=[^。；，,]{0,16}(?:分文未付|未(?:支付|付款)|支付|偿还))/u
const priorUnpaid = /分文未付|从未支付|没有支付|尚未支付|未支付/u
const priorPaid = /已支付|支付(?:本金|利息|货款)?\s*\d/u
const priorLiability = /(连带|补充)(?:赔偿)?责任/u
const priorDisposition = /驳回|支持|(?:判令|被告向原告).*(?:赔偿|支付|偿还)/u

function priorPaymentState(text: string) {
  if (priorUnpaid.test(text)) {
    const remaining = text.replace(/分文未付|(?:(?:从|尚)?未|没有)支付/gu, '')
    return priorPaid.test(remaining) ? undefined : 'unpaid'
  }
  if (!deniedPayment.test(text) && priorPaid.test(text)) return 'paid'
}

function matchesPriorFinding(document: string, source: string, locator: string, material: Evidence, page?: number) {
  const name = material.name + '\n' + material.fileName
  if (!priorLocator.test(locator) || !priorMaterial.test(name)) return false
  if (/(?:一审|原审|前审)/u.test(document) && /二审[^。\n]{0,8}(?:判决|裁定)/u.test(name)
    && !/一审[^。\n]{0,8}(?:判决|裁定)/u.test(name)) return false
  const positions = (text: string) => [...text.normalize('NFKC').matchAll(/第\s*(\d+)\s*(页|段)/gu)]
  const expected = positions(document)
  const actual = positions(locator)
  if (!expected.every(([, number, unit]) => actual.some(([, value, kind]) => kind === unit && Number(value) === Number(number))
    || (unit === '页' && actual.every(([, , kind]) => kind !== '页') && page === Number(number)))) return false
  const section = priorSection.exec(document)?.[0]
  if (section && !(section.startsWith('本院') ? locator.includes(section) : /判项|主文/u.test(locator))) return false
  const claimedParty = priorPaymentParty.exec(document)?.[0]
  const sourceParty = priorPaymentParty.exec(source)?.[0]
  if (claimedParty && sourceParty && claimedParty !== sourceParty) return false
  if (priorPaymentState(document)) {
    const kind = scopedPaymentKind.exec(document)?.[0]
    const sourceKind = scopedPaymentKind.exec(source)?.[0]
    const blanketDenial = !sourceKind && claimedParty && claimedParty === sourceParty && /分文未付/u.test(source)
    return Boolean(priorPaymentState(source) && !differentPaymentPeriod(document, source)
      && (!kind || kind === sourceKind || blanketDenial)
      && !/诉称|辩称|主张|陈述称|请求|拟支付|是否支付|否认|无法认定|不予确认/u.test(source))
  }
  if (priorLiability.test(document)) return priorLiability.test(source)
  if (priorDisposition.test(document)) return priorDisposition.test(source)
  return Boolean(section || expected.length)
}
const value = (item: string) => Number(item.replace(/[,，]/gu, ''))
const dateValue = (text: string) => {
  const match = text.match(datePattern)
  return match ? Number(match[1]) * 10_000 + Number(match[2]) * 100 + Number(match[3]) : undefined
}
type EvidenceWorkspace = Pick<WorkspaceState, 'evidences' | 'evidenceFragments' | 'evidenceInsights'>
type EvidenceSource = { source: DeclarationSource; material: Evidence; relation?: EvidenceLink['relation']; originals?: string[]; sequence?: number }

const sourceFor = (material: Evidence, quote?: string, locator?: string): DeclarationSource => ({
  tier: 'l1', id: material.id, name: material.name || material.fileName, locator,
  quote, version: material.contentHash ?? material.sourceFingerprint,
})

function compare(candidate: string, receipt: string) {
  const differences: NonNullable<Declaration['differences']> = []
  const fields: string[] = []
  let incomplete = false
  const field = (name: string, doc: RegExpMatchArray | null, source: RegExpMatchArray | null, normalize: (match: RegExpMatchArray) => string | number) => {
    if (!doc) return
    if (!source) {
      incomplete = true
      fields.push(`${name}待核实`)
    } else if (normalize(doc) !== normalize(source)) {
      differences.push({ field: name, document: doc[0], source: source[0] })
      fields.push(`${name}不一致`)
    } else fields.push(`${name}一致`)
  }
  field('日期', candidate.match(datePattern), receipt.match(datePattern), match => dateValue(match[0]) ?? '')
  field('金额', candidate.match(amountPattern), receipt.match(amountPattern), match => value(match[1]) * (match[2] ? 10_000 : 1))
  field('主体', candidate.match(party), receipt.match(party), match => match[0])
  field('性质', candidate.match(paymentKind), receipt.match(paymentKind), match => match[0])
  return { differences, incomplete, summary: fields.join('、') }
}

function assertedReceiptPayment(quote: string) {
  const verb = /支付|偿还|转账|付款/u.exec(quote)
  const negation = negativePaymentVerb.exec(quote)
  const negative = verb && negation && negation.index < verb.index ? negation : undefined
  const payment = observedPayment(negative ? quote.slice(0, negative.index) + quote.slice(negative.index + negative[0].length) : quote)
  return payment ? { ...payment, negative: Boolean(negative) } : undefined
}

function reconciliationOfPayment(reference: string, quote: string, assertion: NonNullable<ReturnType<typeof assertedReceiptPayment>>, linked: EvidenceSource[]) {
  const pending = { outcome: 'pending' as const, reason: '现有材料无法确认该笔交易的付款结果、双方或实际金额。' }
  const originals = linked.flatMap(item => item.relation === 'context' ? [] : item.originals ?? [])
  const receipts = originals.flatMap(source => {
    const references = paymentReferences(source)
    if (references.size !== 1 || !references.has(reference)) return []
    const status = paymentReceiptStatus(source)
    if (!status) return []
    const payment = getLinkageSentences(source).map(sentence => laterPayment.exec(sentence.sentenceText)).find(Boolean)
    const amount = paymentReceiptAmount(source) ?? payment?.[4].match(amountPattern)
    return [{ status, amount: amount ? moneyInCents(amount) : undefined,
      payer: receiptPayer.exec(source)?.[1] ?? payment?.[1], payee: receiptPayee.exec(source)?.[1] ?? payment?.[3],
      date: dateValue(receiptDate.exec(source)?.[1] ?? payment?.[2] ?? ''), kind: source.match(scopedPaymentKind)?.[0] }]
  })
  const expected = quote.match(amountPattern)
  const first = receipts[0]
  const expectedKind = assertion.scope.match(scopedPaymentKind)?.[0]
  if (!first || !expected || first.status === 'pending' || !first.payer || (assertion.recipient && !first.payee)
    || first.date !== assertion.date || (expectedKind && first.kind !== expectedKind) || !Number.isSafeInteger(first.amount)
    || receipts.some(item => item.status !== first.status || item.amount !== first.amount || item.payer !== first.payer
      || item.payee !== first.payee || item.date !== first.date || item.kind !== first.kind)) return pending
  if (first.payer !== assertion.payer || (assertion.recipient && first.payee !== assertion.recipient)) {
    const payerMismatch = first.payer !== assertion.payer
    return { outcome: 'fail' as const, reason: '同一交易编号回单记载的付款方或收款方与文书不符。',
      difference: { field: payerMismatch ? '付款方' : '收款方', document: payerMismatch ? assertion.payer : assertion.recipient!,
        source: payerMismatch ? first.payer : first.payee! } }
  }
  if (first.amount !== moneyInCents(expected)) {
    if (first.status === 'failed' || assertion.negative) return pending
    return { outcome: 'fail' as const, reason: '同一交易编号回单的实际金额与文书记载不符。',
      difference: { field: '回单金额', document: expected[0], source: `${first.amount! / 100}元` } }
  }
  if (assertion.negative === (first.status === 'failed')) return { outcome: 'pass' as const }
  return { outcome: 'fail' as const, reason: first.status === 'failed'
    ? '同一交易编号的回单明确记载付款失败。' : '同一交易编号的回单明确记载付款成功。' }
}

function differentField(left: string, right: string, pattern: RegExp) {
  const first = left.match(pattern)?.[1]
  const second = right.match(pattern)?.[1]
  return Boolean(first && second && first !== second)
}

function installmentNumber(text: string) {
  const value = text.match(installment)?.[1]
  if (!value || /^\d+$/u.test(value)) return value && Number(value)
  const digits = '零一二三四五六七八九'
  if (value.length === 1 && value !== '十') return digits.indexOf(value)
  const match = /^([一二三四五六七八九])?十([一二三四五六七八九])?$/u.exec(value)
  return match ? (match[1] ? digits.indexOf(match[1]) : 1) * 10 + (match[2] ? digits.indexOf(match[2]) : 0) : value
}

function differentPaymentPeriod(left: string, right: string) {
  const leftInstallment = installmentNumber(left)
  const rightInstallment = installmentNumber(right)
  if (leftInstallment && rightInstallment && leftInstallment !== rightInstallment) return true
  const first = left.match(statementMonth)
  const second = right.match(statementMonth)
  return Boolean(first && second && (first[1] !== second[1] || Number(first[2]) !== Number(second[2])))
}

function assertedPayment(text: string) {
  const match = laterPayment.exec(text)
  return match && !deniedPayment.test(match[4])
    && !/的(?:义务|责任|期限|条件|约定|计划|安排|请求)|后(?:方可|才(?:能|可)|即可)/u.test(match[4]) ? match : undefined
}

type PaymentDenial = { payer: string; date: number | undefined; scope: string; recipient?: string; through?: number }

function paymentDenial(text: string): PaymentDenial | undefined {
  const straight = noLaterPayment.exec(text)
  if (straight) return { payer: straight[1], date: dateValue(straight[2]), scope: straight[4],
    recipient: straight[3] ?? straight[4].match(recipientAfterPayment)?.[1] }
}

function observedPayment(text: string) {
  const match = assertedPayment(text)
  return match ? { payer: match[1], date: dateValue(match[2]) ?? 0, scope: match[4],
    recipient: match[3] ?? match[4].match(recipientAfterPayment)?.[1] } : undefined
}

function continuedPaymentDenial(text: string): PaymentDenial | undefined {
  const sentences = getLinkageSentences(text)
  for (const [index, { sentenceText }] of sentences.entries()) {
    const boundary = /[，,]\s*(?=(?:此后|其后))/u.exec(sentenceText)
    const continuation = separatePaymentDenial.exec(boundary ? sentenceText.slice(boundary.index + boundary[0].length) : sentenceText)
    if (!continuation) continue
    const original = boundary ? sentenceText.slice(0, boundary.index) : sentences[index - 1]?.sentenceText
    const payment = original && observedPayment(original)
    if (!payment) continue
    const through = continuation[1] ? dateValue(continuation[1]) : undefined
    if (through !== undefined && through < payment.date) continue
    return { payer: payment.payer, date: payment.date, through, recipient: continuation[2] ?? payment.recipient,
      scope: continuation[3] }
  }
}

function isLaterPayment(denial: PaymentDenial, payment: NonNullable<ReturnType<typeof observedPayment>>) {
  const installment = installmentNumber(denial.scope)
  const kind = denial.scope.match(scopedPaymentKind)?.[0]
  return payment.payer === denial.payer && payment.date > (denial.date ?? Infinity)
    && payment.date <= (denial.through ?? Infinity)
    && (!denial.recipient || denial.recipient === payment.recipient)
    && (!installment || installmentNumber(payment.scope) === installment)
    && (!kind || payment.scope.match(scopedPaymentKind)?.[0] === kind)
    && !differentPaymentPeriod(denial.scope, payment.scope)
}

function reversal(document: string, source: string): Declaration['differences'] {
  const statedPayment = priorPaymentState(document)
  const recordedPayment = priorPaymentState(source)
  if (statedPayment && recordedPayment && statedPayment !== recordedPayment) {
    return [{ field: '前审付款认定', document, source }]
  }
  const dismissed = /驳回/u
  const granted = /支持|(?:判令|被告向原告).*(?:赔偿|支付|偿还)/u
  if ((dismissed.test(document) && granted.test(source) && !dismissed.test(source))
    || (granted.test(document) && !dismissed.test(document) && dismissed.test(source))) {
    return [{ field: '前审判项', document, source }]
  }
  const stated = document.match(priorLiability)?.[1]
  const actual = source.match(priorLiability)?.[1]
  if (stated && actual && stated !== actual) return [{ field: '责任性质', document: stated, source: actual }]
  return undefined
}

function matchesLoanPurpose(purpose: string, originals: string[]) {
  const expected = /^(?:借贷合意[，,、]\s*)?本金\s*(\d[\d,]*(?:\.\d+)?)\s*(万)?\s*元?\s*[、，,]\s*借期\s*([零〇一二两三四五六七八九十\d]+)\s*年\s*[、，,]\s*年利率\s*(\d+(?:\.\d+)?)\s*%[。.\s]*$/u.exec(purpose.normalize('NFKC').trim())
  if (!expected) return undefined
  const finance = '壹贰叁肆伍陆柒捌玖拾佰仟萬'
  const digits = '一二三四五六七八九十百千万'
  let matched = false
  for (const text of originals) for (const { sentenceText } of getLinkageSentences(text.normalize('NFKC'))) {
    if (!/今借到|借款本金|签订借款合同/u.test(sentenceText)) continue
    if (/不构成|并非|不承认|未约定|未签订|免息|草案/u.test(sentenceText)) return false
    const amounts = [...sentenceText.matchAll(/¥\s*(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*(万)?元|([零〇一二两三四五六七八九十百千万壹贰叁肆伍陆柒捌玖拾佰仟萬]+)元/gu)]
    const terms = [...sentenceText.matchAll(/借期\s*([零〇一二两三四五六七八九十\d]+)\s*年/gu)]
    const rates = [...sentenceText.matchAll(/年利率\s*(\d+(?:\.\d+)?)\s*%/gu)]
    const actualAmounts = amounts.map(([, currency, arabic, unit, chinese]) =>
      chinese ? 100 * articleIndex(chinese.replace(/[壹贰叁肆伍陆柒捌玖拾佰仟萬]/gu, character => digits[finance.indexOf(character)]))
        : Math.round(value(currency ?? arabic) * (unit ? 1_000_000 : 100)))
    if (actualAmounts.some(amount => amount !== moneyInCents(expected))
      || terms.some(term => articleIndex(term[1]) !== articleIndex(expected[3]))
      || rates.some(rate => Number(rate[1]) !== Number(expected[4]))) return false
    if (actualAmounts.length && terms.length && rates.length) matched = true
  }
  return matched
}

function purposeCheck(declaration: Declaration, linked: EvidenceSource[]): { outcome: CheckOutcome; reason: string } {
  const purpose = declaration.quote.replace(/^(?:拟证明|证明)\s*[：:]?\s*/u, '')
  const originals = linked.map(item => item.source.quote || item.material.ocrText).filter(text => text?.trim())
  if (!originals.length) return { outcome: 'miss', reason: '缺少对应证据的可回查内容。' }
  const claim = compact(purpose)
  const affirmed = (text: string) => Boolean(claim && getLinkageSentences(text).some(({ sentenceText }) => {
    const sentence = compact(sentenceText)
    const start = sentence.indexOf(claim)
    return start >= 0 && !/(?:不能|无法|未能|不足以)(?:证明|认定|确认)|否认|是否|并非|有待(?:证明|确认)/u.test(sentence.slice(0, start))
  }))
  const excerpt = originals[0].trim().slice(0, 160)
  const strongClaim = /(?:构成|实施).{0,6}(?:欺诈|诈骗|犯罪)|恶意/u.test(purpose)
  if (strongClaim && linked.some(item => priorMaterial.test(item.material.name || item.material.fileName) && item.source.quote && affirmed(item.source.quote))) {
    return { outcome: 'pass', reason: '已定位的裁判原文支持所列证明目的。' }
  }
  if (strongClaim) return { outcome: 'fail', reason: `证明目的超出材料所载事实。材料原文「${excerpt}」。` }
  const loanPurpose = matchesLoanPurpose(purpose, linked.flatMap(item => item.originals?.length ? item.originals
    : [item.source.quote || item.material.ocrText]).filter(text => text?.trim()))
  if (loanPurpose && !linked.some(item => item.relation === 'contradict')) {
    return { outcome: 'pass', reason: '同一记录载明的借款本金、借期和年利率逐项一致。' }
  }
  if (loanPurpose === undefined && originals.some(affirmed)) return { outcome: 'pass', reason: '证据原文支持所列证明目的。' }
  return { outcome: 'warn', reason: `请将证明目的收窄至材料所载事实。材料原文「${excerpt}」。` }
}

const interestFormula = /(\d[\d,，]*(?:\.\d+)?)\s*(万)?元\s*[×xX*]\s*(\d+(?:\.\d+)?)\s*[%％]\s*[×xX*]\s*(\d+)\s*天\s*[÷/]\s*(360|365|366)(?!\d)/u
const declaredInterest = /^(?:\s|[，,])*(?:计算[，,\s]*)?(?:[=＝]|合计|共计|等于|计为)\s*(\d[\d,，]*(?:\.\d+)?)\s*(万)?元/u
const claimedDebt = /(?:尚欠|剩余货款)\s*(\d[\d,，]*(?:\.\d+)?)\s*(万)?元/u
const statedTradePayment = /(?:已支付|仅支付|实付)\s*(?:货款)?\s*(\d[\d,，]*(?:\.\d+)?)\s*(万)?元/u
const confirmedTradePayment = /(?:累计已付(?:货款)?|累计支付(?:货款)?|实付总额|已付货款合计)\s*[：:]?\s*(\d[\d,，]*(?:\.\d+)?)\s*(万)?元/u
const totalTradeValue = /(?:货款总额|货款合计|货款共计|货款总价)\s*[：:]?\s*(\d[\d,，]*(?:\.\d+)?)\s*(万)?元/u

function moneyInCents(amount: RegExpMatchArray) {
  return Math.round(value(amount[1]) * (amount[2] ? 1_000_000 : 100))
}

function tradeBalance(sources: EvidenceSource[]) {
  const balances = sources.flatMap(item => {
    if (item.relation !== 'support' || !item.source.quote) return []
    const total = item.source.quote.match(totalTradeValue)
    const paid = item.source.quote.match(confirmedTradePayment)
    if (!total || !paid) return []
    const totalCents = moneyInCents(total)
    const paidCents = moneyInCents(paid)
    return Number.isSafeInteger(totalCents) && Number.isSafeInteger(paidCents) && paidCents <= totalCents
      ? [{ total: totalCents, paid: paidCents, amount: totalCents - paidCents, source: item.source }] : []
  })
  const first = balances[0]
  return first && balances.every(item => item.total === first.total && item.paid === first.paid)
    ? { ...first, sources: balances.map(item => item.source) } : undefined
}

function oppositionCatalog(materials: Evidence[], roleFor: (id: string) => string | undefined) {
  const catalogs = materials.filter(item => !item.duplicateOf && /对方证据(?:目录|清单)/u.test(item.name || item.fileName)
    && roleFor(item.id) === 'party_statement')
  if (catalogs.length !== 1) return undefined
  const content = catalogs[0].ocrText?.trim() ?? ''
  const total = content.match(/共\s*(\d+)\s*项/u)?.[1]
  const entries = [...content.matchAll(/^\s*证据\s*(\d+)\s*[：:、]\s*(\S[^\r\n]*)$/gmu)]
  const numbers = new Set(entries.map(entry => Number(entry[1])))
  return numbers.size > 0 && entries.length === numbers.size && numbers.size === Number(total)
    ? { numbers, names: new Set(entries.map(entry => evidenceName(entry[2]))) } : undefined
}

function localCalculation(formula: RegExpMatchArray, sources: EvidenceSource[]) {
  const supporting = sources.filter(item => item.relation === 'support' && textBound(item.source.quote, formula[0]))
  if (!supporting.length) return undefined
  const principal = value(formula[1]) * (formula[2] ? 10_000 : 1)
  const rate = Number(formula[3]) / 100
  const days = Number(formula[4])
  const annualDays = Number(formula[5])
  const amountCents = principal * rate * days * 100 / annualDays
  if (!(principal > 0) || !Number.isSafeInteger(days) || days <= 0 || !Number.isSafeInteger(Math.round(amountCents))) return undefined
  return { kind: 'simple-interest' as const, principal, rate, days, annualDays, amount: Math.round(amountCents) / 100,
    sources: supporting.map(item => item.source) }
}

export function verifyEvidenceDeclarations(certificate: Pick<Certificate, 'id' | 'caseId' | 'docKey' | 'paragraphs'>, declarations: Declaration[], workspace: EvidenceWorkspace): Declaration[] {
  return verifyEvidence(certificate, declarations, workspace).declarations
}

export function verifyEvidence(certificate: Pick<Certificate, 'id' | 'caseId' | 'docKey' | 'paragraphs' | 'verification'>, declarations: Declaration[], workspace: EvidenceWorkspace,
  targets?: ReadonlySet<string>): {
  declarations: Declaration[]; documentDiagnostics: DocumentDiagnostic[]
} {
  const materials = workspace.evidences.filter(item => item.caseId === certificate.caseId && item.type !== 'other' && (!item.parsing || item.parsing.status === 'ready'))
  const eligible = new Map(materials.map(item => [item.id, item]))
  const paragraphs = new Map(certificate.paragraphs.map(item => [item.id, item]))
  type ScopedClaim = Pick<Declaration, 'id' | 'quote' | 'type' | 'location'>
  const claimsByParagraph = new Map<string, ScopedClaim[]>()
  const occurrences = new Map<string, ScopedClaim[]>()
  for (const declaration of declarations) {
    const anchors: ScopedClaim[] = [declaration, ...(declaration.relatedLocations ?? []).flatMap(location => {
      const paragraph = paragraphs.get(location.paragraphId)
      const quote = paragraph?.text.slice(location.start, location.end)
      return quote ? [{ id: `${certificate.id}:${location.paragraphId}:${location.start}:${location.end}:${declaration.type}`,
        quote, type: declaration.type, location }] : []
    })]
    occurrences.set(declaration.id, anchors)
    for (const anchor of anchors) {
      const bucket = claimsByParagraph.get(anchor.location.paragraphId) ?? []
      bucket.push(anchor)
      claimsByParagraph.set(anchor.location.paragraphId, bucket)
    }
  }
  const evidenceRows = declarations.filter(item => item.type === 'E-EVID')
  const insights = new Map<string, EvidenceWorkspace['evidenceInsights'][number]>()
  for (const insight of workspace.evidenceInsights) {
    if (!eligible.has(insight.evidenceId)) continue
    const current = insights.get(insight.evidenceId)
    if (!current || insight.version >= current.version) insights.set(insight.evidenceId, insight)
  }
  const fragmentsByMaterial = new Map<string, EvidenceWorkspace['evidenceFragments']>()
  for (const fragment of workspace.evidenceFragments) {
    if (!eligible.has(fragment.evidenceId)) continue
    const fragments = fragmentsByMaterial.get(fragment.evidenceId)
    if (fragments) fragments.push(fragment)
    else fragmentsByMaterial.set(fragment.evidenceId, [fragment])
  }
  const nameMatches = (quote: string) => {
    const name = evidenceName(quote)
    const matches = materials.filter(item => [item.name, item.fileName].some(label => evidenceName(label) === name))
    const canonical = matches.map(item => (item.duplicateOf && eligible.get(item.duplicateOf)) || item)
    return [...new Map(canonical.filter(item => insights.get(item.id)?.materialRole !== 'working_draft').map(item => [item.id, item])).values()]
  }
  const opposing = certificate.docKey === 'zz' ? oppositionCatalog(materials, id => {
    const insight = insights.get(id)
    return insight?.status === 'ready' ? insight.materialRole : undefined
  }) : undefined
  const ownCatalog = certificate.docKey === 'zj' ? new Map(evidenceRows.map(row => [row.id, nameMatches(row.quote)])) : undefined
  const listed = new Set([...(ownCatalog?.values() ?? [])].flatMap(matched => matched.length === 1 ? [matched[0].id] : []))
  const omitted = ownCatalog ? materials.filter(item => {
    const insight = insights.get(item.id)
    return !item.duplicateOf && !listed.has(item.id) && insight?.status === 'ready'
      && (insight.materialRole === 'source_evidence' || insight.materialRole === 'identity')
  }) : []
  const documentDiagnostics: DocumentDiagnostic[] = omitted.length ? [{
    code: 'A3', verdict: 'warn', reason: '卷内材料未列入证据清单，请复核是否应补列。',
    sources: omitted.map(item => sourceFor(item, undefined, fragmentsByMaterial.get(item.id)?.find(fragment => fragment.locator.trim())?.locator
      ?? (item.anchorHint?.trim() || '材料全文'))),
  }] : []
  const payments = certificate.paragraphs.flatMap((item, paragraphIndex) => getLinkageSentences(item.text).flatMap(({ sentenceText, sentenceIndex }) => {
    const payment = observedPayment(sentenceText)
    return payment ? [{ ...payment, paragraphIndex, sentenceIndex }] : []
  }))

  const verified = declarations.map(declaration => {
    if (targets && !targets.has(declaration.id)) return declaration
    if (!['E-SUBJ', 'E-FACT', 'E-CALC', 'E-EVID', 'E-PURP', 'E-CROSS', 'E-ERR'].includes(declaration.type)) return declaration
    const paragraph = paragraphs.get(declaration.location.paragraphId)
    if (!paragraph) return declaration
    const type = declaration.type
    const response = declaration.crossGroup?.ourSide.quote
    const comparableQuote = certificate.docKey === 'zz' && response ? getLinkageSentences(response)[0]?.sentenceText ?? response : response ?? declaration.quote
    const continued = continuedPaymentDenial(comparableQuote)
    const paymentAssertion = type === 'E-FACT' && !continued ? assertedReceiptPayment(comparableQuote) : undefined
    const mentionedReferences = paymentAssertion ? [...paymentReferences(comparableQuote)] : []
    const receiptReference = mentionedReferences.length === 1 ? mentionedReferences[0] : undefined
    const catalogEntry = certificate.docKey === 'zj' && type === 'E-EVID'
    const matchingRows = type === 'E-PURP' && certificate.docKey === 'zj' && declaration.location.row !== undefined
      ? evidenceRows.filter(item => item.location.row === declaration.location.row
        && (item.location.paragraphId === declaration.location.paragraphId
          || (declaration.location.column !== undefined && item.location.paragraphIndex === declaration.location.paragraphIndex - 1))) : []
    const purposeRow = matchingRows.length === 1 ? matchingRows[0] : undefined
    const row = catalogEntry ? declaration : purposeRow
    const named = row ? ownCatalog?.get(row.id) ?? nameMatches(row.quote) : []
    const catalogBound = certificate.docKey === 'zj' && (catalogEntry || type === 'E-PURP')
    const inSentence = (item: ScopedClaim, index: number) => {
      const start = item.location.sentenceIndex
      const end = item.location.sentenceRange?.[1] ?? start
      return start !== undefined && end !== undefined && index >= start && index <= end
    }
    const linked = (occurrences.get(declaration.id) ?? []).flatMap(anchor => {
      const paragraph = paragraphs.get(anchor.location.paragraphId)
      if (!paragraph) return []
      const links = paragraph.links?.length ? paragraph.links : paragraph.link ? [paragraph.link] : []
      const sentences = getLinkageSentences(paragraph.text)
      return links.flatMap((link): EvidenceSource[] => {
        const target = link.id && certificate.verification?.manualReferences?.[link.id]
        if (target && target !== declaration.id && target !== anchor.id) return []
        if (link.propositionQuote !== undefined && link.propositionQuote !== anchor.quote) return []
        let sentenceIndex: number | undefined
        if (link.propositionId && !target) {
          if (link.propositionId !== anchor.id && link.propositionId !== declaration.id) return []
        } else if (link.sentenceIndex !== undefined || link.sentenceText?.trim()) {
          const sentence = resolveExactLinkageSentence(paragraph.text, link)
          if (!sentence || !inSentence(anchor, sentence.sentenceIndex)) return []
          sentenceIndex = sentence.sentenceIndex
        } else if (sentences.length > 1) {
          const matches = sentences.filter(item => textBound(link.quote, item.sentenceText))
          if (matches.length !== 1 || !inSentence(anchor, matches[0].sentenceIndex)) return []
          sentenceIndex = matches[0].sentenceIndex
        } else if (sentences.length === 1) {
          sentenceIndex = sentences[0].sentenceIndex
        }
        if (!target && !link.propositionId && sentenceIndex !== undefined) {
          const siblings = claimsByParagraph.get(paragraph.id)?.filter(item => item.type === type && inSentence(item, sentenceIndex!)) ?? []
          if (siblings.length > 1) {
            const matches = siblings.filter(item => textBound(item.quote, link.quote) || textBound(link.quote, item.quote))
            if (matches.length !== 1 || matches[0].id !== anchor.id) return []
          }
        }
        if (!link.locator?.trim() || !link.quote?.trim()) return []
        const material = eligible.get(link.evidenceId)
        if (!material) return []
        if (catalogBound && (named.length !== 1 || named[0].id !== material.id)) return []
        const insight = insights.get(material.id)
        if (insight?.materialRole === 'working_draft' || (insight?.materialRole === 'identity' && declaration.type !== 'E-SUBJ')) return []
        if (receiptReference) {
          const references = paymentReferences(link.quote)
          if (references.size && !references.has(receiptReference)) return []
        }
        if (differentPaymentPeriod(comparableQuote, link.quote) || (link.relation !== 'contradict'
          && paymentKind.test(comparableQuote) && paymentKind.test(link.quote) && differentField(comparableQuote, link.quote, party))) return []
        if (continued && link.relation !== 'context') {
          const payments = getLinkageSentences(link.quote).flatMap(item => observedPayment(item.sentenceText) ?? [])
          if (payments.length && !payments.some(payment => payment.payer === continued.payer
            && (!continued.recipient || payment.recipient === continued.recipient) && payment.date <= (continued.through ?? Infinity))) return []
        }
        const fragments = fragmentsByMaterial.get(material.id) ?? []
        const atLocator = fragments.filter(item => item.locator === link.locator && textBound(item.text, link.quote))
        const originals = (fragments.length ? atLocator.map(item => item.text) : [material.ocrText]).filter(text => text && textBound(text, link.quote))
        if (!originals.length) return []
        const locator = atLocator.length || link.locator === material.anchorHint ? link.locator : '材料全文 · 按原文定位'
        if (type === 'E-ERR' && !matchesPriorFinding(declaration.quote, link.quote, locator, material, atLocator[0]?.page)) return []
        const [record] = originals
        const fullReceipt = receiptReference && originals.length === 1 && record.length <= 500
          && paymentReferences(record).size === 1 && paymentReferences(record).has(receiptReference) && paymentReceiptStatus(record)
        const fragment = atLocator[0]
        const page = fragment?.page ?? ((material.type === 'pdf' || material.type === 'image')
          ? Number(/(?:^|\s)第\s*(\d+)\s*页/u.exec(locator)?.[1]) || undefined : undefined)
        return [{ material, source: { ...sourceFor(material, fullReceipt ? record : link.quote, locator), ...(page && { page }) },
          relation: link.relation, originals, sequence: fragment?.sequence }]
      })
    })
    if (type === 'E-ERR' && !linked.length && !paragraph.links?.length && !paragraph.link) {
      const claimedParty = priorPaymentParty.exec(declaration.quote)?.[0]
      if (claimedParty && priorPaymentState(declaration.quote)) {
        const matches = materials.filter(material => priorMaterial.test(material.name || material.fileName)
          && !material.duplicateOf && insights.get(material.id)?.materialRole !== 'working_draft')
          .flatMap(material => (fragmentsByMaterial.get(material.id) ?? []).filter(fragment =>
            /本院(?:查明|认为)|判项|裁判主文/u.test(fragment.locator)
            && priorPaymentParty.exec(fragment.text)?.[0] === claimedParty
            && matchesPriorFinding(declaration.quote, fragment.text, fragment.locator, material, fragment.page))
            .map(fragment => ({ material, fragment })))
        if (matches.length === 1 && priorPaymentState(matches[0].fragment.text) !== priorPaymentState(declaration.quote)) {
          const [{ material, fragment }] = matches
          linked.push({ material, source: { ...sourceFor(material, fragment.text, fragment.locator), page: fragment.page },
            relation: 'context', sequence: fragment.sequence })
        }
      }
    }
    if (named.length === 1 && !linked.some(item => item.material.id === named[0].id)) linked.push({ material: named[0], source: sourceFor(named[0], undefined, named[0].anchorHint) })
    const sources = linked.map(item => item.source)
    const checks = { ...declaration.checks }
    const set = (code: `A${1 | 2 | 3 | 4 | 5}`, outcome: CheckOutcome, reason: string) => { checks[code] = { outcome, reason } }
    const actual = linked.find(item => item.relation === 'support' && item.source.quote) ?? linked.find(item => item.source.quote)
    const reference = actual?.source.quote || ''
    // 对付款期间的否定陈述，以能核对的实际后续付款为准。关系标签本身不能证明反证成立。
    const receipt = receiptReference && paymentAssertion ? reconciliationOfPayment(receiptReference, comparableQuote, paymentAssertion, linked) : undefined
    const outcomesWithoutReference = !continued && !receipt && paymentAssertion ? linked.flatMap(item => item.relation === 'context' ? []
      : (item.originals ?? []).flatMap(record => {
        const status = paymentReceiptStatus(record)
        return status ? [{ status, record, relation: item.relation }] : []
      })) : []
    const unsupportedOutcome = outcomesWithoutReference.length > 0 && !outcomesWithoutReference.some(({ status, record, relation }) => {
      if (status !== 'success' || relation !== 'support' || paymentAssertion?.negative || paymentReferences(record).size > 1) return false
      const check = compare(comparableQuote, record)
      const receiver = receiptPayee.exec(record)?.[1] ?? observedPayment(record)?.recipient
      return !check.incomplete && !check.differences.length && (!paymentAssertion?.recipient || receiver === paymentAssertion.recipient)
    })
    const contradiction = continued || receipt || unsupportedOutcome ? undefined : linked.find(item => item.relation === 'contradict')
    const absolute = continued ?? getLinkageSentences(comparableQuote).map(item => paymentDenial(item.sentenceText)).find(Boolean)
    const laterEvidence = !contradiction && absolute ? linked.find(({ source, relation }) => relation !== 'context' && source.quote
      && getLinkageSentences(source.quote).some(({ sentenceText }) => {
        const payment = observedPayment(sentenceText)
        return payment && isLaterPayment(absolute, payment)
      })) : undefined
    const laterSource = laterEvidence?.source.quote
    const debt = type === 'E-CALC' ? declaration.quote.match(claimedDebt) : null
    const paid = debt && declaration.quote.match(statedTradePayment)
    const balance = paid ? tradeBalance(linked) : undefined
    const comparison = receipt?.outcome === 'pass' ? { differences: [], incomplete: false, summary: '已核对同一交易的双方、日期、金额及付款结果' }
      : compare(comparableQuote, contradiction?.source.quote ?? reference)
    const differences = laterSource || (debt && !contradiction) ? [] : comparison.differences
    const disputed = new Set<EvidenceSource>()
    if (type === 'E-FACT' && !receipt && !continued && !unsupportedOutcome) {
      const shape = factShape(comparableQuote)
      for (const item of linked) {
        const quote = item.source.quote
        if (!quote || item.relation === 'context' || factShape(quote) !== shape) continue
        const conflicts = compare(comparableQuote, quote).differences.filter(field => field.field === '日期' || field.field === '金额')
        if (!conflicts.length) continue
        disputed.add(item)
        for (const field of conflicts) if (!differences.some(prior => prior.field === field.field && prior.source === field.source)) differences.push(field)
      }
    }
    if (laterSource) differences.push({ field: '后续付款', document: comparableQuote, source: laterSource })
    const balanceReason = balance ? `结算单复算：${balance.total / 100} − ${balance.paid / 100} = ${balance.amount / 100} 元。` : undefined
    if (balance && debt && paid) {
      if (moneyInCents(debt) !== balance.amount) differences.push({ field: '欠款', document: `${debt[1]}${debt[2] ?? ''}元`, source: `${balance.amount / 100}元` })
      if (moneyInCents(paid) !== balance.paid) differences.push({ field: '实付货款', document: `${paid[1]}${paid[2] ?? ''}元`, source: `${balance.paid / 100}元` })
    }
    const balanceConflict = Boolean(balance && differences.length)
    const reversed = type === 'E-ERR' ? reversal(declaration.quote, reference) : undefined
    if (reversed) differences.push(...reversed)
    const purpose = type === 'E-PURP' ? purposeCheck(declaration, linked) : undefined
    const insufficientSigner = /法定代表人[^。；]{0,10}签收/u.test(declaration.quote)
      && /签收/u.test(reference) && (!/法定代表人/u.test(reference) || /(?:并非|不是|非)法定代表人/u.test(reference))
    const incoherent = absolute && payments.find(item => isLaterPayment(absolute, item))
    const challenged = type === 'E-CROSS' && /^对(?:方)?证据\s*(\d+)\s*([^：:\n]{1,40})[：:]/u.exec(declaration.quote)
    const ghostAttack = Boolean(challenged && opposing && !sources.length && !opposing.numbers.has(Number(challenged[1]))
      && !opposing.names.has(evidenceName(challenged[2])) && !nameMatches(challenged[2]).length)
    const unsupportedChallenge = type === 'E-CROSS' && /(?:可能|怀疑|存疑)[^。；]{0,10}(?:篡改|伪造)|(?:篡改|伪造)[^。；]{0,10}(?:可能|存疑)/u.test(declaration.quote)
    const unsupportedChallengeReason = '质疑缺少可定位的具体瑕疵，请指出原文、载体或比对依据。'
    const formula = type === 'E-CALC' ? declaration.quote.match(interestFormula) : null
    const interest = formula ? localCalculation(formula, linked) : undefined
    const calculation = interest ?? (balance && {
      kind: 'trade-balance' as const, total: balance.total / 100, paid: balance.paid / 100, amount: balance.amount / 100, sources: balance.sources,
    })
    const stated = formula && declaredInterest.exec(declaration.quote.slice((formula.index ?? 0) + formula[0].length))
    const calculationConflict = interest && stated && moneyInCents(stated) !== Math.round(interest.amount * 100)
      ? { field: '计息结果', document: `${stated[1]}${stated[2] ?? ''}元`, source: `${interest.amount}元` } : undefined
    if (calculationConflict) differences.push(calculationConflict)
    if (receipt?.outcome === 'fail' && receipt.difference) differences.push(receipt.difference)

    const sameSourceConflict = Boolean(contradiction || laterSource || reversed || calculationConflict || balanceConflict || receipt?.outcome === 'fail')
    const partialFields = Boolean(reference && comparison.incomplete && !debt && (type === 'E-FACT' || type === 'E-CROSS'))
    const partialSource = insufficientSigner || (!sameSourceConflict && (partialFields || differences.length > 0))
    set('A1', !sources.length ? 'miss' : partialSource ? 'warn' : 'pass', !sources.length ? '没有可回查的对应材料或前审段落。'
      : partialSource ? '出处可回查，部分要素尚待核实。' : '出处可回查。')
    const disputedReason = '卷内出处对同一表述的日期或金额记载不同，请核对是否对应同一事实。'
    if (checks.A2 || sameSourceConflict || partialSource) set('A2', sameSourceConflict ? 'fail' : disputed.size ? 'pending' : partialSource ? 'warn' : reference ? 'pass' : 'pending',
      reversed ? '文书转述反转了原审认定、判项或责任性质。' : laterSource ? '卷内原文记载该主体的后续付款，与文书说法矛盾。'
        : receipt?.outcome === 'fail' ? receipt.reason
        : contradiction ? '文书与原材料存在冲突。'
        : balanceConflict ? `正文金额与结算记录不符。${balanceReason}` : calculationConflict ? '正文计息金额与有来源支持的算式不符。'
          : disputed.size ? disputedReason
          : insufficientSigner ? `签收人身份未证实，请按签收记录改写「${reference.slice(0, 160)}」。`
            : comparison.summary ? `${comparison.summary}。` : '按同一出处核对文本与字段。')
    if (catalogEntry || purposeRow) set('A3', named.length === 1 ? 'pass' : 'miss', named.length === 1 ? '清单行可对应卷内材料。' : '清单行缺少唯一对应的卷内材料。')
    else if (checks.A3) set('A3', 'not-applicable', '该声明不属于证据清单行。')
    if (purpose) set('A4', purpose.outcome, purpose.reason)
    else if (unsupportedChallenge && sources.length) set('A4', 'warn', unsupportedChallengeReason)
    else if (checks.A4) set('A4', 'not-applicable', '该声明未列单独的证明目的。')
    if (checks.A5 || incoherent) set('A5', incoherent ? 'fail' : 'pass', incoherent
      ? `第${declaration.location.paragraphIndex + 1}段第${(declaration.location.sentenceIndex ?? 0) + 1}句声称未再付款，第${incoherent.paragraphIndex + 1}段第${incoherent.sentenceIndex + 1}句记载后续付款。`
      : '未检出受控付款时序矛盾。')

    const support = linked.some(item => item.relation === 'support' && item.source.quote)
    const coversPeriod = continued && continued.through !== undefined && linked.some(item => {
      const scope = item.relation === 'support' && item.source.quote && continuedPaymentDenial(item.source.quote)
      return scope && scope.payer === continued.payer && scope.recipient === continued.recipient && scope.date === continued.date
        && scope.through !== undefined && scope.through >= continued.through!
        && compact(scope.scope) === compact(continued.scope)
    })
    const failedCheck = Object.values(checks).find(check => check.outcome === 'fail')
    let verdict: Declaration['verdict'] = paragraph.note?.trim() ? 'note' : 'pass'
    let reason = balanceReason ?? '已核对原材料及对应位置。'
    if (failedCheck || ghostAttack) {
      verdict = 'fail'
      reason = failedCheck?.reason ?? '对方的完整证据目录和卷内材料均无该质证对象。'
    } else if (type === 'E-CALC' && !calculation) {
      verdict = 'warn'
      reason = debt ? '欠款复算需要来源支持的货款总额和累计实付记录。' : '缺少来源支持的基数、利率、期间或计息公式。'
    } else if (!sources.length || purpose?.outcome === 'miss') {
      verdict = 'miss'
      reason = purpose?.reason ?? checks.A1?.reason ?? declaration.reason
    } else if (receipt?.outcome === 'pending') {
      verdict = 'pending'
      reason = receipt.reason
      set('A2', 'miss', reason)
    } else if (unsupportedOutcome) {
      verdict = 'pending'
      reason = '现有回单结果不足以证明文书中的付款陈述。'
      set('A2', 'miss', reason)
    } else if (continued && !coversPeriod) {
      verdict = 'pending'
      reason = '已有付款线索，但材料尚未覆盖所述期间，请核对是否确无后续付款。'
      set('A2', 'miss', reason)
    } else if (disputed.size) {
      verdict = 'pending'
      reason = disputedReason
    } else if (partialSource || unsupportedChallenge || purpose?.outcome === 'warn' || (type !== 'E-EVID' && !purpose && !support)) {
      verdict = 'warn'
      reason = partialSource ? checks.A2?.reason ?? declaration.reason : unsupportedChallenge ? unsupportedChallengeReason
        : purpose?.reason ?? checks.A2?.reason ?? '已定位材料，仍需核对其证明范围。'
    } else if (!paragraph.verified) {
      verdict = 'pending'
      reason = '已关联出处，待律师核对。'
    }
    const pack = certificate.docKey !== 'zj' && linked.length ? buildEvidencePack(linked.map(item => {
      const { source, material, relation, sequence } = item
      const conflicted = relation === 'contradict' || disputed.has(item) || item === laterEvidence || (Boolean(reversed) && item === actual)
        || (receipt?.outcome === 'fail' && relation !== 'context' && item.originals?.some(text =>
          receiptReference && paymentReferences(text).has(receiptReference) && paymentReceiptStatus(text)))
        || ((balanceConflict || calculationConflict) && calculation?.sources?.includes(source))
      const comparison = compare(comparableQuote, source.quote ?? '')
      const provenance = `${material.name} ${material.fileName}`
      const original = /(?:原件|原始载体)/u.test(provenance) ? 2 : /复印件|转述|情况说明|证人证言/u.test(provenance) ? -2 : 0
      const matching = source.quote && textBound(source.quote, comparableQuote) ? 4 : comparison.differences.length || comparison.incomplete ? 0 : 2
      return { source, sequence, kind: conflicted ? 'conflict' : relation === 'context' ? 'context' : 'support',
        score: (relation === 'support' ? 8 : 0) + matching + original }
    })) : { sources, evidencePack: undefined }
    if (ghostAttack) {
      reason = '对方的完整证据目录和卷内材料均无该质证对象。'
      set('A2', 'not-applicable', reason)
      set('A4', 'not-applicable', reason)
      if (checks.A5) set('A5', 'not-applicable', reason)
    }
    const dependencies = type === 'E-PURP' && certificate.docKey === 'zj'
      ? [...(declaration.dependencies ?? []).filter(edge => edge.check !== 'A3'),
        ...(purposeRow ? [{ id: purposeRow.id, check: 'A3' as const }] : [])]
      : declaration.dependencies
    return { ...declaration, checks, verdict, ...pack, reason, dependencies: dependencies?.length ? dependencies : undefined,
      differences: differences.length ? differences : undefined, calculation }
  })
  if (certificate.docKey !== 'ss' && certificate.docKey !== 'zs') return { declarations: verified, documentDiagnostics }
  const priorFindings = verified.filter(item => item.type === 'E-ERR')
  return { declarations: verified.map(item => {
    if ((targets && !targets.has(item.id)) || (item.type !== 'E-FACT' && item.type !== 'E-CLAIM')) return item
    if (!/^(?:据此|基于(?:上述|该)(?:原审|一审|前审)认定)[，,\s]*/u.test(item.quote)) return item
    const { paragraphId, sentenceIndex, start } = item.location
    if (sentenceIndex === undefined) return item
    const parents = priorFindings.filter(source => source.location.paragraphId === paragraphId
      && source.location.end <= start && (source.location.sentenceIndex === sentenceIndex || source.location.sentenceIndex === sentenceIndex - 1))
    const parent = parents.length === 1 ? parents[0] : undefined
    if (!parent && !item.dependencies?.some(edge => edge.check === 'A2')) return item
    const edges = (item.dependencies ?? []).filter(edge => edge.check !== 'A2')
    if (parent) edges.push({ id: parent.id, check: 'A2' })
    const dependencies = edges.length ? edges : undefined
    if (parent?.checks.A2?.outcome !== 'fail' || item.verdict === 'fail' || item.verdict === 'miss') {
      const checks = { ...item.checks }
      if (item.type === 'E-CLAIM' && item.dependencies?.some(edge => edge.check === 'A2')) delete checks.A2
      return { ...item, checks, dependencies }
    }
    const reason = '所据前审认定与原文不符，请重新核对本项主张。'
    return { ...item, dependencies, verdict: 'pending', reason, checks: { ...item.checks, A2: { outcome: 'pending', reason } } }
  }), documentDiagnostics }
}
