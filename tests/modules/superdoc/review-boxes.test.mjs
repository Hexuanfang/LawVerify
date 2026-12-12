import assert from 'node:assert/strict';
import test from 'node:test';
import { applyContextEdit } from '../../../app/src/features/document-editor/context-edits.mjs';
import { automaticRanges, boxTarget, clipReviewSelection, nearestBodyCaret, numberReviewItems, orderReviewItems, rebaseReviewBoxes,
  removeReviewBlock, reviewExcerptTargets, verifiedReviewItems } from '../../../app/src/features/document-editor/review-boxes.mjs';

test('清空编辑原文走精确删除，非空正文仍按原样替换', async () => {
  const target = { kind:'selection', start:{kind:'text',blockId:'body',offset:1}, end:{kind:'text',blockId:'body',offset:4} };
  const doc = { delete:body => ({action:'删除',...body}), replace:body => ({action:'编辑',...body}) };
  assert.deepEqual(await applyContextEdit(doc,'编辑',target,''),{action:'删除',target,behavior:'exact'});
  assert.deepEqual(await applyContextEdit(doc,'编辑',target,' 新正文 '),{action:'编辑',target,text:' 新正文 '});
});

test('核验差异只高亮块内唯一的原文范围，兼容跨段和全角标点', () => {
  const first = '🙂持仓期（2024年';
  const second = '至2026年， 共466天）。';
  const textRanges = [{text:first},{text:second}];
  const anchors = [
    { kind:'text', blockId:'a', range:{start:5,end:5 + first.length} },
    { kind:'text', blockId:'b', range:{start:0,end:second.length} },
  ];
  assert.deepEqual(reviewExcerptTargets(textRanges,anchors,'2024年至2026年,共466天'),[
    { ...anchors[0], range:{start:5 + first.indexOf('2024'),end:5 + first.length} },
    { ...anchors[1], range:{start:0,end:second.indexOf('）')} },
  ]);
  assert.deepEqual(reviewExcerptTargets(textRanges,anchors,'共465天'),[]);
  assert.deepEqual(reviewExcerptTargets([{text:'共466天，共466天'}],[anchors[0]],'共466天'),[]);
  assert.deepEqual(reviewExcerptTargets(textRanges,[anchors[0]],'共466天'),[]);
});

test('空白处的插入回退只使用本页可编辑正文，返回折叠光标', () => {
  const run = (id, top) => ({
    dataset:{ pmStart:'3', pmEnd:'7' }, textContent:'正文摘录',
    closest:() => ({ dataset:{ paraId:id } }),
    getBoundingClientRect:() => ({ top, bottom:top+18, left:100, right:160, width:60, height:18 }),
  });
  const page = { querySelectorAll:() => [run('title',60),run('body',130)] };
  const ids = new Set(['body','another-page']);
  const start = { kind:'text', blockId:'body', offset:2 };
  const end = { kind:'text', blockId:'body', offset:6 };
  assert.deepEqual(nearestBodyCaret(page,80,95,ids),{ kind:'selection', start, end:start });
  assert.deepEqual(nearestBodyCaret(page,220,450,ids),{ kind:'selection', start:end, end });
  assert.equal(nearestBodyCaret(page,100,130,new Set(['another-page'])),null);
});

test('删除后号码保留空缺，右栏按位置而非序号排列', () => {
  const document = { items:[{ id:'lower', block:1 }, { id:'deleted', block:0 }] };
  const first = numberReviewItems(document, [...document.items, { id:'top' }]);
  const undone = numberReviewItems(first, document.items);
  assert.deepEqual(undone.items.map(item => item.reviewNumber), [2,1]);
  assert.equal(undone.nextReviewNumber,4);
  const second = numberReviewItems(first, [...first.items.filter(item => item.id !== 'deleted'), { id:'middle' }]);
  const ordered = orderReviewItems(second.items, {
    top:{ page:1, top:5, left:10 }, middle:{ page:1, top:20, left:10 }, lower:{ page:2, top:5, left:10 },
  });
  assert.deepEqual(ordered.map(item => [item.id,item.reviewNumber]), [['top',3],['middle',4],['lower',2]]);
});

test('旧框选仍可定位到段落和单元格，已变更的摘录不误定位', async () => {
  const rows = [{ nodeId:'paragraph', text:'甲方签收' }];
  const api = { async getNodeById() { return { node:{ text:'乙方回执' } }; } };
  assert.deepEqual(await boxTarget(api, rows, { block:0, start:0, end:2, text:'甲方' }),
    { kind:'text', blockId:'paragraph', range:{ start:0, end:2 } });
  assert.deepEqual(await boxTarget(api, rows, { block:null, nodeId:'cell', start:2, end:4, text:'回执' }),
    { kind:'text', blockId:'cell', range:{ start:2, end:4 } });
  assert.equal(await boxTarget(api, rows, { block:0, start:0, end:2, text:'乙方' }), null);
});

