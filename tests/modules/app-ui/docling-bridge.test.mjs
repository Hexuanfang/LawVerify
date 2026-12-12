import assert from 'node:assert/strict';
import test from 'node:test';
import { associateReviewCandidates, createMaterialImportQueue, doclingReviewItems, matchEvidence, materialImportLanes, parseMaterial, segmentDocument, usesDocling, validCandidate } from
  '../../../app/src/services/local-api/docling.mjs';
import { bodyReviewItems } from '../../../app/src/services/local-api/review-rules.mjs';

test('桌面导入将材料按 20 MiB 分流，保留各队列及原案卷顺序', () => {
  const limit = 20 * 1024 * 1024;
  const materials = [limit + 1, limit, limit + 2, 64].map((size,id) => ({id,file:{size}}));
  const { small, large } = materialImportLanes(materials);
  assert.deepEqual(small.map(item => item.id), [1,3]);
  assert.deepEqual(large.map(item => item.id), [0,2]);
  assert.deepEqual(materials.map(item => item.id), [0,1,2,3]);
});

test('纯小文件批次同时使用两条通道，先空闲的通道继续领取', async () => {
  const enqueue = createMaterialImportQueue();
  const started = [];
  const replies = new Map();
  const materials = ['a', 'b', 'c'].map(id => ({ id, file:{ size:64 } }));
  const done = enqueue(materials, ({ id }, lane) => new Promise(resolve => {
    started.push([id, lane]);
    replies.set(id, resolve);
  }));
  assert.deepEqual(started, [['a', ''], ['b', 'small']]);

  replies.get('b')();
  await new Promise(setImmediate);
  assert.deepEqual(started, [['a', ''], ['b', 'small'], ['c', 'small']]);
  replies.get('a')();
  replies.get('c')();
  await done;
});

test('混合和后续批次共享通道，主通道优先派发等待的大文件', async () => {
  const enqueue = createMaterialImportQueue();
  const started = [];
  const replies = new Map();
  const process = ({ id }, lane) => new Promise(resolve => {
    started.push([id, lane]);
    replies.set(id, resolve);
  });
  const small = id => ({ id, file:{ size:64 } });
  const large = id => ({ id, file:{ size:21 * 1024 * 1024 } });
  const first = enqueue([large('large-1')], process);
  const second = enqueue([small('small-1'), small('small-2'), large('large-2')], process);
  const third = enqueue([small('small-3')], process);
  assert.deepEqual(started, [['large-1', 'large'], ['small-1', 'small']]);

  replies.get('large-1')();
  await new Promise(setImmediate);
  assert.deepEqual(started.at(-1), ['large-2', 'large']);
  replies.get('large-2')();
  await new Promise(setImmediate);
  assert.deepEqual(started.at(-1), ['small-2', '']);
  replies.get('small-1')();
  await new Promise(setImmediate);
  assert.deepEqual(started.at(-1), ['small-3', 'small']);

  replies.get('small-2')();
  replies.get('small-3')();
  await Promise.all([first, second, third]);
});

test('派发报错后释放通道，后续材料仍能启动', async () => {
  const enqueue = createMaterialImportQueue();
  const material = { id:'id', file:{ size:21 * 1024 * 1024 } };
  const failed = enqueue([material], () => { throw Error('解析请求失败'); });
  const followUp = enqueue([material], (_, lane) => assert.equal(lane, 'large'));
  await assert.rejects(failed, /解析请求失败/);
  await followUp;
});

