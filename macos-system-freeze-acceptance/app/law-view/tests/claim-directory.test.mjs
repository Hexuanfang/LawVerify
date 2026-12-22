import test from 'node:test';
import assert from 'node:assert/strict';
import {activeDirectoryIndex,claimDirectory,claimDirectoryRows,nextRiskRow} from '../src/lib/claim-directory.js';

function fixture(){
  const claim=(id,fragment,status,statement)=>({check_id:id,fragment_id:fragment,binding:`binding-${id}`,status,statement});
  const claims=[claim('done','one','SUPPORTED','已确认价款'),claim('conflict','one','CONTRADICTED','付款金额冲突'),
    claim('missing','two','MISSING_EVIDENCE','交货缺证'),claim('supported','two','SUPPORTED','合同约定')];
  return {demo:true,documents:[{id:'doc',sha256:'v'},{id:'other',sha256:'v2'},{id:'stale',sha256:'changed'},
    {id:'reference',reviewContext:{confirmed:true,caseDetails:{documentPurpose:'historical'}}}],materials:[{id:'bank',title:'回单'},{id:'contract',title:'合同'}],
    items:[{id:'i1',docId:'doc',fragmentId:'one',title:'价款及付款',text:'付款原文',section:'事实',status:'review',
      refs:[{id:'a',kind:'evidence',material:'bank',position:'第1页'},{id:'b',kind:'evidence',material:'contract',position:'第2页'}]},
    {id:'i2',docId:'doc',fragmentId:'two',title:'交货',text:'交货原文',section:'事实',status:'review',refs:[{id:'c',kind:'evidence',material:'contract'}]},
    {id:'i3',docId:'other',fragmentId:'three',title:'其他事实',status:'missing',refs:[]},
    {id:'i4',docId:'stale',fragmentId:'four',title:'旧证据',status:'pass',refs:[]},
    {id:'i5',docId:'reference',fragmentId:'five',title:'对照文书',status:'review',refs:[]}],
    harnessReceipts:{doc:{document:{sha256:'v'},scope:{index_generation:'g'},claimReview:{binding:{document_version:'v',index_generation:'g'},checks:claims},
      historyRunId:'run',claimDecisions:{done:{decision:'CONFIRMED',runId:'run',claimBinding:'binding-done',decisionId:'decision'}}},
      stale:{document:{sha256:'old'}}}};
}

test('problem view follows actual risk order and keeps confirmed and stale states distinct',()=>{
  const data=fixture();
  const result=claimDirectory(data,'doc','problem','all','',true);
  assert.deepEqual(result.groups.map(group=>group.title),['存在冲突','待处理','待核验','已确认']);
  assert.deepEqual(result.risks.map(row=>row.id),['conflict','missing','i3']);
  assert.equal(nextRiskRow(result.risks,'i1','done').id,'conflict');
  assert.equal(nextRiskRow(result.risks,'i1','conflict').id,'missing');
  assert.equal(nextRiskRow(result.risks,'i3').id,'conflict');
  assert.equal(result.all.find(row=>row.item.id==='i4').done,false);
  assert.equal(result.all.find(row=>row.item.id==='i4').label,'当前版本待核验');
});

test('search, filter and navigation share the exact visible set of independent claims',()=>{
  const data=fixture();
  const result=claimDirectory(data,'doc','doc','pending','  交货缺证  ',true);
  assert.deepEqual(result.groups.flatMap(group=>group.rows.map(row=>row.id)),['missing']);
  assert.deepEqual(result.navigation.map(row=>row.id),['missing']);
  assert.equal(activeDirectoryIndex(result.navigation,'i1','conflict'),-1);
  assert.equal(activeDirectoryIndex(result.navigation,'i2','missing'),0);
  const empty=claimDirectory(data,'doc','doc','done','交货缺证',true);
  assert.equal(empty.navigation.length,0);
  assert.equal(empty.groups.length,0);
  assert.deepEqual(claimDirectoryRows(data,'doc').map(row=>row.id),['done','conflict','missing','supported']);
});

test('material view preserves every source while navigation visits each claim once',()=>{
  const result=claimDirectory(fixture(),'doc','material','all','',true);
  assert.deepEqual(result.groups.map(group=>group.title),['回单','合同']);
  assert.deepEqual(result.groups[0].rows.map(row=>row.ref.id),['a','a']);
  assert.deepEqual(result.groups[1].rows.map(row=>row.id),['done','conflict','missing','supported']);
  assert.deepEqual(result.navigation.map(row=>row.id),['done','conflict','missing','supported']);
  assert.equal(result.navigation[1].ref.material,'bank');
});

test('changed confirmation binding and ordinary contradiction remain visible for review',()=>{
  const data=fixture();
  data.harnessReceipts.doc.claimDecisions.done.claimBinding='outdated';
  data.items[2].harnessResult={evidence:{claims:[{verdict:'CONTRADICTED'}]}};
  const result=claimDirectory(data,'doc','problem','pending','',true);
  assert.equal(result.all.find(row=>row.id==='done').done,false);
  assert.equal(result.all.find(row=>row.id==='i3').state,'error');
  assert.deepEqual(result.risks.map(row=>row.id),['conflict','i3','missing']);
});
