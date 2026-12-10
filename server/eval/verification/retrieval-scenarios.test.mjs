import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { runBenchmark } from './bench.mjs'
import { scoreRetrievalScenarios } from './retrieval-scenarios.mjs'
import { scoreAnchoredScenarios } from './anchored-scenarios.mjs'

test('未预挂靠的付款场景核对原文、排名候选、判定与确认权限', async () => {
  const { retrieval, anchored } = await runBenchmark('retrieval')
  assert.equal(anchored, undefined)
  assert.equal(retrieval.scenarios, 11)
  assert.equal(retrieval.passed, 11, JSON.stringify(retrieval.rows.filter(row => !row.passed)))
  assert.equal(retrieval.falseClearances, 0)
  assert.deepEqual(retrieval.exactLocationAndVerdict, { numerator: 11, denominator: 11, value: 1 })
})

test('替换金标只能改变得分，不能改变证据检索和实际判定', async () => {
  const data = JSON.parse(await readFile(new URL('./fixtures/retrieval-scenarios.json', import.meta.url), 'utf8'))
  const scenario = data.scenarios.find(item => item.id === 'SALE-AMOUNT-CONFLICT')
  const result = await scoreRetrievalScenarios({ scenarios: [scenario] })
  const changed = structuredClone(scenario)
  changed.expected[0].verdict = 'pass'
  changed.expected[0].sources = ['old']
  const mutated = await scoreRetrievalScenarios({ scenarios: [changed] })
  assert.equal(result.passed, 1)
  assert.equal(mutated.passed, 0)
  assert.deepEqual(result.rows[0].labels[0].actual, mutated.rows[0].labels[0].actual)
})

test('逐字段银行回单能确认币种、金额和双方，待结算或收款方冲突按实际处理', async () => {
  const quote = '被告于2025年5月12日向原告支付货款12000元（交易编号：JS202505120001）。'
  for (const [payee, status, verdict, reviewAllowed] of [
    ['原告', '交易成功', 'pending', true],
    ['原告', '成功（待结算）', 'pending', false],
    ['第三人', '交易成功', 'fail', false],
  ]) {
    const text = `银行电子回单\n打印日期：2025-05-13\n交易编号：JS202505120001\n交易日期：2025-05-12\n付款方：被告\n收款方：${payee}\n交易金额：CNY 12,000.00\n交易摘要：货款\n交易状态：${status}`
    const sample = { id: 'structured-receipt', docKey: 'qs', paragraphs: [quote],
      evidence: [{ id: 'bank', name: '银行电子回单', segments: [{ locator: '第 1 页', text }] }],
      expected: [{ paragraph: 0, type: 'E-FACT', quote, verdict, sources: ['bank'], checks: {}, reviewAllowed }] }
    const result = await scoreRetrievalScenarios({ scenarios: [sample] })
    assert.equal(result.passed, 1, JSON.stringify(result.rows[0].labels[0]))
  }
})

test('只摘成功句也要核对同一原文定位内的冲正状态', async () => {
  const quote = '被告于2025年2月12日向原告支付货款12000元（银行流水号：LS20250212001）。'
  const clipped = quote + '交易状态：成功。'
  const text = clipped + '\n冲正状态：已冲正。'
  const sample = { id: 'clipped-receipt', docKey: 'qs', reviewed: true, paragraphs: [quote],
    evidence: [{ id: 'bank', name: '银行电子回单', segments: [{ locator: '第 1 页', text }] }],
    expected: [{ paragraph: 0, type: 'E-FACT', quote, verdict: 'pending', sources: ['bank'], checks: { A2: 'miss' }, reviewAllowed: false }] }
  const result = await scoreAnchoredScenarios({ scenarios: [sample] }, {}, (certificate, [claim]) => {
    certificate.paragraphs[0].links.push({ propositionId: claim.id, evidenceId: 'bank',
      locator: '第 1 页', quote: clipped, relation: 'support' })
  })
  assert.equal(result.passed, 1, JSON.stringify(result.rows[0].labels[0]))
})

test('正文省略编号或明确否认付款时，回单状态不会反向确认', async () => {
  const prefix = '被告于2025年2月12日'
  const action = '向原告支付货款12000元'
  const reference = '（银行流水号：LS20250212001）。'
  for (const [quote, status, verdict] of [
    [prefix + action + '。', '失败', 'pending'],
    [prefix + '未' + action + reference, '成功', 'fail'],
    [prefix + '未' + action + reference, '失败', 'pass'],
  ]) {
    const text = prefix + action + reference + `交易状态：${status}。`
    const sample = { id: 'payment-assertion', docKey: 'qs', reviewed: true, paragraphs: [quote],
      evidence: [{ id: 'bank', name: '银行电子回单', segments: [{ locator: '第 1 页', text }] }],
      expected: [{ paragraph: 0, type: 'E-FACT', quote, verdict, sources: ['bank'], checks: {}, reviewAllowed: verdict === 'pass' }] }
    const result = await scoreRetrievalScenarios({ scenarios: [sample] })
    assert.equal(result.passed, 1, JSON.stringify(result.rows[0].labels[0]))
  }
})