test('桌面桥接复用当前案卷和修订，浏览器入口保留模拟', async t => {
  assert.equal(usesDocling({}), false);
  const received = [];
  const file = new File(['付款五万元'], '证据.txt');
  globalThis.__TAURI__ = { core: { async invoke(command, input, options) {
    received.push({ command, input, options });
    if (command === 'process_docling_file') {
      if (options.headers['x-lawverify-mode'] === 'segment') {
        return JSON.stringify({ result:[{ id:1, start:1, end:1, text:'收到付款五万元' }] });
      }
      return JSON.stringify({ result:{ parseRevision:2, warnings:[], coverage:{},
        segments:[{ id:'r1', text:'付款五万元', locator:{ paragraph:1 } }] } });
    }
    return JSON.stringify({ result:[{ chunk:{ id:1, text:'收到付款五万元' },
      matches:[{ similarity:0.94, basis:'amount', differences:[], source:{
        materialId:'m', regionId:'r1', parseRevision:2, text:'付款五万元',
      } }] }] });
  } } };
  t.after(() => { delete globalThis.__TAURI__; });

  assert.equal(usesDocling({}), true);
  assert.equal(usesDocling({ sample:true }), false);
  const parsed = await parseMaterial({ file, id:'m', parseRevision:1 }, true);
  assert.equal(parsed.status, 'ready');
  assert.equal(parsed.regions[0].sourceLine, 0);
  assert.equal(received[0].options.headers['x-lawverify-mode'], 'supplement');
  assert.equal(received[0].options.headers['x-lawverify-revision'], '2');
  const caseFile = { id:'case-1', materials:[{ id:'m', name:file.name, ...parsed }] };
  const doc = { id:'doc', paragraphs:['收到付款五万元'], items:[] };
  const chunks = await segmentDocument(new File(['文书测试'], '文书.docx'));
  assert.equal(received[1].options.headers['x-lawverify-mode'], 'segment');
  const items = associateReviewCandidates(bodyReviewItems(doc,caseFile.materials),await matchEvidence(caseFile, chunks),caseFile);
  const match = JSON.parse(received[2].input.payload);
  assert.deepEqual(match.chunks, chunks);
  assert.equal(match.evidence[0].caseId, 'case-1');
  assert.equal(items[0].block, 0);
  assert.equal(items[0].source, undefined);
  assert.equal(items[0].candidates[0].basis, '仅金额对应');
  assert.equal(validCandidate(items[0].candidates[0], caseFile.materials), true);
  assert.equal(validCandidate(items[0].candidates[0], [{ ...caseFile.materials[0], parseRevision:3 }]), false);
});

test('桌面用分片生成核验块，按 ID 关联重复原文的候选，保留人工调整', () => {
  const text = '原告：张某。\n双方于当日转账。';
  const chunks = [{ id:1, start:1, end:2, text }, { id:2, start:3, end:4, text }];
  const doc = { id:'doc', title:'民事起诉状', chunks, items:[] };
  const pending = doclingReviewItems(doc, [], true);
  assert.deepEqual(pending.map(item => [item.chunkId,item.text,item.status]), [[1,text,'pending'],[2,text,'pending']]);
  const materials = ['r1','r2'].map(id => ({ id, name:id, regions:[{ id, text:id }] }));
  const rows = chunks.map((chunk,index) => ({ chunk, matches:[{ source:{
    materialId:materials[index].id, regionId:materials[index].id, parseRevision:1, text:materials[index].id,
  }, similarity:0.9, basis:'text', differences:[] }] }));
  const items = associateReviewCandidates(doclingReviewItems({ ...doc,items:pending }, materials), rows, {materials});
  assert.deepEqual(items.map(item => item.id), pending.map(item => item.id));
  assert.deepEqual(items.map(item => item.candidates[0].region), ['r1','r2']);
  assert.deepEqual(items[0].elementChecks.map(check => check.text), ['原告：张某。','双方于当日转账。']);

  const manual = { id:'manual', text:'原告：张某。', note:'已批注', box:{current:[]} };
  const reviewed = { id:'legacy', text:'双方于当日转账。', note:'原有批注' };
  const deleted = { id:'deleted', text };
  const edited = doclingReviewItems({ ...doc, items:[manual,reviewed], deletedReviewBlocks:[deleted] }, []);
  assert.deepEqual(edited.map(item => [item.id,item.note]), [['manual','已批注'],['legacy','原有批注']]);
  assert.deepEqual(doclingReviewItems({ ...doc, items:[reviewed] }, []).map(item => item.id), ['legacy']);
});

test('表格分片用单元格文字显示，候选仍与原始分片关联', () => {
  const chunk = { id:1, start:1, end:1, text:'| 项目 | 金额 |\n| --- | --- |\n| 书款 | 100元 |' };
  const document = { id:'doc', title:'证据清单', chunks:[chunk], items:[] };
  const items = doclingReviewItems(document, []);
  assert.equal(items[0].text, '项目　金额\n书款　100元');
  assert.deepEqual(items[0].elementChecks.map(row => row.text), ['项目　金额','书款　100元']);
  const rows = [{chunk,matches:[]}];
  assert.deepEqual(associateReviewCandidates(items, rows, {materials:[]})[0].candidates, []);
  assert.equal(associateReviewCandidates(items, [{...rows[0],chunk:{...chunk,text:'另一张表'}}],
    {materials:[]})[0].chunkId, undefined);
});

