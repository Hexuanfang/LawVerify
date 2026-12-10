import { getLinkageSentences, getSentenceLinkageGuard, isDocumentSignature } from '../linkage-policy.js'
import { evidenceNameHeader, evidencePurposeHeader } from './evidence-table.js'
import { elementTypes, normalizeDocKey, profile, verificationChecks } from './profile.js'
import type { CrossGroup, Declaration, DeclarationLocation, DocKey, ElementType, EvidenceCell, FactKind, UnresolvedArgument } from './protocol.js'

type ParagraphInput = { id: string; text: string; richText?: string; aiOrigin?: Declaration['aiOrigin']; evidenceCell?: EvidenceCell }
type ExtractionInput = { id: string; docKey?: string; title?: string; paragraphs: ParagraphInput[]; verification?: { declarations: Declaration[] } }
type ModelCandidate = { paragraphId: string; type: ElementType; quote: string; start?: number; factKinds?: FactKind[] }

const lawCitation = /《[^》\n]+》\s*(?:第\s*[0-9０-９零〇一二两三四五六七八九十百千万]+\s*(?:条(?:\s*之\s*[0-9０-９零〇一二两三四五六七八九十百千万]+)?|[款项编章])\s*)+/gu
const followingArticle = /^\s*(?:[、，,]\s*(?:(?:以及|及|和|与)\s*)?|(?:以及|及|和|与)\s*)第\s*[0-9０-９零〇一二两三四五六七八九十百千万]+\s*条(?:\s*之\s*[0-9０-９零〇一二两三四五六七八九十百千万]+)?(?:\s*第\s*[0-9０-９零〇一二两三四五六七八九十百千万]+\s*[款项])*/u

export function findStatuteAnchors(text: string) {
  return [...text.matchAll(lawCitation)].flatMap(match => {
    const quote = match[0].trimEnd()
    const anchors: Array<{ quote: string; start: number; lawTitle?: string }> = [{ quote, start: match.index }]
    const lawTitle = quote.slice(0, quote.indexOf('》') + 1)
    let cursor = match.index + quote.length
    while (true) {
      const continuation = followingArticle.exec(text.slice(cursor))
      if (!continuation) break
      const start = cursor + continuation[0].indexOf('第')
      cursor += continuation[0].length
      anchors.push({ quote: text.slice(start, cursor), start, lawTitle })
    }
    return anchors
  })
}

export function statuteCitationText(quote: string, paragraph: string, start: number) {
  if (quote.startsWith('《')) return quote
  const title = findStatuteAnchors(paragraph).find(anchor => anchor.start === start && anchor.quote === quote)?.lawTitle
  return title ? title + quote : quote
}

const caseCitation = /[（(]\d{4}[）)][^\s，。；：]{2,36}?\d+号/gu
const factSignals: Array<[FactKind, RegExp]> = [
  ['subject', /原告|被告|申请人|上诉人|公司|当事人/u],
  ['act', /签署|签字|签订|交付|送货|签收|发货|收取|转账|通知|发送|回复|支付|付款|借款|还款|催告|催款|(?:口头|书面)同意/u],
  ['time', /\d{4}[年./-]|当日|当天|次日|同日/u],
  ['place', /省|市|区|住所|住址|所在地/u],
  ['object', /合同|资金|款项|利息|材料|原件|货物|证据/u],
  ['result', /到账|收货|逾期|欠付|结清|损失|未(?:再)?付|名下(?:另)?有|拥有|验收(?:合格|不合格)/u],
  ['cause', /因[^，。]{1,30}(?:致|导致)|系因|由于/u],
  ['intent', /明确表示|曾表示|知悉|承诺|故意/u],
  ['procedure', /申请|立案|送达|裁定|移送|受理/u],
]
const discardHeading = /^(?:[一二三四五六七八九十\d]+[、.．]\s*)?(?:诉讼请求|事实与理由|当事人信息|法律依据|证据清单|代理意见|争议焦点|证明目的|证据名称)[：:。]?$/u
const bareLegalOpinion = /^(?:(?:我方|原告|被告|对方|上诉人|被上诉人)(?:的(?:该|上述)?行为)?\s*|(?:该|上述)行为)?(?:(?:已|明显|显然)*(?:构成|属于)(?:欺诈|诈骗|违约|侵权|犯罪)|(?:我认为|我觉得)[^，,。；;]+)[。！？!?]?$/u
const factActions = factSignals.filter(([kind]) => kind === 'act' || kind === 'result')
const explicitFactSubject = /^(?:原告|被告|对方|甲方|乙方|申请人|上诉人|被上诉人|答辩人)/u
const normativeTail = /^(?:原告|被告|对方|甲方|乙方|申请人|上诉人|被上诉人|答辩人)\s*(?:依法)?(?:应当|应予|有权|不得|须)/u
const splitJoiner = /^[\s，、,。.;；！？!?：:及并且和与]*$/u
const claimCore = (quote: string) => quote.replace(/^(?:并(?:且)?)\s*|[。；;！!？?\s]+$/gu, '')
const directRequest = /^(?:现|故|据此|因此)?\s*(?:请求|诉请|恳请|判令|应判决|改判|发回重审)/u
const letterDemand = /^(?:请在收到本函|请(?:贵方|贵司|阁下)|现敦促|特此催告)/u
const numberedRequest = /^(?:[（(][一二三四五六七八九十\d]+[）)]|[一二三四五六七八九十\d]+[、.．)）])\s*(?:请求|判令|责令|返还|支付|赔偿|撤销|改判|发回|解除|承担|停止|确认)/u
const startsWithRequest = (text: string, docKey?: DocKey) => directRequest.test(text) || (docKey === 'lsh' && letterDemand.test(text))
  || (['qs', 'db', 'ss', 'zs', 'proc'].includes(docKey ?? '') && numberedRequest.test(text))
