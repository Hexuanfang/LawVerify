import assert from 'node:assert/strict';
import test from 'node:test';
import { caseLegalSources, citationKind, legalChunkId, legalCitationMetadata, legalSourcesForChunk, matchesReviewSource } from '../../../app/src/features/workspace/legal-review.mjs';
import { mergeLegalSearchUpdates, prepareLegalSearch } from '../../../app/src/services/local-api/legal-search.mjs';

test('旧案卷复用已查法条，逐条回写并只续查暂停的引文', () => {
  const chunks = [{ id:1, start:1, end:1, text:'《民法典》第九百六十八条、第969条、第972条' }];
  const regulation = '中华人民共和国民法典';
  const references = [968, 969, 972].map(number => {
    const article = `第${number}条`;
    return { key:`《${regulation}》${article}`, regulation, article, references:[article] };
  });
  const before = { chunks, legalSources:{ 1:{
    statute:{ state:'ready', tool:'yuandian_search_legal_articles',
      query:{ regulation_name:regulation, keyword:'第九百六十八条' }, sources:[{ id:'968', kind:'statute' }] },
    case:{ state:'skipped' },
  } } };
  const original = prepareLegalSearch(before, chunks);
  const key = `《${regulation}》第九百六十八条`;
  assert.deepEqual(original.completedArticles, [key]);
  assert.deepEqual(original.completed, { 1:{ statute:true, case:true } });
  const plan = { chunkId:1, kind:'statute',
    articles:[{ ...references[0], reuseKey:key }, references[1], references[2]] };
  const outcome = (index, state, sources, requestId) =>
    ({ chunkId:1, kind:'statute', articleKey:references[index].key, state, sources, requestId });
  const partial = mergeLegalSearchUpdates(original.retained, [
    plan, outcome(1, 'unknown', undefined, 'unknown-payment'), outcome(2, 'paused'),
  ], original.reusable);
  assert.deepEqual(partial[1].statute.articles.map(article => article.state), ['ready', 'unknown', 'paused']);
  assert.equal(partial[1].statute.articles[1].requestId, 'unknown-payment');
  assert.deepEqual(legalSourcesForChunk({ legalSources:partial }, 1).map(source => source.id), ['968']);
  assert.equal(partial[1].case.state, 'skipped');
  assert.equal(before.legalSources[1].statute.articles, undefined);

  const restored = { chunks, legalSources:JSON.parse(JSON.stringify(partial)) };
  const retry = prepareLegalSearch(restored, chunks);
  assert.deepEqual(retry.completedArticles, [references[0].key, references[1].key]);
  assert.deepEqual(retry.completed, { 1:{ case:true } });
  const resumed = mergeLegalSearchUpdates(retry.retained, [{
    ...plan, articles:[{ ...references[0], reuseKey:references[0].key },
      { ...references[1], reuseKey:references[1].key }, references[2]],
  }, outcome(2, 'ready', [{ id:'972', kind:'statute' }])], retry.reusable);
  assert.deepEqual(legalSourcesForChunk({ legalSources:resumed }, 1).map(source => source.id), ['968', '972']);
  assert.equal(resumed[1].statute.articles[1].requestId, 'unknown-payment');
  assert.deepEqual(prepareLegalSearch(restored, [{ ...chunks[0], text:'已更新' }]).completedArticles, []);
});

test('筛选匹配必要来源和实际出处，候选不改变筛选及判定', () => {
  const block = { id:'p', chunkId:5, label:'证据出处', status:'miss', text:'同一正文块', candidates:[{ kind:'case' }] };
  assert.ok(matchesReviewSource(block,[{ material:'m' }],'material'));
  assert.ok(matchesReviewSource(block,[{ kind:'statute' }],'statute'));
  assert.ok(!matchesReviewSource(block,[{ material:'m' }],'case'));
  assert.equal(block.status,'miss');
  assert.equal(block.label,'证据出处');
});

test('重新检索时复用命中和扣点待确认的引文，允许再次检索精确空结果', () => {
  const chunks = [{ id:1, start:1, end:1, text:'同块三条引文' }];
  const articles = [
    { key:'《民法典》第968条', state:'ready' },
    { key:'《中华人民共和国合伙企业法》第16条', state:'empty' },
    { key:'《中华人民共和国民事诉讼法》第68条', state:'unknown' },
  ];
  const baseline = { chunks, legalSources:{ 1:{ statute:{ state:'ready',articles }, case:{ state:'empty' } } } };
  const search = prepareLegalSearch(baseline,chunks);
  assert.deepEqual(search.completedArticles,[articles[0].key,articles[2].key]);
  assert.deepEqual(search.completed,{ 1:{ case:true } });
  assert.equal(search.retained[1].statute.articles[1].state,'empty');
});