test('旧框选随改文更新当前范围，文字删除后仍保留首次摘录', () => {
  const item = { id:'box', text:'甲方', box:{
    original:{ revision:0, quote:'甲方' }, current:[{ block:0, start:0, end:2, text:'甲方' }],
  } };
  const doc = { items:[item] };
  const edit = (start,end) => ({ start:{block:0,offset:start}, end:{block:0,offset:end} });
  const inserted = rebaseReviewBoxes(doc, doc, ['甲方回执'], ['前述甲方回执'], edit(0,0));
  assert.equal(inserted.items[0].box.current[0].start, 2);
  const replaced = rebaseReviewBoxes(doc, doc, ['甲方回执'], ['乙方回执'], edit(0,2));
  assert.equal(replaced.items[0].text, '乙方');
  assert.equal(replaced.items[0].box.original.quote, '甲方');
  const split = rebaseReviewBoxes(doc, doc, ['甲方回执'], ['甲','方回执']);
  assert.deepEqual(split.items[0].box.current.map(range => range.block), [0,1]);
  const deleted = rebaseReviewBoxes(doc, doc, ['甲方回执'], ['回执'], edit(0,2));
  assert.deepEqual(deleted.items[0].box.current, []);
  assert.equal(deleted.items[0].box.original.quote, '甲方');
});

test('自动块精确锚定跨段摘录和重复原文，自动块和手动块使用同一裁剪规则', () => {
  const rows = [{text:'标题'}, {text:'甲乙 丙丁'}, {text:'戊己甲乙'}, {text:'甲乙'}];
  const located = automaticRanges([
    {id:'auto', text:'丙丁\n戊己', chunk:{}}, {id:'repeat', text:'甲乙', chunk:{}},
  ], rows, 1);
  assert.deepEqual(located.get('auto'), [
    {block:1,start:3,end:5,text:'丙丁'}, {block:2,start:0,end:2,text:'戊己'},
  ]);
  assert.equal(located.get('repeat')[0].block, 2);
  const selected = [{block:1,start:0,end:5,text:'甲乙 丙丁'}, {block:2,start:0,end:4,text:'戊己甲乙'}];
  const result = clipReviewSelection(selected, [{id:'auto',ranges:located.get('auto')}]);
  assert.deepEqual(result.conflicts,['auto']);
  assert.deepEqual(result.groups.map(group => group[0].text), ['甲乙 ', '甲乙']);
  assert.deepEqual(clipReviewSelection(selected, [{id:'manual',ranges:selected}]).groups, []);
});

test('分片按顺序定位跨段正文、重复文字和整张表，内容不符时不定位', () => {
  const rows = [
    {text:'标题'}, {text:'甲方签收。'}, {text:'凭证入档。'}, {nodeType:'table'}, {text:'甲方签收。'},
  ];
  const table = [
    { block:null, nodeId:'a', start:0, end:2, text:'金额' },
    { block:null, nodeId:'b', start:0, end:4, text:'100元' },
  ];
  const items = ['甲方签收。\n凭证入档。','| 金额 |\n| --- |\n| 100元 |','甲方签收。',
    '| 金额 |\n| --- |\n| 200元 |'].map((text,index) => ({ id:index, text, chunk:{ id:index+1 } }));
  const ranges = automaticRanges(items, rows, 1, new Map([[3,table]]));
  assert.deepEqual(ranges.get(0).map(range => range.block), [1,2]);
  assert.deepEqual(ranges.get(1), table);
  assert.equal(ranges.get(2)[0].block, 4);
  assert.equal(ranges.has(3), false);
});

test('删除自动块后重开及重跑均保留当前分块，删除批注引用并且序号继续递增', () => {
  const removed = { id:'auto-1', reviewNumber:1, text:'甲方', note:'旧批注', source:{text:'旧引用'} };
  const kept = { id:'auto-2', reviewNumber:2, text:'乙方' };
  const range = { block:1, start:0, end:2, text:'甲方' };
  const before = { items:[removed,kept], nextReviewNumber:3 };
  const deleted = JSON.parse(JSON.stringify(removeReviewBlock(before,removed,[range])));
  assert.deepEqual(deleted.deletedReviewBlocks, [{id:'auto-1',text:'甲方',ranges:[range]}]);
  const manual = {id:'new',text:'甲',box:{current:[]}};
  const current = { ...deleted,...numberReviewItems(deleted,[kept,manual]) };
  const refreshed = verifiedReviewItems(current,[removed,{ ...kept,status:'warn' },{id:'new-auto',text:'甲方乙方'}]);
  assert.deepEqual(refreshed.items.map(item => [item.id,item.reviewNumber]), [['auto-2',2],['new',3]]);
  assert.equal(refreshed.items[0].status,'warn');
  assert.equal(refreshed.nextReviewNumber,4);
});
