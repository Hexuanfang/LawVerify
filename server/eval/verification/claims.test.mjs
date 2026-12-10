import assert from 'node:assert/strict'
import test from 'node:test'
import { extractDeclarations } from '../../src/intelligence/verification/extract.ts'
import { preserveScopedReferences, verificationAuthorityKey } from '../../src/intelligence/verification/review-state.ts'
import { verifyEvidenceDeclarations } from '../../src/intelligence/verification/evidence.ts'

const extract = (docKey, ...texts) => extractDeclarations({ id: 'test', docKey,
  paragraphs: texts.map((text, index) => ({ id: `p${index}`, text })) })

test('约定金额和利率只立事实，独立诉请分别定位', () => {
  const loan = extract('qs', '被告以经营周转为由向原告借款500,000元，并出具借条一张，约定借期一年，年利率12%。')
  assert.deepEqual(loan.declarations.map(item => item.type), ['E-FACT'])
  const claims = extract('qs', '请求判令被告返还借款本金500,000元并支付利息30,000元。')
  assert.deepEqual(claims.declarations.map(item => [item.type, item.quote]), [
    ['E-CLAIM', '请求判令被告返还借款本金500,000元'], ['E-CLAIM', '支付利息30,000元。'],
  ])
})

test('模型引文只差承接词和句末标点时保留一条诉请', () => {
  const text = '原告请求判令被告返还借款本金80000元，并承担本案诉讼费用。'
  const result = extractDeclarations({ id: 'test', docKey: 'qs', paragraphs: [{ id: 'p0', text }] }, [
    { paragraphId: 'p0', type: 'E-CLAIM', quote: '并承担本案诉讼费用' },
  ])
  assert.deepEqual(result.declarations.filter(item => item.type === 'E-CLAIM').map(item => item.quote), [
    '原告请求判令被告返还借款本金80000元', '承担本案诉讼费用。',
  ])
})

test('句首日期是同一转账的原文要素，独立后续行为仍单独立卡', () => {
  const transfer = '2024年3月2日，被告向原告转账5000元，流水号为A001。'
  const notice = '另于3月3日发送催款通知。'
  const claims = extract('qs', transfer.replace('。', '，') + notice).declarations.filter(item => item.type === 'E-FACT')
  assert.deepEqual(claims.map(item => item.quote), [transfer.slice(0, -1), notice])
  assert.ok(claims[0].factKinds.includes('time'))
  const { declarations } = extractDeclarations({ id: 'model', docKey: 'qs', paragraphs: [{ id: 'p', text: transfer }] }, [
    { paragraphId: 'p', type: 'E-FACT', quote: '2024年3月2日' },
    { paragraphId: 'p', type: 'E-FACT', quote: '被告向原告转账5000元，流水号为A001。' },
  ])
  assert.deepEqual(declarations.filter(item => item.type === 'E-FACT').map(item => item.quote), [transfer])
})

test('跨段同一交易只立一张卡，保持两处原文并保留新事实及不同流水号', () => {
  const first = '2024年3月2日，被告向原告转账5000元，流水号为A001。'
  const repeated = '前述同一笔付款中，' + first
  const { declarations, unresolvedUnits } = extract('qs', first, repeated)
  const facts = declarations.filter(item => item.type === 'E-FACT')
  assert.equal(facts.length, 1)
  assert.equal(facts[0].quote, first)
  assert.deepEqual(facts[0].relatedLocations, [{ paragraphId: 'p1', paragraphIndex: 1, start: 0, end: repeated.length, sentenceIndex: 0 }])
  assert.deepEqual(unresolvedUnits, [])
  for (const second of [first.replace('A001', 'A002'), first.replace('5000', '5200'),
    first.replace('。', '，款项系利息。'), first.replace('被告', '第三人')]) {
    assert.equal(extract('qs', first, second).declarations.filter(item => item.type === 'E-FACT').length, 2, second)
  }
  const noStableReference = first.replace('，流水号为A001', '')
  assert.equal(extract('qs', noStableReference, noStableReference).declarations.filter(item => item.type === 'E-FACT').length, 2)
})

