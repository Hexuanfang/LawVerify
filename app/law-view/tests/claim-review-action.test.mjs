import assert from 'node:assert/strict';
import test from 'node:test';
import {claimExecutionLabel,claimReviewAction} from '../src/lib/claim-review-action.js';
import {pendingEvidenceCompletion,reviewReceiptMessage} from '../src/lib/harness.js';
import {historySources} from '../src/lib/review-history.js';

const entry={fragment_id:'b2',statement:'答辩人（被告）：陈某甲',status:'NEEDS_REVIEW',
  anchors:[{quote:'答辩人（被告）：陈某甲'}],dispatch_state:'NOT_EXECUTED',reason:'CLAIM_RESULT_MISSING',
  source_results:[{source_kind:'CASE_EVIDENCE',status:'NEEDS_REVIEW',required:false}]};
const executed={fragment_id:'b2',dispatch_state:'ORDINARY_EXECUTED',status:'NEEDS_REVIEW'};

test('仅为本版本获批且未补核的范围不一致项提供续跑',()=>{
  const approval={binding:'same',decision:'approved'};
  const doc={id:'d',sha256:'abc',reviewContext:{confirmed:true,modelTransfer:true,claimApproval:{c:approval}}};
  const row={check_id:'c',binding:'same',alignment:{relation:'NONE'},reason:'CLAIM_SCOPE_DIFFERENT'};
  const receipt={historyRunId:'run',document:{sha256:'abc'},claimReview:{checks:[row]}};
  const rec={items:[],harnessReceipts:{d:receipt}};
  assert.equal(pendingEvidenceCompletion(rec,doc),true);
  for(const [obj,key,value] of [[approval,'decision','deferred'],[approval,'binding','other'],[doc,'sha256','other'],
      [receipt,'historyRunId',null],[doc.reviewContext,'modelTransfer',false],[row,'supplement',{}],[row.alignment,'blocked',true]]){
    const saved=obj[key];obj[key]=value;
    assert.equal(pendingEvidenceCompletion(rec,doc),false);
    obj[key]=saved;
  }
});

test('拆解、同段冲突及范围不一致分别显示实际原因',()=>{
  const action=claimReviewAction({...entry,reason:'D5_CHECK_NOT_RELEASED',release_gap:'WRONG_CATEGORY'});
  assert.match(action.reason,/分类/);
  assert.equal(action.id,'prepare');
  const cross={...entry,source_results:[{required:true,reason:'PROCEDURE_TARGET_NOT_UNIQUELY_LOCATED'}]};
  const conflict=claimReviewAction(cross,{evidence:{claims:[{verdict:'CONFLICT'}]}});
  assert.equal(conflict.label,'查看冲突');
  assert.match(conflict.hint,/原诉请/);
  const scope={...entry,alignment:{relation:'NONE'},reason:'CLAIM_SCOPE_DIFFERENT'};
  assert.match(claimExecutionLabel(scope),/已比对/);
  assert.match(reviewReceiptMessage({summary:{complete:true},claim_review:{checks:[cross,scope]}}),/1 项比对范围不一致，1 项待定位对照文书/);
});

test('按同段证据分流，不把段落结论当作主张结论，失效时才建议重核',()=>{
  const ref=relation=>({kind:'evidence',source:{relation}});
  const compare=(...refs)=>claimReviewAction(entry,null,false,refs);
  assert.equal(compare(ref('SUPPORT')).label,'核对证据');
  assert.equal(compare(ref('CONTEXT')).label,'查看证据缺口');
  assert.equal(compare(ref('SUPPORT'),ref('OPPOSE')).label,'查看冲突');
  assert.equal(compare(ref('OPPOSE')).statusLabel,'同段有反证');
  assert.equal(compare({...ref('SUPPORT'),source:{status:'CANDIDATE_ONLY'}}).id,'prepare');
  assert.equal(claimReviewAction({...entry,reason:'REFERENCE_REVALIDATION_FAILED'}).id,'recheck');
  assert.equal(claimReviewAction({...entry,reason:'D5_CHECK_NOT_RELEASED'},null,false,[ref('OPPOSE')]).id,'prepare');
});