const requestSeparator = /(?:\s*[，、]\s*(?:并(?:且)?\s*)?|\s*并(?:且)?\s*)(?=(?:(?:判令|请求|责令|支付|返还|赔偿|承担|停止|解除|撤销|改判|发回重审|确认)))/gu
const factSeparator = /[，,]\s*(?=(?:另(?:外|于)|随后|此后|其后|此后又|并于|又于|(?:原告|被告|甲方|乙方|对方|答辩人)(?:于|已|曾|向|将|当日)))/gu
const transactionReminder = /^(?:前述|上述)(?:同一笔|该笔|这笔)?(?:转账|交易|付款|支付|还款|借款交付)(?:中|如下)?\s*[，,：:]\s*/u
const sameTransactionReminder = /^(?:前述|上述)(?:同一笔|该笔|这笔)/u
const leadingFactDate = /^(?:于\s*)?(?:\d{4}\s*[年./-]\s*)?\d{1,2}\s*[月./-]\s*\d{1,2}\s*日?(?:\s*(?:上午|下午|晚间|当日))?$/u
const transactionNumber = /(?:银行)?(?:交易|流水|回单)(?:参考)?(?:编号|号码|号)\s*(?:为|是|:)?\s*([A-Z0-9][A-Z0-9-]{3,39})(?=$|[,，。.!！?？;；、()（）])/giu
const transactionDate = /^(?:([^,，。！？!?；;：:\d]{1,30}?)于)?(\d{4}[年./-]\d{1,2}[月./-]\d{1,2}日?)[,，]?/u
const factDateOnly = (text: string) => leadingFactDate.test(text.trim().replace(transactionReminder, '').replace(/[。.!！?？]+$/u, ''))

function transactionStatementKey(quote: string) {
  const original = quote.normalize('NFKC').replace(/\s+/gu, '').replace(/[。.!！?？；;]+$/u, '')
  const reminder = transactionReminder.exec(original)?.[0]
  const normalized = original.slice(reminder?.length ?? 0)
  const identifiers = new Set([...normalized.matchAll(transactionNumber)].map(match => match[1].toUpperCase()))
  if (identifiers.size > 1 || !/转账|支付|偿还|付款|还款|到账|交付借款/u.test(normalized)
    || !/\d+(?:\.\d+)?万?元/u.test(normalized)) return undefined
  const date = transactionDate.exec(normalized)
  if (!date && (!identifiers.size || !/\d{4}[年./-]\d{1,2}[月./-]\d{1,2}/u.test(normalized))) return undefined
  // 只消除句首日期语序差异，其余陈述必须一致。
  const key = date ? `${date[2]}：${date[1] ?? ''}${normalized.slice(date[0].length)}` : normalized
  return { key, identified: identifiers.size === 1, explicitlyRepeated: Boolean(reminder && sameTransactionReminder.test(reminder)) }
}
const explicitCalculation = /[×÷*=]|算式|(?:按|以)[^。；]{0,35}(?:计[算收付]|折算)|(?:计算|合计|共计|尚欠|结欠|余额|暂计|折算|复利|计至)[^。；]{0,32}\d[\d,.，]*\s*(?:万)?元/u
const numericCalculation = /\d[^。；]*(?:元|[%％]|天|年)|以[^。；]+为基数/u
const isCalculation = (text: string) => explicitCalculation.test(text) && numericCalculation.test(text)
  && !(/签订|约定|合同(?:载明|记载)/u.test(text) && !/[×÷*=]|(?:尚欠|结欠|余额|暂计|折算)|(?:按|以)[^。；]{0,35}(?:计[算收付]|折算)/u.test(text))
