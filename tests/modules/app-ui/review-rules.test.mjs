import assert from 'node:assert/strict';
import test from 'node:test';
import { bodyReviewItems, documentChecks, elementType, omissionFinding, reviewBody, verifySelectedPassage } from '../../../app/src/services/local-api/review-rules.mjs';
import { canExport, reviewItem } from '../../../app/src/services/local-api/mock.mjs';
import { loadWorkspaceCases } from '../../../app/src/services/local-api/workspace.mjs';

test('按 1207 上传规则归类，含本案与类案的区分', () => {
  const rows = [
    ['原告：张某。','E-SUBJ'],['一、判令偿还借款。','E-CLAIM'],['诉讼请求：偿还借款。','E-FACT'],
    ['利息计算为500元。','E-FACT'],['证据一为银行回单。','E-FACT'],['拟证明双方曾转账。','E-FACT'],
    ['依据《中华人民共和国民法典》第六百七十五条。','E-LAW'],['类案参考（2021）京01民终1234号。','E-CASE'],
    ['本案（2021）京01民初1234号。','E-FACT'],['2026年12月10日','E-PROC'],
  ];
  for (const [text,type] of rows) assert.equal(elementType(text,'民事起诉状'),type,text);
  assert.equal(elementType('证据一为银行回单。','证据清单'),'E-EVID');
  assert.equal(elementType('对真实性无异议。','质证意见'),'E-CROSS');
});

test('缺项可补写并重查，覆盖缺口受限时不产生新缺项', () => {
  const doc = { id:'d', title:'民事起诉状', paragraphs:['原告：张某。','判令偿还。','双方于当日转账。'], items:[] };
  const blocks = bodyReviewItems(doc,[]);
  const report = documentChecks(doc,blocks);
  const missing = report.items.find(item => item.kind === 'omission');
  assert.equal(missing.field,'证据及证据来源');
  assert.equal(omissionFinding(doc,missing,'已核对').status,'fail');
  assert.equal(omissionFinding(doc,missing,'证据来源：银行回单。').status,'pass');
  const limited = documentChecks({ ...doc, coverage:{ gaps:[{ page:2 }] } },blocks);
  assert.equal(limited.consistency.status,'limited');
  assert.deepEqual(limited.items.filter(item => item.kind).map(item => item.kind),['coverage']);
});

test('按原型提醒相同表述的金额差异，公开证据候选不自动通过法条', () => {
  const doc = { id:'d', title:'民事起诉状',
    paragraphs:['甲方向乙方支付200元。','甲方向乙方支付300元。','依据《中华人民共和国民法典》第六百七十五条。'], items:[] };
  const blocks = bodyReviewItems(doc,[]);
  assert.equal(blocks.at(-1).status,'miss');
  const result = documentChecks(doc,blocks);
  assert.equal(result.consistency.status,'review');
  assert.deepEqual(result.consistency.issues[0].refs.map(ref => ref.id),blocks.slice(0,2).map(block => block.id));
});

test('DOCX 标题和正文分开，原句独立、出处保留原文及段号，数字差异可以定位', () => {
  const doc = { id:'doc', title:'民事起诉状', file:{}, paragraphs:[], items:[] };
  const raw = [
    { text:'民事起诉状', block:0, heading:true },
    { text:'原告：林例甲。被告：林例乙。', block:1 },
    { text:'事实与理由', block:2, heading:true },
    { text:'支付100元。支付200元。', block:3 },
    { text:'依据《中华人民共和国民法典》第六百七十五条。', block:4 },
  ];
  const materials = [{ id:'m', name:'回单.txt', regions:[{ id:'r', text:'备注：支付１００元。', sourceLine:6 }] }];
  const body = reviewBody(doc,raw);
  const queued = bodyReviewItems(doc,[],body,true);
  assert.ok(queued.every(item => item.status === 'pending'));
  const items = bodyReviewItems({ ...doc,items:queued },materials,body);
  assert.deepEqual(items.map(item => item.status),['pass','pass','pass','miss','miss']);
  assert.equal(items[2].source.excerpt,'支付１００元。');
  assert.equal(items[2].source.location,'第 7 段');
  assert.equal(items[4].type,'E-LAW');
  assert.deepEqual(items[4].sources,[]);
  const checks = documentChecks(doc,items,raw);
  assert.equal(checks.consistency.checkedUnits,3);
  assert.deepEqual(checks.consistency.issues[0].refs.map(ref=>ref.id),items.slice(2,4).map(item=>item.id));
  assert.equal(checks.items.some(item => item.field === '事实与理由'),false);
  const selected = verifySelectedPassage({ id:'manual', text:'支付100元。支付200元。', box:{} },doc.title,materials);
  assert.deepEqual(selected.elementChecks.map(item=>item.status),['pass','miss']);
  assert.equal(selected.status,'miss');
  assert.equal(selected.sources.length,1);
});

