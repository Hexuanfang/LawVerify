import assert from 'node:assert/strict';
import test from 'node:test';
import {claimReferences,evidenceLabel,nextCitation,referenceScope} from '../src/lib/review-references.js';
import {claimReviewAction} from '../src/lib/claim-review-action.js';

const support={id:'r1',kind:'evidence',source:{evidence_id:'e1',relation:'SUPPORT'}};
const oppose={id:'r2',kind:'evidence',source:{evidence_id:'e2',relation:'OPPOSE'}};
const candidate={id:'r3',kind:'evidence',source:{evidence_id:'e3',status:'CANDIDATE_ONLY'}};
const law={id:'l1',kind:'law'},precedent={id:'c1',kind:'case',material:'file'};
const refs=[support,law,candidate,precedent,oppose];

test('页签隔离证据和法源，关联了原件的案例仍然是案例',()=>{
  for(const kind of [undefined,'all','evidence'])assert.deepEqual(referenceScope(refs,kind),[support,candidate,oppose]);
  for(const kind of ['law','case'])assert.deepEqual(referenceScope(refs,kind),[law,precedent]);
  assert.deepEqual(referenceScope([candidate],'law'),[]);
  assert.deepEqual(referenceScope([law],'evidence'),[]);
});

test('本项无引用时保留同段反证、支持证据和单独的待核候选',()=>{
  const groups=claimReferences(refs,{source_results:[{reference_ids:[]}]});
  assert.deepEqual(groups,{direct:[],segment:[oppose,support],candidates:[candidate],legal:[]});
  assert.deepEqual([...groups.segment,candidate].map(evidenceLabel),['反证','支持证据','候选材料']);
  assert.equal(evidenceLabel({source:{relation:'CONTEXT'}}),'背景材料');
});

test('独立主张与自动补核来源只出现一次，候选不能成为直接依据',()=>{
  const claim={source_results:[{reference_ids:['e1','e3']}],supplement:{references:[{evidence_id:'e2'}]},
    result_refs:[{kind:'LEGAL_REFERENCE',result_id:'l1'}]};
  assert.deepEqual(claimReferences(refs,claim),{direct:[oppose,support],segment:[],candidates:[candidate],legal:[law]});
});

test('核对引用能从已确认的证据切到待核法源',()=>{
  assert.deepEqual(nextCitation({refs:[support,law],confirmedRefs:['r1']}),{kind:'law',refId:'l1'});
  assert.deepEqual(nextCitation({refs:[law,{...oppose,risk:true}]}),{kind:'evidence',refId:'r2'});
});

test('主体、法源和事实按实际执行状态分流，并显示中断原因',()=>{
  for(const element_type of ['E-SUBJ','E-LAW','E-FACT']){
    const claim={fragment_id:'b2',element_type,dispatch_state:'NOT_EXECUTED',reason:'CLAIM_RESULT_MISSING'};
    const result={conclusion:{status:'INCOMPLETE'},evidence:{issues:[{code:'NETWORK_ERROR'}]}};
    const retry=claimReviewAction(claim,result);
    assert.equal(retry.id,'resume');
    assert.match(retry.reason,/云端响应未完整返回/);
    assert.equal(claimReviewAction(claim,{conclusion:{status:'REVIEW_REQUIRED'}}).id,'prepare');
    assert.equal(claimReviewAction({...claim,reason:'LEGAL_APPLICATION_REVIEW',dispatch_state:'ORDINARY_EXECUTED'}).id,'legal');
  }
});