test('跨段归并后仍核对后段挂接的原件', () => {
  const text = '2024年3月2日，被告向原告转账5000元，流水号为A001。'
  const certificate = { id: 'test', caseId: 'case', docKey: 'qs', paragraphs: [
    { id: 'p0', text, verified: false },
    { id: 'p1', text, links: [{ propositionId: `test:p1:0:${text.length}:E-FACT`, propositionQuote: text,
      evidenceId: 'material', locator: '第 2 页', quote: text, relation: 'support', sentenceIndex: 0 }] },
  ] }
  const { declarations } = extractDeclarations(certificate)
  const verified = verifyEvidenceDeclarations(certificate, declarations,
    { evidences: [{ id: 'material', caseId: 'case', name: '转账回单', ocrText: text, anchorHint: '第 2 页' }],
      evidenceFragments: [], evidenceInsights: [] }).filter(item => item.type === 'E-FACT')
  assert.equal(verified.length, 1)
  assert.equal(verified[0].sources[0]?.id, 'material')
  assert.equal(verified[0].sources[0]?.locator, '第 2 页')
})

test('有明确指代且事实一致的跨段复述保留两个定位', () => {
  const first = '原告于2024年3月15日向被告交付借款50万元。'
  const restated = '前述同一笔借款交付，2024年3月15日，原告向被告交付借款50万元。'
  const facts = (...paragraphs) => extract('qs', ...paragraphs).declarations.filter(item => item.type === 'E-FACT')
  const [claim, ...extra] = facts(first, restated)
  assert.deepEqual(extra, [])
  assert.equal(claim.quote, first)
  assert.deepEqual(claim.relatedLocations, [{ paragraphId: 'p1', paragraphIndex: 1, start: 0, end: restated.length, sentenceIndex: 0 }])
  assert.equal(facts(first, restated.replace('前述同一笔借款交付，', '')).length, 2)
  assert.equal(facts(first, restated.replace('50万元', '52万元')).length, 2)
  assert.equal(facts(first, first, restated).length, 3)
})

test('代理词归并同一笔转账的备注，保留新的转账和后续通知', () => {
  const first = '原告于2024年3月15日向被告转账50万元。'
  const detail = '转账备注载明借款本金。'
  const second = '该款于次日转账至第三人账户。'
  const notice = '随后被告向原告发送通知。'
  const text = first + detail + second + notice
  const facts = extract('dlc', text).declarations.filter(item => item.type === 'E-FACT')
  assert.deepEqual(facts.map(item => item.quote), [first + detail, second, notice])
  assert.deepEqual(facts[0].location.sentenceRange, [0, 1])
  assert.equal(text.slice(facts[0].location.start, facts[0].location.end), first + detail)
})

test('答辩回应是一张跨句卡并保留两个定位', () => {
  const text = '原告所述“2023年4月1日支付利息30,000元”与事实不符。答辩人于2023年4月11日支付利息35,000元，此后未再付款。'
  const { declarations } = extract('db', text)
  assert.deepEqual(declarations.map(item => item.type), ['E-CROSS'])
  const item = declarations[0]
  assert.deepEqual(item.location.sentenceRange, [0, 1])
  assert.equal(item.crossGroup.stance, 'deny')
  assert.match(item.crossGroup.counterpart.quote, /30,000元/u)
  assert.match(item.crossGroup.ourSide.quote, /35,000元/u)
  assert.equal(item.quote, text)
})

test('未知类型限于明确主张，法条只查存在与效力', () => {
  const result = extract(undefined, '争议焦点是管辖权。原审认定货款已付错误。对方主张证据不予采信。依据《民法典》第六百七十五条。')
  assert.equal(result.classificationRequired, true)
  assert.deepEqual(result.declarations.map(item => [item.type, Object.keys(item.checks)]), [['E-LAW', ['B1', 'B2']]])
})

