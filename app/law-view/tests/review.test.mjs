import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { applyDatePlan, canPass, changeMaterial, confirmMaterialChange, dateChangePlan, extractReceiptDate, markReferences, needsSupply, nextItem, progress, proposeDates, registerSupplement } from '../src/lib/review.js';
import { canResumeReview, claimReviewFragmentReady, claimReviewNote, claimReviewReady, importHarnessReceipt, needsRevisionReview, pendingReviewDocuments, rebindRevisionContext, recordClaimDecision, reviewCaseCause, reviewDisplayMessage, reviewReceiptMessage, revisedReviewItem, revisionReviewRequestMatches } from '../src/lib/harness.js';
import { needsConnectionRecovery } from '../src/lib/harness.js';
const demo=JSON.parse(readFileSync(new URL('../src/data/demo.json',import.meta.url),'utf8'));

test('回执没有页码时保留原文位置，旧案卷恢复时清除推定的首页',async()=>{
  const {fromSnapshot}=await import('../src/lib/native.js');
  const record={documents:[{id:'draft',sha256:'hash'}],materials:[],items:[]};
  const references=[{quote:'甲',locator:{location:{position:'#/texts/2',pages:[]}}},
    {quote:'乙',locator:{location:{pages:[3]}}}];
  const result={conclusion:{status:'REVIEW_REQUIRED'},evidence:{claims:[{references}]}};
  const receipt={document:{sha256:'hash'},items:[{fragment_id:'a',text:'原文',result}]};
  const imported=importHarnessReceipt(receipt,record,'draft');
  const item=imported.items[0];
  assert.deepEqual(item.refs.map(ref=>ref.page),[null,3]);
  assert.equal(item.refs[0].position,'#/texts/2');
  const before={...imported,items:[{...item,refs:item.refs.map(ref=>({...ref,page:1}))}]};
  assert.deepEqual(fromSnapshot(before).items[0].refs.map(ref=>ref.page),[null,3]);
  assert.equal(before.items[0].refs[0].page,1);
});

test('已支持付款的覆盖统计在回执导入和旧案卷重新打开后均显示事实获支持',async()=>{
  const {fromSnapshot}=await import('../src/lib/native.js');
  const record={documents:[{id:'draft',sha256:'hash'}],materials:[],items:[]};
  const result={conclusion:{status:'ALL_CHECKED_SUPPORTED'},evidence:{summary:{status:'ALL_SUPPORTED'},claims:[{verdict:'SUPPORTED'}]}};
  const receipt={document:{sha256:'hash'},items:[{fragment_id:'a',text:'已付款',result}]};
  const imported=importHarnessReceipt(receipt,record,'draft');
  assert.deepEqual(imported.harnessCoverage[0],['事实与证据','1 项事实均获支持']);
  const stale={...imported,harnessCoverage:[['事实与证据','1 项未返回']],items:[{...imported.items[0],coverage:[['事实与证据','未返回']]}]};
  const restored=fromSnapshot(stale);
  assert.deepEqual(restored.harnessCoverage,imported.harnessCoverage);
  assert.equal(restored.items[0].harnessResult,result);
  assert.equal(stale.items[0].coverage[0][1],'未返回');
});

test('automatic recovery requires a saved partial receipt and only transient failures',()=>{
  const item=code=>({result:{conclusion:{status:'INCOMPLETE'},evidence:{issues:[{code}]}}});
  const receipt={summary:{complete:false},history_run_id:'run',items:[item('NETWORK_ERROR'),item('MODEL_REQUEST_UNCONFIRMED')]};
  assert.equal(needsConnectionRecovery(receipt),true);
  assert.equal(needsConnectionRecovery({...receipt,history_run_id:null}),false);
  assert.equal(needsConnectionRecovery({...receipt,reuse:{claimSelection:{}}}),false);
  assert.equal(needsConnectionRecovery({...receipt,items:[item('MODEL_REQUEST_UNCONFIRMED')]}),false);
  const split=item('UNPROCESSED_FRAGMENT');
  split.result.evidence.issues[0].stage='split';
  assert.equal(needsConnectionRecovery({...receipt,items:[split]}),false);
  split.result.evidence.unprocessed_spans=[{start:56,end:77}];
  assert.equal(needsConnectionRecovery({...receipt,items:[split]}),true);
  assert.equal(needsConnectionRecovery({...receipt,items:[split,item('CASE_BUDGET_EXCEEDED')]}),false);
  for(const code of ['MCP_EGRESS_NOT_AUTHORIZED','CASE_BUDGET_EXCEEDED','MODEL_TRANSFER_NOT_ALLOWED','INVALID_SPLIT']){
    assert.equal(needsConnectionRecovery({...receipt,items:[...receipt.items,item(code)]}),false);
  }
});

