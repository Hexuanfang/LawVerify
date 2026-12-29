import test from 'node:test';
import assert from 'node:assert/strict';
import {approvePendingGroups,batchCandidates,selectedBatchEntries,savedApprovalProgress,savedGroupDecision,subjectRegistration} from '../src/lib/claim-approval.js';
import {approvalIdentity,approvalStorageKey,readApprovalDraft,saveApprovalDraft,restoreApprovalDraft,approvalEntry,approvalRowIdentity,boundCheckChoice,currentCheckChoice,canApproveClaim,approvalIssue,approvalTotals,bulkApprovalEntries,finalizeClaimChoices,loadClaimRows,originalApprovalBindings,claimApprovalBindings,groupClaimRows,approvalGroupDecision,approvalGroupTotals} from '../src/lib/claim-approval.js';

const row=(id='one',changes={})=>({candidate_id:id,statement:'已支付100元',anchors:[{start:3,end:10,quote:'已支付100元'}],claim:{binding:'binding-'+id},fragmentId:'fragment-'+id,state:'VERIFIED',sources:[{id:'source',version:'v1'}],...changes});
const validation={materialTypes:['收款凭证'],caseInfo:{plaintiff:'甲',defendant:'乙',side:'原告'},procedureSources:[{id:'filing'}]};

test('跨页批准只处理传入范围的待批准组，保留旧决定和原文绑定',async()=>{
  const rows=Array.from({length:207},(_,i)=>row('r'+i,{anchors:[{start:i*10,end:i*10+7,quote:'已支付100元'}]}));
  const draft=state({r1:entry(rows[1],'approved',choice(rows[1])),r2:entry(rows[2],'deferred',{})});
  const original=row('original',{originalScope:true,state:'UNRESOLVED',anchors:rows[3].anchors});
  const groups=groupClaimRows([...rows,original]);
  let lookups=0;
  const result=await approvePendingGroups(groups.slice(1),draft,()=>({approved:false}),validation,async()=>{lookups++;return true;});
  assert.equal(result.approved,204);
  assert.equal(lookups,1);
  assert.deepEqual(result.remaining,[]);
  assert.equal(Object.keys(result.entries).length,205);
  assert.deepEqual(Object.keys(draft.entries),['r1','r2']);
  for(const key of ['r0','r1','r2'])assert.equal(result.entries[key],undefined);
  const saved=state({...draft.entries,...result.entries});
  assert.equal(originalApprovalBindings([original],saved).original.decision,'approved');
  assert.equal(claimApprovalBindings(rows,saved).r206.decision,'approved');
  assert.equal(saved.entries.original.choice.approved,false);
});

