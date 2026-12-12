import assert from 'node:assert/strict';
import test from 'node:test';
import { reviewDetails, reviewStatus, reviewSummary } from '../../../app/src/features/workspace/review-details.mjs';
import { reviewItem } from '../../../app/src/services/local-api/mock.mjs';

test('详情按核验项类型组合维度，未知的判定为未核实', () => {
  const factual = reviewDetails({ label:'事实陈述', checks:{ A2:'不通过' } }, [2,3]);
  assert.equal(factual.position,'第 2、3 页');
  assert.equal(factual.checks.length,5);
  assert.equal(factual.checks[0].status,'未核实');
  assert.equal(factual.checks[1].status,'不通过');
  assert.equal(reviewDetails({ label:'数额计算' }).checks.length,11);
  assert.equal(reviewDetails({ label:'法条引用' }).checks.length,6);
  assert.equal(reviewDetails({ label:'类案引用' }).checks.length,7);
  for (const [types, count] of [
    [['E-SUBJ','E-FACT','E-EVID','E-PURP'],5],
    [['E-CLAIM','E-LAW','E-PROC'],6],
    [['E-CASE'],7],
    [['E-CALC','E-CROSS','E-ERR'],11],
    [['E-FOCUS'],18],
  ]) {
    for (const type of types) assert.equal(reviewDetails({ type }).checks.length,count,type);
  }
  assert.deepEqual(reviewDetails({ kind:'coverage' }).checks,[]);
});

test('真实核验项使用自己的差异和关联摘录，检索候选不算关联出处', () => {
  const first = { name:'记录一', text:'摘录一' };
  const second = { name:'记录二', excerpt:'摘录二' };
  const diff = { rows:[['金额','35 元','42 元']] };
  const item = { id:'非示例编号', status:'fail', issue:'越界', sources:[first,second], diff, advice:'调整证明目的' };
  assert.equal(reviewStatus(item),'不通过·越界');
  assert.equal(reviewDetails(item).diff,diff);
  assert.equal(reviewDetails(item).advice,'调整证明目的');
  assert.deepEqual(reviewDetails(item).sources,[first,second]);
  const missing = reviewDetails({ id:'review-0', status:'miss', candidates:[first] });
  assert.deepEqual(missing.sources,[]);
  assert.equal(missing.diff,undefined);
});

test('右栏编辑和清空框选批注更新同一 note 字段，不改变待核验状态', () => {
  const item = { status:'pending', note:'框选批注', box:{ original:{ quote:'文书文字' } } };
  const updated = reviewItem(item,{ kind:'note', reason:'右栏批注' });
  const cleared = reviewItem(updated,{ kind:'note', reason:'' });
  assert.equal(updated.note,'右栏批注');
  assert.equal(cleared.note,'');
  assert.equal(cleared.status,'pending');
  assert.equal(cleared.box,item.box);
});

test('没有维度结论时保持原型的未核实，检索候选不生成判定', () => {
  const issue = { chunkId:1, label:'证据出处', status:'miss', candidates:[] };
  const checks = item => reviewDetails(item).checks.map(check => check.status);
  assert.deepEqual(checks(issue),Array(5).fill('未核实'));
  assert.equal(checks({ ...issue, status:'pending' })[0],'未核实');
  const found = { ...issue, status:'warn', candidates:[{ differences:[] }] };
  assert.deepEqual(checks(found),Array(5).fill('未核实'));
  assert.deepEqual(checks({ ...found, candidates:[{ differences:['数字不一致'] }] }),
    Array(5).fill('未核实'));
  assert.equal(checks({ ...issue, checks:{ A1:'通过' } })[0],'通过');
});

test('人工关联后标签保留缺源判定，人工确认通过才改判', () => {
  const source = { name:'举证材料', text:'你出资，我选股' };
  const item = reviewItem({ chunkId:1, status:'miss' }, { kind:'source', source });
  const details = reviewDetails(item);
  assert.equal(item.status,'miss');
  assert.equal(reviewStatus(item),'不通过·缺源');
  assert.equal(details.checks[0].status,'未核实');
  assert.deepEqual(details.sources,[{ ...source, manual:true }]);
  const accepted = reviewItem(item, { kind:'clear-warning', verdict:reviewStatus(item) });
  assert.equal(reviewStatus(accepted),'通过');
  assert.equal(accepted.clearedWarning,true);
});