test('continuous review skips only documents with a matching saved complete receipt and review items',()=>{
  const doc=id=>({id,file:{hash:id}});
  const record={documents:[doc('first'),{...doc('second'),phase:'awaiting'},doc('third'),doc('fourth'),doc('fifth')],
    items:[{docId:'first'},{docId:'second'},{docId:'third'},{docId:'fifth'}],
    harnessReceipts:{first:{document:{sha256:'first'}},second:{document:{sha256:'second'}},third:{document:{sha256:'old'}},fourth:{document:{sha256:'fourth'}}}};
  assert.deepEqual(pendingReviewDocuments(record).map(row=>row.id),['second','third','fourth','fifth']);
});

test('confirmed historical and opponent documents do not enter the review queue',()=>{
  const document=(id,documentPurpose,confirmed=true)=>({id,file:{hash:id},phase:'awaiting',reviewContext:{confirmed,caseDetails:{documentPurpose}}});
  const record={documents:[document('target','review'),document('history','historical'),document('other','opponent'),document('unconfirmed','historical',false)],items:[]};
  assert.deepEqual(pendingReviewDocuments(record).map(row=>row.id),['target','unconfirmed']);
});

test('case library uses the confirmed cause without modifying the original case information',()=>{
  const confirmed=type=>({reviewContext:{confirmed:true,case:{type}}});
  const record={type:'待识别',documents:[confirmed('买卖合同纠纷')]};
  assert.equal(reviewCaseCause(record),'买卖合同纠纷');
  assert.equal(record.type,'待识别');
  assert.equal(reviewCaseCause({...record,documents:[...record.documents,confirmed('服务合同纠纷')]}),'待识别');
});

test('one confirmed receipt generates two editable date candidates and two linked replacements',()=>{
  assert.equal(extractReceiptDate(demo.items[2].supplement.detail),'2025-03-20');
  assert.equal(extractReceiptDate('供货验收单签收日期：2025 年 3 月 18 日'),'');
  assert.deepEqual(proposeDates('2025-03-20'),{due:'2025-04-19',loss:'2025-04-20',condition:'2025-03-20'});
  const plan=dateChangePlan(demo.items,'2025-04-22','2025-04-23');
  assert.equal(plan.length,2);
  const updated=applyDatePlan(demo,plan,'2025-04-22','2025-04-23');
  assert.match(updated.items[2].text,/4 月 22 日届满[\s\S]*4 月 23 日起承担/);
  assert.match(updated.items[4].text,/4 月 23 日起计算/);
  assert.equal(updated.items[2].step,'references');
  assert.equal(updated.items[2].status,'review');
  assert.equal(updated.items[4].status,'missing');
  assert.equal(progress(updated.items).done,2);
});

test('unparsed supplement waits and advances without marking the sentence complete',()=>{
  const next=registerSupplement(demo,'due',{material:'new',title:'新收票凭证.pdf',detail:'',pending:true},{id:'new',name:'新收票凭证.pdf'});
  assert.equal(next.items[2].status,'waiting');
  assert.equal(next.items[2].step,'parse');
  assert.equal(nextItem(next.items,2),3);
  assert.equal(progress(next.items).done,2);
});

test('actual incomplete harness receipt preserves its unresolved status and source identity',()=>{
  const record={demo:false,materials:[{id:'doc-a',title:'材料 A'}],items:[]};
  const receipt={items:[{fragment_id:'a',text:'主张甲。',result:{conclusion:{status:'INCOMPLETE'},evidence:{claims:[{claim_id:'f',reason:'缺少回执',references:[{document_id:'doc-a',quote:'材料原文'}]}]}}}]};
  const imported=importHarnessReceipt(receipt,record,'claim');
  assert.equal(imported.items[0].status,'missing');
  assert.equal(imported.items[0].refs[0].material,'doc-a');
  assert.equal(imported.items[0].harnessResult.conclusion.status,'INCOMPLETE');
});

