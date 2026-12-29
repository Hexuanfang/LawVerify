import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Button, Icon } from '../components/ui.jsx';
import { claimDirectory, rowClaimId } from '../lib/claim-directory.js';
import { findingGroups } from '../lib/review-findings.js';
import { reviewDiagnosticGroups } from '../lib/harness.js';
import { FindingBadge } from './ReviewFindings.jsx';

export { claimDirectoryRows,claimStatusLabels } from '../lib/claim-directory.js';

export function ClaimDirectory({record,doc,itemId,claimId,onPick,busy,native,filter='all',setFilter=()=>{},query,setQuery,directory,type='all',setType,sort='risk',setSort,onPrevious,onNext,previousDisabled,nextDisabled}){
  const [localQuery,setLocalQuery]=useState('');
  const list=useRef(null);
  useLayoutEffect(()=>{
    const selected=list.current?.querySelector('[aria-current="true"]');
    if(!selected)return;
    if(list.current.contains(document.activeElement))selected.focus({preventScroll:true});
    selected.scrollIntoView({block:'nearest',inline:'nearest'});
  },[itemId,claimId,doc?.id]);
  const search=query??localQuery,changeSearch=setQuery||setLocalQuery;
  const {all,done,groups,current}=useMemo(()=>directory||claimDirectory(record,doc?.id,'doc',filter,search,native,{type,sort}),
    [directory,record,doc?.id,filter,search,native,type,sort]);
  const diagnostics=reviewDiagnosticGroups(record.harnessReceipts?.[doc?.id],record.items.filter(item=>item.docId===doc?.id)).filter(({row})=>row.kind!=='MISSING_FIELD');
  return <aside className="claim-directory"><header className="claim-directory-heading side-head compact review-directory-head"><div className="between"><h2>复核清单</h2><small>{done}/{all.length}</small></div><progress value={done} max={all.length||1} aria-label="律师复核进度"/>
    <div className="claim-directory-filters review-tabs" role="group" aria-label="主张状态筛选">{[['pending',`待处理 ${all.length-done}`],['all','全部'],['done','已处理']].map(([value,label])=><button type="button" key={value} aria-pressed={filter===value} onClick={()=>setFilter(value)}>{label}</button>)}</div>
    <label className="claim-directory-search"><Icon name="search" size={15}/><input aria-label="搜索主张" placeholder="搜索主张、原文或位置" value={search} onChange={event=>changeSearch(event.target.value)} onKeyDown={event=>{
      if(event.nativeEvent.isComposing)return;
      if(event.key==='Escape')changeSearch('');
      if(event.key==='Enter'&&!busy){
        event.preventDefault();
        const first=list.current?.querySelector('.claim-directory-row');
        first?.focus();first?.click();
      }
    }}/></label>
    {setType&&<div className="review-directory-options"><select aria-label="筛选核验类型" value={type} onChange={event=>setType(event.target.value)}><option value="all">全部类型</option>{findingGroups.map(([value,label])=><option key={value} value={value}>{label}</option>)}</select><select aria-label="主张排序" value={sort} onChange={event=>setSort(event.target.value)}><option value="risk">风险优先</option><option value="original">原文顺序</option></select></div>}
    </header>
    <nav ref={list} className="claim-directory-list issue-list side-scroll" aria-label="主张目录">{groups.map(group=><section key={group.title}>{group.rows.map(row=>{const selected=row.item.id===itemId&&(row.fragmentOnly||row.claim?rowClaimId(row)===claimId:true);return <button type="button" key={JSON.stringify([row.item.id,row.id,row.ref?.id])} className={'claim-directory-row '+(selected?'selected':'')} aria-current={selected?'true':undefined} disabled={busy} onClick={()=>onPick(row.item.id,row.ref?{kind:row.ref.kind,refId:row.ref.id}:null,rowClaimId(row))}><div><div className="row directory-badges">{row.systemCategory?<FindingBadge label={row.statusLabel} category={row.systemCategory}/>:<small className={'directory-status '+row.state}><i/>{row.label}</small>}{row.done&&<span className="status green">已处理</span>}</div><b title={row.title}>{row.title}</b>{(row.ref?.position||row.item.section)&&<small>{row.ref?.position||row.item.section}</small>}</div></button>;})}</section>)}{!groups.length&&<p className="claim-directory-empty">当前范围没有主张。</p>}
      {(diagnostics.length>0||current?.stale)&&<section className="claim-directory-scope"><h3>文书范围</h3>{diagnostics.length>0&&<div><span>待核范围</span><b className="warn">{diagnostics.length} 处</b></div>}{current?.stale&&<div><span>当前版本</span><b className="warn">待核验</b></div>}</section>}
    </nav><footer className="compact-footer">{onPrevious&&onNext&&<div className="review-directory-navigation"><Button icon="left" aria-label="上一条主张" disabled={previousDisabled} onClick={onPrevious}>上一项</Button><Button aria-label="下一条主张" disabled={nextDisabled} onClick={onNext}>下一项 <Icon name="right" size={14}/></Button></div>}<small>↑↓ 切换 · R 返回证据</small></footer></aside>;
}
