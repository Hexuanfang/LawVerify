import assert from 'node:assert/strict';
import test from 'node:test';
import { verifyBlockDimensions } from '../../../app/src/services/local-api/dimension-checks.mjs';
import { reviewDetails } from '../../../app/src/features/workspace/review-details.mjs';
import { reviewDimensionOverview } from '../../../app/src/features/workspace/dimension-overview.mjs';

const material = (text, rev = 2, status = 'ready') => ({
  id:'evidence', name:'举证转写.md', status, parseRevision:rev,
  regions:[{ id:'r1', text, locator:{ paragraph:3 } }],
});
const candidate = (text, differences = []) => ({
  material:'evidence', region:'r1', parseRevision:2, text, basis:'仅金额对应', differences,
});

test('只对照可定位的同字段金额，并指出该出处的证明边界', () => {
  const excerpt = '本 次合作最终 实 际亏损金额 为 78509. 27元';
  const item = { text:'本案全部亏损78,509.27元应当按约定分担，甲方应承担39,254.64元。', candidates:[candidate(excerpt)] };
  const checks = verifyBlockDimensions(item,[material(excerpt)]);
  assert.equal(checks.A2.status,'通过');
  assert.equal(checks.A2.rows[0].source.region,'r1');
  assert.equal(checks.A4.status,'预警');
  assert.match(checks.A4.reason,/仅能对照总亏损/);
  const mismatch = verifyBlockDimensions({ ...item, text:item.text.replace('78,509.27','75,000.27') },[material(excerpt)]);
  assert.equal(mismatch.A2.status,'预警');
  assert.equal(mismatch.A2.rows[0].equal,false);
  const stale = verifyBlockDimensions(item,[material(excerpt,3)]);
  assert.equal(stale.A2,undefined);
  assert.equal(stale.A4,undefined);
  assert.equal(verifyBlockDimensions(item,[material(excerpt,2,'running')]).A2,undefined);
  assert.equal(verifyBlockDimensions({ ...item, text:'本案涉及一笔金额78,509.27元。' },[material(excerpt)]).A2,undefined);
});

test('有来源的检索差异可回查，空差异与相似度不能单独通过', () => {
  const text = '汇款人否认存在该笔付款';
  const source = '汇款人确认存在该笔付款';
  const checks = verifyBlockDimensions({ text, candidates:[candidate(source,['否定或限制措辞不同'])] },[material(source)]);
  assert.equal(checks.A2.status,'预警');
  assert.equal(checks.A2.rows[0].compared,source);
  assert.equal(verifyBlockDimensions({ text, candidates:[candidate(source)] },[material(source)]).A2,undefined);
});

test('只核明确引语的可回查字面覆盖，局部候选、节引与断块保留未核实', () => {
  const excerpt = '你出资，我选股。';
  const item = { text:'甲明确提出“你出资，我选股”。', candidates:[] };
  const found = verifyBlockDimensions(item,[material(excerpt)]).A3;
  assert.equal(found.status,'通过');
  assert.deepEqual([found.rows[0].source.region,found.rows[0].source.location],['r1','第 3 段']);
  const partial = verifyBlockDimensions({ ...item, text:item.text + '乙表示“我不同意承担亏损”。' },[material(excerpt)]).A3;
  assert.equal(partial.status,'未核实');
  assert.equal(partial.rows.filter(row => row.source).length,1);
  const broken = verifyBlockDimensions({ ...item, text:item.text + '乙补充表示“我还需要' },[material(excerpt)]).A3;
  assert.equal(broken.status,'未核实');
  const omitted = verifyBlockDimensions({ ...item, text:'甲明确提出“你出资……我选股”。' },[material(excerpt)]).A3;
  assert.equal(omitted.status,'未核实');
});

test('复算日期区间和明确公式，容许含首尾的日期口径', () => {
  const checks = text => verifyBlockDimensions({ text },[]).A5;
  const duration = checks('持仓期间（2024年5月27日至2026年5月21日，共466天）。');
  assert.equal(duration.status,'预警');
  assert.match(duration.rows[0].compared,/724 天.*725 天/);
  assert.equal(checks('2024年2月28日至2024年3月1日，共3天。').status,'通过');
  assert.equal(checks('2025年2月29日至2025年3月1日，共2天。'),undefined);
  assert.equal(checks('应承担39,254.64元（78,509.27÷2）').status,'通过');
  assert.equal(checks('应承担39,200.64元（78,509.27÷2）').status,'预警');
  assert.equal(checks('应承担-39,254.64元（78,509.27÷2）'),undefined);
});

test('结果详情保留四维证据，未取得判据的条目仍是未核实', () => {
  const item = { chunkId:1, status:'miss', text:'结果为5元（10÷2）', candidates:[] };
  const dimensionFindings = verifyBlockDimensions(item,[]);
  const checks = reviewDetails({ ...item, dimensionFindings }).checks;
  assert.deepEqual(checks.map(check => check.status),['未核实','未核实','未核实','未核实','通过']);
  assert.equal(checks[4].finding.rows[0].claim,'5元(10÷2)');
});

test('四维汇总分别计数，明确差异只收录能直接对照的行', () => {
  const text = '本次合作实际亏损金额为50元';
  const items = [
    { id:'date', chunkId:1, reviewNumber:6, status:'miss', text:'2024年5月27日至2026年5月21日，共466天', candidates:[] },
    { id:'match', chunkId:2, reviewNumber:10, status:'warn', text:'本案全部亏损50元，甲应承担25元(50÷2)。', candidates:[candidate(text)] },
    { id:'amount', chunkId:3, reviewNumber:12, status:'warn', text:'本案全部亏损60元，甲应承担30元。', candidates:[candidate(text)] },
    { id:'hint', chunkId:4, status:'warn', text:'据称没有汇款。', candidates:[candidate(text,['否定措辞不同'])] },
    { id:'pending', chunkId:5, status:'pending', text:'结果为4元(10÷2)', candidates:[] },
    { id:'manual', status:'pending', text:'其余' },
  ];
  const doc = { phase:'ready', items };
  const overview = reviewDimensionOverview(doc,[material(text)]);
  assert.equal(overview.total,5);
  assert.deepEqual(overview.counts.map(({pass,warning,unknown}) => [pass,warning,unknown]),[[1,2,2],[0,0,5],[0,2,3],[1,1,3]]);
  assert.deepEqual(overview.differences.map(({itemId,code,number}) => [itemId,code,number]),[['date','A5',6],['amount','A2',12]]);
  assert.match(overview.differences[0].claim,/466天/);
  assert.match(overview.differences[0].compared,/724 天.*725 天/);
  assert.deepEqual(overview.blocks.get('pending').dimensionFindings,{});
  const awaiting = reviewDimensionOverview({ ...doc, phase:'awaiting' },[material(text)]);
  assert.deepEqual(awaiting.counts.map(({pass,warning,unknown}) => [pass,warning,unknown]),Array(4).fill([0,0,5]));
  assert.deepEqual(awaiting.differences,[]);
});