const counterparty = /(?:原告|被告|对方|上诉人|被上诉人)(?:所述|称|认为|主张|提出|诉称)/u
const rebuttal = /(?:与事实不符|不实|有误|不予认可|不予采信|否认|并非|实际(?:上)?|但|答辩人|我方|经查|认可|承认|无异议)/u
const opposingExhibit = /^对(?:于|方)?\s*(?:提交的\s*)?证据\s*(?:第\s*)?[\d一二三四五六七八九十]/u
const appealEvidence = /(?:^|[，,；;：:]\s*|二审(?:中|阶段)?[\s，,]*)(?:(?:上诉人|被上诉人|我方)\s*)?(?:(?:现|拟|另行|补充|依法)\s*)?(?:向(?:二审)?(?:人民)?法院\s*)?(?:提交(?:了|以下|如下)?(?:二审)?新证据|新证据\s*(?:[：:]|《)|申请(?:二审)?(?:(?:人民)?法院)?(?:依法)?(?:调查取证|(?:调查)?调取))/u
const issueSignal = /质证|认可|真实性|关联性|合法性|采信|证明力|篡改|伪造|不能排除|该(?:证据|借条|流水|截图|原件)/u
const replyBoundary = /与事实不符|不予(?:认可|采信)|不认可|无异议|经查|[，,；;]\s*(?=但|实际|答辩人|我方|否认|承认|认可|有误|不实)/u
const paymentContinuation = /^(?:此后|其后)\s*[，,]?\s*(?:(?:截至|至)\d{4}年\d{1,2}月\d{1,2}日\s*[，,]?\s*)?(?:未再|再未).{0,20}(?:支付|偿还|付款|付)/u
const substantiveTitle = /^(?:民事)?(?:起诉状|反诉状|上诉状|答辩书|再审申请书|申诉状|律师函|代理词|法律意见书|质证意见|证据目录|(?:管辖权异议|保全|回避|执行)申请书)[。:：]?$/u
const signatureDate = /^(?:(?:落款)?日期:)?(?:\d{4}|[〇零○一二三四五六七八九]{4})年[\d〇零一二三四五六七八九十]{1,3}月[\d〇零一二三四五六七八九十]{1,3}日[。.]?$/u
const identityField = /^(?:原告|被告|第三人|上诉人|被上诉人|申请人|被申请人|答辩人|委托人|法定代表人|姓名|住址|住所)[：:（(]/u
const unitBoundary = /^(?:其次|另外|反之|第一|第二|第三|关于|至于)/u
const argumentContinuation = /^(?:该|上述|对此|据此|相应|因而|由此|相关|双方对此|这笔)/u
const newDatedAction = /^(?:该|上述|这笔)[^，,。；;]{0,16}?(?:于|在)?(?:同日|当日|次日|随后|另于|\d{1,4}[年月])[，,]?[^，,。；;]{0,22}(?:转账|汇款|支付|偿还|交付|签订|发送|催告|收取)/u
const transferDetail = /^(?:(?:该|上述|本笔)笔?)?(?:转账|汇款)(?:附言|备注)(?:为|载明|记载|注明|显示|写明|[：:])/u
const unknownTypes = new Set<ElementType>(['E-CLAIM', 'E-FACT', 'E-LAW', 'E-CALC'])

function sentenceSpans(text: string) {
  let cursor = 0
  return getLinkageSentences(text).flatMap(({ sentenceText, sentenceIndex }) => {
    const start = text.indexOf(sentenceText, cursor)
    if (start < 0) return []
    cursor = start + sentenceText.length
    return [{ text: sentenceText, sentenceIndex, start, end: cursor }]
  })
}

function argumentUnits(sentences: ReturnType<typeof sentenceSpans>, mergeIdentity: boolean, closingDateIndex?: number) {
  type Span = ReturnType<typeof sentenceSpans>[number]
  const units: Span[][] = []
  let unit: Span[] = []
  for (const sentence of sentences) {
    const guard = getSentenceLinkageGuard(sentence.text)
    if (sentence.sentenceIndex === closingDateIndex || discardHeading.test(sentence.text) || substantiveTitle.test(sentence.text)
      || (guard.skip && !(mergeIdentity && identityField.test(sentence.text)))) {
      unit = []
      continue
    }
    if (unit.length >= 6 || unitBoundary.test(sentence.text)
      || (unit.length > 0 && identityField.test(unit[0].text) !== identityField.test(sentence.text))) unit = []
    if (!unit.length) units.push(unit)
    unit.push(sentence)
  }
  return units
}

export function parseModelDeclarationCandidates(paragraph: ParagraphInput, input: unknown): ModelCandidate[] | undefined {
  if (!Array.isArray(input)) return undefined
  const sentences = sentenceSpans(paragraph.text)
  const result = input.flatMap(entry => {
    if (!entry || typeof entry !== 'object') return []
    const { sentenceIndex, sentenceRange, type: rawType, quote: rawQuote, nature, factKinds: rawKinds } = entry as Record<string, unknown>
    const type = elementTypes.find(candidate => candidate === rawType)
    const range = Array.isArray(sentenceRange) ? sentenceRange : [sentenceIndex, sentenceIndex]
    if (range.length !== 2 || !range.every(Number.isInteger) || range[0] > range[1] || !type
      || typeof rawQuote !== 'string' || (type === 'E-FACT' && nature !== 'fact')) return []
    const first = sentences.find(item => item.sentenceIndex === range[0])
    const last = sentences.find(item => item.sentenceIndex === range[1])
    if (!first || !last || sentences.slice(range[0], range[1] + 1).some(item => getSentenceLinkageGuard(item.text).kind === 'heading')) return []
    const span = paragraph.text.slice(first.start, last.end)
    const quote = rawQuote.trim()
    const offset = span.indexOf(quote)
    if (!quote || offset < 0 || span.indexOf(quote, offset + 1) >= 0) return []
    if ((type === 'E-LAW' && !findStatuteAnchors(paragraph.text).some(anchor => anchor.quote === quote && anchor.start === first.start + offset))
      || (type === 'E-CASE' && ![...quote.matchAll(caseCitation)].some(match => match[0] === quote))) return []
    const factKinds = type === 'E-FACT' && Array.isArray(rawKinds)
      ? factSignals.map(([kind]) => kind).filter(kind => rawKinds.includes(kind)) : undefined
    return [{ paragraphId: paragraph.id, type, quote, start: first.start + offset, factKinds }]
  })
  return input.length && !result.length ? undefined : result
}

const plainCell = (cell: string) => cell.replace(/<[^>]+>/gu, '').replace(/&(nbsp|amp|lt|gt|quot);/gu, (_, key: string) =>
  ({ nbsp: ' ', amp: '&', lt: '<', gt: '>', quot: '"' })[key] ?? '').trim()

const evidenceNumberHeader = /^(?:序号|(?:证据|材料)(?:编号|序号))$/u
const numberedEvidenceEntry = /^\s*(补充\s*)?证据(?:材料)?\s*(?:第\s*)?([0-9一二三四五六七八九十百]+)\s*(?:号\s*)?(?:[：:、.．）)]|\s)/u