test('支持原型所需来源、块内元素和真实引用，排除不相干的来源', () => {
  const item = { id:'law', chunkId:1, type:'E-LAW', requiredSources:['l2'] };
  assert.ok(matchesReviewSource(item,[],'statute'));
  assert.ok(!matchesReviewSource(item,[],'case'));
  assert.ok(matchesReviewSource({ elementChecks:[{ type:'E-CASE' }] },[],'case'));
  assert.ok(!matchesReviewSource({ src:'l0', type:'E-SUBJ', requiredSources:[] },[],'material'));
});

test('来源类型决定出处字段，案件材料不进入法源抽屉', () => {
  assert.equal(citationKind({kind:'statute'}),'statute');
  assert.equal(citationKind({kind:'case'}),'case');
  assert.equal(citationKind({kind:'statute',material:'m'}),undefined);
  assert.deepEqual(legalCitationMetadata({ location:'第一条', court:'忽略', date:'2021-01-01', level:'现行有效' },'statute'),
    ['第一条','现行有效','2021-01-01 施行']);
  assert.deepEqual(legalCitationMetadata({ location:'案号', court:'法院', date:'2021-08-12' },'case'),['案号','法院','2021-08-12']);
});

test('法源随当前分片显示，即使材料匹配未返回该分片也可查看', () => {
  const item = { chunk:{id:6}, status:'miss' };
  const statute = { id:'statute-1', name:'民法典', location:'第一条', kind:'statute' };
  const precedent = { id:'case-1', name:'民间借贷纠纷' };
  const doc = { legalSources:{
    6:{ statute:{ sources:[statute,statute] }, case:{ sources:[precedent] } },
    7:{ case:{ sources:[{...precedent,id:'case-2'}] } },
  } };
  assert.deepEqual(legalSourcesForChunk(doc,legalChunkId(item)),[statute,{...precedent,kind:'case'}]);
  assert.deepEqual(legalSourcesForChunk(doc,6,'statute'),[statute]);
  assert.deepEqual(legalSourcesForChunk(doc,6,'material'),[]);
  assert.deepEqual(legalSourcesForChunk(doc,8),[]);
  assert.equal(item.status,'miss');
});

test('案件法源按来源和版本去重，保留跨文书关联和旧文书人工出处', () => {
  const statute = { id:'law-id', kind:'statute', name:'民法典', location:'第一条', version:'current' };
  const previous = { ...statute, version:'previous' };
  const precedent = { id:'law-id', kind:'case', name:'民间借贷纠纷' };
  const manual = { name:'（2021）京01民终1234号', loc:'裁判理由' };
  const docs = [{ id:'one', title:'起诉状', chunks:[{id:1},{id:2}],
    items:[{ id:'a', chunkId:1, sources:[statute] }, { id:'b', chunk:{id:2} }],
    legalSources:{
      1:{ statute:{ sources:[statute] }, case:{ sources:[precedent] } },
      2:{ statute:{ sources:[previous] } },
      3:{ case:{ sources:[{ ...precedent,id:'obsolete' }] } },
    },
  }, { id:'two', title:'答辩状', chunks:[{id:1}], items:[{ id:'a', chunkId:1 }],
    legalSources:{ 1:{ statute:{ sources:[statute] } } },
  }, { id:'old', title:'旧文书', items:[{ id:'x', type:'E-CASE', sources:[manual,{ material:'attachment' }] }] }];
  const entries = caseLegalSources(docs,(_doc,item) => item.sources ?? []);
  assert.deepEqual(entries.statute.map(({source}) => source.version),['current','previous']);
  assert.deepEqual([...entries.statute[0].references.values()].map(row => [row.documentTitle,row.item.id,!!row.confirmed]),
    [['起诉状','a',true],['答辩状','a',false]]);
  assert.deepEqual(entries.case.map(({source}) => source.name),[precedent.name,manual.name]);
  assert.equal([...entries.case[1].references.values()][0].confirmed,true);
});
