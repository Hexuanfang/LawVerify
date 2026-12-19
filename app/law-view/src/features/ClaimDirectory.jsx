import { useState } from 'react';
import { Icon, Tabs } from '../components/ui.jsx';
import { claimDecisionCurrent } from '../lib/harness.js';
import { closed, statusLabels } from '../lib/review.js';
import { caseDocuments, documentStateLabels } from '../lib/case-documents.js';

export const claimStatusLabels={SUPPORTED:'待律师确认',CONTRADICTED:'存在冲突 · 待处理',MISSING_EVIDENCE:'缺少证据',NEEDS_REVIEW:'待复核',INCOMPLETE:'执行未完成'};

export function claimDirectoryRows(record,documentId,scope='doc'){
  const items=record.items.filter(item=>scope!=='doc'||item.docId===documentId);
  const statuses=new Map(caseDocuments(record,true).map(row=>[row.document.id,row]));
  return items.flatMap(item=>{
    const receipt=record.harnessReceipts?.[item.docId];
    const claims=receipt?.claimReview?.checks?.filter(claim=>claim.fragment_id===item.fragmentId)||[];
    const stale=statuses.get(item.docId)?.stale;
    if(!claims.length||stale)return [{item,id:item.id,title:item.title,done:!stale&&closed(item),state:stale?'warn':closed(item)?'ok':item.status==='pending'?'pending':'warn',label:stale?'当前版本待核验':statusLabels[item.status]||'待核验'}];
    return claims.map(claim=>{
      const done=claimDecisionCurrent(receipt,claim),state=done?'ok':claim.status==='CONTRADICTED'?'error':claim.status==='SUPPORTED'?'pending':'warn';
      return {item,claim,id:claim.check_id,title:claim.statement,done,state,label:done?'律师已确认':claimStatusLabels[claim.status]||'待核'};
    });
  });
}

export function ClaimDirectory({record,doc,itemId,claimId,onPick,onDocument,onCase,onHelp,busy,native,mode='doc',setMode=()=>{},filter='all',setFilter=()=>{}}){
  const [query,setQuery]=useState('');
  const documents=caseDocuments(record,native),current=documents.find(row=>row.document.id===doc?.id);
  const all=claimDirectoryRows(record,doc?.id,mode),done=all.filter(row=>row.done).length;
  const filtered=all.filter(row=>(filter==='all'||(filter==='done'?row.done:!row.done))&&[row.title,row.item.text,row.item.section,row.claim?.speaker].filter(Boolean).join(' ').toLowerCase().includes(query.trim().toLowerCase()));
  const groups=mode==='material'?record.materials.map(material=>({title:material.title,rows:filtered.flatMap(row=>row.item.refs.filter(ref=>ref.material===material.id).map(ref=>({...row,ref})))})):
    mode==='problem'?[['已确认','ok'],['存在冲突','error'],['待处理','warn'],['待核验','pending']].map(([title,state])=>({title,rows:filtered.filter(row=>row.state===state)})):
      [...new Set(filtered.map(row=>row.item.section||'文书正文'))].map(title=>({title,rows:filtered.filter(row=>(row.item.section||'文书正文')===title)}));
  const diagnostics=record.harnessReceipts?.[doc?.id]?.claimReview?.diagnostics||[];
  return <aside className="claim-directory"><header className="claim-directory-heading"><h2>主张工作清单</h2><p>已确认 {done} / {all.length} 项</p>{doc&&<label className="claim-directory-document"><Icon name="file" size={15}/><select aria-label="切换待核文书" value={doc.id} disabled={busy} onChange={event=>onDocument(event.target.value)}>{documents.map(({document,state})=><option key={document.id} value={document.id}>{document.title||document.name} · {documentStateLabels[state]}</option>)}</select></label>}</header>
    <label className="claim-directory-search"><Icon name="search" size={15}/><input aria-label="搜索主张" placeholder="搜索主张、争点或原文" value={query} onChange={event=>setQuery(event.target.value)}/></label>
    <div className="claim-directory-filters" role="group" aria-label="主张状态筛选">{[['all','全部'],['pending','待处理'],['done','已确认']].map(([value,label])=><button type="button" key={value} aria-pressed={filter===value} onClick={()=>setFilter(value)}>{label}</button>)}</div>
    <Tabs.Root value={mode} onValueChange={setMode} className="claim-directory-tabs"><Tabs.List aria-label="核验目录"><Tabs.Trigger value="doc">按文书</Tabs.Trigger><Tabs.Trigger value="material">按材料</Tabs.Trigger><Tabs.Trigger value="problem">按问题</Tabs.Trigger></Tabs.List></Tabs.Root>
    <nav className="claim-directory-list" aria-label="主张目录">{groups.filter(group=>group.rows.length).map(group=><section key={group.title}><h3>{group.title}</h3>{group.rows.map(row=><button type="button" key={row.id+(row.ref?.id||'')} className={'claim-directory-row '+(row.item.id===itemId&&(!row.claim||row.claim.check_id===claimId)?'selected':'')} disabled={busy} onClick={()=>onPick(row.item.id,row.ref?{kind:row.ref.kind,refId:row.ref.id}:null,row.claim?.check_id||null)}><i className={row.state}/><div><b title={row.title}>{row.title}</b><small className={row.state}>{row.ref?row.ref.position:row.label}</small></div></button>)}</section>)}{!filtered.length&&<p className="claim-directory-empty">当前范围没有主张。</p>}
      {(diagnostics.length>0||current?.stale)&&<section className="claim-directory-scope"><h3>文书范围</h3>{diagnostics.length>0&&<div><span>待核范围</span><b className="warn">{diagnostics.length} 处</b></div>}{current?.stale&&<div><span>当前版本</span><b className="warn">待核验</b></div>}</section>}
    </nav><footer><button className="link" onClick={onCase}>文书管理 <Icon name="right" size={13}/></button>{onHelp&&<button className="link" onClick={onHelp}>快捷键</button>}<small>{record.demo?'虚构示例':'本地案卷'} · {current?.document?.workingFileId?'当前工作稿':'原版文书'}</small></footer></aside>;
}
