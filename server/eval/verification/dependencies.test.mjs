import assert from 'node:assert/strict'
import test from 'node:test'
import { applyDeclarationDependencies, dependentDeclarationIds } from '../../src/intelligence/verification/dependencies.ts'

const item = (id, type, verdict, sentenceIndex = 0, checks = {}) => ({ id, type, verdict, checks, reason: '原结论', location: { paragraphId: 'p', sentenceIndex }, sources: [] })

test('同句事实不通过重开适配、类案降近似；B2 失效不能被级联掩盖', () => {
  const input = [item('fact', 'E-FACT', 'miss'), item('law', 'E-LAW', 'fail', 0, { B2: { outcome: 'fail', reason: '版本失效' } }),
    item('citation', 'E-CASE', 'pass'), item('unrelated', 'E-CASE', 'pass', 1)]
  const [fact, law, citation, unrelated] = applyDeclarationDependencies(input)
  assert.strictEqual(fact, input[0])
  assert.equal(law.verdict, 'fail')
  assert.equal(law.checks.B4.outcome, 'pending')
  assert.deepEqual(citation.dependencies, [{ id: 'fact', check: 'C4' }, { id: 'law', check: 'C6' }])
  assert.equal(citation.verdict, 'warn')
  assert.equal(citation.checks.C6.outcome, 'warn')
  assert.equal(unrelated.verdict, 'pass')
  assert.equal(input[2].verdict, 'pass')
})

test('依赖按合并主张的每处原文匹配，去重且不波及邻句', () => {
  const fact = { ...item('fact', 'E-FACT', 'miss'), relatedLocations: [
    { paragraphId: 'p', sentenceIndex: 0, start: 12, end: 22 },
    { paragraphId: 'p', sentenceIndex: 2, start: 45, end: 55 },
  ] }
  const [_, law, citation, unrelated] = applyDeclarationDependencies([
    fact, item('law', 'E-LAW', 'pass'), item('citation', 'E-CASE', 'pass', 2), item('unrelated', 'E-CASE', 'pass', 1),
  ])
  assert.deepEqual(law.dependencies, [{ id: fact.id, check: 'B4' }])
  assert.equal(law.verdict, 'pending')
  assert.deepEqual(citation.dependencies, [{ id: fact.id, check: 'C4' }])
  assert.equal(citation.verdict, 'warn')
  assert.equal(unrelated.verdict, 'pass')
  assert.deepEqual([...dependentDeclarationIds([fact, law, citation, unrelated], [fact.id])], ['fact', 'law', 'citation'])
})
