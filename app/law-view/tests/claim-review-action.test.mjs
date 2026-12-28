import assert from 'node:assert/strict';
import test from 'node:test';
import {claimExecutionLabel,claimReviewAction} from '../src/lib/claim-review-action.js';
import {reviewReceiptMessage} from '../src/lib/harness.js';
import {historySources} from '../src/lib/review-history.js';

const entry={fragment_id:'b2',statement:'答辩人（被告）：陈某甲',status:'NEEDS_REVIEW',
  anchors:[{quote:'答辩人（被告）：陈某甲'}],dispatch_state:'NOT_EXECUTED',reason:'CLAIM_RESULT_MISSING',
  source_results:[{source_kind:'CASE_EVIDENCE',status:'NEEDS_REVIEW',required:false}]};
const executed={fragment_id:'b2',dispatch_state:'ORDINARY_EXECUTED',status:'NEEDS_REVIEW'};

test('区分自动补核、普通执行、复用与未执行',()=>{
  assert.equal(claimExecutionLabel({...executed,supplement:{assessment_complete:true}}),'已自动补核');
  assert.equal(claimExecutionLabel(executed),'普通核验 · 已执行');
  assert.equal(claimExecutionLabel({...executed,alignment:{reused:true}}),'已复用比对结果');
  assert.equal(claimExecutionLabel({...entry,alignment:{reused:true}}),'未执行');
});

test('自动比对后只要求处理实际差异，保留冲突优先级',()=>{
  assert.equal(claimReviewAction({...executed,reason:'LEGAL_APPLICATION_REVIEW'}).label,'查看引文出处');
  assert.equal(claimReviewAction({...executed,reason:'CLAIM_PARTIAL_MATCH'}).label,'对照关联证据');
  assert.equal(claimReviewAction({...executed,status:'CONTRADICTED',reason:'CLAIM_PARTIAL_MATCH'}).id,'edit');
  assert.equal(claimReviewAction({...entry,reason:'CLAIM_SCOPE_DIFFERENT'}).id,'prepare');
  assert.equal(claimReviewAction({...entry,reason:'CLAIM_ALIGNMENT_INCOMPLETE'}).id,'retry');
});

test('自动补核区分证据缺口和冲突，审阅历史可以回看依据',()=>{
  const ref={evidence_id:'doc1',quote:'转账记录'};
  const claim={...executed,reason:'CLAIM_SUPPLEMENT_REVIEW',supplement:{assessment_complete:true,references:[ref]}};
  assert.equal(claimReviewAction(claim).id,'compare');
  assert.equal(claimReviewAction({...claim,reason:'CLAIM_SUPPLEMENT_GAP'}).id,'supplement');
  assert.equal(claimReviewAction({...claim,status:'CONTRADICTED',reason:'CLAIM_SUPPLEMENT_CONFLICT'}).id,'edit');
  assert.deepEqual(historySources({receipt:{items:[]}},claim).references,[ref]);
  const message=reviewReceiptMessage({summary:{complete:true},claim_review:{status:'PARTIAL',checks:[claim]}});
  assert.match(message,/已自动补核 1 项/);
  assert.doesNotMatch(message,/已关联|核验已完成/);
});

test('段落已返回时说明未匹配的原因，拆解未通过的主张回到核对主张',()=>{
  const result={evidence:{claims:[{quote:entry.statement,statement:'陈某甲是本案的答辩人及被告'}]}};
  const action=claimReviewAction(entry,result);
  assert.equal(action.label,'补充核验');
  assert.match(action.reason,/表述/);
  const blocked={...entry,reason:'D5_CHECK_NOT_RELEASED'};
  assert.equal(claimReviewAction(blocked,result).label,'核对主张');
  assert.equal(claimReviewAction({...entry,fragment_id:null}).id,'prepare');
  const message=reviewReceiptMessage({summary:{complete:true},claim_review:{status:'PARTIAL',checks:[entry,blocked]}});
  assert.match(message,/1 项拆解待复核，1 项未匹配到结果/);
  assert.doesNotMatch(message,/核验已完成/);
});

test('未执行、失败、冲突、缺证、支持和撤销分别使用对应操作',()=>{
  assert.equal(claimReviewAction(entry,{conclusion:{status:'INCOMPLETE'}}).label,'重试核验');
  assert.equal(claimReviewAction({...entry,status:'INCOMPLETE'}).id,'retry');
  assert.equal(claimReviewAction({...executed,status:'CONTRADICTED'}).label,'修订本句');
  assert.equal(claimReviewAction({...executed,status:'MISSING_EVIDENCE'}).label,'补充凭证');
  assert.equal(claimReviewAction(executed).label,'定向重核');
  assert.equal(claimReviewAction({...executed,status:'SUPPORTED'}).id,'confirm');
  assert.equal(claimReviewAction({...entry,status:'SUPPORTED'}).id,'complete');
  assert.equal(claimReviewAction({...executed,status:'SUPPORTED'},null,true).id,'reopen');
});
