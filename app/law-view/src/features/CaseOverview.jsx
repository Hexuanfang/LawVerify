import {displayDateTime} from '../lib/date-input.js';
import { materialProgress, materialStatus } from '../lib/material-scope.js';
import { taskOverview } from '../lib/audit-tasks.js';
import { useState } from 'react';
import { Button, FileBadge, Icon, Modal } from '../components/ui.jsx';
import { workspace } from '../lib/native.js';
import { BatchIntakeDialog } from './BatchIntake.jsx';
import { caseDocuments, documentWorkAction, workingDocumentLabel } from '../lib/case-documents.js';
import { claimDirectory } from '../lib/claim-directory.js';
import {savedApprovalProgress} from '../lib/claim-approval.js';
import { pendingEditReview } from '../lib/claim-adjustment.js';
import { pendingSupplementTasks, supplementStates, supplementTaskState } from '../lib/supplement-tasks.js';
import './review-findings.css';

function CaseBudget({record,revision,busy}) {
  const [status,setStatus]=useState(null),[saving,setSaving]=useState(false),[error,setError]=useState('');
  const [limit,setLimit]=useState(''),[reason,setReason]=useState(''),[id,setId]=useState('');
  const valid=!!status&&/^[0-9]+$/.test(limit)&&Number(limit)>status.maxPoints&&Number(limit)<=2147483648&&reason.trim();
  async function load(){
    setSaving(true);setError('');setLimit('');setReason('');
    try{
      setStatus(await workspace('getCaseBudget',{caseId:record.id,revision}));
      setId(crypto.randomUUID());
    }catch(issue){setError(issue.message);}
    finally{setSaving(false);}
  }
  async function extend(){
    if(!valid||busy||saving)return;
    setSaving(true);setError('');
    try{
      const current=await workspace('extendCaseBudget',{caseId:record.id,revision,extensionId:id,
        previousCap:status.maxPoints,newCap:Number(limit),committedPoints:status.committedPoints,reason:reason.trim()});
      setStatus(current);setLimit('');setReason('');setId(crypto.randomUUID());
    }catch(issue){setError(issue.message);}
    finally{setSaving(false);}
  }
  return <>
    <Button className="light" disabled={busy||saving} onClick={load}>案卷积分</Button>
    {!status&&error&&<span role="alert" className="warn">{error}</span>}
    {status&&<Modal open title="案卷积分" onClose={()=>{if(!saving)setStatus(null);}}>
      <div className="body">
        <p>{record.title}</p>
        <p>累计上限 {status.maxPoints} 积分 · 已用 {status.committedPoints} · 预留 {status.reservedPoints}</p>
        {status.extensions.map(row=><p key={row.id}>已追加 {row.newCap-row.previousCap} 积分，累计上限 {row.newCap} · {row.reason} · {displayDateTime(row.timeMs)}</p>)}
        <label className="field">追加后累计上限<input inputMode="numeric" maxLength={10} value={limit} disabled={saving} onChange={event=>setLimit(event.target.value)}/></label>
        <label className="field">追加原因<input maxLength={300} value={reason} disabled={saving} onChange={event=>setReason(event.target.value)}/></label>
        {valid&&<p>本次追加 {Number(limit)-status.maxPoints} 积分。确认后记入审计，核验需另行启动。</p>}
        {error&&<p role="alert" className="warn">{error}</p>}
      </div>
      <footer><Button disabled={saving} onClick={()=>setStatus(null)}>关闭</Button><Button primary disabled={!valid||busy||saving} onClick={extend}>确认追加</Button></footer>
    </Modal>}
  </>;
}

