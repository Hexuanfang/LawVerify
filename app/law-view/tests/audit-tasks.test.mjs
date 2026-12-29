import test from 'node:test';
import assert from 'node:assert/strict';
import { importHarnessReceipt, recordClaimDecision, claimReviewReady } from '../src/lib/harness.js';
import { taskOverview } from '../src/lib/audit-tasks.js';
import { registerSupplementTask } from '../src/lib/supplement-tasks.js';

function receipt(){
  const checks=['反证主张','缺证主张'].map((quote,index)=>({
    check_id:'c'+index,binding:'b'+index,fragment_id:'f',statement:quote,
    anchors:[{quote}],source_results:[],status:index?'MISSING_EVIDENCE':'CONTRADICTED'
  }));
  return {document:{sha256:'doc'},scope:{index_generation:'g'},history_run_id:'run',summary:{complete:true},
    items:[{fragment_id:'f',text:'反证主张，缺证主张。',result:{conclusion:{status:'REVIEW_REQUIRED'},evidence:{claims:[]}}}],
    claim_review:{schema_version:1,binding:{document_version:'doc',index_generation:'g'},checks},
    recheck:{tasks:checks.map(({check_id,fragment_id,anchors},i)=>({check_id,fragment_id,anchors,action:i?'SUPPLEMENT':'REVIEW_CONFLICT'})),uncovered:[]}};
}
const initial=()=>({documents:[{id:'d',file:{hash:'doc'}}],materials:[],items:[]});

test('同段反证和补证分别定位，登记意见不能解除导出门禁，补证不重复计数',()=>{
  const input=receipt();
  let record=importHarnessReceipt(input,initial(),'d','doc');
  const {audit,count}=taskOverview(record);
  assert.equal(count,1);
  assert.equal(taskOverview(record).reviewCount,1);
  assert.deepEqual(audit.map(row=>row.claim.check_id),['c0','c1']);
  record=recordClaimDecision(record,'d',audit[0].claim,{run_id:'run',decision_id:'a',checkId:'c0',targetType:'CLAIM',claimBinding:'b0',decision:'NEEDS_REVIEW',reason:'金额冲突'});
  assert.equal(taskOverview(record).audit[0].reviewed,true);
  assert.equal(claimReviewReady(record,'d'),false);
  record=registerSupplementTask(record,audit[1].item,audit[1].claim,{requirement:'流水',newMaterials:[{id:'m',status:'ready',regions:[{text:'流水'}]}]});
  const updated=taskOverview(JSON.parse(JSON.stringify(record)));
  assert.equal(updated.count,1);
  assert.equal(updated.rows[0].state,'recheck');
  assert.equal(updated.reviewCount,0);
  assert.equal(updated.recheckCount,1);
  assert.ok(updated.audit.every(row=>row.stale));
  assert.equal(updated.audit[1].supplement.claimId,'c1');
});

test('错位锚点与重复任务不可直接操作，旧回执及新一轮无任务时不沿用历史任务',()=>{
  const input=receipt();
  input.recheck.tasks[0].anchors=[{quote:'缺证主张'}];
  input.recheck.tasks.push({...input.recheck.tasks[1]});
  const record=importHarnessReceipt(input,initial(),'d','doc');
  assert.deepEqual(taskOverview(record).audit.map(row=>row.claim),[null,null]);
  delete input.recheck;
  assert.equal(taskOverview(importHarnessReceipt(input,record,'d','doc')).audit.length,0);
});
