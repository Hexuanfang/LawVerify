import test from 'node:test';
import assert from 'node:assert/strict';
import {approvalIdentity,approvalEntry,approvalRowIdentity,readApprovalDraft,saveApprovalDraft,effectiveApprovalDraft,approvalTotals,claimApprovalBindings,finalizeClaimChoices,editedApprovalChoice} from '../src/lib/claim-approval.js';
import {claimTitle,firstAffectedReview,pendingEditReview} from '../src/lib/claim-adjustment.js';
import {documentWorkAction} from '../src/lib/case-documents.js';
import {importHarnessReceipt} from '../src/lib/harness.js';

const row=(id,binding,extra={})=>({candidate_id:id,statement:'主张'+id,kind:'付款',anchors:[{quote:'主张'+id,start:0,end:3}],claim:{binding},state:'VERIFIED',fragmentId:'f-'+id,sources:[],...extra});
const valid=(r,decision='approved')=>({binding:approvalRowIdentity(r),decision,choice:{approved:false}});
const upstream={sourceKey:'source',decomposition:{planBinding:{documentVersion:'doc',indexGeneration:'index',planDigest:'p2',edit_revision:2,pending_edit_ids:[]}}};
const edited=(overrides={})=>({id:'d',phase:'awaiting',file:{hash:'doc'},claimEdits:{revision:2,digest:'new',operations:[{editId:'one',documentVersion:'doc',indexGeneration:'index',affectedCheckIds:['a'],approvedOutputs:[{checkId:'a',binding:'first'}]},{editId:'two',documentVersion:'doc',indexGeneration:'index',affectedCheckIds:['a','b'],approvedOutputs:[{checkId:'a',binding:'second'}]}]},reviewContext:{confirmed:true,claimConfirmationPending:true,sourceKey:'source',confirmedAt:'stamp',claimEditApprovalRevision:0,claimApproval:{c:{binding:'third',decision:'confirmed'}}},...overrides});
test('编辑输出明确批准、其他受影响事项继续待批准，正式范围按当前绑定恢复',()=>{
  const rows=[row('a','second'),row('b','changed'),row('c','third'),row('u','unreleased',{state:'UNRESOLVED'})],doc=edited();
  let draft=effectiveApprovalDraft(rows,{identity:'i',entries:{}},doc,upstream,()=>({approved:false}));
  assert.equal(approvalEntry(draft,rows[0]).decision,'approved');assert.equal(approvalEntry(draft,rows[1]),null);assert.equal(approvalEntry(draft,rows[2]).inherited,true);
  assert.deepEqual(approvalTotals(rows,draft),{total:4,eligible:3,approved:2,deferred:0,pending:1,unavailable:1});
  assert.throws(()=>finalizeClaimChoices(rows,draft,{}),/仍有待批准/);
  draft=effectiveApprovalDraft(rows,{identity:'i',entries:{b:valid(rows[1]),a:valid(rows[0],'editing')}},doc,upstream,()=>({approved:false}));
  assert.equal(approvalEntry(draft,rows[0]).decision,'editing');
  const stale=effectiveApprovalDraft([row('a','first'),row('c','changed')],{entries:{}},doc,upstream,()=>({approved:false}));
  assert.deepEqual(stale.entries,{});
  draft=effectiveApprovalDraft(rows,{identity:'i',entries:{b:valid(rows[1])}},doc,upstream,()=>({approved:false}));
  assert.deepEqual(claimApprovalBindings(rows,draft),{a:{binding:'second',decision:'approved'},b:{binding:'changed',decision:'approved'},c:{binding:'third',decision:'confirmed'}});
});
test('仅同一文书方案的人为编辑迁移未受影响的办理草稿',()=>{
  const values=new Map(),storage={getItem:k=>values.get(k),setItem:(k,v)=>values.set(k,v)};
  const record={id:'case'},before=edited({claimEdits:undefined}),after=edited(),r1=row('a','first'),r2=row('c','third');
  const old=approvalIdentity(record,before,{...upstream,decomposition:{planBinding:{documentVersion:'doc',indexGeneration:'index',planDigest:'p1'}}});
  const next=approvalIdentity(record,after,upstream);
  saveApprovalDraft(storage,'key',old,d=>({...d,entries:{a:valid(r1),c:valid(r2)},lastSelected:'a'}));
  const migrated=readApprovalDraft(storage,'key',next,after);
  assert.equal(approvalEntry(migrated,r1),null);assert.ok(approvalEntry(migrated,r2));assert.equal(migrated.lastSelected,null);
  const again=saveApprovalDraft(storage,'key',next,d=>({...d,lastSelected:'c'}),after);assert.ok(approvalEntry(again,r2));
  const another=approvalIdentity(record,{...after,file:{hash:'new-doc'}},upstream);
  assert.deepEqual(readApprovalDraft(storage,'key',another,after).entries,{});
});
test('显示标题不能替代原文，编辑后待重核与回执完成的入口独立',()=>{
  const doc=edited({claimTitles:{a:{title:'付款事项',binding:'second'}}});
  const record={id:'case',harnessReceipts:{d:{historyRunId:'old',claimReview:{binding:{edit_digest:'old'}}}},materials:[]};
  assert.equal(claimTitle(doc,row('a','second')),'付款事项');assert.equal(claimTitle(doc,row('a','changed')),'主张a');
  assert.ok(pendingEditReview(record,doc));assert.equal(documentWorkAction(record,{document:doc,state:'machine'},{native:true}).button,'继续批准主张');
  doc.reviewContext.claimConfirmationPending=false;
  assert.equal(documentWorkAction(record,{document:doc,state:'machine'},{native:true}).button,'确认定向重核');
  record.harnessReceipts.d.claimReview.binding.edit_digest='new';assert.equal(pendingEditReview(record,doc),false);
  record.harnessReceipts.d.reuse={claimSelection:{edit_revision:2}};assert.equal(pendingEditReview(record,doc),true);
  doc.phase='complete';assert.equal(pendingEditReview(record,doc),false);
  const receipt={reuse:{claimSelection:{affected_check_ids:['b'],executed_fragment_ids:['f-b']}},claim_review:{checks:[{check_id:'a',fragment_id:'f-a'},{check_id:'b',fragment_id:'f-b'}]}};
  assert.deepEqual(firstAffectedReview({items:[{id:'at',docId:'d',fragmentId:'f-a'},{id:'bt',docId:'d',fragmentId:'f-b'}]},'d',receipt),{itemId:'bt',claimId:'b'});
});