test('independent claims require current audit before a fragment or document can be exported',()=>{
  const binding='a'.repeat(64), claim={check_id:'c1',binding,fragment_id:'b1',statement:'付款100元',status:'SUPPORTED',anchors:[{start:0,end:6,quote:'付款100元'}],source_results:[]};
  const receipt={document:{sha256:'hash'},scope:{index_generation:'g'},history_run_id:'run-1',summary:{complete:true},
    coverage:{status:'COMPLETE'},items:[{fragment_id:'b1',text:'付款100元',result:{conclusion:{status:'ALL_CHECKED_SUPPORTED'}}}],
    claim_review:{schema_version:1,binding:{document_version:'hash',index_generation:'g'},status:'COMPLETE',checks:[claim],diagnostics:[]}};
  let record=importHarnessReceipt(receipt,{documents:[{id:'doc',sha256:'hash'}],materials:[],items:[]},'doc');
  assert.equal(claimReviewReady(record,'doc'),false);
  assert.equal(claimReviewFragmentReady(record,record.items[0]),false);
  record=recordClaimDecision(record,'doc',claim,{run_id:'run-1',checkId:'c1',targetType:'CLAIM',claimBinding:binding,decision:'CONFIRMED',reason:'复核原件一致',decision_id:'audit-1'});
  assert.equal(claimReviewReady(record,'doc'),true);
  assert.equal(claimReviewFragmentReady(record,record.items[0]),true);
  assert.match(claimReviewNote(record,record.items[0]),/独立主张 付款100元.*律师已确认 复核原件一致/);
  assert.equal(claimReviewReady({...record,items:[]},'doc'),false);
  assert.throws(()=>recordClaimDecision(record,'doc',claim,{run_id:'old',checkId:'c1',targetType:'CLAIM',claimBinding:binding,decision:'CONFIRMED',decision_id:'old-audit'}),/不符/);
  const next=importHarnessReceipt({...receipt,history_run_id:'run-2'},record,'doc');
  assert.equal(claimReviewReady(next,'doc'),false);
  assert.deepEqual(next.harnessReceipts.doc.claimDecisions,{});
  assert.throws(()=>importHarnessReceipt({...receipt,claim_review:{...receipt.claim_review,binding:{document_version:'old',index_generation:'g'}}},record,'doc'),/无效/);
});

test('intelligent deep review uses the current name in execution errors and legacy messages',()=>{
  assert.equal(reviewDisplayMessage('HARNESS_UNAVAILABLE'),'智能深度核验请求失败');
  assert.equal(reviewDisplayMessage('本机 Harness Python 不可用。'),'本机智能深度核验服务不可用。');
  assert.equal(reviewDisplayMessage('Harness 核验未完成，请确认缺口。'),'智能深度核验未完成，请确认缺口。');
  assert.equal(reviewDisplayMessage('VERSION_CONFLICT'),'案卷版本已变化，请重新打开已保存的最新版本。');
});