function evidenceRows(paragraph: ParagraphInput, tableNumbers?: Set<string>) {
  const rows: { quote: string; start: number; type: ElementType; row: number; column?: number }[] = []
  const cell = paragraph.evidenceCell
  if (cell) {
    const quote = paragraph.text.trim()
    if (quote && (cell.role === 'evidence' || cell.role === 'purpose')) rows.push({
      quote, start: paragraph.text.indexOf(quote), type: cell.role === 'evidence' ? 'E-EVID' : 'E-PURP', row: cell.row, column: cell.column,
    })
    return rows
  }
  const tables = [...(paragraph.richText ?? '').matchAll(/<table\b[^>]*>([\s\S]*?)<\/table>/giu)]
  if (tables.length === 1) {
    let cursor = 0
    let titleColumn = -1
    let purposeColumn = -1
    const rowsHtml = [...tables[0][1].matchAll(/<tr\b[^>]*>([\s\S]*?)<\/tr>/giu)]
    const hasSpans = /\b(?:rowspan|colspan)\s*=/iu.test(tables[0][1])
    for (const [rowIndex, row] of rowsHtml.entries()) {
      const cells = [...row[1].matchAll(/<t[dh]\b[^>]*>([\s\S]*?)<\/t[dh]>/giu)].map(item => plainCell(item[1]))
      const allCells = cells.map((quote, index) => {
        const start = paragraph.text.indexOf(quote, cursor)
        if (start >= 0) cursor = start + quote.length
        return { quote, start, column: index + 1 }
      })
      const namedTitle = cells.findIndex(cell => evidenceNameHeader.test(cell))
      const namedPurpose = cells.findIndex(cell => evidencePurposeHeader.test(cell))
      if (namedTitle >= 0 || namedPurpose >= 0) {
        titleColumn = namedTitle
        purposeColumn = namedPurpose
        continue
      }
      for (const [index, type] of [[titleColumn, 'E-EVID'], [purposeColumn, 'E-PURP']] as const) {
        const cell = allCells[index]
        if (cell?.quote && cell.start >= 0) rows.push({ ...cell, column: hasSpans ? undefined : cell.column, type, row: rowIndex + 1 })
      }
    }
    if (rows.length) return rows
  }
  let textHeader: { name: number; purpose: number } | undefined
  for (const [lineIndex, match] of [...paragraph.text.matchAll(/[^\r\n]+/gu)].entries()) {
    const line = match[0]
    if (!line.trim()) continue
    if (/[|｜]/u.test(line)) {
      let cursor = match.index
      const columns = line.split(/[|｜]/u).map(value => {
        const start = cursor + value.length - value.trimStart().length
        cursor += value.length + 1
        return { quote: value.trim(), start }
      })
      if (!columns[0].quote) columns.shift()
      if (!columns.at(-1)?.quote) columns.pop()
      if (columns.length && columns.every(cell => /^:?-{3,}:?$/u.test(cell.quote))) continue
      const nameColumn = columns.findIndex(cell => evidenceNameHeader.test(cell.quote))
      const purposeColumn = columns.findIndex(cell => evidencePurposeHeader.test(cell.quote))
      if (nameColumn >= 0 && purposeColumn >= 0) {
        textHeader = { name: nameColumn, purpose: purposeColumn }
        continue
      }
      const numbered = columns.length === 3 && /^\d+$/u.test(columns[0].quote)
      const prefix = /^(?:证明目的|拟证明事实|证明内容|证明对象|拟证明|证明(?!力)|拟证)\s*[：:]?\s*/u
      const field = textHeader ?? (numbered ? { name: 1, purpose: 2 }
        : columns.length === 2 && prefix.test(columns[1].quote) ? { name: 0, purpose: 1 } : undefined)
      if (field && columns[field.name]?.quote) {
        const name = columns[field.name]
        const purpose = columns[field.purpose]
        const row = lineIndex + 1
        rows.push({ type: 'E-EVID', ...name, row })
        const proofText = purpose?.quote.replace(prefix, '')
        if (proofText) rows.push({ type: 'E-PURP', quote: proofText, start: purpose.start + purpose.quote.length - proofText.length, row })
        continue
      }
    }
    if (tableNumbers) {
      const entry = numberedEvidenceEntry.exec(line.normalize('NFKC'))
      if (!entry || (!entry[1] && tableNumbers.has(entry[2]))) continue
    }
    if (/^(?:证据名称|材料名称)\s/u.test(line) || evidencePurposeHeader.test(line.trim())) continue
    const purposeStart = line.search(/\t|[；;]\s*(?:证明|拟证)|证明(?:目的|对象)[：:]|(?<=(?:截图|录音|视频|流水|借条|凭证))证明(?=对方|原告|被告|借贷|款项)/u)
    const name = (purposeStart < 0 ? line : line.slice(0, purposeStart)).trim()
    if (name && !discardHeading.test(name)) rows.push({ type: 'E-EVID', quote: name, start: match.index + line.indexOf(name), row: lineIndex + 1 })
    if (purposeStart >= 0) {
      const purpose = line.slice(purposeStart).replace(/^[\t；;\s]*(?:证明(?:目的|对象)[：:]\s*)?/u, '').trim()
      if (purpose) rows.push({ type: 'E-PURP', quote: purpose, start: match.index + line.indexOf(purpose, purposeStart), row: lineIndex + 1 })
    }
  }
  return rows
}

