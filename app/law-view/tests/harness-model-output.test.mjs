import test from 'node:test';
import assert from 'node:assert/strict';
import { modelClaimLabel, readableModelOutput, resolveModelFragment } from '../src/lib/harness-model-output.js';

const initial = '{"items":[{"fragment_id":"f4","claims":[{"quote":"被告尚欠货款。","statement":"尚欠80,000元","assessment":{"coverage":"PARTIAL","reason":"已取得两笔付款凭证';

test('model text is readable before the JSON result closes and grows within the same fact', () => {
  const first = readableModelOutput(initial);
  assert.equal(first.length, 1);
  assert.equal(first[0].fragmentId, 'f4');
  assert.deepEqual(first[0].lines.map(row => row.text), [
    '尚欠80,000元', '现有证据只能部分支持该项主张。', '已取得两笔付款凭证',
  ]);
  const second = readableModelOutput(initial + '，仍需对照合同金额。","missing":["付款明细"]}}]}]}');
  assert.equal(second[0].lines[2].text, '已取得两笔付款凭证，仍需对照合同金额。');
  assert.equal(second[0].lines[3].label, '待补材料');
  assert.equal(second[0].lines[3].text, '付款明细');
});

test('partial Unicode escape is withheld until its characters are received', () => {
  const prefix = '{"claims":[{"statement":"核对\\u4e';
  assert.equal(readableModelOutput(prefix)[0].lines[0].text, '核对');
  assert.equal(readableModelOutput(prefix + '59\\n甲')[0].lines[0].text, '核对乙\n甲');
  assert.equal(readableModelOutput('{"claims":[{"statement":"甲\\ud83d')[0].lines[0].text, '甲');
  assert.equal(readableModelOutput('{"claims":[{"statement":"甲\\ud83d\\ude00')[0].lines[0].text, '甲😀');
});

test('reassessment and source requirements retain separate facts and evidence relations', () => {
  const text = JSON.stringify({items: [{fragment_id:'b1',assessments:[
    {claim_id:'c1',coverage:'NONE',references:[{span_id:'s1',relation:'OPPOSE',reason:'金额不同。'}],reason:'有反证。',missing:['付款凭证']},
    {claim_id:'c2',coverage:'FULL',reason:'签收单支持。'},
  ]},{fragment_id:'b2',claims:[{statement:'确认交付'}],excluded_spans:[{quote:'请求赔偿',reason:'诉讼请求，并非事实。'}],overflow:true}]});
  const blocks = readableModelOutput(text);
  assert.equal(blocks.length, 5);
  assert.deepEqual(blocks[0].lines.map(row=>row.label), ['模型判断','判断依据','反向材料','待补材料']);
  assert.equal(blocks[0].claimId, 'c1');
  assert.equal(blocks[1].claimId, 'c2');
  assert.ok(blocks[0].lines[2].text.includes('模型引用编号 s1'));
  assert.equal(modelClaimLabel(blocks[0].claimId), '第 1 项待证事实');
  assert.equal(blocks[1].lines[0].text, '现有证据能够完整支持该项主张。');
  assert.equal(blocks[2].fragmentId, 'b2');
  assert.equal(blocks[3].lines[1].text, '诉讼请求，并非事实。');
  assert.equal(blocks[4].lines[0].label, '核验范围');
});

test('incomplete keys and a missing stream section cannot invent narrative content', () => {
  assert.deepEqual(readableModelOutput('{"items":[{"frag'), []);
  assert.deepEqual(readableModelOutput('reason":"未知内容"', {gap:true}), []);
  assert.deepEqual(readableModelOutput('{"reason":"中途接收的内容"}', {gap:true,missingPrefix:true}), []);
  const blocks = readableModelOutput(initial + '\n[部分输出未接收]\n","missing":["未收到的内容"]', {gap:true});
  assert.equal(blocks[0].lines.at(-1).text, '已取得两笔付款凭证');
  assert.ok(!JSON.stringify(blocks).includes('未收到的内容'));
});

test('an unfinished coverage enum cannot be presented as a judgment', () => {
  const prefix = '{"claims":[{"statement":"甲","assessment":{"coverage":"FULL';
  assert.deepEqual(readableModelOutput(prefix)[0].lines.map(row => row.label), ['核对事实']);
  assert.deepEqual(readableModelOutput(prefix + '"')[0].lines.map(row => row.label), ['核对事实', '模型判断']);
});

test('batch aliases are resolved from their own ordered fragment events, including rejected inputs', () => {
  const run = {batch:2,seq:10,id:null};
  const activity = [
    {kind:'progress',batch:1,seq:1,stage:'fragment',state:'started',id:'b1'},
    {kind:'progress',batch:2,seq:4,stage:'fragment',state:'invalid',id:'f4'},
    {kind:'progress',batch:2,seq:5,stage:'fragment',state:'started',id:'f5'},
    {kind:'progress',batch:2,seq:6,stage:'fragment',state:'completed',id:'f5'},
    {kind:'progress',batch:2,seq:7,stage:'fragment',state:'started',id:'f6'},
  ];
  assert.equal(resolveModelFragment(run,'b1',activity).id,'f4');
  assert.equal(resolveModelFragment(run,'b2',activity).id,'f5');
  assert.equal(resolveModelFragment(run,'b3',activity).id,'f6');
  assert.deepEqual(resolveModelFragment(run,'b1',activity,true), {id:'',label:'本批第 1 个片段'});
  assert.deepEqual(resolveModelFragment(run,'b2',[...activity,{kind:'gap',batch:2,seq:8}]), {id:'',label:'本批第 2 个片段'});
  assert.deepEqual(resolveModelFragment(run,'b1',[]), {id:'',label:'本批第 1 个片段'});
  assert.equal(resolveModelFragment({...run,id:'f8'},'',activity).id,'f8');
});