test('manual claim edits invalidate older receipt and audit even when the DOCX hash matches',()=>{
  const claim={check_id:'c1',binding:'b'.repeat(64),fragment_id:'b1',statement:'付款100元',status:'SUPPORTED',anchors:[{start:0,end:6,quote:'付款100元'}],source_results:[]};
  const receipt={document:{sha256:'hash'},scope:{index_generation:'g'},history_run_id:'old',summary:{complete:true},coverage:{status:'COMPLETE'},
    items:[{fragment_id:'b1',text:claim.statement,result:{conclusion:{status:'ALL_CHECKED_SUPPORTED'}}}],
    claim_review:{schema_version:1,binding:{document_version:'hash',index_generation:'g'},status:'COMPLETE',checks:[claim],diagnostics:[]}};
  let record=importHarnessReceipt(receipt,{documents:[{id:'doc',sha256:'hash'}],materials:[],items:[]},'doc');
  const decision={run_id:'old',checkId:'c1',targetType:'CLAIM',claimBinding:claim.binding,decision:'CONFIRMED',reason:'原件一致',decision_id:'audit'};
  record=recordClaimDecision(record,'doc',claim,decision);
  const ledger={schemaVersion:1,revision:1,digest:'c'.repeat(64),operations:[]};
  record={...record,documents:[{...record.documents[0],claimEdits:ledger}]};
  assert.equal(claimReviewReady(record,'doc'),false);
  assert.equal(claimReviewFragmentReady(record,record.items[0]),false);
  assert.equal(needsRevisionReview(record,record.documents[0]),true);
  assert.deepEqual(pendingReviewDocuments(record).map(doc=>doc.id),['doc']);
  assert.throws(()=>recordClaimDecision(record,'doc',claim,decision),/编辑版本/);
  assert.throws(()=>importHarnessReceipt(receipt,record,'doc'),/人工主张编辑/);
  const updated=importHarnessReceipt({...receipt,history_run_id:'new',claim_review:{...receipt.claim_review,binding:{...receipt.claim_review.binding,edit_revision:1,edit_digest:ledger.digest}}},record,'doc');
  assert.equal(needsRevisionReview(updated,updated.documents[0]),false);
  assert.equal(claimReviewReady(updated,'doc'),false);
  const audited=recordClaimDecision(updated,'doc',claim,{...decision,run_id:'new',decision_id:'new-audit'});
  assert.equal(claimReviewReady(audited,'doc'),true);
  assert.equal(claimReviewFragmentReady(audited,audited.items[0]),true);
});

test('未决扣费和两家供应商的不同状态在旧回执中分别显示',()=>{
  const document={id:'draft',sha256:'hash'};
  const result={conclusion:{status:'INCOMPLETE'},evidence:{issues:[{code:'MODEL_REQUEST_UNCONFIRMED'}]},
    legal_references:{issues:[{code:'RATE_LIMITED',citation_id:'law'}],items:[{
      citation_id:'law',status:'INCOMPLETE',verification:{source_status:'RATE_LIMITED',providers:[
        {provider:'yuandian',status:'RATE_LIMITED'},{provider:'pkulaw',status:'SOURCE_UNAVAILABLE'}]}
    }]}};
  const receipt={document:{sha256:'hash'},summary:{complete:false},items:[{fragment_id:'f',text:'合成原文',result}]};
  const record=importHarnessReceipt(receipt,{documents:[document],items:[],materials:[]},'draft');
  assert.match(record.items[0].reason,/任务中心核对扣费.*元典限流或额度受限.*北大法宝暂不可用/);
  assert.match(reviewReceiptMessage(receipt),/请先在任务中心核对扣费/);
  const paused={...receipt,items:[receipt.items[0],receipt.items[0]],pending_charge_count:1};
  assert.match(reviewReceiptMessage(paused),/2 项因前序请求待对账而暂停.*1 笔请求待确认/);
  assert.match(reviewReceiptMessage({...paused,pending_charge_count:0}),/可继续核验/);
  assert.equal(record.items[0].harnessResult.conclusion.status,'INCOMPLETE');
});

test('partial receipt explains execution failures and keeps already confirmed resumed items',()=>{
  const document={id:'claim',sha256:'hash',phase:'awaiting'};
  const supported={fragment_id:'ok',run_id:'old-item',conclusion:{status:'ALL_CHECKED_SUPPORTED'},evidence:{claims:[]}};
  const failed={fragment_id:'bad',conclusion:{status:'INCOMPLETE'},evidence:{issues:[{stage:'split',code:'TIMEOUT'}]}};
  const before={documents:[document],materials:[],items:[
    {id:'claim:ok',docId:'claim',text:'已核原文',status:'pass',harnessResult:supported,confirmedRefs:['one']},
    {id:'claim:bad',docId:'claim',text:'未核原文',harnessResult:failed},
  ],harnessReceipts:{claim:{document:{sha256:'hash'},historyRunId:'old'}}};
  assert.equal(canResumeReview(before,document),true);
  assert.equal(canResumeReview(before,{...document,sha256:'changed'}),false);
  const receipt={document:{sha256:'hash'},summary:{complete:false},items:[
    {fragment_id:'ok',text:'已核原文',result:supported},{fragment_id:'bad',text:'未核原文',result:failed},
  ],reuse:{source_run_id:'old',reused_fragment_ids:['ok'],reasons:{ok:'SAME_INPUT_COMPLETED_FRAGMENT'}}};
  const next=importHarnessReceipt(receipt,before,'claim');
  assert.equal(next.items[0].status,'pass');
  assert.deepEqual(next.items[0].confirmedRefs,['one']);
  assert.equal(next.items[1].status,'missing');
  assert.match(next.items[1].reason,/模型调用超时/);
  assert.match(reviewReceiptMessage(receipt),/1 项未完成.*已复用 1 项.*模型调用超时 1 项/);
});

