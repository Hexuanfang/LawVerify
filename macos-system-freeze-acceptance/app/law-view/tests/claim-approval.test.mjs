import test from 'node:test';
import assert from 'node:assert/strict';
import {approvalIdentity,approvalStorageKey,readApprovalDraft,saveApprovalDraft,approvalEntry,approvalRowIdentity,boundCheckChoice,currentCheckChoice,canApproveClaim,approvalIssue,approvalTotals,finalizeClaimChoices,loadClaimRows} from '../src/lib/claim-approval.js';

const row=(id='one',changes={})=>({candidate_id:id,statement:'已支付100元',anchors:[{start:3,end:10,quote:'已支付100元'}],claim:{binding:'binding-'+id},fragmentId:'fragment-'+id,state:'VERIFIED',sources:[{id:'source',version:'v1'}],...changes});
const validation={materialTypes:['收款凭证'],caseInfo:{plaintiff:'甲',defendant:'乙',side:'原告'},procedureSources:[{id:'filing'}]};
const choice=r=>boundCheckChoice(r,{approved:true,issue:'付款',kinds:['收款凭证'],evidenceId:'source',facts:{amount:'100元'}});
const entry=(r,decision,config)=>({binding:approvalRowIdentity(r),decision,choice:config});
const state=entries=>({identity:'identity',entries,lastSelected:null});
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
test('普通范围批准、专项批准、待核登记和无法映射分别统计',()=>{
  const ordinary=row('ordinary'),special=row('special'),deferred=row('deferred'),unavailable=row('unavailable',{state:'UNRESOLVED',fragmentId:null});
  const rows=[ordinary,special,deferred,unavailable],draft=state({ordinary:entry(ordinary,'approved',boundCheckChoice(ordinary,{})),special:entry(special,'approved',choice(special)),deferred:entry(deferred,'deferred',choice(deferred)),unavailable:entry(unavailable,'approved',choice(unavailable))});
  assert.deepEqual(approvalTotals(rows,draft),{total:4,eligible:3,approved:2,deferred:1,pending:0,unavailable:1});
  assert.deepEqual(finalizeClaimChoices(rows,draft,validation),{special:choice(special)});
  delete draft.entries.ordinary;assert.throws(()=>finalizeClaimChoices(rows,draft,validation),/仍有待批准/);
});
test('原文、绑定及专项必要信息校验保留',()=>{
  const r=row();
  assert.ok(canApproveClaim(r));assert.equal(approvalIssue(r,choice(r),validation),'');
  for(const invalid of [row('one',{fragmentId:null}),row('one',{claim:{}}),row('one',{anchors:[{start:1,end:1,quote:'无效'}]}),row('one',{manualOnly:true})])assert.equal(canApproveClaim(invalid),false);
  assert.equal(currentCheckChoice(row('one',{claim:{binding:'new'}}),choice(r)),null);
  for(const changes of [{issue:''},{kinds:['未分类']},{evidenceId:'stale'},{first:'2026-02-01'},{completePeriod:true},{eventKind:'PAYMENT',matter:''},{facts:{amount:'500元'}},{procedureSourceIds:['invalid'],matter:'付款'}])assert.notEqual(approvalIssue(r,{...choice(r),...changes},validation),'');
  assert.equal(approvalIssue(r,{...choice(r),procedureSourceIds:['filing'],matter:'付款'},validation),'');
});
