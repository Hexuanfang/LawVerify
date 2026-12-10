import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { scoreAnchoredScenarios } from './anchored-scenarios.mjs'
import { runBenchmark } from './bench.mjs'

test('有出处场景独立计入定位、判定、关键检查和来源，互为反例的付款场景均通过', async () => {
  const { anchored, seed } = await runBenchmark('anchored')
  assert.equal(seed, undefined)
  assert.equal(anchored.scenarios, 14)
  assert.equal(anchored.passed, anchored.scenarios, JSON.stringify(anchored.rows.filter(item => !item.passed)))
  assert.deepEqual(anchored.exactLocation, { numerator: 20, denominator: 20, value: 1 })
  assert.deepEqual(anchored.exactLocationAndVerdict, anchored.exactLocation)
  assert.deepEqual(anchored.sourceAndChecks, anchored.exactLocation)
  assert.equal(anchored.falseClearances, 0)
  assert.equal(anchored.missedBlockingAnchors, 0)
  assert.equal(anchored.unexpected, 0)
})

test('替换后续付款记录但保留原标注时，评测必须发现判定及来源的变化', async () => {
  const fixture = JSON.parse(await readFile(new URL('./fixtures/anchored-scenarios.json', import.meta.url), 'utf8'))
  const sample = fixture.scenarios.find(item => item.id === 'REPLY-PAYMENT-LATER-CONFLICT')
  const changed = structuredClone(sample)
  changed.evidence[1].segments[0].text = '答辩人于2024年5月2日向原告支付货款1万元。'
  const report = await scoreAnchoredScenarios({ scope: fixture.scope, scenarios: [changed] }, {})
  const [result] = report.rows[0].labels
  assert.equal(report.passed, 0)
  assert.equal(result.exactLocation, true)
  assert.equal(result.verdictMatches, false)
  assert.equal(result.sourcesMatch, false)
  assert.equal(result.actual.verdict, 'pending')
})

test('证据包指标分开统计写回、展示和律师主出处，未复标留空', async () => {
  const fixture = JSON.parse(await readFile(new URL('./fixtures/anchored-scenarios.json', import.meta.url), 'utf8'))
  const original = fixture.scenarios.find(item => item.id === 'JUDGMENT-PAID-QUOTED')
  const evaluate = scenario => scoreAnchoredScenarios({ scope: fixture.scope, scenarios: [scenario] }, {})
  const report = await evaluate(original)
  assert.deepEqual(report.evidencePack.attachedMaterialsPerClaim, { numerator: 1, denominator: 1, value: 1 })
  assert.deepEqual(report.evidencePack.displayedMaterialsPerClaim, { numerator: 1, denominator: 1, value: 1 })
  assert.deepEqual(report.evidencePack.redundantDisplayedLocationRate, { numerator: 0, denominator: 1, value: 0 })
  assert.deepEqual(report.evidencePack.lawyerPrimarySourceHitRate, { numerator: 0, denominator: 0, value: null })
  const withLabel = structuredClone(original)
  withLabel.expected[0].lawyerPrimarySource = { id: original.evidence[0].id, locator: original.evidence[0].segments[0].locator }
  assert.deepEqual((await evaluate(withLabel)).evidencePack.lawyerPrimarySourceHitRate, { numerator: 1, denominator: 1, value: 1 })
  withLabel.expected[0].lawyerPrimarySource.locator = '错位'
  assert.deepEqual((await evaluate(withLabel)).evidencePack.lawyerPrimarySourceHitRate, { numerator: 0, denominator: 1, value: 0 })
  withLabel.paragraphs[0] = `原审判项中，${withLabel.paragraphs[0]}`
  assert.deepEqual((await evaluate(withLabel)).evidencePack.lawyerPrimarySourceHitRate, { numerator: 0, denominator: 1, value: 0 })
})

test('同一材料换到错误页行不会被评测当作正确出处', async () => {
  const fixture = JSON.parse(await readFile(new URL('./fixtures/anchored-scenarios.json', import.meta.url), 'utf8'))
  const original = fixture.scenarios.find(item => item.id === 'JUDGMENT-PAID-QUOTED')
  const changed = structuredClone(original)
  changed.evidence[0].segments[0].locator = '第7页·本院认为'
  changed.links[0].locator = '第7页·本院认为'
  const [result] = (await scoreAnchoredScenarios({ scope: fixture.scope, scenarios: [changed] }, {})).rows[0].labels
  assert.equal(result.verdictMatches, false)
  assert.equal(result.actual.verdict, 'miss')
  assert.deepEqual(result.actual.sources, [])
  assert.equal(result.sourcesMatch, false)
})

test('只在同款项、同期间的成功支付能构成后续付款反证', async () => {
  const fixture = JSON.parse(await readFile(new URL('./fixtures/anchored-scenarios.json', import.meta.url), 'utf8'))
  const sample = fixture.scenarios.find(item => item.id === 'REPLY-PAYMENT-SUPPORTED')
  const alternatives = [
    '答辩人于2024年4月11日向原告支付货款3万元。',
    '答辩人于2024年4月18日向原告支付违约金1万元。',
    '答辩人于2024年4月18日向原告支付货款1万元未成功。',
  ]
  for (const line of alternatives) {
    const changed = structuredClone(sample)
    changed.links.push({ paragraph: 0, sentence: 1, evidence: 'other', locator: '第2页', relation: 'contradict' })
    changed.evidence.push({ id: 'other', name: '补充材料', segments: [{ locator: '第2页', text: line }] })
    const [result] = (await scoreAnchoredScenarios({ scope: fixture.scope, scenarios: [changed] }, {})).rows[0].labels
    assert.equal(result.actual?.verdict, 'pass', line)
  }
})

test('同句和跨句的期间缺口均不能人工直接通过', async () => {
  const fixture = JSON.parse(await readFile(new URL('./fixtures/anchored-scenarios.json', import.meta.url), 'utf8'))
  const sample = fixture.scenarios.find(item => item.id === 'REPLY-PAYMENT-INCOMPLETE-PERIOD')
  const changed = structuredClone(sample)
  changed.paragraphs[0] = changed.paragraphs[0].replace('此后截至', '此后，截至')
  changed.expected[0].quote = changed.paragraphs[0]
  const [result] = (await scoreAnchoredScenarios({ scope: fixture.scope, scenarios: [changed] }, {})).rows[0].labels
  assert.equal(result.actual?.verdict, 'pending')
  assert.equal(result.actual?.reviewAllowed, false)
  changed.paragraphs[0] = changed.paragraphs[0].replace('3万元。此后，', '3万元，此后，')
  changed.expected[0].quote = changed.paragraphs[0]
  const [inline] = (await scoreAnchoredScenarios({ scope: fixture.scope, scenarios: [changed] }, {})).rows[0].labels
  assert.equal(inline.actual?.verdict, 'pending')
  assert.equal(inline.actual?.reviewAllowed, false)
})
