import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { TextAddress } from 'superdoc'
import { createReviewHighlights, reviewTextTargets } from './reviewHighlights.ts'

test('核验高亮定位到原句所在的块及偏移，正文改动后失效', () => {
  const blocks = [
    { blockId: 'first-row', text: '已还款', offset: 2 },
    { blockId: 'second-cell', text: '已还款', separator: '\t' },
    { blockId: 'next-row', text: '已确认', separator: '\n', offset: 1 },
  ]
  const original = '已还款\t已还款\n已确认'
  assert.deepEqual(reviewTextTargets(original, '还款\n已确', 5, 10, blocks), [
    { kind: 'text', blockId: 'second-cell', range: { start: 1, end: 3 } },
    { kind: 'text', blockId: 'next-row', range: { start: 1, end: 3 } },
  ])
  assert.deepEqual(reviewTextTargets(original, '已还款', 0, 3, blocks), [
    { kind: 'text', blockId: 'first-row', range: { start: 2, end: 5 } },
  ])
  assert.deepEqual(reviewTextTargets(original, '已还款', 0, 3,
    [blocks[0], blocks[1], { ...blocks[2], text: '未确认' }]), [])
  assert.deepEqual(reviewTextTargets(original, '已确认', 0, 3, blocks), [])
})

test('同一核验卡可高亮跨段复述并跳到第二处，改字后取消旧高亮', async () => {
  const painted: { target: TextAddress }[][] = []
  const jumped: TextAddress[] = []
  const mock = { ui: {
    decorations: { subscribe: () => () => {}, highlight: () => ({
      id: 'review-1', replace: (targets: { target: TextAddress }[]) => painted.push(targets), clear: () => {}, dispose: () => {},
    }) },
    viewport: { scrollIntoView: async ({ target }: { target: TextAddress }) => { jumped.push(target) } },
  } }
  const first = '已经转账。'
  const second = '前述已经转账。'
  const review: Parameters<ReturnType<typeof createReviewHighlights>['refresh']>[0] = {
    filter: 'all', selected: 'claim', elements: [{ id: 'claim', certificateId: 'doc', paragraphId: 'p1', type: 'E-FACT',
    start: 0, end: first.length, quote: first, original: { id: 'p1', text: first, verified: false },
    src: 'l1', verdict: 'pending', sources: [], conf: null, reason: '待核验', note: '', verified: false,
    relatedAnchors: [{ original: second, quote: second, location: { paragraphId: 'p2', paragraphIndex: 1, start: 0, end: second.length } }],
  }] }
  const blocks = new Map([['p1', [{ blockId: 'first', text: first }]], ['p2', [{ blockId: 'second', text: second }]]])
  const highlights = createReviewHighlights(mock as unknown as Parameters<typeof createReviewHighlights>[0], () => {})
  highlights.refresh(review, blocks)
  assert.deepEqual(painted.at(-1)?.map(({ target }: { target: { blockId: string } }) => target.blockId), ['first', 'second'])
  await highlights.locate('claim', 0)
  assert.deepEqual(jumped, [{ kind: 'text', blockId: 'second', range: { start: 0, end: second.length } }])
  blocks.set('p2', [{ blockId: 'second', text: '尚未转账。' }])
  highlights.refresh(review, blocks)
  await highlights.locate('claim', 0)
  assert.deepEqual(painted.at(-1)?.map(({ target }: { target: { blockId: string } }) => target.blockId), ['first'])
  assert.equal(jumped.length, 1)
  highlights.dispose()
})