test('无法抽取的实质段保留待办，纯结构区块跳过', () => {
  const result = extract('qs', '民事起诉状', '对此还有待查清的情况。', '此致人民法院。')
  assert.deepEqual(result.declarations, [])
  assert.deepEqual(result.unresolvedUnits.map(item => [item.location.paragraphId, item.verdict]), [['p1', 'pending']])
})

test('跳过明确落款及紧随的日期，保留正文日期和签署争议', () => {
  const separated = extract('qs', '民事起诉状', '2024年3月16日', '对此还有待查清的情况。', '具状人：王某', '二〇二四年四月十日')
  assert.deepEqual(separated.unresolvedUnits.map(item => item.location.paragraphId), ['p1', 'p2'])
  assert.deepEqual(extract('qs', '具状人：王某\n2024年4月10日').unresolvedUnits, [])
  assert.deepEqual(extract('qs', '具状人：王某', '日期：2024 年 4 月 10 日').unresolvedUnits, [])
  const disputed = extract('qs', '具状人：王某，原告否认实际签署。')
  assert.ok(disputed.declarations.length || disputed.unresolvedUnits.length)
  assert.ok(extract('qs', '原告：王某，争议是冒用身份。').declarations.some(item => item.type === 'E-PROC'))
})

test('导入定型覆盖十类、别名与标题正文冲突', async () => {
  const { classifyDocument, profile } = await import('../../src/intelligence/verification/profile.ts')
  for (const [key, rule] of Object.entries(profile.profiles)) {
    assert.equal(classifyDocument({ title: rule.recognition.title[0], firstNParagraphs: rule.recognition.structure }).docKey, key, rule.name)
  }
  const conflict = classifyDocument({ fileName: '起诉状.docx', title: '起诉状',
    firstNParagraphs: ['对证据1的质证意见：真实性、关联性均不予认可，该证据不予采信。'] })
  assert.equal(conflict.confidence, 'low')
  assert.equal(conflict.docKey, undefined)
  assert.equal(classifyDocument({ title: '反诉状' }).docKey, 'db')
  assert.equal(classifyDocument({ title: '执行申请书' }).docKey, 'proc')
})

test('句内法条按真实原文定位，法源变动使已有核验结果过期', () => {
  const text = '依据《测试法》第一条、第二条，请求返还借款。'
  const { declarations } = extract('qs', text)
  assert.deepEqual(declarations.map(item => item.type), ['E-CLAIM'])
  const anchors = declarations[0].embeddedLaws
  assert.deepEqual(anchors.map(item => item.quote), ['《测试法》第一条', '第二条'])
  for (const { quote, location } of anchors) assert.equal(text.slice(location.start, location.end), quote)
  const key = verificationAuthorityKey({ knowledgeStatutes: [{ id: 'law', version: '1' }], knowledgeCases: [] }, declarations)
  assert.notEqual(key, verificationAuthorityKey({ knowledgeStatutes: [{ id: 'law', version: '2' }], knowledgeCases: [] }, declarations))
})

test('对方转述的承认不属于我方立场，回应中的复算结果仍独立立卡', () => {
  const [reply] = extract('db', '原告称被告承认拖欠货款，但实际原告尚未交付货物。').declarations
  assert.equal(reply.crossGroup.counterpart.quote, '原告称被告承认拖欠货款')
  assert.equal(reply.crossGroup.ourSide.quote, '但实际原告尚未交付货物。')
  assert.notEqual(reply.crossGroup.stance, 'admit')
  const mixed = extract('db', '原告称被告欠款30万元。答辩人已支付20万元，但按合同约定计算利息共计3万元。')
  assert.deepEqual(mixed.declarations.map(item => item.type), ['E-CROSS', 'E-CALC'])
})

