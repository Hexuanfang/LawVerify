import test from 'node:test';
import assert from 'node:assert/strict';
import { claimDirectory, nextContinuousReview, rowClaimId } from '../src/lib/claim-directory.js';
import { claimReviewReady, recordClaimDecision, reviewDiagnosticGroups } from '../src/lib/harness.js';
import { caseDocuments } from '../src/lib/case-documents.js';
import { reviewFindings } from '../src/lib/review-findings.js';
import { attachmentBinding, pendingReportSupplements, pendingSupplementTasks, registerSupplementTask, recordSupplementRun, recordSupplementDecision, supplementReportLines, supplementTaskState } from '../src/lib/supplement-tasks.js';
import { fromSnapshot, toSnapshot, runReview } from '../src/lib/native.js';
import { reportGateTarget } from '../src/lib/report-navigation.js';
import { restoreTasks, persistTasks, updateTask, reusableJob } from '../src/lib/task-ledger.js';
import { acceptsIntakeFile } from '../src/lib/material-scope.js';

function fixture(){
  const doc=id=>({id,phase:'complete',file:{hash:id}});
  const item=(docId,id,status='review')=>({id,docId,fragmentId:id,title:id,text:id,status,refs:[]});
  const claim=(id,status)=>({check_id:id,fragment_id:id,binding:'binding-'+id,status,statement:id,anchors:[{origin:'WORKING_DOCUMENT',quote:id,start:0,end:id.length} ],source_results:[]});
  const receipt=(id,checks)=>({document:{sha256:id},scope:{index_generation:'g'},historyRunId:'run-'+id,claimReview:{schema_version:1,binding:{document_version:id,index_generation:'g'},status:'COMPLETE',checks},coverage:{status:'COMPLETE'},claimDecisions:{}});
  return {id:'case',title:'案件',documents:[doc('one'),doc('two')],materials:[{id:'m',status:'ready',regions:[{text:'凭证'}],file:{hash:'m'},parseRevision:1}],items:[item('one','a'),item('one','b'),item('two','c')],
    harnessReceipts:{one:receipt('one',[claim('a','SUPPORTED'),claim('b','CONTRADICTED')]),two:receipt('two',[claim('c','SUPPORTED')])}};
}

test('筛选范围结束时显式续办，普通连续复核仍可跨事项',()=>{
  const record=fixture(),claim=record.harnessReceipts.one.claimReview.checks[0];
  const after=recordClaimDecision(record,'one',claim,{run_id:'run-one',checkId:'a',claimBinding:claim.binding,targetType:'CLAIM',decision_id:'audit',decision:'CONFIRMED',reason:'已核对'});
  assert.equal(nextContinuousReview(record,after,'one','a','a',{query:'a',type:'supported',sort:'risk',stopAtBoundary:true}),null);
  assert.ok(nextContinuousReview(record,after,'one','a','a',{sort:'risk'}));
});

test('缺项确认仅在当前回执完整覆盖且每个诊断均有有效决定时解除导出阻断',()=>{
  const record=fixture(),receipt=record.harnessReceipts.two;
  const [claim]=receipt.claimReview.checks;
  receipt.claimDecisions.c={runId:receipt.historyRunId,decisionId:'audit',decision:'CONFIRMED',claimBinding:claim.binding};
  const field={kind:'MISSING_FIELD',field_id:'f',field:'独立诉请'};
  receipt.claimReview.status='PARTIAL';
  receipt.claimReview.diagnostics=[field];
  assert.equal(claimReviewReady(record,'two'),false);
  const decision={runId:receipt.historyRunId,decisionId:'field-audit',decision:'NOT_APPLICABLE',reason:'合成付款样本'};
  receipt.fieldDecisions={f:decision};
  assert.equal(claimReviewReady(record,'two'),true);
  for(const invalid of [{runId:'previous'},{reason:' '},{decision:'NEEDS_REVIEW'}]){
    receipt.fieldDecisions.f={...decision,...invalid};
    assert.equal(claimReviewReady(record,'two'),false);
  }
  receipt.fieldDecisions.f=decision;
  receipt.claimReview.diagnostics.push({kind:'DECOMPOSITION_UNRESOLVED'});
  assert.equal(claimReviewReady(record,'two'),false);
  receipt.claimReview.diagnostics.pop();
  receipt.coverage.status='PARTIAL';
  assert.equal(claimReviewReady(record,'two'),false);
});