test('仅缺模型授权时保留待复核状态，旧回执重开不新增补证待办',async()=>{
  const {fromSnapshot,toSnapshot}=await import('../src/lib/native.js');
  const {taskOverview}=await import('../src/lib/audit-tasks.js');
  const record={documents:[{id:'draft',file:{hash:'hash'}}],materials:[],items:[]};
  const result={conclusion:{status:'INCOMPLETE'},evidence:{claims:[],issues:[{stage:'split',code:'MODEL_TRANSFER_NOT_ALLOWED'}]}};
  const receipt={document:{sha256:'hash'},summary:{complete:false},items:[{fragment_id:'a',text:'主张甲。',result}]};
  const next=importHarnessReceipt(receipt,record,'draft','hash');
  const item=next.items[0];
  assert.equal(item.status,'review');
  assert.equal(needsSupply(item),false);
  assert.equal(canPass(item),false);
  assert.equal(taskOverview(next).count,0);
  const old=toSnapshot({...next,items:[{...item,status:'missing'}]});
  assert.equal(fromSnapshot(old).items[0].status,'review');
  assert.equal(taskOverview(fromSnapshot(old)).count,0);
  assert.equal(needsSupply({...item,supplement:{pending:true}}),true);
  const missing={...result,evidence:{...result.evidence,claims:[{missing:['原始回单']}]}};
  assert.equal(needsSupply({...item,status:'missing',harnessResult:missing}),true);
  assert.equal(fromSnapshot({...old,items:[{...item,status:'missing',harnessResult:missing}]}).items[0].status,'missing');
});

test('a supplement recheck distinguishes full document coverage from selected claims',()=>{
  const selection={
    supplement_task_ids:['s1','s2'],requested_check_ids:[],full_scope_required:true,
    required_fragment_ids:['a','b','c'],executed_fragment_ids:['a','b'],pending_fragment_ids:['c'],
  };
  const receipt={summary:{complete:false},items:[],reuse:{claimSelection:selection}};
  const full=reviewReceiptMessage(receipt);
  assert.match(full,/关联 2 项补证待办。重核范围为全文 3 个片段。实际收到 2 个重核片段回执，1 个未返回/);
  assert.doesNotMatch(full,/指定 0 项主张/);
  const targeted={...selection,full_scope_required:false,requested_check_ids:['claim-1']};
  const partial=reviewReceiptMessage({...receipt,reuse:{claimSelection:targeted}});
  assert.match(partial,/关联 2 项补证待办。指定 1 项主张/);
  assert.doesNotMatch(partial,/全文/);
});

test('material changes are queued per page and a single confirmation restores only unaffected prior conclusions',()=>{
  const first=changeMaterial(demo,'delivery',2,'第 2 页人工修正');
  assert.equal(first.items[1].status,'review');
  const second=changeMaterial(first,'shipping',1,'另一材料人工修正');
  assert.equal(second.items[2].materialChanges.length,2);
  const one=confirmMaterialChange(second,'delivery',2);
  assert.equal(one.items[1].status,'pass');
  assert.equal(one.items[2].materialChanges.length,1);
  assert.equal(one.items[2].status,'review');
  assert.equal(confirmMaterialChange(one,'shipping',1).items[2].materialChanges.length,0);
});

test('a contradictory citation blocks whole-sentence approval; retained and waiting are distinct',()=>{
  const item=demo.items[3];
  assert.equal(canPass(item),true);
  const disputed={...item,...markReferences(item,[item.refs[0].id],'矛盾')};
  assert.equal(canPass(disputed),false);
  assert.equal(needsSupply({...item,status:'waiting',step:'impact'}),false);
  assert.equal(needsSupply({...item,status:'waiting',step:'receipt'}),true);
});

