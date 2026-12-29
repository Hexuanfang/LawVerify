import test from 'node:test';
import assert from 'node:assert/strict';
import {compareReviewHistory,historySources,reviewHistoryList,reviewHistoryDetail} from '../src/lib/review-history.js';

const summary={run_id:'first',document_id:'draft',revision:1,document_sha256:'hash',status:'PARTIAL'};
const claim={check_id:'c',statement:'甲付款',fragment_id:'b',anchors:[{origin:'WORKING_DOCUMENT',block_id:'b',start:0,end:3,quote:'甲付款'}],
  result_refs:[{kind:'EVIDENCE_CLAIM',fragment_id:'b',result_id:'x'}],source_results:[]};
const record={...summary,case_id:'case',receipt:{document:{sha256:'hash'},claim_review:{checks:[claim]},items:[
  {fragment_id:'b',result:{evidence:{claims:[{claim_id:'x',references:[{evidence_id:'a'}]},{claim_id:'y',references:[{evidence_id:'b'}]}]}}},
]}};

test('只读列表按文书隔离，按需取详情并复核身份及权限',async()=>{
  const calls=[];
  const original=globalThis.__TAURI__;
  let detail=record;
  globalThis.__TAURI__={core:{invoke:async(_,input)=>{
    const request=JSON.parse(input.payload);
    calls.push(request);
    if(request.op==='listEvidenceReviews')return JSON.stringify({result:[summary,{...summary,document_id:'other'},{run_id:'broken',status:'INVALID'}]});
    return JSON.stringify(detail?{result:detail}:{error:'当前案卷已缩小历史核验所用材料的授权范围。'});
  }}};
  try{
    const rows=await reviewHistoryList('case','draft');
    assert.deepEqual(rows.map(row=>row.run_id),['first','broken']);
    assert.equal(calls.length,1);
    await assert.rejects(reviewHistoryDetail('case','draft',rows[1]),/不可用/);
    assert.equal(calls.length,1);
    assert.deepEqual(await reviewHistoryDetail('case','draft',summary),record);
    detail={...record,case_id:'other'};
    await assert.rejects(reviewHistoryDetail('case','draft',summary),/不符/);
    for(const invalid of [{items:[null]},{claim_review:{checks:[null]}},{claim_review:{checks:[{anchors:[null]}]}}]){
      detail={...record,receipt:{...record.receipt,...invalid}};
      await assert.rejects(reviewHistoryDetail('case','draft',summary),/不符/);
    }
    detail={...record,receipt:{...record.receipt}};
    delete detail.receipt.claim_review;
    assert.deepEqual(await reviewHistoryDetail('case','draft',summary),detail);
    detail=null;
    await assert.rejects(reviewHistoryDetail('case','draft',summary),/缩小/);
    assert.deepEqual(calls.map(x=>x.op),['listEvidenceReviews',...Array(7).fill('getEvidenceReview')]);
  }finally{
    if(original)globalThis.__TAURI__=original;
    else delete globalThis.__TAURI__;
  }
});

test('同一稿件的相同主张可对照，重复或变化的原文留待重新核对',()=>{
  const changed={...claim,binding:'new',status:'SUPPORTED'};
  const next={...record,run_id:'next',receipt:{...record.receipt,claim_review:{checks:[changed]}}};
  assert.equal(compareReviewHistory(record,next).matched.length,1);
  assert.deepEqual(historySources(record,claim).references,[{evidence_id:'a'}]);
  assert.equal(compareReviewHistory(record,{...next,document_sha256:'other'}).matched.length,0);
  next.receipt.claim_review.checks.push(changed);
  assert.equal(compareReviewHistory(record,next).unmatched.length,3);
  assert.throws(()=>compareReviewHistory(record,{...next,case_id:'other'}),/不同文书/);
});