function sentenceTypes(text: string, docKey?: DocKey): ElementType[] {
  if (discardHeading.test(text) || /^[\d\s—_\-“”‘’「」『』"']+$/u.test(text)) return []
  const types: ElementType[] = []
  if (identityField.test(text)) return /冒用|主体资格|无权代理|实际签署/u.test(text) ? ['E-SUBJ', 'E-PROC'] : ['E-SUBJ']
  if (/(?:请求|诉请|恳请|判令|应判决|改判|发回重审)/u.test(text) || startsWithRequest(text, docKey)) types.push('E-CLAIM')
  if (isCalculation(text)) types.push('E-CALC')
  if (/(?:原审|一审|二审|前审|原判).*(?:认定|判项|错误|不当|未查明|驳回)/u.test(text)) types.push('E-ERR')
  if (/(?:管辖|期间|保全|移送|期限|送达|再审要件)/u.test(text)) types.push('E-PROC')
  if (/(?:争议焦点|争点|争议集中|关键问题)/u.test(text)) types.push('E-FOCUS')
  if (!types.includes('E-ERR') && (/(?:质证|不予认可|(?:对方|原告|被告|上诉人|被上诉人)主张|真实性|关联性|合法性|不予采信)/u.test(text)
    || (docKey === 'zz' && opposingExhibit.test(text)))) types.push('E-CROSS')
  if ((docKey === 'zz' && /证据|流水|截图|借条|凭证/u.test(text)) || (docKey === 'ss' && appealEvidence.test(text))) types.push('E-EVID')
  if (!types.includes('E-ERR') && !startsWithRequest(text, docKey) && !bareLegalOpinion.test(text)
    && !(types.includes('E-CALC') && /(?:尚欠|结欠|余额)/u.test(text))
    && (factActions.some(([, pattern]) => pattern.test(text)) || (docKey && factSignals.some(([key, pattern]) => ['intent', 'cause'].includes(key) && pattern.test(text))))) types.push('E-FACT')
  if (!docKey) return types.filter(type => unknownTypes.has(type) && (type !== 'E-CLAIM' || startsWithRequest(text)))
  return types
}

export function extractDeclarations(document: ExtractionInput, model: ModelCandidate[] = []) {
  const docKey = normalizeDocKey(document.docKey)
  const mergeWindow = docKey ? profile.profiles[docKey].splitHints?.mergeWindow : undefined
  let tableNumbers: Set<string> | undefined
  if (docKey === 'zj' && document.paragraphs.some(paragraph => paragraph.evidenceCell?.role === 'evidence')) {
    const numberColumns = new Set(document.paragraphs.flatMap(({ text, evidenceCell }) =>
      evidenceCell?.role === 'header' && evidenceNumberHeader.test(text.trim()) ? [evidenceCell.column] : []))
    tableNumbers = new Set(document.paragraphs.flatMap(({ text, evidenceCell }) =>
      evidenceCell?.role === 'other' && numberColumns.has(evidenceCell.column) ? [text.trim().normalize('NFKC')] : []))
  }
  const declarations: Declaration[] = []
  const offCandidates: Declaration[] = []
  const unresolvedUnits: UnresolvedArgument[] = []
  const occupied = new Set<string>()
  const superseded = new Set<string>()
  const priorOrigins = new Map(document.verification?.declarations.filter(item => item.aiOrigin).map(item => [item.id, item]))
  const modelByParagraph = new Map<string, ModelCandidate[]>()
  for (const item of model) {
    const list = modelByParagraph.get(item.paragraphId)
    if (list) list.push(item)
    else modelByParagraph.set(item.paragraphId, [item])
  }
  const lastParagraph = document.paragraphs.filter(paragraph => paragraph.text.trim()).at(-1)
  let lastSentence = ''
  for (const [paragraphIndex, paragraph] of document.paragraphs.entries()) {
    const paragraphDeclarations: Declaration[] = []
    const location = (start: number, end: number, extra: Partial<DeclarationLocation> = {}): DeclarationLocation =>
      ({ paragraphId: paragraph.id, paragraphIndex, start, end, ...extra })
    const add = (type: ElementType, quote: string, start: number, extra: Partial<DeclarationLocation> = {}, modelFactKinds: FactKind[] = [], crossGroup?: CrossGroup) => {
      if (!elementTypes.includes(type) || (!docKey && !unknownTypes.has(type)) || start < 0 || !quote.trim()
        || paragraph.text.slice(start, start + quote.length) !== quote) return
      const id = `${document.id}:${paragraph.id}:${start}:${start + quote.length}:${type}`
      if (occupied.has(id)) return
      occupied.add(id)
      const target = docKey && profile.profiles[docKey].elements[type].level === 'off' ? offCandidates : declarations
      const reason = '已定位原文，待判定。'
      const prior = priorOrigins.get(id)
      const declaration: Declaration = { id, type, quote, location: location(start, start + quote.length, extra),
        ...(crossGroup ? { crossGroup } : {}),
        ...(type === 'E-FACT' ? { factKinds: factSignals.filter(([kind, pattern]) => pattern.test(quote) || modelFactKinds.includes(kind)).map(([kind]) => kind) } : {}),
        aiOrigin: paragraph.aiOrigin ?? (prior?.quote === quote ? prior.aiOrigin : undefined), verdict: 'pending', reason, conf: null, sources: [],
        checks: Object.fromEntries(verificationChecks(docKey, type).map(code => [code, { outcome: 'pending', reason }])),
      }
      target.push(declaration)
      paragraphDeclarations.push(declaration)
    }
    const sentenceRanges = sentenceSpans(paragraph.text)
    const ending = sentenceRanges.at(-1)
    const closingDateIndex = paragraph === lastParagraph && ending && signatureDate.test(ending.text.normalize('NFKC').replace(/\s+/gu, ''))
      && isDocumentSignature(sentenceRanges.at(-2)?.text ?? lastSentence) ? ending.sentenceIndex : undefined
    lastSentence = ending?.text ?? lastSentence
    const units = argumentUnits(sentenceRanges, Boolean(docKey), closingDateIndex)
    const position = (first: number, last = first): Partial<DeclarationLocation> =>
      first === last ? { sentenceIndex: first } : { sentenceIndex: first, sentenceRange: [first, last] }
    const accounted = new Set<number>()
    const embeddedLaws = new Map<number, NonNullable<Declaration['embeddedLaws']>>()
    const emit = (text: string, start: number, sentenceIndex: number, suffix = false) => {
      const types = sentenceTypes(text, docKey)
      const split = types.includes('E-FACT') && types.includes('E-CALC') && [...text.matchAll(/[，,]\s*(?=(?:利息|违约金|损失|金额|计算|以|按|每月|每日))/gu)]
        .find(separator => factActions.some(([, pattern]) => pattern.test(text.slice(0, separator.index)))
          && sentenceTypes(text.slice(separator.index + separator[0].length), docKey).includes('E-CALC'))
      const opinion = [...text.matchAll(/[，,]\s*/gu)].find(separator => bareLegalOpinion.test(text.slice(separator.index + separator[0].length)))
      for (const type of types) {
        if (suffix && type !== 'E-CLAIM' && type !== 'E-CALC'
          && (type !== 'E-FACT' || !explicitFactSubject.test(text) || !factActions.some(([, pattern]) => pattern.test(text)))) continue
        if (split && type === 'E-FACT') add(type, text.slice(0, split.index).trimEnd(), start, { sentenceIndex })
        else if (split && type === 'E-CALC') {
          const offset = split.index + split[0].length
          add(type, text.slice(offset), start + offset, { sentenceIndex })
        } else if (opinion && type === 'E-FACT') {
          const fact = text.slice(0, opinion.index).trimEnd()
          if (factActions.some(([, pattern]) => pattern.test(fact))) add(type, fact, start, { sentenceIndex })
        } else if (type === 'E-CLAIM' || type === 'E-FACT') {
          const marks = [...text.matchAll(type === 'E-CLAIM' ? requestSeparator : factSeparator)].filter(mark => {
            if (type === 'E-CLAIM') return !['ss', 'zs'].includes(docKey ?? '')
            if (factDateOnly(text.slice(0, mark.index))) return false
            const tail = text.slice(mark.index + mark[0].length)
            return !/^(?:此后|其后)?(?:再)?(?:未|没有)|^[^，,。]{0,18}(?:签收|验收)/u.test(tail)
              && factActions.some(([, pattern]) => pattern.test(tail))
          })
          let from = 0
          for (const mark of [...marks, { index: text.length, 0: '' }]) {
            const quote = text.slice(from, mark.index).trimEnd()
            add(type, quote, start + from, { sentenceIndex })
            from = mark.index + mark[0].length
          }
        } else add(type, text, start, { sentenceIndex })
      }
    }
    for (const unit of units) {
      const first = unit[0]
      const last = unit.at(-1)!
      if (unit.length > 1 && unit.every(item => identityField.test(item.text) && !/冒用|主体资格|无权代理|实际签署/u.test(item.text))) {
        add('E-SUBJ', paragraph.text.slice(first.start, last.end), first.start, position(first.sentenceIndex, last.sentenceIndex))
        unit.forEach(item => accounted.add(item.sentenceIndex))
      }
      if (mergeWindow !== 'cross') continue
      for (const [index, item] of unit.entries()) {
        if (accounted.has(item.sentenceIndex)) continue
        const opponent = docKey === 'zz' ? opposingExhibit.exec(item.text) : counterparty.exec(item.text)
        if (!opponent) continue
        const following = unit.slice(index + 1)
        const nextExhibit = following.findIndex(next => opposingExhibit.test(next.text))
        let end = docKey === 'zz'
          ? (following.slice(0, nextExhibit < 0 ? undefined : nextExhibit).filter(next => issueSignal.test(next.text)).at(-1) ?? item)
          : following[0] && rebuttal.test(following[0].text) && !counterparty.test(following[0].text) ? following[0] : item
        const next = following[end === item ? 0 : 1]
        if (docKey === 'db' && next && paymentContinuation.test(next.text) && /支付|付款|转账|偿还/u.test(end.text)) end = next
        const quote = paragraph.text.slice(item.start, end.end)
        if (docKey === 'db' && !rebuttal.test(quote.slice(opponent.index + opponent[0].length))) continue
        const cited = /[“"「]([^”"」]+)[”"」]/u.exec(item.text)
        const searchStart = cited ? cited.index + cited[0].length : opponent.index + opponent[0].length
        const response = replyBoundary.exec(item.text.slice(searchStart))
        const separator = docKey === 'zz' ? item.text.search(/[：:]/u) : -1
        const boundary = separator >= 0 ? separator : response ? searchStart + response.index
          : docKey === 'zz' && end === item ? opponent[0].length : item.text.length
        if (docKey === 'db' && boundary === item.text.length && end === item) continue
        const counterStart = item.start + (cited ? cited.index + 1 : 0)
        const counterEnd = cited ? counterStart + cited[1].length : item.start + boundary
        const ourStart = boundary === item.text.length && end !== item ? end.start
          : item.start + boundary + (item.text.slice(boundary).match(/^[，,；;：:\s]+/u)?.[0].length ?? 0)
        const anchor = (start: number, end: number, first: number, last = first) =>
          ({ quote: paragraph.text.slice(start, end), location: location(start, end, position(first, last)) })
        const ourSide = anchor(ourStart, end.end, ourStart >= item.end ? end.sentenceIndex : item.sentenceIndex, end.sentenceIndex)
        const stance = /部分(?:认可|承认)/u.test(ourSide.quote) ? 'partial' : /不符|不实|不予|不认可|否认|有误|并非/u.test(ourSide.quote) ? 'deny'
          : /承认|认可|无异议/u.test(ourSide.quote) ? 'admit' : 'reframe'
        add('E-CROSS', quote, item.start, position(item.sentenceIndex, end.sentenceIndex), [],
          { counterpart: anchor(counterStart, counterEnd, item.sentenceIndex), ourSide, stance })
        for (const member of unit) {
          if (member.start < item.start || member.end > end.end) continue
          accounted.add(member.sentenceIndex)
          const offset = Math.max(member.start, ourStart)
          const reply = paragraph.text.slice(offset, member.end)
          const clause = /[，,]\s*(?=(?:但|另|同时|其中|并)?(?:按|以|利息|违约金|合计|共计))/gu
          const lastClause = [...reply.matchAll(clause)].at(-1)
          const shift = lastClause ? lastClause.index + lastClause[0].length : 0
          if (isCalculation(reply.slice(shift))) add('E-CALC', reply.slice(shift), offset + shift, { sentenceIndex: member.sentenceIndex })
          for (const citation of findStatuteAnchors(reply)) {
            const start = offset + citation.start
            const items = embeddedLaws.get(member.sentenceIndex) ?? []
            items.push({ quote: citation.quote, ...(citation.lawTitle && { lawTitle: citation.lawTitle }),
              location: location(start, start + citation.quote.length, { sentenceIndex: member.sentenceIndex }) })
            embeddedLaws.set(member.sentenceIndex, items)
          }
        }
      }
    }
    const active = new Set(units.flat().map(item => item.sentenceIndex))
    for (const { text: sentenceText, sentenceIndex, start } of sentenceRanges) {
      if (!active.has(sentenceIndex) || accounted.has(sentenceIndex)) continue
      const spans = findStatuteAnchors(sentenceText)
      const cases = [...sentenceText.matchAll(caseCitation)]
      const lawAt = spans[0]?.start ?? -1
      const lastLaw = spans.at(-1)
      const lawEnd = lastLaw ? lastLaw.start + lastLaw.quote.length : 0
      const trailing = lawAt < 0 ? '' : sentenceText.slice(lawEnd).replace(/^[，、；：:,\s]+/u, '')
      const inline = docKey !== 'zj' && lawAt >= 0 && (startsWithRequest(sentenceText, docKey)
        || startsWithRequest(trailing, docKey) || (explicitFactSubject.test(trailing) && !normativeTail.test(trailing)
          && factActions.some(([, pattern]) => pattern.test(trailing))))
      const independent = /^(?:\s*[（(\d一二三四五六七八九十]+[、.)）]\s*)?(?:法律依据[：:]?\s*)?(?:依据|根据|适用|参照|援引)?\s*《/u.test(sentenceText)
      if (inline && docKey) embeddedLaws.set(sentenceIndex, spans.map(anchor => ({
        quote: anchor.quote, ...(anchor.lawTitle && { lawTitle: anchor.lawTitle }),
        location: location(start + anchor.start, start + anchor.start + anchor.quote.length, { sentenceIndex }),
      })))
      if (!inline && (docKey || independent)) for (const anchor of spans) add('E-LAW', anchor.quote, start + anchor.start, { sentenceIndex })
      for (const match of cases) add('E-CASE', match[0], start + match.index, { sentenceIndex })
      if (mergeWindow === 'row' || docKey === 'zj') continue
      if (!spans.length && !cases.length) emit(sentenceText, start, sentenceIndex)
      else {
        const first = Math.min(spans[0]?.start ?? Infinity, cases[0]?.index ?? Infinity)
        const before = sentenceText.slice(0, first).replace(/(?:依据|根据|参照|援引|适用)\s*$/u, '').replace(/[\s，、；：:,]+$/gu, '')
        if (inline && /^(?:现|故|据此|因此)?\s*(?:请求|诉请|恳请|判令)$/u.test(before) && /[\p{Script=Han}]/u.test(trailing)) {
          emit(sentenceText, start, sentenceIndex)
          continue
        }
        if (before) emit(before, start, sentenceIndex)
        const end = Math.max(lawEnd, ...cases.map(match => match.index + match[0].length))
        const leading = /^[\s，、；：:,]*/u.exec(sentenceText.slice(end))?.[0].length ?? 0
        const tail = sentenceText.slice(end + leading)
        if (startsWithRequest(tail, docKey) || /^(?:利息|违约金)/u.test(tail) || (leading > 0 && explicitFactSubject.test(tail) && !normativeTail.test(tail)))
          emit(tail, start + end + leading, sentenceIndex, true)
      }
    }
    if (docKey === 'zj' && (paragraph.evidenceCell || !(sentenceRanges.length === 1
      && (closingDateIndex !== undefined || isDocumentSignature(sentenceRanges[0].text))))) {
      for (const { type, quote, start, row, column } of evidenceRows(paragraph, tableNumbers)) add(type, quote, start, { row, column })
    }
    const candidates = (modelByParagraph.get(paragraph.id) ?? []).flatMap(item => {
      if (!item.quote?.trim() || (item.type === 'E-FACT'
        && (factDateOnly(item.quote) || bareLegalOpinion.test(item.quote.trim()) || startsWithRequest(item.quote.trim(), docKey)))) return []
      if (docKey === 'zj' || (item.type === 'E-CALC' && !isCalculation(item.quote))
        || (!docKey && !sentenceTypes(item.quote).includes(item.type) && item.type !== 'E-LAW')) return []
      const start = item.start ?? paragraph.text.indexOf(item.quote)
      if (start < 0 || (item.start === undefined && paragraph.text.indexOf(item.quote, start + 1) >= 0)) return []
      const end = start + item.quote.length
      const first = sentenceRanges.find(sentence => start >= sentence.start && start < sentence.end)
      const last = sentenceRanges.find(sentence => end > sentence.start && end <= sentence.end)
      if (docKey === 'ss' && item.type === 'E-EVID' && (!first || !appealEvidence.test(first.text))) return []
      if (!first || !last || !units.some(unit => unit[0].start <= first.start && unit.at(-1)!.end >= last.end)
        || sentenceRanges.some(sentence => sentence.sentenceIndex >= first.sentenceIndex && sentence.sentenceIndex <= last.sentenceIndex
          && accounted.has(sentence.sentenceIndex)) || (item.type === 'E-LAW' && !paragraphDeclarations.some(existing => existing.type === 'E-LAW'
            && existing.location.start === start && existing.location.end === end))) return []
      return paragraph.text.slice(start, end) === item.quote ? [{ ...item, start, end, first: first.sentenceIndex, last: last.sentenceIndex }] : []
    })
    for (const existing of paragraphDeclarations) {
      const { start, end } = existing.location
      const inside = candidates.filter(item => item.type === existing.type && item.start >= start && item.end <= end
        && (item.start !== start || item.end !== end))
      const pieces = [...new Map(inside.map(item => [`${item.start}:${item.end}`, item])).values()].sort((left, right) => left.start - right.start)
      if (pieces.length < 2) continue
      let edge = start
      const covers = pieces.every(piece => {
        if (piece.start < edge || !splitJoiner.test(paragraph.text.slice(edge, piece.start))) return false
        edge = piece.end
        return true
      })
      if (covers && splitJoiner.test(paragraph.text.slice(edge, end))) superseded.add(existing.id)
    }
    for (const item of candidates) {
      const { start, end, first, last } = item
      const overlapping = paragraphDeclarations.find(existing => !superseded.has(existing.id) && existing.type === item.type
        && ((existing.location.start <= start && end <= existing.location.end) || (start <= existing.location.start && existing.location.end <= end)
          || (item.type === 'E-CLAIM' && existing.location.start < end && start < existing.location.end
            && claimCore(existing.quote) === claimCore(item.quote))))
      if (overlapping) {
        if (item.factKinds && overlapping.location.start === start && overlapping.location.end === end) {
          overlapping.factKinds = [...new Set([...(overlapping.factKinds ?? []), ...item.factKinds])]
        }
        continue
      }
      add(item.type, item.quote, start, position(first, last), item.factKinds)
    }
    for (const unit of units) {
      const first = unit[0]
      const last = unit.at(-1)!
      const facts = paragraphDeclarations.filter(item => item.type === 'E-FACT' && !superseded.has(item.id)
        && item.location.start >= first.start && item.location.end <= last.end).sort((a, b) => a.location.start - b.location.start)
      if (mergeWindow === 'paragraph' || mergeWindow === 'action') {
        let previous: Declaration | undefined
        for (const fact of facts) {
          const continuation = mergeWindow === 'paragraph' ? !newDatedAction.test(fact.quote) && (argumentContinuation.test(fact.quote)
            || (transferDetail.test(fact.quote) && /转账|汇款/u.test(previous?.quote ?? '')))
            : Boolean(previous && /借款|借条/u.test(previous.quote) && /^(?:同日|当天|当日)[，,].{0,24}(?:转账|交付)/u.test(fact.quote)
              && previous.quote.match(/\d[\d,.]*元/u)?.[0] === fact.quote.match(/\d[\d,.]*元/u)?.[0])
          if (!previous || !continuation || fact.location.sentenceIndex === previous.location.sentenceIndex) {
            previous = fact
            continue
          }
          const mergedStart = previous.location.start
          const mergedEnd = fact.location.end
          add('E-FACT', paragraph.text.slice(mergedStart, mergedEnd), mergedStart,
            position(previous.location.sentenceIndex!, fact.location.sentenceRange?.[1] ?? fact.location.sentenceIndex!),
            [...(previous.factKinds ?? []), ...(fact.factKinds ?? [])])
          superseded.add(previous.id)
          superseded.add(fact.id)
          previous = paragraphDeclarations.at(-1)
        }
      }
      if (docKey && docKey !== 'zj' && !paragraphDeclarations.some(item => !superseded.has(item.id)
        && profile.profiles[docKey].elements[item.type].level !== 'off'
        && item.location.start < last.end && item.location.end > first.start)) {
        unresolvedUnits.push({ id: `${document.id}:${paragraph.id}:${first.start}:${last.end}:pending`,
          quote: paragraph.text.slice(first.start, last.end), location: location(first.start, last.end, position(first.sentenceIndex, last.sentenceIndex)),
          verdict: 'pending', reason: '本段未抽出可核验主张，请人工判断。' })
      }
    }
    for (const item of paragraphDeclarations) {
      if (item.type !== 'E-FACT' && item.type !== 'E-CLAIM' && item.type !== 'E-CROSS') continue
      const first = item.location.sentenceIndex
      if (first === undefined) continue
      const last = item.location.sentenceRange?.[1] ?? first
      const citations = [...embeddedLaws].flatMap(([index, anchors]) => index >= first && index <= last ? anchors : [])
      if (citations.length) item.embeddedLaws = citations
    }
  }
  const identity = docKey ? profile.profiles[docKey].identityElements : []
  declarations.sort((left, right) => Number(!identity.includes(left.type)) - Number(!identity.includes(right.type))
    || left.location.paragraphIndex - right.location.paragraphIndex || left.location.start - right.location.start)
  const transactions = new Map<string, Declaration>()
  const ambiguousTransactions = new Set<string>()
  const resolved = declarations.filter(item => {
    if (superseded.has(item.id)) return false
    if (!docKey || docKey === 'zj' || item.type !== 'E-FACT' || item.embeddedLaws?.length) return true
    const statement = transactionStatementKey(item.quote)
    if (!statement) return true
    const { key, identified, explicitlyRepeated } = statement
    const first = transactions.get(key)
    if (!first) transactions.set(key, item)
    if (first && !identified && (!explicitlyRepeated || first.location.paragraphId === item.location.paragraphId)) ambiguousTransactions.add(key)
    if (!identified && (!explicitlyRepeated || ambiguousTransactions.has(key))) return true
    if (!first || first.location.paragraphId === item.location.paragraphId) return true
    first.relatedLocations = [...(first.relatedLocations ?? []), item.location]
    first.factKinds = [...new Set([...(first.factKinds ?? []), ...(item.factKinds ?? [])])]
    first.aiOrigin ??= item.aiOrigin
    return false
  })
  return { docKey, classificationRequired: !docKey, unresolvedUnits, declarations: resolved,
    offCandidates: offCandidates.filter(item => !superseded.has(item.id)) }
}
