import { useEffect, useRef, useState } from 'react';
import { BrandWordmark, Button, Icon, Modal } from './ui.jsx';
import { caseProcedureLabel, workflowSteps, workingDocumentLabel } from '../lib/case-documents.js';
import { isReviewTarget } from '../lib/harness.js';
import './workflow-shell.css';

export function WorkflowBrandBar({onLibrary,onAccount,onTasks,taskCount=0,busy=false,demo=false,children}){
  const [help,setHelp]=useState(false);
  return <><header className="workflow-brandbar appbar">
    {onLibrary?<button type="button" className="brand" aria-label="LawVerify · 返回案件库" disabled={busy} onClick={onLibrary}><BrandWordmark width={124}/></button>:<span className="brand"><BrandWordmark width={124}/></span>}
    {children||<span className="section-name">文书核验工作台</span>}
    <div className="workflow-brand-actions right"><span className="demo-chip"><span className="dot"/>{demo?'演示 · 虚构数据':'本地案卷'}</span>{onTasks&&taskCount>0&&<Button icon="clock" onClick={onTasks}>任务中心 {taskCount}</Button>}{onAccount&&<Button icon="user" disabled={busy} onClick={onAccount}>账号设置</Button>}<Button icon="book" onClick={()=>setHelp(true)}>帮助</Button></div>
  </header><Modal open={help} title="帮助" onClose={()=>setHelp(false)}><div className="body"><div className="stack"><h3>案件办理流程</h3><p>先整理材料，再确认方案和待核主张。启动智能核验后，完整结果会自动进入律师复核。核验报告随时可查，满足导出条件后即可保存 Word。</p><p>在任务中心可查看并继续已登记的任务，原件及核验结果保存在本机。</p><p className="muted">在主张清单中使用 ↑ / ↓ 切换事项，A 批准当前主张。复核时点击引用查看原件及位置，按 R 返回证据。</p></div></div><footer><Button onClick={()=>setHelp(false)}>关闭</Button></footer></Modal></>;
}