test('区分自动补核、普通执行、复用与未执行',()=>{
  assert.equal(claimExecutionLabel({...executed,supplement:{assessment_complete:true}}),'已自动补核');
  assert.equal(claimExecutionLabel(executed),'普通核验 · 已执行');
  assert.equal(claimExecutionLabel({...executed,alignment:{reused:true}}),'已复用比对结果');
  assert.equal(claimExecutionLabel({...entry,alignment:{reused:true}}),'未执行');
});

test('自动比对后只要求处理实际差异，保留冲突优先级',()=>{
  assert.equal(claimReviewAction({...executed,reason:'LEGAL_APPLICATION_REVIEW'}).label,'查看引文出处');
  assert.equal(claimReviewAction({...executed,reason:'CLAIM_PARTIAL_MATCH'}).label,'核对证据');
  assert.equal(claimReviewAction({...executed,status:'CONTRADICTED',reason:'CLAIM_PARTIAL_MATCH'}).id,'compare');
  assert.equal(claimReviewAction({...entry,reason:'CLAIM_SCOPE_DIFFERENT'}).id,'prepare');
  assert.equal(claimReviewAction({...entry,reason:'CLAIM_ALIGNMENT_INCOMPLETE'}).id,'prepare');
});

test('自动补核区分证据缺口和冲突，审阅历史可以回看依据',()=>{
  const ref={evidence_id:'doc1',quote:'转账记录'};
  const claim={...executed,reason:'CLAIM_SUPPLEMENT_REVIEW',supplement:{assessment_complete:true,references:[ref]}};
  assert.equal(claimReviewAction(claim).id,'compare');
  assert.equal(claimReviewAction({...claim,reason:'CLAIM_SUPPLEMENT_GAP'}).id,'supplement');
  assert.equal(claimReviewAction({...claim,status:'CONTRADICTED',reason:'CLAIM_SUPPLEMENT_CONFLICT'}).id,'compare');
  assert.deepEqual(historySources({receipt:{items:[]}},claim).references,[ref]);
  const message=reviewReceiptMessage({summary:{complete:true},claim_review:{status:'PARTIAL',checks:[claim]}});
  assert.match(message,/已自动补核 1 项/);
  assert.doesNotMatch(message,/已关联|核验已完成/);
});

test('段落已返回时说明未匹配的原因，拆解未通过的主张回到核对主张',()=>{
  const result={evidence:{claims:[{quote:entry.statement,verdict:'SUPPORTED',statement:'陈某甲是本案的答辩人及被告'}]}};
  const action=claimReviewAction(entry,result);
  assert.equal(action.label,'核对证据');
  assert.match(action.reason,/表述/);
  const blocked={...entry,reason:'D5_CHECK_NOT_RELEASED'};
  assert.equal(claimReviewAction(blocked,result).label,'核对主张');
  assert.equal(claimReviewAction({...entry,fragment_id:null}).id,'prepare');
  const message=reviewReceiptMessage({summary:{complete:true},claim_review:{status:'PARTIAL',checks:[entry,blocked]}});
  assert.match(message,/1 项拆解待复核，1 项未匹配到结果/);
  assert.doesNotMatch(message,/核验已完成/);
});

test('未执行、失败、冲突、缺证、支持和撤销分别使用对应操作',()=>{
  assert.equal(claimReviewAction(entry,{conclusion:{status:'INCOMPLETE'}}).label,'继续核验');
  assert.equal(claimReviewAction({...entry,status:'INCOMPLETE'}).id,'prepare');
  assert.equal(claimReviewAction({...executed,status:'CONTRADICTED'}).label,'查看冲突');
  assert.equal(claimReviewAction({...executed,status:'MISSING_EVIDENCE'}).label,'补充凭证');
  assert.equal(claimReviewAction(executed).label,'核对主张');
  assert.equal(claimReviewAction({...executed,status:'SUPPORTED'}).id,'confirm');
  assert.equal(claimReviewAction({...entry,status:'SUPPORTED'}).id,'prepare');
  assert.equal(claimReviewAction({...executed,status:'SUPPORTED'},null,true).id,'reopen');
});
