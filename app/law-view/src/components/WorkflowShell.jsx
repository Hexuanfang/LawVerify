import { useEffect, useRef, useState } from 'react';
import { BrandWordmark, Button, Icon, Modal } from './ui.jsx';
import { caseProcedureLabel, workflowSteps } from '../lib/case-documents.js';
import { isReviewTarget } from '../lib/harness.js';
import './workflow-shell.css';

export function WorkflowBrandBar({onLibrary,onAccount,onTasks,busy=false}){
  return <header className="workflow-brandbar"><div className="workflow-brand-identity">{onLibrary?<button type="button" className="workflow-brand-link" aria-label="LawVerify · 返回案件库" disabled={busy} onClick={onLibrary}><BrandWordmark dark width={118}/></button>:<BrandWordmark dark width={118}/>}<span>文书核验工作台</span></div><div className="workflow-brand-actions"><span className="workflow-local"><Icon name="shield" size={15}/>本地案卷</span>{onTasks&&<Button onClick={onTasks}>任务中心</Button>}{onAccount&&<Button icon="user" disabled={busy} onClick={onAccount}>账号设置</Button>}</div></header>;
}

export function WorkflowShell({record,document,stage,states=[],schemeTarget=2,reviewProgress,overview=false,mode='three',onStage,onLibrary,onCase,onMaterials,onDocumentPick,onAccount,onTasks,onRequests,onRetrySave,requestCount=0,caseStatus,busy,saved,actions,children}){
  const [history,setHistory]=useState(false);
  const steps=useRef(null);
  const hasDocuments=record.documents.length>0;
  const hasTargets=record.documents.some(isReviewTarget);
  const selectedReference=Boolean(document&&!isReviewTarget(document));
  useEffect(()=>{
    const nav=steps.current;if(!nav)return;
    const center=()=>{const current=nav.querySelector('[aria-current="step"]');if(current&&nav.scrollWidth>nav.clientWidth)nav.scrollLeft=Math.max(0,nav.scrollLeft+current.getBoundingClientRect().left-nav.getBoundingClientRect().left-nav.clientWidth/2+current.offsetWidth/2);};
    center();const observer=new ResizeObserver(center);observer.observe(nav);return()=>observer.disconnect();
  },[stage,overview]);
  return <div className={`law-workflow workflow-layout-${mode} workflow-stage-${stage}${overview?' workflow-overview':''}`}>
    <WorkflowBrandBar onLibrary={overview?null:onLibrary} onAccount={onAccount} onTasks={onTasks} busy={busy}/>
    <header className="workflow-header"><div className="workflow-breadcrumb"><Button icon="left" className="workflow-case-back" disabled={busy} onClick={overview?onLibrary:onCase}>{overview?'案件库':'案件工作台'}</Button><div className="workflow-case-identity"><h2 className="workflow-case-name" title={record.title}>{record.title}</h2><p>{[record.id,record.type,caseProcedureLabel(record)].filter(Boolean).join(' · ')}</p></div></div><div className="workflow-header-actions">
      {!overview&&document&&onDocumentPick&&<label className="workflow-document-select"><span>当前文书</span><select aria-label="切换待核文书" disabled={busy} value={document.id} onChange={event=>onDocumentPick(event.target.value)}>{record.documents.map(doc=><option key={doc.id} value={doc.id}>{doc.name||doc.title}{doc.workingFileId||doc.workingFile?' · 工作稿':''}</option>)}</select></label>}
      {!overview&&hasDocuments&&onRequests&&<Button icon="clipboard" disabled={busy} onClick={onRequests}>补证待办 {requestCount}</Button>}
      {caseStatus&&<span className={`workflow-case-status ${caseStatus.tone||''}`}>{caseStatus.label}</span>}
      {!overview&&(saved?<span className="workflow-saved">已保存</span>:onRetrySave?<button className="link workflow-unsaved" disabled={busy} onClick={onRetrySave}>重试保存</button>:<span className="workflow-unsaved">等待保存确认</span>)}
      {!overview&&hasDocuments&&(actions||<Button className="workflow-records" disabled={busy} onClick={()=>setHistory(true)}>核验记录</Button>)}
    </div></header>
    {!overview&&<nav ref={steps} className="workflow-steps" aria-label="五阶段流程">{workflowSteps(stage,states,schemeTarget).map(({label,target,current,state},index)=>{const visual=current?'current':state||'pending',needsDocument=target===5?!hasDocuments:target>1&&(!hasTargets||selectedReference&&target<5);return <div key={label} className="workflow-step-slot"><button type="button" className={`workflow-step ${visual}`} aria-label={label} aria-current={current?'step':undefined} disabled={busy||needsDocument||!(target===1?onMaterials:onStage)} title={needsDocument?'选择待核文书后可使用':state==='done'?`${label} · 已完成`:state==='warning'?`${label} · 仍有待核事项`:label} onClick={()=>target===1?onMaterials():onStage(target)}><span className="workflow-step-symbol" aria-hidden="true">{!current&&state==='done'?<Icon name="check" size={15}/>:!current&&state==='warning'?<Icon name="issue" size={15}/>:index+1}</span><span>{label}</span>{target===5&&reviewProgress&&<small className="workflow-stage-count" title="当前文书独立主张复核进度">{reviewProgress.done}/{reviewProgress.total}</small>}</button></div>;})}</nav>}
    <div className="workflow-main">{children}</div>
    <Modal open={history} title="核验记录" onClose={()=>setHistory(false)}><div className="history-list">{(record.history||[]).map((entry,index)=><div key={index}><div className="between"><b>{record.items.find(item=>item.id===entry.itemId)?.title||'案卷记录'}</b><small>{entry.time}</small></div><p>{entry.message}</p></div>)}{!record.history?.length&&<p className="empty">尚无核验记录。</p>}</div></Modal>
  </div>;
}

export function WorkflowEmpty({title,description,onAction,action}){
  return <section className="workflow-empty"><Icon name="clipboard" size={36}/><h2>{title}</h2><p>{description}</p>{onAction&&<Button primary onClick={onAction}>{action}</Button>}</section>;
}

export function WorkflowResizeHandle({width,onChange}){
  const drag=useRef(null);
  const clamp=value=>Math.min(560,Math.max(320,value));
  return <div className="workflow-resize-handle" role="separator" aria-label="调整主张详情栏宽度" aria-orientation="vertical" aria-valuemin={320} aria-valuemax={560} aria-valuenow={width} tabIndex={0}
    onPointerDown={event=>{drag.current={x:event.clientX,width};event.currentTarget.setPointerCapture(event.pointerId);}}
    onPointerMove={event=>{if(drag.current)onChange(clamp(drag.current.width+drag.current.x-event.clientX));}}
    onLostPointerCapture={()=>{drag.current=null;}}
    onKeyDown={event=>{if(event.key==='ArrowLeft'||event.key==='ArrowRight'){event.preventDefault();onChange(clamp(width+(event.key==='ArrowLeft'?20:-20)));}}}/>;
}