test('必要来源调整仅在新绑定和实际条件有效时继承批准',()=>{
  const doc=edited(),r=row('a','second');
  doc.claimEdits.operations[1].approvedOutputs[0].choice={approved:true,issue:'新核验事项',kinds:['合同'],anchors:[],claimBinding:'old'};
  const value=editedApprovalChoice(doc,upstream,r);
  assert.equal(value.issue,'新核验事项');assert.equal(value.claimBinding,'second');assert.deepEqual(value.anchors,r.anchors);
  const draft=effectiveApprovalDraft([r],{entries:{}},doc,upstream,()=>value,()=>'' );
  assert.equal(finalizeClaimChoices([r],draft,{materialTypes:['合同'],caseInfo:{},procedureSources:[]}).a.issue,'新核验事项');
  const blocked=effectiveApprovalDraft([r],{entries:{}},doc,upstream,()=>value,()=> '当前来源失效');
  assert.equal(approvalEntry(blocked,r),null);
});

test('仅原生当前运行回执可导入已验证继承审计，导入外部文件不恢复决定',()=>{
  const record={documents:[{id:'d',sha256:'doc',file:{hash:'doc'}}],items:[],materials:[],harnessReceipts:{}};
  const claim={check_id:'x',binding:'b',status:'SUPPORTED',fragment_id:'f',anchors:[],source_results:[]};
  const receipt={document:{sha256:'doc'},scope:{index_generation:'g'},history_run_id:'new',summary:{complete:true},items:[{fragment_id:'f',text:'原文',result:{conclusion:{status:'SUPPORTED'},evidence:{claims:[]}}}],claim_review:{schema_version:1,binding:{document_version:'doc',index_generation:'g'},checks:[claim]},
    inherited_claim_decisions:[{decision_id:'d1',run_id:'new',checkId:'x',claimBinding:'b',decision:'CONFIRMED',targetType:'CLAIM',reason:'核对原件',inheritedFrom:{runId:'old',decisionId:'d0'}}]};
  assert.deepEqual(importHarnessReceipt(receipt,record,'d','doc').harnessReceipts.d.claimDecisions,{});
  assert.equal(importHarnessReceipt(receipt,record,'d','doc',{inheritAudits:true}).harnessReceipts.d.claimDecisions.x.runId,'new');
});

test('尚无编辑标题的原文候选可显示原始主张',()=>{
  assert.equal(claimTitle({}, {candidate_id:'legacy',statement:'原文候选'}),'原文候选');
});