test('编辑后的匿名 DOCX 工作稿可重新分片，材料导入仍根据扩展名识别', async t => {
  const bytes = new Uint8Array([80,75,3,4]);
  const calls = [];
  globalThis.__TAURI__ = { core:{ async invoke(command, input, options) {
    calls.push({command,input,headers:options.headers});
    return JSON.stringify({result:[]});
  } } };
  t.after(() => { delete globalThis.__TAURI__; });

  const workingFile = new Blob([bytes], {type:'application/zip'});
  assert.deepEqual(await segmentDocument(workingFile), []);
  assert.equal(calls[0].command, 'process_docling_file');
  assert.equal(calls[0].headers['x-lawverify-extension'], 'docx');
  assert.equal(calls[0].headers['x-lawverify-mode'], 'segment');
  assert.deepEqual(new Uint8Array(calls[0].input), bytes);

  const material = await parseMaterial({ file:new File(['证据原文'], '无扩展名'),id:'m',parseRevision:0 });
  assert.equal(material.error, '无法确定文件格式。');
  assert.equal(calls.length, 1);
});

test('原生桥接以字符串拒绝时保留解析失败原因', async t => {
  globalThis.__TAURI__ = { core: { async invoke() { throw '本机解析任务中断。'; } } };
  t.after(() => { delete globalThis.__TAURI__; });
  const result = await parseMaterial({ id:'m', file:new File(['正文'], '证据.txt') });
  assert.deepEqual(result, { status:'error', error:'本机解析任务中断。' });
});

test('多页进度只接收当前材料和修订，回退与完成后清理进度', async t => {
  const target = new EventTarget();
  const { addEventListener, removeEventListener } = globalThis;
  globalThis.addEventListener = target.addEventListener.bind(target);
  globalThis.removeEventListener = target.removeEventListener.bind(target);
  t.after(() => {
    if (addEventListener) globalThis.addEventListener = addEventListener;
    else delete globalThis.addEventListener;
    if (removeEventListener) globalThis.removeEventListener = removeEventListener;
    else delete globalThis.removeEventListener;
  });
  const seen = [];
  const emit = detail => target.dispatchEvent(new CustomEvent('lawverify:parse-progress', { detail }));
  globalThis.__TAURI__ = { core: { async invoke(command, input, options) {
    assert.equal(options.headers['x-lawverify-parse-case'], 'case-1');
    emit(['other', 2, 1, 4]);
    emit(['m', 1, 1, 4]);
    emit(['m', 2, 1, 4]);
    emit(['m', 2, 5, 4]);
    emit(['m', 2, 0, 0]);
    return JSON.stringify({ result:{ parseRevision:2, warnings:[], coverage:{pageCount:4},
      segments:[{ id:'r1', text:'证据', locator:{ page:2 } }] } });
  } } };
  t.after(() => { delete globalThis.__TAURI__; });
  const result = await parseMaterial({ id:'m', parseRevision:1, file:new File(['PDF'], '证据.pdf') },
    false, progress => seen.push(progress), 'case-1');
  emit(['m', 2, 4, 4]);
  assert.equal(result.status, 'ready');
  assert.deepEqual(seen, [{done:1,total:4},null]);
});

test('孤立数字不参与出处检索，也不能作为旧的金额候选展示', async t => {
  const material = { id:'m', parseRevision:1, regions:[
    { id:'r1', text:'二' }, { id:'r2', text:'２。' }, { id:'r3', text:'支付2元' },
    { id:'r4', text:'二千元' }, { id:'r5', text:'二人各半' },
  ] };
  globalThis.__TAURI__ = { core:{ async invoke(command, {payload}) {
    assert.equal(command,'match_docling');
    assert.deepEqual(JSON.parse(payload).evidence.map(region => region.regionId),['r3','r4','r5']);
    return JSON.stringify({ result:[] });
  } } };
  t.after(() => { delete globalThis.__TAURI__; });
  await matchEvidence({ id:'case', materials:[material] }, []);
  const candidate = { material:'m', parseRevision:1, basis:'仅金额对应' };
  assert.equal(validCandidate({ ...candidate, region:'r1', text:'二' }, [material]),false);
  assert.equal(validCandidate({ ...candidate, region:'r3', text:'支付2元' }, [material]),true);
});