test('receipt binds to imported source bytes; rejected mismatches do not create new review items',()=>{
  const record={demo:false,documents:[{id:'claim',sha256:'expected'}],materials:[],items:[]};
  const receipt={document:{sha256:'wrong'},items:[{fragment_id:'f',text:'主张甲。',result:{conclusion:{status:'INCOMPLETE'}}}]};
  assert.throws(()=>importHarnessReceipt(receipt,record,'claim'),/SHA-256/);
  assert.equal(record.items.length,0);
});

test('receipt keeps specialty configuration and actual result as independent status',()=>{
  const document={id:'claim',sha256:'expected'},record={documents:[document],materials:[],items:[]};
  const specialty_configuration=[{id:'sale',kind:'sale_balance',checkId:'target',state:'BOUND'},{id:'loan',kind:'loan_interest',state:'NEEDS_INPUT',reason:'缺少流水'}];
  const case_review={calculations:[{calculation_id:'sale',kind:'sale_balance',status:'CONTRADICTED',calculated:'60.00',asserted:'70.00'}]};
  const receipt={document:{sha256:'expected'},items:[{fragment_id:'f',text:'货款余额：70元',result:{conclusion:{status:'INCOMPLETE'}}}],specialty_configuration,case_review};
  const saved=importHarnessReceipt(receipt,record,'claim').harnessReceipts.claim;
  assert.deepEqual(saved.specialtyConfiguration,specialty_configuration);
  assert.deepEqual(saved.caseReview,case_review);
  assert.equal(importHarnessReceipt(receipt,record,'claim').items[0].coverage.find(row=>row[0]==='金额复算')[1],'存在矛盾');
});

test('货款余额片段缺证时仅使用同一原文已核实的全案复算解释，保留初核回执',()=>{
  const text='货款余额：60元',anchor={start:96,end:104,quote:text};
  const record={documents:[{id:'draft',sha256:'doc'}],materials:[],items:[]};
  const probe={statement:'货款余额复算',quote:text,assessment_complete:true,verdict:'INDETERMINATE',reason:'缺完整流水'};
  const claim={check_id:'check',binding:'binding',fragment_id:'b12',element_type:'E-CALC',statement:text,anchors:[anchor],
    status:'SUPPORTED',source_results:[{required:true,status:'SUPPORTED'}],result_refs:[{kind:'CASE_REVIEW',result_id:'sale',fragment_id:'b12'}]};
  const receipt={document:{sha256:'doc'},scope:{index_generation:'index'},
    claim_review:{schema_version:1,binding:{document_version:'doc',index_generation:'index'},checks:[claim]},
    specialty_configuration:[{kind:'sale_balance',id:'sale',checkId:'check',state:'BOUND'}],
    case_review:{calculations:[{kind:'sale_balance',calculation_id:'sale',target_check_id:'check',status:'SUPPORTED',anchor,
      reason:'完整流水已核实，余额为60元',references:[{quote:'付款40元'}]}]},
    items:[{fragment_id:'b12',text,result:{conclusion:{status:'REVIEW_REQUIRED'},evidence:{claims:[probe]},
      review:{checks:[{check_id:'check',all_necessary_supported:true}]}}}]};
  const project=()=>importHarnessReceipt(receipt,record,'draft').items[0];
  assert.equal(project().reason,'完整流水已核实，余额为60元');
  assert.equal(project().harnessResult.evidence.claims[0].reason,'缺完整流水');
  receipt.case_review.calculations[0].anchor={...anchor,start:12,end:20};
  assert.equal(project().reason,'缺完整流水');
  receipt.case_review.calculations[0].anchor=anchor;
  const deadline='上诉期限：2025-06-03';
  const deadlineAnchor={start:0,end:deadline.length,quote:deadline};
  Object.assign(probe,{statement:'上诉期限复算',quote:deadline,reason:'缺签收回证'});
  Object.assign(claim,{statement:deadline,anchors:[deadlineAnchor]});
  receipt.items[0].text=deadline;
  receipt.specialty_configuration[0].kind='appeal_deadline';
  const calculation=receipt.case_review.calculations[0];
  Object.assign(calculation,{kind:'appeal_deadline',anchor:deadlineAnchor,reason:'顺延至2025-06-03',references:[{quote:'送达日期：2025-05-16'}]});
  assert.equal(project().reason,'顺延至2025-06-03');
  assert.equal(project().harnessResult.evidence.claims[0].reason,'缺签收回证');
  calculation.status='INDETERMINATE';
  assert.equal(project().reason,'缺签收回证');
  calculation.status='SUPPORTED';
  claim.source_results[0].status='MISSING_EVIDENCE';
  assert.equal(project().reason,'缺签收回证');
});

