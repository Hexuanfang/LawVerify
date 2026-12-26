import { useEffect, useRef, useState } from 'react';
import { BrandWordmark, Button, Icon, Modal } from './ui.jsx';
import { caseProcedureLabel, workflowSteps, workingDocumentLabel } from '../lib/case-documents.js';
import { isReviewTarget } from '../lib/harness.js';
import './workflow-shell.css';

export function WorkflowBrandBar({onLibrary,onAccount,onTasks,taskCount=0,busy=false,demo=false}){
  const [help,setHelp]=useState(false);
  return <><header className="workflow-brandbar appbar">
    {onLibrary?<button type="button" className="brand" aria-label="LawVerify · 返回案件库" disabled={busy} onClick={onLibrary}><BrandWordmark dark width={118}/></button>:<span className="brand"><BrandWordmark dark width={118}/></span>}
    <span className="section-name">文书核验工作台</span>
    <div className="workflow-brand-actions right"><span className="demo-chip"><span className="dot"/>{demo?'本地交互原型 · 虚构数据':'本地案卷'}</span>{onTasks&&taskCount>0&&<Button icon="clock" onClick={onTasks}>任务中心 {taskCount}</Button>}{onAccount&&<Button icon="user" disabled={busy} onClick={onAccount}>账号设置</Button>}<Button icon="book" onClick={()=>setHelp(true)}>帮助</Button></div>
  </header><Modal open={help} title="帮助" onClose={()=>setHelp(false)}><div className="body"><div className="stack"><h3>案件办理流程</h3><p>材料整理、方案与主张、智能核验、律师复核、核验报告依次保留实际办理进度。</p><p>在任务中心可查看并继续已登记的任务，原件及核验结果保存在本机。</p><p className="muted">在主张清单中使用 ↑ / ↓ 切换事项，A 批准当前主张。复核时点击引用查看原件及位置，按 R 返回证据。</p></div></div><footer><Button onClick={()=>setHelp(false)}>关闭</Button></footer></Modal></>;
}

export function WorkflowShell({record,document,stage,states=[],schemeTarget=2,reviewProgress,schemeProgress,overview=false,mode='three',onStage,onLibrary,onCase,onMaterials,onDocumentPick,onAccount,onTasks,taskCount=0,onRequests,onRetrySave,requestCount=0,caseStatus,busy,saved,children}){
  const steps=useRef(null);
  const hasDocuments=record.documents.length>0;
  const hasAudit=record.documents.some(doc=>record.harnessReceipts?.[doc.id]?.recheck?.tasks?.length);
  const hasTargets=record.documents.some(isReviewTarget);
  const selectedReference=Boolean(document&&!isReviewTarget(document));
  useEffect(()=>{
    const nav=steps.current;if(!nav)return;
    const center=()=>{const current=nav.querySelector('[aria-current="step"]');if(current&&nav.scrollWidth>nav.clientWidth)nav.scrollLeft=Math.max(0,nav.scrollLeft+current.getBoundingClientRect().left-nav.getBoundingClientRect().left-nav.clientWidth/2+current.offsetWidth/2);};
    center();const observer=new ResizeObserver(center);observer.observe(nav);return()=>observer.disconnect();
  },[stage,overview]);
  return <div className={`law-workflow workflow-layout-${mode} workflow-stage-${stage}${overview?' workflow-overview':''}`}>
    <WorkflowBrandBar onLibrary={overview?null:onLibrary} onAccount={onAccount} onTasks={onTasks} taskCount={taskCount} busy={busy} demo={record.demo===true}/>
    <header className={'workflow-header casebar'+(overview?' casebar-overview':'')}><div className="workflow-breadcrumb case-name"><Button icon="back" className="workflow-case-back" disabled={busy} onClick={overview?onLibrary:onCase}>{overview?'案件库':'案件工作台'}</Button><div className="workflow-case-identity"><h2 className="workflow-case-name" title={record.title}>{record.title}</h2><p>{[record.id,record.type,caseProcedureLabel(record)].filter(Boolean).join(' · ')}</p></div></div><div className="workflow-header-actions case-tools">
      {!overview&&document&&onDocumentPick&&<label className="workflow-document-select doc-select"><span>当前文书</span><select aria-label="切换待核文书" disabled={busy} value={document.id} onChange={event=>onDocumentPick(event.target.value)}>{record.documents.map(doc=><option key={doc.id} value={doc.id}>{workingDocumentLabel(doc)}</option>)}</select></label>}
      {!overview&&hasDocuments&&onRequests&&<Button icon="layers" className="light" disabled={busy} onClick={onRequests}>{hasAudit?'审计与补证':'补证待办'} {requestCount}</Button>}
      {caseStatus&&<span className={`workflow-case-status status ${caseStatus.tone==='ok'?'green':caseStatus.tone==='warn'?'amber':'blue'}`}>{caseStatus.label}</span>}
      {!overview&&!saved&&(onRetrySave?<button className="link workflow-unsaved" disabled={busy} onClick={onRetrySave}>重试保存</button>:<span className="workflow-unsaved">等待保存确认</span>)}
    </div></header>
    {!overview&&<nav ref={steps} className="workflow-steps steps" aria-label="五阶段流程">{workflowSteps(stage,states,schemeTarget).map(({label,target,current,state},index)=>{const visual=`${state||'pending'}${current?' current':''}`,needsDocument=target===5?!hasDocuments:target>1&&(!hasTargets||selectedReference&&target<5),progress=target===5?reviewProgress:target===2||target===3?schemeProgress:null;return <button key={label} type="button" className={`workflow-step step ${visual}`} aria-label={label} aria-current={current?'step':undefined} disabled={busy||needsDocument||!(target===1?onMaterials:onStage)} title={needsDocument?'选择待核文书后可使用':state==='done'?`${label} · 已完成`:state==='warning'?`${label} · 仍有待核事项`:label} onClick={()=>target===1?onMaterials():onStage(target)}><span className="workflow-step-symbol step-number" aria-hidden="true">{state==='done'?<Icon name="check" size={13}/>:index+1}</span><strong>{label}</strong>{progress&&<small className="workflow-stage-count">{progress.done}/{progress.total}</small>}</button>;})}</nav>}
    <div className="workflow-main">{children}</div>
  </div>;
}

export function WorkflowEmpty({title,description,onAction,action}){
  return <section className="workflow-empty"><Icon name="clipboard" size={36}/><h2>{title}</h2><p>{description}</p>{onAction&&<Button primary onClick={onAction}>{action}</Button>}</section>;
}