test('替换已选出处只改一条，保留判定、批注和原有操作', () => {
  const older = { name:'原始材料', material:'file', region:'r1', text:'原文' };
  const statute = { kind:'statute', name:'旧出处', location:'第三条', text:'相关条文' };
  const original = { status:'miss', note:'原批注', source:older, sources:[older,statute], audit:'旧操作' };
  const updated = reviewItem(original,{ kind:'source', index:1, source:{ ...statute,name:'手填出处' } });
  assert.deepEqual(updated.sources.map(row => row.name),['原始材料','手填出处']);
  assert.equal(updated.source,older);
  assert.equal(updated.status,'miss');
  assert.equal(updated.note,'原批注');
  assert.equal(updated.audit.length,2);
  assert.ok(updated.sources[1].manual);
  assert.equal(reviewItem(updated,{ kind:'source', source:older }).sources.length,2);
});

test('对应法条关联后保留红灯，只有该句改为法源待复核', () => {
  const title = '民事答辩状（一审）';
  const text = '依据《民法典》第九百六十八条。依据《民法典》第969条。';
  const source = { kind:'statute', name:'中华人民共和国民法典', location:'第968条', excerpt:'用于核对的条文摘录' };
  const issue = verifySelectedPassage({ id:'issue', text, candidates:[source] }, title, []);
  assert.ok(issue.elementChecks.every(row => row.issue === undefined));
  const linked = reviewItem(issue, { kind:'source', source });
  const rerun = verifySelectedPassage(linked, title, []);
  for (const result of [linked, rerun]) {
    assert.equal(result.status, 'miss');
    assert.equal(result.elementChecks[0].issue, '法源待复核');
    assert.equal(result.elementChecks[1].issue, undefined);
    assert.match(result.elementChecks[1].reason, /来源不足/);
    assert.equal(result.issue, undefined);
    assert.equal(canExport({ phase:'ready', file:{}, items:[result] }), false);
  }
  const allLinked = reviewItem(linked, { kind:'source', source:{ ...source, location:'第九百六十九条' } });
  assert.equal(allLinked.issue, '法源待复核');
  assert.deepEqual(allLinked.elementChecks.map(row => row.issue), ['法源待复核','法源待复核']);
  const replaced = reviewItem(allLinked,{ kind:'source', index:0, source:{ ...source, name:'刑法' } });
  assert.equal(replaced.elementChecks[0].issue, undefined);
  assert.equal(replaced.elementChecks[1].issue, '法源待复核');
});

test('同句多条法条、案号或必要案卷材料未齐全时仍显示缺源', () => {
  const statute = { kind:'statute', name:'《中华人民共和国民法典》', location:'第968条', text:'法条摘录', manual:true };
  const other = { ...statute, location:'第969条第二款' };
  const candidate = { kind:'case', name:'合成判决', location:'（2021）京01民终1234号', excerpt:'可核对的原文摘录' };
  const find = (type,text,sources) => verifySelectedPassage({ type, text, sources },'民事答辩状（一审）',[]);
  const text = '依据《民法典》第九百六十八、９６９条。';
  assert.match(find('E-LAW',text,[statute]).reason,/来源不足/);
  assert.equal(find('E-LAW',text,[statute,other]).issue,'法源待复核');
  const needsMaterial = find('E-LAW','依据《民法典》第968条，据此提出异议。',[statute]);
  assert.equal(needsMaterial.issue,undefined);
  assert.match(needsMaterial.reason,/待核对案件材料/);
  assert.equal(find('E-CASE','类案参考(2021)京01民终1234号。',[{ ...candidate, manual:true }]).issue,'法源待复核');
  assert.equal(find('E-CASE','类案参考（2021）京01民终1234号。',[candidate]).issue,undefined);
  assert.equal(find('E-CASE','类案参考（2021）京01民终***号。',[{ ...candidate, manual:true }]).issue,undefined);
});

test('读取旧案卷时重新解释已关联法条，保留人工通过和未关联项', async t => {
  const issue = { type:'E-LAW', text:'依据《民法典》第968条。', status:'miss', reason:'当前可回查来源不足。' };
  const source = { kind:'statute', name:'中华人民共和国民法典', location:'第九百六十八条', text:'法条摘录', manual:true };
  const linked = { ...issue, sources:[source] };
  const passed = { ...linked, status:'pass', clearedWarning:true, reason:'人工确认通过' };
  globalThis.__TAURI__ = { core:{ invoke:async (command, {payload}) => {
    assert.equal(command,'workspace_snapshot');
    const { op } = JSON.parse(payload);
    return JSON.stringify({ result:op === 'listWorkspaceCases' ? ['case'] : {
      revision:4, snapshot:{ schemaVersion:1, id:'case', materials:[],
        documents:[{ id:'doc', phase:'ready', items:[linked,issue,passed] }] },
    } });
  } } };
  t.after(() => { delete globalThis.__TAURI__; });
  const [{ status, value }] = await loadWorkspaceCases();
  assert.equal(status,'fulfilled');
  const items = value.caseFile.documents[0].items;
  assert.deepEqual(items.map(row => row.status), ['miss','miss','pass']);
  assert.equal(items[0].issue,'法源待复核');
  assert.equal(items[1].reason,issue.reason);
  assert.deepEqual(items[2],passed);
});