test('同段同范围的拆解诊断合并展示，缺项单列，保留原始导出阻断',()=>{
  const record=fixture(),receipt=record.harnessReceipts.one;
  const anchor={origin:'WORKING_DOCUMENT',block_id:'a',start:0,end:1};
  const gap={kind:'DECOMPOSITION_UNRESOLVED',reason:'MODEL_UNRESOLVED',anchor_refs:[anchor]};
  receipt.claimReview.status='PARTIAL';
  receipt.claimReview.diagnostics=[gap,gap,{...gap,reason:'NO_ANCHORED_FIRST_PASS_CANDIDATE',
    anchor_refs:[{...anchor,quote:'a'}]}, {...gap,anchor_refs:[{...anchor,block_id:'b'}]},
    {kind:'MISSING_FIELD',field_id:'f',field:'独立诉请'}];
  const rows=caseDocuments(record);
  assert.equal(rows[0].diagnostics,2);
  const findings=reviewFindings(record,rows);
  const gaps=findings.filter(row=>row.category==='incomplete');
  assert.deepEqual(gaps.map(row=>row.itemId),['a','b']);
  assert.match(gaps[0].detail,/模型未完成.*首次拆解/);
  assert.ok(findings.some(row=>row.title==='独立诉请'));
  record.items[0].harnessResult={conclusion:{status:'ALL_CHECKED_SUPPORTED'}};
  receipt.claimReview.checks=receipt.claimReview.checks.filter(row=>row.fragment_id!=='a');
  const directory=claimDirectory(record,'one','doc','all','',true,{sort:'risk'});
  assert.equal(directory.all.find(row=>row.item.id==='a').systemCategory,'supported');
  assert.equal(receipt.claimReview.diagnostics.length,5);
  assert.equal(claimReviewReady(record,'one'),false);
});

test('未执行主张按唯一原文合并句末标点差异，保留其他原文范围和导出阻断',()=>{
  const record=fixture(),receipt=record.harnessReceipts.one;
  const item=record.items[0];
  item.text='甲方付款。';
  item.harnessResult={conclusion:{status:'INCOMPLETE'}};
  const anchor={origin:'WORKING_DOCUMENT',block_id:'a',start:12,end:16,quote:'甲方付款'};
  const claim={...receipt.claimReview.checks[0],fragment_id:null,dispatch_state:'NOT_EXECUTED',
    status:'NEEDS_REVIEW',statement:anchor.quote,anchors:[anchor]};
  const gap={kind:'DECOMPOSITION_UNRESOLVED',reason:'NO_ANCHORED_FIRST_PASS_CANDIDATE',
    anchor_refs:[{...anchor,end:17,quote:'甲方付款。'}]};
  const diagnostics=[
    {kind:'CLAIM_NOT_EXECUTED',check_id:claim.check_id,reason:'D5_CHECK_NOT_RELEASED',anchor_refs:[anchor]},
    gap,
    {...gap,reason:'INDEPENDENT_REVIEW_OR_DEPENDENCY_UNRESOLVED',anchor_refs:[anchor]},
  ];
  Object.assign(receipt.claimReview,{status:'UNAVAILABLE',checks:[claim],diagnostics});
  const before=structuredClone(receipt);
  const rows=caseDocuments(record);
  const findings=reviewFindings(record,rows).filter(row=>row.documentId==='one'&&row.category==='incomplete');
  assert.equal(rows[0].diagnostics,1);
  assert.equal(findings.length,1);
  assert.equal(findings[0].itemId,item.id);
  assert.match(findings[0].detail,/独立复核.*首次拆解.*必要依据/);
  assert.equal(claimReviewReady(record,'one'),false);
  assert.deepEqual(receipt,before);
  const items=rows[0].items;
  assert.equal(reviewDiagnosticGroups(receipt,[...items,{...item,id:'duplicate'}]).length,3);
  for(const other of [{...anchor,start:13},{...anchor,end:18},{...anchor,quote:'乙方付款'}]){
    const extra={...gap,anchor_refs:[other]};
    const current={...receipt,claimReview:{...receipt.claimReview,diagnostics:[...diagnostics,extra]}};
    assert.equal(reviewDiagnosticGroups(current,items).length,2);
  }
});

