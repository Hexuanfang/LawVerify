import test from 'node:test';
import assert from 'node:assert/strict';
import { caseDocuments, caseProcedureLabel, documentWorkAction, workflowSteps } from '../src/lib/case-documents.js';

test('案件程序与立场兼容旧案卷英文枚举和缺失值',()=>{
  const record={stage:'first_instance',side:'plaintiff'};
  assert.equal(caseProcedureLabel(record),'民事一审 · 原告');
  assert.deepEqual(record,{stage:'first_instance',side:'plaintiff'});
  assert.equal(caseProcedureLabel({stage:'second_instance',side:'DEFENDANT'}),'民事二审 · 被告');
  assert.equal(caseProcedureLabel({stage:'final_award',side:'respondent'}),'商事仲裁 · 被申请人');
  assert.equal(caseProcedureLabel({stage:'民事一审',side:'第三人'}),'民事一审 · 第三人');
  assert.equal(caseProcedureLabel({side:'plaintiff'}),'程序待确认 · 原告');
  assert.equal(caseProcedureLabel({stage:'unknown',side:'unknown_role'}),'程序待确认 · 立场待确认');
});

test('multi-document list reflects each document, current versions and reference purpose',()=>{
  const record={documents:[{id:'new',sha256:'new'},{id:'partial',sha256:'p',phase:'awaiting'},{id:'review',sha256:'r'},{id:'done',sha256:'d'},{id:'reference',reviewContext:{confirmed:true,caseDetails:{documentPurpose:'historical'}}}],
    items:[{docId:'partial',status:'pass'},{docId:'review',status:'review'},{docId:'done',status:'pass'}],
    harnessReceipts:{partial:{document:{sha256:'p'}},review:{document:{sha256:'r'}},done:{document:{sha256:'d'}}}};
  assert.deepEqual(caseDocuments(record,true).map(row=>row.state),['machine','machine','review','complete','reference']);
  assert.equal(caseDocuments(record,true)[1].stale,true);
  assert.equal(caseDocuments(record,false)[3].counts.done,1);
});

test('closed fragments do not imply claim completion and a changed version hides old confirmations',()=>{
  const claim={check_id:'c',binding:'binding',status:'SUPPORTED',fragment_id:'f',anchors:[{quote:'原文'}]};
  const record={documents:[{id:'doc',sha256:'v'}],items:[{docId:'doc',fragmentId:'f',text:'原文',status:'pass'}],
    harnessReceipts:{doc:{document:{sha256:'v'},scope:{index_generation:'g'},coverage:{status:'COMPLETE'},historyRunId:'run',
      claimReview:{schema_version:1,status:'COMPLETE',binding:{document_version:'v',index_generation:'g'},checks:[claim]},claimDecisions:{}}}};
  assert.equal(caseDocuments(record,true)[0].state,'review');
  record.harnessReceipts.doc.claimDecisions.c={decision:'CONFIRMED',runId:'run',claimBinding:'binding',decisionId:'decision'};
  assert.equal(caseDocuments(record,true)[0].state,'complete');
  record.harnessReceipts.doc.claimReview.binding.index_generation='old';
  assert.equal(caseDocuments(record,false)[0].stale,true);
  assert.equal(caseDocuments(record,false)[0].confirmed,0);
  record.harnessReceipts.doc.claimReview.binding.index_generation='g';
  record.documents[0].reviewContext={claimConfirmationPending:true};
  assert.equal(caseDocuments(record,false)[0].confirmed,0);
  delete record.documents[0].reviewContext;
  record.documents[0].workingFileId='changed';
  const stale=caseDocuments(record,true)[0];
  assert.equal(stale.state,'machine');assert.equal(stale.confirmed,0);
});

test('workbench routes each document to its existing unfinished operation',()=>{
  const record={id:'case',materials:[],harnessReceipts:{}};
  const document={id:'doc'};
  const row={document,state:'machine'};
  const options={native:true};
  assert.equal(documentWorkAction(record,row,options).view,'settings');
  document.reviewContext={confirmed:true,claimConfirmationPending:true};
  assert.equal(documentWorkAction(record,row,options).view,'claims');
  document.reviewContext.claimConfirmationPending=false;
  assert.equal(documentWorkAction(record,row,options).view,'run');
  assert.equal(documentWorkAction(record,{...row,partial:true},options).button,'继续核验');
  assert.equal(documentWorkAction(record,row,{...options,run:{documentId:'doc',state:'cancelled'}}).view,'harness');
  assert.equal(documentWorkAction(record,{...row,state:'review'},options).view,'review');
  assert.equal(documentWorkAction(record,{...row,state:'complete'},options).button,'查看复核记录');
  assert.equal(documentWorkAction(record,{...row,state:'reference'},options).button,'查看对照');
  record.materials.push({parseRevision:0,status:'queued'});
  assert.equal(documentWorkAction(record,row,options).view,'materials');
  assert.equal(documentWorkAction(record,row).view,'review');
});

test('办案流程合并核验与报告，保留内部阶段和批准进度',()=>{
  const states=['done','done','warning','pending','pending','pending'];
  assert.deepEqual(workflowSteps(3,states,3).map(step=>step.target),[1,3,5]);
  assert.deepEqual(workflowSteps(2,states,2).map(step=>step.label),['材料整理','确认核验','律师复核']);
  for(const [stage,current] of [[0,2],[1,0],[2,1],[3,1],[4,1],[5,2],[6,2]]){
    const steps=workflowSteps(stage,states,2);
    assert.equal(steps.filter(step=>step.current).length,1);
    assert.equal(steps[current].current,true);
  }
  assert.equal(workflowSteps(3,states,3)[1].state,'warning');
  states[2]='done';
  assert.equal(workflowSteps(4,states)[1].state,'warning','完成批准不能算作完成核验');
  states[3]='done';
  assert.equal(workflowSteps(5,states)[1].state,'done');
  assert.equal(workflowSteps(6,states)[2].state,'pending','查看报告不代表复核通过');
  states[4]='done';
  assert.equal(workflowSteps(6,states)[2].state,'done');
});