test('某成员配置无效或任一原文无法唯一定位时整组保留，其他组继续',async()=>{
  const invalid=row('invalid'),ordinary=row('ordinary');
  const ambiguous=row('ambiguous',{anchors:[...ordinary.anchors,{start:50,end:52,quote:'重复'}]});
  const valid=row('valid',{anchors:[{start:10,end:12,quote:'有效'}]});
  const groups=groupClaimRows([ordinary,invalid,ambiguous,valid,row('manual',{manualOnly:true,anchors:[]})]);
  const result=await approvePendingGroups(groups,state({}),r=>r===invalid?{...choice(r),evidenceId:'gone'}:{approved:false},
    validation,async quote=>quote!=='重复');
  assert.equal(result.approved,1);
  assert.deepEqual(result.remaining,['ordinary','ambiguous']);
  assert.deepEqual(Object.keys(result.entries),['valid']);
});
const choice=r=>boundCheckChoice(r,{approved:true,issue:'付款',kinds:['收款凭证'],evidenceId:'source',facts:{amount:'100元'}});
const entry=(r,decision,config)=>({binding:approvalRowIdentity(r),decision,choice:config});
const state=entries=>({identity:'identity',entries,lastSelected:null});
test('补证后仅预选唯一对应的申请人登记行，不能混用标题或另一方',()=>{
  const materials={reg:{kind:'当事人登记表'},contract:{kind:'合同'}};
  const sources=['当事人登记表','申请人：甲','被申请人：乙'].map((text,i)=>({id:'s'+i,materialId:'reg',text}));
  const claim=row('a',{statement:'申请人：甲',claim:{element_type:'E-SUBJ',binding:'new'},sources});
  assert.deepEqual(subjectRegistration(claim,materials),{approved:true,evidenceId:'s1',kinds:['当事人登记表']});
  assert.equal(subjectRegistration({...claim,sources:[...sources,{...sources[1],id:'s3'}]},materials),null);
  assert.equal(subjectRegistration({...claim,statement:'申请人：乙'},materials),null);
  assert.equal(subjectRegistration(claim,{reg:materials.contract}),null);
  assert.equal(subjectRegistration({...claim,originalScope:true},materials),null);
  const plaintiff={...claim,statement:'原告：甲',sources:[{id:'p',materialId:'reg',text:'原告：甲'}]};
  assert.equal(subjectRegistration(plaintiff,materials).evidenceId,'p');
  assert.equal(subjectRegistration({...plaintiff,statement:'被告：甲'},materials),null);
});
test('分批仅纳入当前范围内未办理的普通整组，保留专项、人工调整和已有决定',()=>{
  const ordinary=row('ordinary'),mixed=groupClaimRows([row('left'),row('right')])[0];
  const draft=state({right:entry(mixed.members[1],'deferred'),editing:entry(row('editing'),'editing'),done:entry(row('done'),'approved')});
  draft.saleBindings={sale:{bound:{}}};
  const groups=[mixed,row('done'),row('editing'),ordinary,row('bound'),row('target'),row('special'),row('edit',{manualEditId:'e'}),
    row('original',{originalScope:true}),row('missing',{anchors:[]}),row('manual',{manualOnly:true})];
  assert.deepEqual(batchCandidates(groups,draft,r=>({approved:r.candidate_id==='special'}),{specialtyCandidates:[{checkId:'target'}]}),[ordinary]);
});
test('分批按每组的所有核验项保存，拒绝超限、重复、绑定变化或部分已处理的提交',()=>{
  const rows=Array.from({length:7},(_,i)=>row('id'+i,{anchors:[{start:i*10,end:i*10+7,quote:'已支付100元'}]}));
  const extra=row('extra',{anchors:rows[0].anchors});
  rows.push(extra);
  const groups=groupClaimRows(rows),draft=state({});
  const submit=(selected,current=rows,previous=draft)=>selectedBatchEntries(current,selected,previous,()=>({approved:false}),validation,{});
  const selected=[groups[0],groups[3]];
  assert.deepEqual(Object.keys(submit(selected)),['id0','extra','id3']);
  assert.equal(Object.keys(submit(groups.slice(0,5))).length,6);
  for(const invalid of [[],groups.slice(0,6),[groups[0],groups[0]]])assert.throws(()=>submit(invalid),/请选择/);
  assert.throws(()=>submit(selected,rows.slice(0,-1)),/变化/);
  assert.throws(()=>submit(selected,[{...rows[0],sources:[]},...rows.slice(1)]),/变化/);
  assert.throws(()=>submit(selected,rows,state({extra:entry(extra,'approved')})),/变化/);
  assert.deepEqual(draft.entries,{});
});
test('真实分页超过 200 项，无重复、遗漏或预览截断',async()=>{
  const binding={planDigest:'p',documentVersion:'v',indexGeneration:'g'},all=Array.from({length:237},(_,i)=>({check_id:'c'+i}));
  const offsets=[];
  const rows=await loadClaimRows({id:'d'},binding,async(_,q)=>{offsets.push(q.offset);assert.equal(q.limit,100);return {planBinding:binding,offset:q.offset,total:all.length,rows:all.slice(q.offset,q.offset+q.limit)}});
  assert.deepEqual(offsets,[0,100,200]);assert.deepEqual(rows,all);
});
test('分页身份变化、重复行、零进度均停止批准',async()=>{
  const binding={planDigest:'p'},doc={id:'d'};
  for(const page of [{planBinding:{planDigest:'other'},offset:0,total:1,rows:[{check_id:'c'}]},{planBinding:binding,offset:0,total:2,rows:[{check_id:'c'},{check_id:'c'}]},{planBinding:binding,offset:0,total:1,rows:[]}])await assert.rejects(loadClaimRows(doc,binding,async()=>page));
  assert.equal(await loadClaimRows(doc,binding,async()=>({}),()=>{},()=>false),null);
});
test('一键批准跨三页保存所有可批准主张，重跑不改已保存的决定',async()=>{
  const binding={planDigest:'p'},doc={id:'d'},all=Array.from({length:237},(_,i)=>{
    const id='c'+i;
    return {...row(id,{anchors:[{start:i*10,end:i*10+7,quote:'已支付100元'}]}),check_id:id};
  });
  const rows=await loadClaimRows(doc,binding,async(_,q)=>({planBinding:binding,offset:q.offset,total:all.length,rows:all.slice(q.offset,q.offset+q.limit)}));
  const draft=state({c0:entry(rows[0],'deferred',boundCheckChoice(rows[0],{approved:false})),c1:entry(rows[1],'approved',choice(rows[1]))});
  const batch=bulkApprovalEntries(rows,draft,()=>({approved:false}),validation);
  assert.equal(batch.approved,235);
  assert.deepEqual(batch.needsReview,[]);
  assert.equal(batch.entries.c0,undefined);
  assert.equal(batch.entries.c1,undefined);
  assert.equal(batch.entries.c236.binding,approvalRowIdentity(rows.at(-1)));
  const saved=state({...draft.entries,...batch.entries});
  assert.deepEqual(approvalTotals(rows,saved),{total:237,eligible:237,approved:236,deferred:1,pending:0,unavailable:0});
  assert.deepEqual(finalizeClaimChoices(rows,saved,validation),{c1:choice(rows[1])});
  assert.deepEqual(bulkApprovalEntries(rows,saved,()=>assert.fail('already decided'),validation),{entries:{},approved:0,needsReview:[]});
});
test('一键批准保留无法绑定和专项配置未完成的主张，保留每个有效原文绑定',()=>{
  const first=row('first'),duplicate=row('duplicate'),special=row('special');
  const raw=row('raw',{state:'UNRESOLVED',fragmentId:null,originalScope:true});
  const unavailable=row('unavailable',{state:'UNRESOLVED',fragmentId:null});
  const invalid=row('invalid');
  const draft=state({first:entry(first,'approved',choice(first))});
  const picked=r=>r===invalid?{...choice(r),evidenceId:'missing'}:choice(r);
  const rows=[first,duplicate,special,raw,unavailable,invalid];
  const batch=bulkApprovalEntries(rows,draft,picked,validation);
  assert.deepEqual(Object.keys(batch.entries),['duplicate','special','raw']);
  assert.deepEqual(batch.needsReview,['invalid']);
  assert.equal(batch.entries.raw.choice.approved,false);
  const saved=state({...draft.entries,...batch.entries});
  assert.equal(saved.entries.first,draft.entries.first);
  assert.deepEqual(Object.keys(claimApprovalBindings(rows,saved)),['first','duplicate','special']);
  assert.deepEqual(Object.keys(originalApprovalBindings(rows,saved)),['raw']);
  assert.equal(approvalTotals(rows,saved).unavailable,1);
  assert.equal(approvalTotals(rows,saved).pending,1);
});
test('本机草稿恢复、版本隔离与写入失败',()=>{
  const values=new Map(),storage={getItem:k=>values.get(k),setItem:(k,v)=>values.set(k,v)};
  const doc={id:'d',file:{hash:'hash'},reviewContext:{confirmedAt:'first'}},record={id:'case'},upstream={sourceKey:'s',decomposition:{planBinding:{planDigest:'p'}}};
  const identity=approvalIdentity(record,doc,upstream),key=approvalStorageKey(record.id,doc.id),r=row();
  const saved=saveApprovalDraft(storage,key,identity,prev=>({...prev,lastSelected:'one',entries:{one:entry(r,'approved',choice(r))}}));
  assert.deepEqual(readApprovalDraft(storage,key,identity),saved);
  const changed=approvalIdentity(record,{...doc,reviewContext:{confirmedAt:'second'}},upstream);
  assert.deepEqual(readApprovalDraft(storage,key,changed).entries,{});
  assert.equal(approvalEntry(saved,row('one',{sources:[{id:'source',version:'v2'}]})),null);
  assert.throws(()=>saveApprovalDraft({...storage,setItem:()=>{throw Error('quota')}},key,identity,p=>({...p,entries:{}})),/quota/);
  assert.deepEqual(readApprovalDraft(storage,key,identity),saved);
});
test('同一方案重新准备仅恢复原文和来源仍匹配的批准记录',()=>{
  const doc={id:'d',file:{hash:'hash'},reviewContext:{confirmedAt:'first'}},record={id:'case'},upstream={sourceKey:'s',decomposition:{planBinding:{planDigest:'old'}}};
  const ordinary=row('ordinary',{claim:undefined}),first=approvalIdentity(record,doc,upstream);
  const draft={identity:first,entries:{ordinary:entry(ordinary,'approved',boundCheckChoice(ordinary,{}))},lastSelected:'ordinary'};
  const second=approvalIdentity(record,doc,{...upstream,decomposition:{planBinding:{planDigest:'new'}}});
  const restored=restoreApprovalDraft(draft,second,doc);
  assert.equal(approvalEntry(restored,ordinary).decision,'approved');
  assert.equal(approvalEntry(restored,{...ordinary,anchors:[{start:4,end:11,quote:'已支付100元'}]}),null);
  assert.deepEqual(originalApprovalBindings([ordinary],restored),{ordinary:{binding:approvalRowIdentity(ordinary),decision:'approved'}});
});
test('修改法条来源时连带撤销同争点论证和类案，保留独立专项',()=>{
  const identity=revision=>JSON.stringify(['same',{edit_revision:revision}]);
  const draft={identity:identity(0),entries:{},specialties:{
    rule:{checkId:'law',requiredCheckIds:['date']},
    argument:{checkId:'analysis',parameters:{ruleSpecialtyId:'rule'}},
    comparison:{checkId:'cases',comparison:{ruleSpecialtyId:'rule'}},
    independent:{checkId:'loan'}
  },saleBindings:{rule:{},argument:{},comparison:{},independent:{}}};
  const restored=restoreApprovalDraft(draft,identity(1),{claimEdits:{operations:[{affectedCheckIds:['date']}]}});
  assert.deepEqual(Object.keys(restored.specialties),['independent']);
  assert.deepEqual(Object.keys(restored.saleBindings),['independent']);
});
test('普通范围批准、专项批准、待核登记和无法映射分别统计',()=>{
  const ordinary=row('ordinary'),special=row('special'),deferred=row('deferred'),unavailable=row('unavailable',{state:'UNRESOLVED',fragmentId:null});
  const rows=[ordinary,special,deferred,unavailable],draft=state({ordinary:entry(ordinary,'approved',boundCheckChoice(ordinary,{})),special:entry(special,'approved',choice(special)),deferred:entry(deferred,'deferred',choice(deferred)),unavailable:entry(unavailable,'approved',choice(unavailable))});
  assert.deepEqual(approvalTotals(rows,draft),{total:4,eligible:3,approved:2,deferred:1,pending:0,unavailable:1});
  assert.deepEqual(finalizeClaimChoices(rows,draft,validation),{special:choice(special)});
  delete draft.entries.ordinary;assert.throws(()=>finalizeClaimChoices(rows,draft,validation),/仍有待批准/);
});
test('独立复核未完成但原文可校验的主张只批准原文核验范围',()=>{
  const raw=row('unresolved',{state:'UNRESOLVED',originalScope:true,fragmentId:null,sources:[]});
  assert.equal(canApproveClaim(raw),true);
  assert.equal(canApproveClaim({...raw,originalScope:false}),false);
  const draft=state({unresolved:entry(raw,'approved',boundCheckChoice(raw,{approved:false}))});
  assert.equal(approvalTotals([raw],draft).approved,1);
  assert.deepEqual(claimApprovalBindings([raw],draft),{});
  assert.deepEqual(finalizeClaimChoices([raw],draft,validation),{});
  assert.deepEqual(originalApprovalBindings([raw],draft),{unresolved:{binding:approvalRowIdentity(raw),decision:'approved',anchors:raw.anchors}});
});
test('同一原文仅边缘标点不同的候选合并办理，保留所有绑定及不同位置',()=>{
  const a=row('a',{statement:'已支付100元。',anchors:[{start:3,end:11,quote:'已支付100元。'}],kind:'事实'});
  const b=row('b',{statement:'已支付100元',anchors:[{start:3,end:10,quote:'已支付100元'}],kind:'金额'});
  const other=row('other',{statement:b.statement,anchors:[{start:30,end:37,quote:b.statement}]});
  const internal=row('internal',{statement:'已支付1.00元',anchors:[{start:3,end:11,quote:'已支付1.00元'}]});
  const groups=groupClaimRows([a,b,other,internal]);
  assert.equal(groups.length,3);
  assert.deepEqual(groups[0].members,[a,b]);
  assert.equal(groups[0].kind,'事实、金额');
  const draft=state({a:entry(a,'approved',boundCheckChoice(a,{}))});
  assert.equal(approvalGroupDecision(groups[0],draft),'pending');
  draft.entries.b=entry(b,'approved',boundCheckChoice(b,{}));
  assert.equal(approvalGroupDecision(groups[0],draft),'approved');
  assert.deepEqual(approvalGroupTotals(groups,draft),{total:3,eligible:3,approved:1,deferred:0,unavailable:0,pending:2});
  assert.equal(Object.keys(claimApprovalBindings([a,b],draft)).length,2);
});
test('已保存的审批范围按原文分组，新增候选不自动标为已确认',()=>{
  const original=row('a',{claim:null});
  const separate=row('b',{anchors:[{start:30,end:37,quote:'已支付100元'}]});
  const groups=groupClaimRows([original,row('new'),separate]);
  const context={originalApproval:{a:{binding:approvalRowIdentity(original),decision:'approved'}},claimApproval:{}};
  assert.equal(savedGroupDecision(groups[0],context),'confirmed');
  assert.equal(savedGroupDecision(groups[1],context),'unconfirmed');
  context.originalApproval.a.binding='old';
  assert.equal(savedGroupDecision(groups[0],context),'unconfirmed');
});
test('批准进度按原文分组，核验项保留各自绑定，旧案卷按核验项显示',()=>{
  const rows=Array.from({length:57},(_,index)=>{
    const start=(index%42)*20;
    return row(String(index),{anchors:[{start,end:start+7,quote:'已支付100元'}]});
  });
  const draft=state(Object.fromEntries(rows.map(r=>[r.candidate_id,entry(r,'approved',boundCheckChoice(r,{}))])));
  const claimApproval=claimApprovalBindings(rows,draft);
  const claimApprovalSummary=approvalGroupTotals(groupClaimRows(rows),draft);
  assert.deepEqual(savedApprovalProgress({claimApproval,claimApprovalSummary}),{done:42,total:42,grouped:true,approvedChecks:57});
  assert.deepEqual(savedApprovalProgress({claimApproval}),{done:57,total:57,grouped:false,approvedChecks:57});
  assert.equal(savedApprovalProgress({claimApproval,claimApprovalSummary,claimConfirmationPending:true}),null);
});
test('原文、绑定及专项必要信息校验保留',()=>{
  const r=row();
  assert.ok(canApproveClaim(r));assert.equal(approvalIssue(r,choice(r),validation),'');
  for(const invalid of [row('one',{fragmentId:null}),row('one',{claim:{}}),row('one',{anchors:[{start:1,end:1,quote:'无效'}]}),row('one',{manualOnly:true})])assert.equal(canApproveClaim(invalid),false);
  assert.equal(currentCheckChoice(row('one',{claim:{binding:'new'}}),choice(r)),null);
  for(const changes of [{issue:''},{kinds:['未分类']},{evidenceId:'stale'},{first:'2026-02-01'},{completePeriod:true},{eventKind:'PAYMENT',matter:''},{facts:{amount:'500元'}},{procedureSourceIds:['invalid'],matter:'付款'}])assert.notEqual(approvalIssue(r,{...choice(r),...changes},validation),'');
  assert.equal(approvalIssue(r,{...choice(r),procedureSourceIds:['filing'],matter:'付款'},validation),'');
});

test('一审文书对照须绑定唯一原文和有效事项，批量批准保留缺项',()=>{
  const claim=row('one',{sources:[]});
  const context={...validation,procedureSources:[{id:'complaint'},{id:'defense'}]};
  const filing=boundCheckChoice(claim,{approved:true,issue:'付款争议',matter:'设备款',
    procedureSourceIds:['complaint','defense']});
  const approve=choice=>bulkApprovalEntries([claim],state({}),()=>choice,context);
  const accepted=approve(filing);
  assert.deepEqual(finalizeClaimChoices([claim],state(accepted.entries),context).one,filing);
  for(const invalid of [{matter:''},{matter:'款'.repeat(161)},{issue:'款'.repeat(501)},
    {procedureSourceIds:['complaint','complaint']},{procedureSourceIds:['deleted']}]){
    assert.deepEqual(approve({...filing,...invalid}).needsReview,['one']);
  }
  assert.ok(approvalIssue(claim,filing,{...context,procedureSources:[]}));
  assert.ok(approvalIssue(claim,filing,{...context,procedureSources:[...context.procedureSources,{id:'complaint'}]}));
});