test('超过 3000 个证据区域时分批，合并每个分片的前三条候选', async t => {
  const chunks = [
    { id:1, start:1, end:1, text:'第一段文书' },
    { id:2, start:2, end:2, text:'第二段文书' },
  ];
  const regions = Array.from({ length:3000 }, (_, index) => ({ id:`r${index}`, text:'付款记录' }));
  const material = { id:'m', parseRevision:2, regions };
  const last = { id:'last', parseRevision:3, regions:[{ id:'r0', text:'收到欠款' }] };
  const calls = [];
  globalThis.__TAURI__ = { core:{ async invoke(command, {payload}) {
    assert.equal(command, 'match_docling');
    const request = JSON.parse(payload);
    const evidence = request.evidence;
    assert.deepEqual(request.chunks, chunks);
    calls.push(evidence.length);
    if (evidence.length > 3000) return JSON.stringify({ error:'核验内容超出批次限制。' });
    const candidate = (segment, similarity) => ({ segment, similarity, source:evidence[segment] });
    return JSON.stringify({ result:[
      { chunk:chunks[0], matches:evidence.length === 1 ? [candidate(0, 0.95)]
        : [candidate(10, 0.99), candidate(9, 0.95), candidate(8, 0.91)] },
      { chunk:chunks[1], matches:[] },
    ] });
  } } };
  t.after(() => { delete globalThis.__TAURI__; });

  const single = await matchEvidence({ id:'case', materials:[material] }, chunks);
  assert.deepEqual(calls, [3000]);
  assert.deepEqual(single[0].matches.map(match => match.segment), [10, 9, 8]);

  const rows = await matchEvidence({ id:'case', materials:[material, last] }, chunks);
  assert.deepEqual(calls, [3000, 3000, 1]);
  assert.deepEqual(rows.map(row => row.chunk), chunks);
  assert.deepEqual(rows[0].matches.map(match => match.segment), [10, 9, 3000]);
  assert.deepEqual(rows[0].matches[2].source, {
    caseId:'case', materialId:'last', regionId:'r0', parseRevision:3, text:'收到欠款',
  });
  assert.deepEqual(rows[1].matches, []);
});

test('证据匹配按 UTF-8 体积分批，后续批次失败后可完整重试', async t => {
  const chunks = [{ id:1, start:1, end:1, text:'文书分片' }];
  const text = '证据'.repeat(1400);
  const regions = Array.from({ length:1100 }, (_, index) => ({ id:`r${index}`, text }));
  const caseFile = { id:'case', materials:[{ id:'m', regions }] };
  const received = [];
  let fail = true;
  globalThis.__TAURI__ = { core:{ async invoke(command, {payload}) {
    assert.equal(command, 'match_docling');
    assert.ok(Buffer.byteLength(payload, 'utf8') <= 8 * 1024 * 1024);
    const { evidence } = JSON.parse(payload);
    received.push(...evidence.map(region => region.regionId));
    if (fail && evidence.at(-1).regionId === regions.at(-1).id) {
      return JSON.stringify({ error:'匹配服务不可用' });
    }
    return JSON.stringify({ result:[{ chunk:chunks[0], matches:[] }] });
  } } };
  t.after(() => { delete globalThis.__TAURI__; });

  await assert.rejects(matchEvidence(caseFile, chunks), /匹配服务不可用/);
  assert.deepEqual(received, regions.map(region => region.id));
  fail = false;
  received.length = 0;
  assert.deepEqual(await matchEvidence(caseFile, chunks), [{ chunk:chunks[0], matches:[] }]);
  assert.deepEqual(received, regions.map(region => region.id));
});

test('材料超过 20 MiB 仍交给本机解析，超过 100 MiB 时在读取前拒绝', async t => {
  const size = 21 * 1024 * 1024;
  globalThis.__TAURI__ = { core: { async invoke(command, input) {
    assert.equal(command, 'process_docling_file');
    assert.equal(input.byteLength, size);
    return JSON.stringify({ result:{ parseRevision:1, coverage:{}, warnings:[], segments:[{
      id:'r1', text:'付款五万元', locator:{ page:1 },
    }] } });
  } } };
  t.after(() => { delete globalThis.__TAURI__; });

  const parsed = await parseMaterial({ id:'large', file:new File([new ArrayBuffer(size)], '大图.png') });
  assert.equal(parsed.status, 'ready');
  const oversize = { size:100 * 1024 * 1024 + 1, toBrowserFile() { assert.fail('超限文件不应读取'); } };
  assert.deepEqual(await parseMaterial({ id:'oversize', file:oversize }), {
    status:'error', error:'文件超过 100 MB。',
  });
});