test('覆盖阻断项以唯一原文锚点定位，歧义不猜测位置',()=>{
  const record=fixture();
  record.items[0].text='独立付款期限为六月十日';
  record.harnessReceipts.one.coverage.status='PARTIAL';
  record.harnessReceipts.one.claimReview.diagnostics=[{kind:'DECOMPOSITION_UNRESOLVED',anchor_refs:[{origin:'WORKING_DOCUMENT',quote:'付款期限为六月十日'}]}];
  const rows=record.documents.map(document=>({document,stale:false,items:record.items.filter(item=>item.docId===document.id)}));
  assert.deepEqual(reportGateTarget(record,rows,[],1,true),{documentId:'one',stage:5,itemId:'a',claimId:''});
  record.items[1].text=record.items[0].text;
  assert.deepEqual(reportGateTarget(record,rows,[],1,true),{documentId:'one',stage:3});
});

test('独立审计未覆盖原文阻断导出，定位仅使用唯一片段',()=>{
  const record=fixture(),receipt=record.harnessReceipts.two;
  const [claim]=receipt.claimReview.checks;
  receipt.claimDecisions.c={runId:receipt.historyRunId,decisionId:'audit',decision:'CONFIRMED',claimBinding:claim.binding};
  assert.equal(claimReviewReady(record,'two'),true);
  receipt.recheck={tasks:[],uncovered:[{unit_id:'u',fragment_ids:['c'],status:'PARTIAL'}]};
  assert.equal(claimReviewReady(record,'two'),false);
  const rows=record.documents.map(document=>({document,stale:false,items:record.items.filter(item=>item.docId===document.id)}));
  assert.deepEqual(reportGateTarget(record,rows,[],1,true),{documentId:'two',stage:5,itemId:'c',claimId:''});
  receipt.recheck.uncovered[0].fragment_ids=['c','d'];
  assert.deepEqual(reportGateTarget(record,rows,[],1,true),{documentId:'two',stage:3});
  receipt.recheck.uncovered=[];
  assert.equal(claimReviewReady(record,'two'),true);
  delete receipt.recheck.uncovered;
  assert.equal(claimReviewReady(record,'two'),false);
});

test('专属补证使用已解析案卷材料，保留另一份回执并追加完整历史',()=>{
  const record=fixture();
  record.materials.push({id:'m2',status:'ready',regions:[{text:'补充凭证'}],file:{hash:'m2'},parseRevision:1});
  const item=record.items[0],claim=record.harnessReceipts.one.claimReview.checks[0];
  let next=registerSupplementTask(record,item,claim,{requirement:'银行凭证',materialIds:['m']});
  const taskId=next.supplementTasks[0].id;
  assert.deepEqual(next.supplementTasks[0].affectedDocuments,['one']);
  assert.equal(next.documents[1],record.documents[1]);
  assert.equal(next.harnessReceipts.two,record.harnessReceipts.two);
  next=registerSupplementTask(next,item,claim,{requirement:'凭证金额不足，需要补充',taskId,materialIds:['m2']});
  const task=next.supplementTasks[0];
  assert.deepEqual(task.attachments,['m','m2']);
  assert.deepEqual(task.history.filter(row=>row.event==='ATTACH').map(row=>row.detail),[['m'],['m','m2']]);
  assert.equal(next.documents[1],record.documents[1]);
  assert.deepEqual(toSnapshot(next).supplementTasks,fromSnapshot(toSnapshot(next)).supplementTasks);
  next=recordSupplementDecision(next,item,claim,'NEEDS_REVIEW','凭证不足');
  assert.equal(next.supplementTasks[0].history.at(-1).event,'NEEDS_REVIEW');
});

test('入卷格式许可保留受支持的手工补录材料并过滤空文件和其他格式',()=>{
  for(const name of ['原件.DOCX','合同.pdf','扫描.tiff','对账.xls','微信.webp','凭证.txt'])assert.ok(acceptsIntakeFile({name,size:1}));
  for(const name of ['软件.exe','压缩包.zip','原件','pdf'])assert.equal(acceptsIntakeFile({name,size:1}),false);
  assert.equal(acceptsIntakeFile({name:'空.pdf',size:0}),false);
});