test('人工清除预警后详情将已关联法条显示为法源待复核', () => {
  const pendingLaw = { type:'E-LAW', status:'miss', issue:'法源待复核', reason:'已关联对应法源，待复核原文、版本及适用性。' };
  const missingLaw = { type:'E-LAW', status:'miss', reason:'当前可回查来源不足。' };
  const pendingCase = { ...pendingLaw, type:'E-CASE' };
  const elements = [pendingLaw,missingLaw,pendingCase];
  const item = { status:'miss', elementChecks:elements };
  const labels = details => details.elementChecks.map(row => row.statusLabel ?? reviewStatus(row));
  const previous = ['不通过·法源待复核','不通过·缺源','不通过·法源待复核'];
  assert.deepEqual(labels(reviewDetails(item)),previous);
  assert.deepEqual(labels(reviewDetails({ ...item, status:'pass' })),previous);

  const cleared = reviewItem(item,{ kind:'clear-warning', verdict:reviewStatus(item) });
  const reopened = JSON.parse(JSON.stringify(cleared));
  const details = reviewDetails(reopened);
  assert.equal(reviewStatus(reopened),'通过');
  assert.deepEqual(labels(details),['法源待复核','不通过·缺源','不通过·法源待复核']);
  assert.equal(details.elementChecks[0].reason,pendingLaw.reason);
  assert.equal(details.elementChecks[1].reason,missingLaw.reason);
  assert.deepEqual(reopened.elementChecks,elements);
});

test('同一块十条法条逐句区分检索命中和缺源', () => {
  const civil = '中华人民共和国民法典';
  const partnership = '中华人民共和国合伙企业法';
  const procedural = '中华人民共和国民事诉讼法';
  const found = [967,968,969,972,978,592];
  const element = (law, number, prefix = '') =>
    ({ type:'E-LAW', status:'miss', text:`${prefix}《${law}》第${number}条。`, reason:'当前可回查来源不足。' });
  const elements = [...found.map(number => element(civil,number)),
    ...[16,20,33].map(number => element(partnership,number)),element(procedural,68)];
  const source = (name, number) => ({ id:`${name}-${number}`, kind:'statute', name, location:`第${number}条` });
  const candidates = [...found.map(number => source('民法典',number)),source('示例国合伙企业法',16)];
  const item = { type:'E-LAW',status:'miss',elementChecks:elements };
  const labels = result => result.elementChecks.map(row => row.statusLabel ?? reviewStatus(row));
  assert.deepEqual(labels(reviewDetails(item,null,null,candidates)),
    [...Array(6).fill('法源待复核'),...Array(4).fill('不通过·缺源')]);
  assert.equal(reviewStatus(item),'不通过·缺源');
  assert.equal(item.elementChecks[0].status,'miss');
  const allCandidates = [...candidates,...[16,20,33].map(number => source(partnership,number)),source(procedural,68)];
  assert.equal(reviewDetails(item,null,null,allCandidates).statusLabel,'法源待复核');
  assert.equal(reviewDetails(item,null,null,candidates).statusLabel,undefined);
  const withFact = { ...item,elementChecks:[element(civil,967,'据此'),elements[0]] };
  assert.deepEqual(labels(reviewDetails(withFact,null,null,candidates)),['不通过·缺源','法源待复核']);
  const one = element(procedural,68);
  const versioned = { ...source('民事诉讼法（2023年修正）',68), location:'第 六 十 八 条', excerpt:'合成摘录' };
  assert.equal(reviewDetails(one,null,null,[versioned]).statusLabel,'法源待复核');
  assert.equal(reviewItem(one,{ kind:'source', source:versioned }).issue,'法源待复核');
});

test('原型的核验总结按运行、待核、红灯、预警、完成依次取值', () => {
  const pass = { status:'pass', source:{ name:'卷内证据' } };
  const warn = { status:'warn' };
  const miss = { status:'miss', kind:'omission' };
  const pending = { status:'pending' };
  const summary = (items, phase = 'ready') => reviewSummary({ phase, items });
  assert.equal(summary([pass,warn,miss,pending],'running').message,'正在核验');
  assert.equal(summary([pass,warn,miss,pending]).message,'有 1 个标注待核验');
  assert.deepEqual(summary([pass,warn,miss]), {
    red:0, yellow:1, green:1, pending:0, blocking:1, busy:false, message:'有 1 项需处理', tone:'bad',
  });
  assert.equal(summary([pass,warn]).message,'有 1 项建议复核');
  assert.equal(summary([pass,warn]).tone,'warn');
  assert.equal(summary([pass]).message,'本轮核验已完成');
  assert.equal(summary([pass]).tone,'ok');
  assert.equal(summary([{ status:'pass' }]).tone,'');
  assert.equal(summary([pending],'awaiting').tone,'');
  assert.equal(summary([pass],'awaiting').message,'等待点击 AI 核验');
  assert.equal(summary([{ ...pending, rechecking:true }]).message,'正在核验');
});
