import { useMemo, useState } from 'react';
import { Button, Icon, Tabs } from '../components/ui.jsx';
import { claimDirectory, rowClaimId } from '../lib/claim-directory.js';
import { findingGroups } from '../lib/review-findings.js';

export { claimDirectoryRows,claimStatusLabels } from '../lib/claim-directory.js';

export function ClaimDirectory({record,doc,itemId,claimId,onPick,onHelp,onNextRisk,busy,native,mode='doc',setMode=()=>{},filter='all',setFilter=()=>{},query,setQuery,directory,type='all',setType,sort='risk',setSort,onPrevious,onNext,previousDisabled,nextDisabled}){
  const [localQuery,setLocalQuery]=useState('');
  const search=query??localQuery,changeSearch=setQuery||setLocalQuery;
  const {all,done,groups,filtered,current}=useMemo(()=>directory||claimDirectory(record,doc?.id,mode,filter,search,native),
    [directory,record,doc?.id,mode,filter,search,native]);
  const diagnostics=record.harnessReceipts?.[doc?.id]?.claimReview?.diagnostics||[];
  return <aside className="claim-directory"><header className="claim-directory-heading"><div className="between"><h2>复核清单</h2><small>{done}/{all.length}</small></div><progress value={done} max={all.length||1} aria-label="律师复核进度"/></header>
    <label className="claim-directory-search"><Icon name="search" size={15}/><input aria-label="搜索主张" placeholder="搜索主张、争点或原文" value={search} onChange={event=>changeSearch(event.target.value)}/></label>
    <div className="claim-directory-filters" role="group" aria-label="主张状态筛选">{[['all','全部'],['pending','待处理'],['done','已确认']].map(([value,label])=><button type="button" key={value} aria-pressed={filter===value} onClick={()=>setFilter(value)}>{label}</button>)}</div>
    {setType&&<div className="review-directory-options"><select aria-label="筛选核验类型" value={type} onChange={event=>setType(event.target.value)}><option value="all">全部类型</option>{findingGroups.map(([value,label])=><option key={value} value={value}>{label}</option>)}</select><select aria-label="主张排序" value={sort} onChange={event=>setSort(event.target.value)}><option value="risk">风险优先</option><option value="original">原文顺序</option></select></div>}
    <Tabs.Root value={mode} onValueChange={setMode} className="claim-directory-tabs"><Tabs.List aria-label="核验目录"><Tabs.Trigger value="doc">按文书</Tabs.Trigger><Tabs.Trigger value="material">按材料</Tabs.Trigger><Tabs.Trigger value="problem">按问题</Tabs.Trigger></Tabs.List></Tabs.Root>
    <nav className="claim-directory-list" aria-label="主张目录">{groups.map(group=><section key={group.title}><h3>{group.title}</h3>{group.rows.map(row=>{const selected=row.item.id===itemId&&(row.fragmentOnly||row.claim?rowClaimId(row)===claimId:true);return <button type="button" key={JSON.stringify([row.item.id,row.id,row.ref?.id])} className={'claim-directory-row '+(selected?'selected':'')} aria-current={selected?'true':undefined} disabled={busy} onClick={()=>onPick(row.item.id,row.ref?{kind:row.ref.kind,refId:row.ref.id}:null,rowClaimId(row))}><div><small className={'directory-status '+row.state}><i/>{row.label}</small><b title={row.title}>{row.title}</b>{row.ref?.position&&<small>{row.ref.position}</small>}</div></button>;})}</section>)}{!groups.length&&<p className="claim-directory-empty">{mode==='material'&&filtered.length?'当前主张没有关联材料，可按文书查看。':'当前范围没有主张。'}</p>}
      {(diagnostics.length>0||current?.stale)&&<section className="claim-directory-scope"><h3>文书范围</h3>{diagnostics.length>0&&<div><span>待核范围</span><b className="warn">{diagnostics.length} 处</b></div>}{current?.stale&&<div><span>当前版本</span><b className="warn">待核验</b></div>}</section>}
    </nav><footer>{onPrevious&&onNext&&<div className="review-directory-navigation"><Button icon="left" aria-label="上一条主张" disabled={previousDisabled} onClick={onPrevious}>上一项</Button><Button aria-label="下一条主张" disabled={nextDisabled} onClick={onNext}>下一项 <Icon name="right" size={14}/></Button></div>}{onHelp&&<button className="link" onClick={onHelp}>快捷键</button>}{onNextRisk&&<button className="link" disabled={busy} onClick={onNextRisk}>下一疑点 <Icon name="right" size={13}/></button>}<small>{record.demo?'虚构示例':'本地案卷'} · {current?.document?.workingFileId?'当前工作稿':'原版文书'}</small></footer></aside>;
}