export function WorkflowShell({record,document,stage,states=[],schemeTarget=2,reviewProgress,schemeProgress,runState,overview=false,mode='three',onStage,onLibrary,onCase,onMaterials,onDocumentPick,onAccount,onTasks,taskCount=0,onRequests,onRetrySave,requestCount=0,busy,saved,children}){
  const steps=useRef(null);
  const hasDocuments=record.documents.length>0;
  const hasAudit=record.documents.some(doc=>record.harnessReceipts?.[doc.id]?.recheck?.tasks?.length);
  const hasTargets=record.documents.some(isReviewTarget);
  const selectedReference=Boolean(document&&!isReviewTarget(document));
  const hasRun=runState||record.harnessReceipts?.[document?.id]||states[3]==='done'||states[3]==='warning';
  const showRun=hasTargets&&!selectedReference&&stage!==4&&(hasRun||states[2]==='done');
  const runLabel=['failed','cancelled','partial','recovering'].includes(runState)?'核验未完成':
    ['running','saving','cancelling'].includes(runState)?'核验进度':hasRun?'核验记录':'智能核验';
  useEffect(()=>{
    const nav=steps.current;if(!nav)return;
    const center=()=>{const current=nav.querySelector('[aria-current="step"]');if(current&&nav.scrollWidth>nav.clientWidth)nav.scrollLeft=Math.max(0,nav.scrollLeft+current.getBoundingClientRect().left-nav.getBoundingClientRect().left-nav.clientWidth/2+current.offsetWidth/2);};
    center();const observer=new ResizeObserver(center);observer.observe(nav);return()=>observer.disconnect();
  },[stage,overview,hasDocuments]);
  return <div className={`law-workflow workflow-layout-${mode} workflow-stage-${stage}${overview?' workflow-overview':''}`}>
    <WorkflowBrandBar onLibrary={overview?null:onLibrary} onAccount={onAccount} onTasks={onTasks} taskCount={taskCount} busy={busy} demo={record.demo===true}>
    <div className={'workflow-header casebar'+(overview?' casebar-overview':'')}><div className="workflow-breadcrumb case-name"><Button icon="back" className="workflow-case-back" disabled={busy} onClick={overview?onLibrary:onCase}>{overview?'案件库':'案件工作台'}</Button><div className="workflow-case-identity"><h2 className="workflow-case-name" title={record.title}>{record.title}</h2><p>{[record.id,record.type,caseProcedureLabel(record)].filter(Boolean).join(' · ')}</p></div></div><div className="workflow-header-actions case-tools">
      {!overview&&document&&onDocumentPick&&record.documents.length>1&&<label className="workflow-document-select doc-select"><span>当前文书</span><select aria-label="切换待核文书" disabled={busy} value={document.id} onChange={event=>onDocumentPick(event.target.value)}>{record.documents.map(doc=><option key={doc.id} value={doc.id}>{workingDocumentLabel(doc)}</option>)}</select></label>}
      {!overview&&document&&record.documents.length===1&&<span className={stage===5?"compact-doc-name":"single-doc-name"} title={workingDocumentLabel(document)}>{workingDocumentLabel(document)}</span>}
      {!overview&&hasDocuments&&onRequests&&<Button icon="layers" className="light" disabled={busy} onClick={onRequests}>{hasAudit?'审计与补证':'补证待办'} {requestCount}</Button>}

      {!overview&&!saved&&(onRetrySave?<button className="link workflow-unsaved" disabled={busy} onClick={onRetrySave}>重试保存</button>:<span className="workflow-unsaved">等待保存确认</span>)}
    </div></div>
    </WorkflowBrandBar>
    {!overview&&hasDocuments&&<nav ref={steps} className="workflow-steps steps" aria-label="办案流程">
      <div className="workflow-track">
        {workflowSteps(stage,states,schemeTarget).map(({label,target,current,state},index)=>{
          const needsDocument=index===1&&(!hasTargets||selectedReference);
          const progress=index===2?reviewProgress:index===1&&stage!==4&&state!=='done'?schemeProgress:null;
          const title=needsDocument?'选择待核文书后可使用':index===1?'确认方案、批准主张并启动智能核验':label;
          const stay=stage===target;
          return <button type="button" key={label} className={`workflow-step step ${state||'pending'}${current?' current':''}`}
            aria-label={label} aria-current={current?'step':undefined} title={title}
            disabled={busy||needsDocument||!(target===1?onMaterials:onStage)}
            onClick={()=>{if(!stay)target===1?onMaterials():onStage(target);}}>
            <span className="workflow-step-symbol step-number" aria-hidden="true">{state==='done'?<Icon name="check" size={13}/>:index+1}</span>
            <strong>{label}</strong>
            {progress&&
              <small className="workflow-stage-count" title={index===2?'复核进度':progress.grouped?'按原文分组的批准进度':'核验项批准进度'}>{progress.done}/{progress.total}</small>}
          </button>;
        })}
      </div>
      {hasTargets&&<div className="workflow-outputs">
        {showRun&&<Button icon="clock" disabled={busy||!onStage} aria-label={runLabel} title={runLabel} onClick={()=>onStage(4)}>{runLabel}</Button>}
        <Button icon={stage===6?'back':'book'} aria-label={stage===6?'返回复核':'核验报告'} aria-current={stage===6?'page':undefined}
          disabled={busy||!onStage} onClick={()=>onStage(stage===6?5:6)}>{stage===6?'返回复核':'核验报告'}</Button>
      </div>}
    </nav>}
    <div className="workflow-main">{children}</div>
  </div>;
}

export function WorkflowEmpty({title,description,onAction,action}){
  return <section className="workflow-empty"><Icon name="clipboard" size={36}/><h2>{title}</h2><p>{description}</p>{onAction&&<Button primary onClick={onAction}>{action}</Button>}</section>;
}
