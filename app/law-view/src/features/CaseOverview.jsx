import { materialProgress } from '../lib/material-scope.js';
import { taskOverview } from '../lib/audit-tasks.js';
import { useState } from 'react';
import { Button, FileBadge, Icon, Modal } from '../components/ui.jsx';
import { workspace } from '../lib/native.js';
import { BatchIntakeDialog } from './BatchIntake.jsx';
import { caseDocuments, documentWorkAction, workingDocumentLabel } from '../lib/case-documents.js';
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
        {status.extensions.map(row=><p key={row.id}>已追加 {row.newCap-row.previousCap} 积分，累计上限 {row.newCap} · {row.reason} · {new Date(row.timeMs).toLocaleString('zh-CN')}</p>)}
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
  const count=state=>rows.filter(row=>row.state===state).length;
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
  const complete=count('complete');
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
    <main className="page case-overview">
      <header className="heading"><div><h1>案件工作台</h1><p>跟踪各文书的当前版本、核验进度和补证事项。</p></div><div className="actions">{budgetRevision&&<CaseBudget record={record} revision={budgetRevision} busy={busy}/>}<Button className="light" icon="book" disabled={busy||!targets.length} onClick={onReport}>查看核验报告</Button><Button primary icon="upload" disabled={busy} onClick={()=>setIntake(true)}>批量入卷</Button></div></header>
      {(rows.length>0||record.materials.length>0)&&<div className="library-summary workbench-summary" aria-label="案件办理进度"><span><b>{targets.length}</b> 份待核文书</span><span><b>{complete}</b> 份复核完成</span><span><b>{record.materials.length}</b> 份材料</span><span><b>{requestCount}</b> 项补证待办</span></div>}
      <section className="panel workbench-docs" aria-label="文书管理"><header className="panel-head between"><div><h2>待核文书 <small>{rows.length} 份</small></h2><p>根据各文书当前状态继续对应办理事项。</p></div>{next?<span className="status blue">建议继续办理</span>:rows.length>0&&complete===targets.length?<span className="status green">全部复核完成</span>:null}</header>
        {(message||notice)&&<p role="status" className="notice">{message||notice.message}</p>}
        {rows.length>0?<div className="table-wrap workbench-table"><table><thead><tr><th>文件及工作稿</th><th>核验状态</th><th>批准进度</th><th>律师复核</th><th>下一步</th></tr></thead><tbody>{rows.map(row=>{
          const {document,counts,claims,stale,diagnostics,state}=row;
          const approvals=Object.values(document.reviewContext?.claimApproval||{}),approved=approvals.filter(row=>['approved','confirmed'].includes(row.decision)).length;
          const action=documentWorkAction(record,row,{native,preparation,run:run?.documentId===document.id?run:restoredRun?.(document)}),recommended=next?.document.id===document.id;
          const versionLabel=workingDocumentLabel(document).split(' · ').at(-1);
          return <tr key={document.id} className={recommended?'workbench-next':''}><td className="workbench-file"><div className="file"><FileBadge name={document.name} kind={document.kind}/><span><b className="file-name" title={document.title}>{document.name||document.title}</b><small>{versionLabel==='工作稿'?'当前工作稿':`工作稿 ${versionLabel}`} · {state==='reference'?'专项对照文书':'待核文书'}</small></span></div></td><td data-label="核验状态"><div className="doc-state-stack"><span className={'status '+(state==='complete'?'green':state==='reference'?'purple':'blue')}>{action.label}</span>{recommended&&<small className="recommend-next">建议继续</small>}</div></td><td data-label="批准进度">{stale?(claims?'待更新':'—'):approvals.length?approved+'/'+approvals.length:'—'}{!stale&&diagnostics>0&&<small className="warn"> · {diagnostics} 处待核范围</small>}</td><td data-label="律师复核">{stale||!counts.total?'待更新':counts.done+'/'+counts.total}</td><td className="workbench-action"><div className="actions"><Button className={recommended?'':'light'} primary={recommended} icon="right" disabled={busy} onClick={()=>onDocument(document.id)}>{action.button}</Button></div></td></tr>;
        })}</tbody></table></div>:<div className="empty"><Icon name="file" size={28}/><h3>暂无待核文书</h3><p>通过上方批量入卷添加 DOCX 待核文书、证据及对照材料。</p></div>}
      </section>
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
      {(rows.length>0||record.materials.length>0)&&<><div className="gap"/><div className="cols equal workbench-cards"><section className="panel"><header className="panel-head between"><div><h2>证据材料</h2><p>{record.materials.filter(row=>row.evidenceScope!=='exclude').length} 份已纳入 · {record.materials.filter(row=>row.requiresManualInput||row.unparsedRegions?.length).length} 份待补录</p></div><Button className="link" icon="right" disabled={busy} onClick={onMaterials}>整理材料</Button></header><div className="pad">{record.materials.length>0&&<progress className="prototype-native-progress" aria-label="材料解析进度" value={parsedMaterials} max={record.materials.length}/>}<p className="muted">{record.materials.length?parsedMaterials+' / '+record.materials.length+' 份可查看解析原文。'+(missingTexts?missingTexts+' 份有历史解析记录，原文待恢复。':''):'暂无证据材料，请从批量入卷添加。'}</p></div></section>
      <section className="panel"><header className="panel-head between"><div><h2>补证与待重核</h2><p>{conflicts.length>0&&<>{conflicts.length} 项反证 · </>}{requestCount} 项补证待办 · {pendingChanges.length} 份待确认重核</p></div>{(audit.length>0||requests.length>0||pendingChanges.length>0)&&<Button className="link" icon="right" disabled={busy} onClick={onRequests}>查看待办</Button>}</header><div className="pad">{pendingChanges.slice(0,2).map(doc=><div className="list-row" key={doc.id}><span>{doc.name||doc.title} · 待确认重核</span><span className="status amber">待确认</span></div>)}{requests.slice(0,Math.max(0,2-pendingChanges.length)).map(request=><div className="list-row" key={request.id}><span>{request.title}</span><span className="status amber">{request.status}</span></div>)}{!pendingChanges.length&&!requests.length&&<p className="muted">当前没有待补证或待重核事项。</p>}</div></section></div></>}
    </main>
    <BatchIntakeDialog open={intake} record={record} onSubmit={add} onClose={()=>setIntake(false)}/>
  </div>;
}