test('风险优先，批准后仍保留整段复核并继续其他文书',()=>{
  const record=fixture(),claim=record.harnessReceipts.one.claimReview.checks[0];
  assert.deepEqual(claimDirectory(record,'one','doc','pending','',true,{sort:'risk'}).navigation.map(row=>row.id),['b','a']);
  const decision={run_id:'run-one',checkId:'a',claimBinding:claim.binding,targetType:'CLAIM',decision_id:'audit',decision:'CONFIRMED',reason:'已核对'};
  const after=recordClaimDecision(record,'one',claim,decision);
  assert.equal(claimDirectory(after,'one','doc','pending','',true,{sort:'risk'}).navigation.find(row=>row.item.id==='a').fragmentOnly,true);
  const completed={...after,items:after.items.map(item=>item.id==='a'?{...item,status:'retained'}:item)};
  const fragment=claimDirectory(completed,'one','doc','done','',true,{sort:'risk'}).filtered.find(row=>row.fragmentOnly);
  assert.equal(fragment.systemCategory,'retained');
  const next=nextContinuousReview(record,after,'one','a','a',{query:'a',sort:'risk'});
  assert.equal(rowClaimId(next),'');
  const other=nextContinuousReview(after,after,'one','a','',{sort:'risk'},['a','b']);
  assert.equal(other.item.docId,'two');
  const revoked=recordClaimDecision(after,'one',claim,{...decision,decision:'NEEDS_REVIEW',decision_id:'audit2'});
  assert.equal(claimDirectory(revoked,'one','doc','pending','',true,{sort:'risk'}).navigation.find(row=>row.id==='a').claim.check_id,'a');
});

test('补证登记、解析、重核、复核、撤销及追加使用实际材料与回执',()=>{
  const record=fixture(),item=record.items[0],claim=record.harnessReceipts.one.claimReview.checks[0];
  let next=registerSupplementTask(record,item,claim,{requirement:'银行凭证'}),task=next.supplementTasks[0];
  assert.equal(supplementTaskState(next,task),'waiting');
  next=registerSupplementTask(next,item,claim,{requirement:'银行凭证',taskId:task.id,materialIds:['m']});task=next.supplementTasks[0];
  assert.equal(supplementTaskState(next,task),'recheck');assert.equal(pendingSupplementTasks(next,next.documents[0]).length,1);
  const snapshot=toSnapshot(next);assert.deepEqual(fromSnapshot(snapshot).supplementTasks,next.supplementTasks);
  const result={summary:{complete:true},history_run_id:'run-new',reuse:{claimSelection:{supplement_bindings:{[task.id]:attachmentBinding(next,task)}}}};
  const fake=recordSupplementRun(next,'one',{...result,reuse:{}},false);
  assert.equal(supplementTaskState(fake,fake.supplementTasks[0]),'recheck');
  next={...next,documents:next.documents.map(doc=>({...doc,phase:'complete',evidenceScopeStale:false})),harnessReceipts:{...next.harnessReceipts,one:{...next.harnessReceipts.one,historyRunId:'run-new'}}};
  const locked=[{materialId:'m',excluded:true,locked:true}];
  const filing={...result,claim_review:{checks:[{...claim,status:'SUPPORTED',source_results:[
    {source_kind:'PROCEDURE_SOURCE',status:'SUPPORTED',reference_ids:['filing']}]}]},
    reuse:{claimSelection:{...result.reuse.claimSelection,filing_supplements:{[task.id]:{m:['filing']}}}}};
  assert.equal(recordSupplementRun(next,'one',result,false,locked).supplementTasks[0].checked.one,undefined);
  assert.equal(recordSupplementRun(next,'one',filing,false,locked).supplementTasks[0].checked.one.runId,'run-new');
  assert.equal(recordSupplementRun(next,'one',filing,false,[{...locked[0],locked:false}]).supplementTasks[0].checked.one,undefined);
  next=recordSupplementRun(next,'one',result,false);task=next.supplementTasks[0];
  assert.equal(supplementTaskState(next,task),'review');
  const unverified={...task,checked:{one:{binding:attachmentBinding(next,task)}}};
  const oldRecord={...next,supplementTasks:[unverified]};
  assert.equal(supplementTaskState(oldRecord,unverified),'recheck');
  assert.deepEqual(pendingSupplementTasks(oldRecord,oldRecord.documents[0]),[unverified]);
  assert.equal(supplementTaskState({...next,items:[...next.items,item]},task),'location');
  const legacy={...task,fragmentId:undefined,claimId:undefined,claimBinding:undefined};
  assert.equal(supplementTaskState(next,legacy),'review');
  assert.equal(supplementTaskState({...next,items:[]},legacy),'restore');
  assert.equal(supplementTaskState({...next,items:[{...item,text:'变更后的原文'}]},legacy),'location');
  assert.match(supplementReportLines(next,'one')[0],/银行凭证.*本轮已重核.*待律师复核/);
  assert.deepEqual(supplementReportLines(next,'two'),[]);
  assert.doesNotMatch(supplementReportLines({...next,materials:[{...next.materials[0],parseRevision:2}]},'one')[0],/本轮已重核/);
  next=recordClaimDecision(next,'one',claim,{run_id:'run-new',checkId:'a',claimBinding:claim.binding,targetType:'CLAIM',decision_id:'audit',decision:'CONFIRMED',reason:'已核对'});
  next={...next,items:next.items.map(row=>row.id==='a'?{...row,status:'pass'}:row)};
  assert.equal(supplementTaskState(next,task),'done');
  assert.deepEqual(pendingReportSupplements(next),[]);
  next=recordClaimDecision(next,'one',claim,{run_id:'run-new',checkId:'a',claimBinding:claim.binding,targetType:'CLAIM',decision_id:'audit2',decision:'NEEDS_REVIEW',reason:'重开'});
  assert.equal(supplementTaskState(next,task),'review');
  assert.deepEqual(pendingReportSupplements(next),[task]);
  next=registerSupplementTask(next,item,claim,{requirement:'新增回执',taskId:task.id,newMaterials:[{id:'m2',status:'error',regions:[],file:{hash:'m2'},parseRevision:1}]});
  assert.equal(supplementTaskState(next,next.supplementTasks[0]),'parsing');
  assert.deepEqual(next.supplementTasks[0].affectedDocuments,['one','two']);
  assert.deepEqual(next.supplementTasks[0].attachments,['m','m2']);
  next={...next,materials:next.materials.map(row=>row.id==='m2'?{...row,regions:[{text:'已核实的人工补录'}],parseRevision:2}:row)};
  assert.equal(supplementTaskState(next,next.supplementTasks[0]),'recheck');
});