test('a saved revision invalidates changed item references and binds automatic review to its specific input',()=>{
  const original={id:'claim:a',docId:'claim',text:'已经交付',originalText:'已经交付',status:'pass',note:'核验备注',
    refs:[{id:'one'}],confirmedRefs:['one'],marks:{one:'一致'},harnessResult:{run_id:'old'},coverage:[['事实','已核']]};
  const changed=revisedReviewItem({...original,text:'尚未交付'});
  assert.equal(changed.status,'pending');
  assert.equal(changed.harnessResult,null);
  assert.deepEqual(changed.refs,[]);
  assert.deepEqual(changed.marks,{});
  assert.equal(changed.note,original.note);
  assert.equal(original.status,'pass');
  const doc={id:'claim',workingFile:{hash:'new'},phase:'awaiting'};
  const record={id:'case',documents:[doc],items:[changed],harnessReceipts:{claim:{document:{sha256:'old'}}}};
  const request={caseId:'case',documentId:'claim',hash:'new',online:true,inputKey:'approved-input'};
  assert.equal(needsRevisionReview(record,doc),true);
  assert.equal(revisionReviewRequestMatches(request,record,true,'approved-input'),true);
  assert.equal(revisionReviewRequestMatches(request,record,false,'approved-input'),false);
  assert.equal(revisionReviewRequestMatches(request,record,true,'changed-materials'),false);
  assert.equal(revisionReviewRequestMatches({...request,hash:'prior'},record,true,'approved-input'),false);
  const restored={...record,harnessReceipts:{claim:{document:{sha256:'new'}}}};
  assert.equal(revisionReviewRequestMatches(request,restored,true,'approved-input'),true);
  assert.equal(revisionReviewRequestMatches(request,{...restored,items:[{...changed,status:'review'}]},true,'approved-input'),false);
});

test('revision can rebind confirmed context only while prior scope and approved candidates still match',()=>{
  const approved={candidate_id:'b1.1',statement:'已付款',anchors:[{start:0,end:3,quote:'已付款'}],sources:[{id:'proof'}]};
  const context={confirmed:true,sourceKey:'old',scope:'facts',legal:{statutes:true},checks:{'b1.1':{approved:true,anchors:approved.anchors}}};
  const doc={id:'claim',reviewContext:context};
  const old={sourceKey:'old',documentType:'民事起诉状',stage:'first_instance',materials:[{id:'m1'}],caseNumbers:[],checks:[approved]};
  const preparation=upstream=>({indexGeneration:'index',document:{upstream}});
  const current={...old,sourceKey:'new'};
  const changes=[{before:'尚欠100元',after:'尚欠200元'}];
  const rebind=(upstream,edited=changes)=>rebindRevisionContext(doc,preparation(old),preparation(upstream),edited);
  assert.deepEqual(rebind(current),{...context,sourceKey:'new'});
  assert.equal(rebind({...current,checks:[{...approved,anchors:[{start:1,end:4,quote:'已付款'}]}]}),null);
  assert.equal(rebind({...current,checks:[{...approved,sources:[]}]}),null);
  assert.equal(rebind({...current,materials:[{id:'m2'}]}),null);
  assert.equal(rebind({...current,caseNumbers:['（2026）京民终1号']}),null);
  assert.equal(rebind(current,[{before:'尚欠100元',after:'按民法典第五百七十七条承担责任'}]),null);
  assert.equal(rebind(current,[{before:'依据民法典第五条',after:'依据合同法第五条'}]),null);
  assert.equal(rebind(current,[{before:'依据民法典第十条之一',after:'依据民法典第十条之二'}]),null);
  assert.equal(rebind(current,[{before:'依据民法典第十条第一款',after:'依据民法典第十条第二款'}]),null);
  assert.deepEqual(rebind(current,[{before:'《设备采购合同》金额100元',after:'《设备采购合同》金额200元'}]),{...context,sourceKey:'new'});
  assert.equal(rebindRevisionContext(doc,preparation(old),{...preparation(current),indexGeneration:'changed'},changes),null);
});