test('夹在请求中的法条不截断诉请，编号请求分别保留', () => {
  const text = '请求依据《民法典》第六百七十五条返还本金5万元。'
  const cited = extract('qs', text).declarations
  assert.deepEqual(cited.map(item => [item.type, item.quote]), [['E-CLAIM', text]])
  assert.equal(cited[0].embeddedLaws[0].quote, '《民法典》第六百七十五条')
  assert.deepEqual(extract('qs', '1. 返还本金50万元。2. 支付利息10万元。').declarations.map(item => item.type), ['E-CLAIM', 'E-CLAIM'])
})

test('旧句级材料只支持该句中唯一匹配的主张', () => {
  const text = '原告交付货物，被告已发送催款通知。'
  const excerpt = '原告交付货物'
  const certificate = { id: 'claims', caseId: 'case', docKey: 'qs', paragraphs: [{ id: 'p', text, verified: true,
    links: [{ evidenceId: 'e', sentenceIndex: 0, locator: '第1页', quote: excerpt, relation: 'support' }] }] }
  const { declarations } = extractDeclarations(certificate)
  assert.equal(declarations.length, 2)
  const result = verifyEvidenceDeclarations(certificate, declarations, { evidences: [{ id: 'e', caseId: 'case',
    name: '交货单', fileName: '交货单.txt', ocrText: excerpt, anchorHint: '第1页' }], evidenceFragments: [], evidenceInsights: [] })
  assert.equal(result.find(item => item.quote === excerpt).verdict, 'pass')
  assert.equal(result.find(item => item.quote.includes('催款')).verdict, 'miss')
})

test('同段前插文字保留跨句回应的人工出处并迁移定位', () => {
  const text = '原告称“被告未付款”与事实不符。答辩人已支付5万元。'
  const link = { id: 'manual', evidenceId: 'e', sentenceIndex: 0, locator: '第1页', quote: '已经支付5万元' }
  const before = { id: 'test', docKey: 'db', paragraphs: [{ id: 'p', text, links: [link] }] }
  const { declarations } = extractDeclarations(before)
  assert.equal(declarations[0].type, 'E-CROSS')
  before.verification = { declarations, manualReferences: { manual: declarations[0].id } }
  const next = { ...before, paragraphs: [{ id: 'p', text: '双方近期交换了材料。' + text, links: [] }] }
  const preserved = preserveScopedReferences(before, next)
  assert.equal(preserved.paragraphs[0].links[0]?.id, 'manual')
  assert.equal(preserved.paragraphs[0].links[0]?.sentenceIndex, 1)
  assert.equal(preserved.verification.manualReferences.manual,
    extractDeclarations(next).declarations.find(item => item.type === 'E-CROSS').id)
})

test('管道清单可按表头定位正文，Markdown 分隔线不立卡', () => {
  const text = '| 序号 | 证据名称 | 证明目的 |\n| --- | --- | --- |\n| 1 | 押金收据 | 承租人已支付押金9000元。 |\n| 2 | 转账回单 | 拟证明事实：承租人已支付押金9000元。 |'
  const { declarations } = extract('zj', text)
  assert.deepEqual(declarations.map(item => [item.type, item.quote, item.location.row]), [
    ['E-EVID', '押金收据', 3], ['E-PURP', '承租人已支付押金9000元。', 3],
    ['E-EVID', '转账回单', 4], ['E-PURP', '承租人已支付押金9000元。', 4],
  ])
  for (const { quote, location } of declarations) assert.equal(text.slice(location.start, location.end), quote)
})

test('答辩组继承停顿之后的简称条号，并保留真实字符范围', () => {
  const text = '原告称答辩人未还款，与事实不符。答辩人已偿还货款，依据《民法典》第六百六十七条，及第五百七十七条。'
  const reply = extract('db', text).declarations.find(item => item.type === 'E-CROSS')
  assert.deepEqual(reply.embeddedLaws.map(item => item.quote), ['《民法典》第六百六十七条', '第五百七十七条'])
  for (const { quote, location } of reply.embeddedLaws) assert.equal(text.slice(location.start, location.end), quote)
})