test('报告首项阻断定位实际文书和主张',()=>{
  const record=fixture(),rows=record.documents.map(document=>({document,items:record.items.filter(item=>item.docId===document.id),stale:document.id==='two'}));
  assert.equal(reportGateTarget(record,rows,[],0,true).documentId,'two');
  rows[1].stale=false;
  assert.deepEqual(reportGateTarget(record,rows,[{doc:record.documents[0],claim:record.harnessReceipts.one.claimReview.checks[1],confirmed:false}],2,true),{documentId:'one',stage:5,itemId:'b',claimId:'b'});
});

test('关闭恢复按任务输入身份，禁止把不同任务当作可恢复检查点',async()=>{
  const identity={caseId:'case',documentId:'one',kind:'review',revision:2,hash:'one',stage:'first_instance',allowOnline:false,forceFull:false,retryDecomposition:false,claimSelection:null,runId:'run'};
  const storage=new Map();storage.getItem=key=>storage.get(key);storage.setItem=(key,value)=>storage.set(key,value);
  persistTasks(storage,updateTask({},identity,{state:'running',jobId:'job'}));
  const task=Object.values(restoreTasks(storage))[0];assert.equal(task.state,'restoring');
  assert.equal(reusableJob(task,2,{id:'one',file:{hash:'one'}},false),task);
  assert.equal(reusableJob(task,3,{id:'one',file:{hash:'one'}},false),null);
  const requests=[];
  globalThis.__TAURI__={core:{invoke:async(command,{payload})=>{const req=JSON.parse(payload);requests.push(req.op);return JSON.stringify({result:req.op==='cancelEvidenceReview'?true:{done:true,identity,result:{scope:{case_id:'case',snapshot_id:'app-2'},document:{sha256:'one'}}}});}}};
  try{await runReview('case',2,{id:'one',file:{hash:'one'}},'first_instance',{forceFull:false,resumeJob:task});assert.ok(!requests.includes('startEvidenceReview'));assert.equal(requests.at(-1),'cancelEvidenceReview');}finally{delete globalThis.__TAURI__;}
});