test('D7 revision rebinds only unchanged independent approvals to the new claim identities',()=>{
  const row=(id,fragment,statement,start,binding)=>({candidate_id:id,fragment_id:fragment,statement,anchors:[{start,end:start+statement.length,quote:statement}],
    sources:[{id:'source-'+fragment}],claim:{check_id:id,binding,element_type:'E-FACT',speaker:'原告',polarity:'AFFIRM',modality:'ASSERTED',group_ids:[]}});
  const a=row('old-a','a','已付100元',0,'binding-a'),b=row('old-b','b','已付200元',10,'binding-b');
  const newA=row('new-a','a','已付100元',1,'new-binding-a'),newB=row('new-b','b','已付300元',11,'new-binding-b');
  const context={confirmed:true,sourceKey:'old',checks:Object.fromEntries([a,b].map(row=>[row.candidate_id,{approved:true,anchors:row.anchors,claimBinding:row.claim.binding}]))};
  const prep=(key,checks)=>({indexGeneration:'same',document:{upstream:{sourceKey:key,decomposition:{},checks,materials:[],caseNumbers:[]}}});
  const result=rebindRevisionContext({reviewContext:context},prep('old',[a,b]),prep('new',[newA,newB]),[{before:b.statement,after:newB.statement}]);
  assert.deepEqual(result.checks,{'new-a':{approved:true,anchors:newA.anchors,claimBinding:newA.claim.binding}});
});

test('revised receipt retains confirmed closed dependencies but reopens rerun and changed references',()=>{
  const supported={run_id:'old-item',conclusion:{status:'ALL_CHECKED_SUPPORTED'},review:{checks:[{check_id:'approved-a',sources:[{references:[{document_id:'proof',quote:'付款100元',relation:'SUPPORT'}]}]}]}};
  const original={document:{sha256:'old'},history_run_id:'old',case_review:{status:'COMPLETE'},items:[{fragment_id:'a',text:'已付100元',result:supported},{fragment_id:'b',text:'尚欠200元',result:supported}]};
  const initial=importHarnessReceipt(original,{documents:[{id:'claim',sha256:'old'}],materials:[{id:'proof',title:'回单'}],items:[]},'claim');
  const before={...initial,documents:[{id:'claim',workingFileId:'new',phase:'awaiting'}],items:initial.items.map(item=>item.fragmentId==='a'?
    {...item,status:'pass',marks:{[item.refs[0].id]:'一致'}}:revisedReviewItem({...item,text:'尚欠300元',note:'保留备注'}))};
  const receipt={document:{sha256:'new'},summary:{complete:true},items:[{fragment_id:'a',text:'已付100元',result:supported},
    {fragment_id:'b',text:'尚欠300元',result:{run_id:'new-item',conclusion:{status:'REVIEW_REQUIRED'}}}],
    case_review:{status:'COMPLETE'},reuse:{source_run_id:'old',reused_fragment_ids:['a'],rerun_fragment_ids:['b'],reasons:{a:'CURRENT_CLOSED_DEPENDENCIES_AND_REFERENCES_MATCH'}}};
  const imported=importHarnessReceipt(receipt,before,'claim','new');
  assert.equal(imported.items[0].status,'pass');
  assert.equal(imported.items[1].status,'review');
  assert.equal(imported.items[1].originalText,'尚欠200元');
  assert.equal(imported.items[1].note,'保留备注');
  assert.equal(needsRevisionReview(imported,imported.documents[0]),false);
  const different={...receipt,initial_candidates:{a:[{document_id:'proof',text:'另一处材料原文'}]}};
  assert.equal(importHarnessReceipt(different,before,'claim','new').items[0].status,'review');
  const conflict={...receipt,case_review:{status:'PARTIAL',events:[{event_id:'payment',check_ids:['approved-a','approved-b'],status:'PARTIAL'}],conflicts:[{event_id:'payment'}]}};
  const affected=importHarnessReceipt(conflict,before,'claim','new');
  assert.equal(affected.items[0].status,'review');
  assert.match(affected.items[0].reason,/全案核验结果已变化/);
  assert.match(reviewReceiptMessage(receipt,{resuming:true}),/已复用 1 项.*重核 1 项/);
});
