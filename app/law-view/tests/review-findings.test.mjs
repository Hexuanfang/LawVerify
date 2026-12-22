import test from 'node:test';
import assert from 'node:assert/strict';
import {caseDocuments} from '../src/lib/case-documents.js';
import {countReviewFindings,filterReviewFindings,reviewFindings} from '../src/lib/review-findings.js';

function scenario(checks,items,diagnostics=[]){
  const document={id:'doc',name:'当前稿.docx',sha256:'v1'};
  const receipt={document:{sha256:'v1'},scope:{index_generation:'g1'},historyRunId:'run',
    claimReview:{binding:{document_version:'v1',index_generation:'g1'},checks,diagnostics},claimDecisions:{}};
  return {documents:[document],items:items.map(item=>({docId:'doc',status:'review',...item})),harnessReceipts:{doc:receipt}};
}
const claim=(id,fragmentId,status,extra={})=>({check_id:id,fragment_id:fragmentId,binding:'binding',statement:`原文 ${id}`,
  anchors:[{start:0,end:4,quote:`原文 ${id}`}],status,dispatch_state:'ORDINARY_EXECUTED',source_results:[],...extra});
const item=(id,text,status)=>({id,fragmentId:id,text,title:text,harnessResult:{conclusion:{status}}});
const findings=record=>reviewFindings(record,caseDocuments(record,false));

test('a supported independent claim cannot conceal unfinished fragment scope or an unmapped claim',()=>{
  const record=scenario([claim('a','f1','SUPPORTED'),claim('b','missing','SUPPORTED')],
    [item('f1','原文 a','INCOMPLETE')]);
  const results=findings(record);
  assert.equal(results.find(row=>row.claimId==='a').category,'supported');
  assert.equal(results.filter(row=>row.category==='incomplete').length,2);
  assert.equal(results.filter(row=>row.category==='supported').length,1);
  assert.equal(results.find(row=>row.category==='incomplete'&&row.itemId==='f1').title,'原文 a');
});

test('legal failure linked to a claim is counted once and detailed, other unverified citations remain visible',()=>{
  const row=item('f1','原文 a','INCOMPLETE');
  row.harnessResult.legal_references={items:[
    {citation_id:'legal-1',status:'INCOMPLETE',identity:{name:'示例法',provision:'第一条'},verification:{source_status:'RATE_LIMITED'}},
    {citation_id:'legal-2',status:'REVIEW_REQUIRED',identity:{name:'另一法规',provision:'第二条'},verification:{source_status:'LOCATED',citation:{status:'MISMATCH'}}},
  ],issues:[{citation_id:'legal-1',code:'RATE_LIMITED'}]};
  const record=scenario([claim('a','f1','NEEDS_REVIEW',{source_results:[{source_kind:'STATUTE',required:true,status:'NEEDS_REVIEW'}],
    result_refs:[{kind:'LEGAL_REFERENCE',result_id:'legal-1',fragment_id:'f1'}]})],[row]);
  const legal=findings(record).filter(row=>row.category==='legal');
  assert.equal(legal.length,2);
  assert.match(legal.find(row=>row.claimId==='a').detail,/额度受限/);
  assert.match(legal.find(row=>!row.claimId).title,/另一法规/);
});

test('stale binding or unconfirmed current context never display historical support as current',()=>{
  const record=scenario([claim('a','f1','SUPPORTED')],[item('f1','原文 a','ALL_CHECKED_SUPPORTED')]);
  record.harnessReceipts.doc.claimReview.binding.index_generation='old';
  assert.deepEqual(findings(record).map(row=>row.category),['incomplete']);
  record.harnessReceipts.doc.claimReview.binding.index_generation='g1';
  record.documents[0].reviewContext={claimConfirmationPending:true};
  assert.deepEqual(findings(record).map(row=>row.category),['incomplete']);
});

test('manual passes do not invent machine support and document ordering follows original fragments',()=>{
  const confirmed={id:'f1',fragmentId:'f1',text:'人工核对',status:'pass'};
  const record=scenario([claim('b','f2','SUPPORTED')],[confirmed,item('f2','原文 b','ALL_CHECKED_SUPPORTED')]);
  const results=findings(record);
  assert.equal(countReviewFindings(results).confirmed,1);
  assert.deepEqual(filterReviewFindings(results,'all','document').map(row=>row.itemId),['f1','f2']);
});