export function CaseOverview({record,native,busy,notice,preparation,run,restoredRun,requestCount=0,preferredDocumentId,onDocument,onMaterials,onReport,onRequests,onImport,onPrepareMaterials,budgetRevision}) {
  const [intake,setIntake]=useState(false),[message,setMessage]=useState('');
  const rows=caseDocuments(record,native),targets=rows.filter(row=>row.state!=='reference');
  const manual=record.materials.filter(row=>materialStatus(row).tone==='warn').length;
  const pendingChanges=targets.map(row=>row.document).filter(doc=>pendingEditReview(record,doc)||
    pendingSupplementTasks(record,doc).some(task=>supplementTaskState(record,task)==='recheck'));
  const {audit,rows:tasks,legacy:legacyRequests,missing}=taskOverview(record);
  const conflicts=audit.filter(row=>row.action==='REVIEW_CONFLICT');
  const requests=[
    ...audit.filter(row=>row.action!=='SUPPLEMENT').map(row=>({id:row.id,title:row.title,status:row.label})),
    ...tasks.filter(row=>row.state!=='done').map(({task,state})=>({id:task.id,title:task.requirement,status:supplementStates[state]})),
    ...missing.map(row=>({id:row.id,title:row.title,status:'待补证'})),
    ...legacyRequests.map(item=>({id:item.id,title:item.reason||item.title,status:'待补证'}))
  ];
  const next=targets.find(row=>row.document.id===preferredDocumentId&&row.state!=='complete')||targets.find(row=>row.state!=='complete');
  const focus=next?.state==='review'?claimDirectory(record,next.document.id,'doc','pending','',native,{sort:'risk'})
    .navigation.find(row=>!row.stale&&!row.referenceOnly):null;
  const ordered=next?[next,...rows.filter(row=>row!==next)]:rows;
  const hasRequests=Boolean(audit.length||requests.length||pendingChanges.length);
  const inventory=preparation?.caseId===record.id&&preparation.state==='ready'
    ?preparation.results?.[0]?.result?.materialInventory:null;
  const {available:parsedMaterials,missing:missingTexts}=materialProgress(record.materials);
  const quality={indexed:'已建索引',partial:'已建索引 · 待补录',excluded:'已排除',missing:'暂无可检索原文'};

  async function add(_data,batch,updateProgress){
    const result=await onImport(batch,updateProgress);
    setMessage(result.message);
    return result;
  }
  return <div className="case-overview-screen">
    <main className="page case-overview scene-page">
      <header className="scene-title">
        <h1>案件工作台</h1>
        <div className="actions">
          {budgetRevision&&<CaseBudget record={record} revision={budgetRevision} busy={busy}/>}
          {targets.length>0&&<Button className={next?'light':''} primary={!next} icon="book" disabled={busy} onClick={onReport}>查看核验报告</Button>}
          <Button className={rows.length||record.materials.length?'light':''} primary={!rows.length&&!record.materials.length} icon="upload" disabled={busy} onClick={()=>setIntake(true)}>批量入卷</Button>
        </div>
      </header>
      {(message||notice)&&<p role="status" className="notice">{message||notice.message}</p>}
      {rows.length>0?<section className="scene-list" aria-label="文书管理">
        {ordered.map(row=>{
          const {document,counts,claims,stale,diagnostics,state}=row;
          const approvals=savedApprovalProgress(document.reviewContext);
          const action=documentWorkAction(record,row,{native,preparation,run:run?.documentId===document.id?run:restoredRun?.(document)});
          const recommended=next===row;
          const info=[!stale&&approvals?'已批准 '+approvals.done+' / '+approvals.total+(approvals.grouped?' 组':' 项'):'',
            !stale&&counts.total?'已复核 '+counts.done+' / '+counts.total+' 段':'',
            !stale&&diagnostics?diagnostics+' 处待核范围':'',
            stale&&claims?'原核验结果待更新':''].filter(Boolean);
          return <article className="scene-row scene-doc" key={document.id}>
            <div className="scene-identity">
              <span className="scene-paper"><FileBadge name={document.name} kind={document.kind}/></span>
              <div>
                <span className={'scene-state '+state}>{action.label}</span>
                <h2>{workingDocumentLabel(document)}</h2>
                {info.length>0&&<p>{info.join(' · ')}</p>}
                {!stale&&state==='review'&&counts.total>0&&<progress aria-label="当前工作稿复核进度" value={counts.done} max={counts.total}/>}
              </div>
            </div>
            <div className="workbench-action"><Button className={recommended?'':'light'} primary={recommended} disabled={busy} onClick={()=>onDocument(document.id)}>{action.button}<Icon name="arrow" size={16}/></Button></div>
            {recommended&&focus&&<div className="scene-focus">
              <Icon name="clipboard" size={16}/><span>下一项</span><strong>{focus.title}</strong><span>{focus.item.section}</span>
            </div>}
          </article>;
        })}
      </section>:!record.materials.length&&<section className="scene-empty"><Icon name="folder" size={32}/><h2>案卷中还没有文件</h2><p>可以先收材料，等工作稿到手再开始核验。</p></section>}
      {(record.materials.length>0||rows.length>0)&&<section className="scene-resources" aria-label="案卷材料与待办">
        {hasRequests&&<div className="scene-resource">
          <Icon name="clipboard" size={21}/>
          <div><h2>补证与待重核 <small>{[requestCount?requestCount+' 项待补证':'',pendingChanges.length?pendingChanges.length+' 份待重核':'',conflicts.length?conflicts.length+' 项反证':''].filter(Boolean).join(' · ')}</small></h2>

            {pendingChanges.slice(0,2).map(doc=><p key={doc.id}>{doc.name||doc.title} · 待确认重核</p>)}
            {requests.slice(0,Math.max(0,2-pendingChanges.length)).map(request=><p key={request.id}>{request.title} · {request.status}</p>)}
          </div>
          <Button className="link" disabled={busy} onClick={onRequests}>查看待办<Icon name="right" size={15}/></Button>
        </div>}
        <div className="scene-resource">
          <Icon name="folder" size={21}/>
          <div><h2>证据材料{record.materials.length>0&&<small> {record.materials.length} 份</small>}</h2>
            <p>{record.materials.length?[parsedMaterials+' 份可查看原文',manual?manual+' 份待补录':'',missingTexts?missingTexts+' 份原文待恢复':''].filter(Boolean).join(' · '):'尚未添加证据材料'}</p>
          </div>
          <Button primary={!rows.length} className={rows.length?'link':''} disabled={busy} onClick={onMaterials}>整理材料<Icon name="right" size={15}/></Button>
        </div>
      </section>}
      {native&&!rows.length&&record.materials.length>0&&!inventory&&<section className="panel">
        <header className="panel-head between"><h2>材料清单与事实线索</h2>
          <Button disabled={busy} onClick={onPrepareMaterials}>{preparation?.state==='running'?'正在建立本地索引…':'准备材料索引'}</Button>
        </header>
      </section>}
      {!rows.length&&inventory?.length>0&&<section className="panel">
        <header className="panel-head"><h2>材料清单与事实线索</h2></header>
        <div className="pad">{inventory.map(item=>{
          const material=record.materials.find(row=>row.id===item.materialId);
          if(!material||material.file?.hash!==item.sha256)return null;
          return <div key={item.materialId} className="list-row"><div>
            <b>{material.title||material.name||material.file?.name||'未命名材料'}</b>
            <p>{quality[item.quality]} · {item.fragments} 个片段</p>
            {item.paymentFacts?<><p>识别到 {item.paymentFacts.count} 条付款记录，待核对原件</p>
              {item.paymentFacts.examples.map(fact=><div key={fact.fragmentId+'-'+fact.span[0]}>
                <small>{fact.position}</small><p>{fact.text}</p>
              </div>)}</>:item.lead&&<><small>{item.lead.position}</small><p>{item.lead.text}</p></>}
          </div></div>;
        })}</div>
      </section>}

    </main>
    <BatchIntakeDialog open={intake} record={record} onSubmit={add} onClose={()=>setIntake(false)}/>
  </div>;
}
