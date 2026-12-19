import { useEffect, useRef, useState } from 'react';
import { Button, Icon, Modal } from './ui.jsx';
import './workflow-shell.css';

export const workflowStages=['入卷与范围','核验设置','主张确认','智能核验','律师复核','核验报告'];

export function WorkflowShell({record,document,stage,states=[],mode='three',onStage,onLibrary,onCase,onMaterials,onReview,onReport,busy,saved,actions,railActive,children}){
  const [history,setHistory]=useState(false);
  const steps=useRef(null);
  const hasDocuments=record.documents.length>0;
  useEffect(()=>{
    const nav=steps.current;if(!nav)return;
    const center=()=>{const current=nav.querySelector('[aria-current="step"]');if(current&&nav.scrollWidth>nav.clientWidth)nav.scrollLeft=Math.max(0,nav.scrollLeft+current.getBoundingClientRect().left-nav.getBoundingClientRect().left-nav.clientWidth/2+current.offsetWidth/2);};
    center();const observer=new ResizeObserver(center);observer.observe(nav);return()=>observer.disconnect();
  },[stage]);
  const rail=[['案件','archive',1,onCase],['材料','file',1,onMaterials],['核验','clipboard',5,onReview],['报告','clipboard',6,onReport]];
  const current=railActive||(stage===6?'报告':stage===1?'案件':'核验');
  return <div className={`law-workflow workflow-layout-${mode} workflow-stage-${stage}`}>
    <aside className="workflow-rail" aria-label="案卷导航"><button className="workflow-logo" title="案件库" aria-label="LawVerify · 返回案件库" disabled={busy} onClick={onLibrary}><img src={`${import.meta.env.BASE_URL}brand/lawverify-app-icon.svg`} alt=""/><span>LawVerify</span></button><nav>{rail.map(([label,icon,value,handler])=><button type="button" key={label} className={current===label?'active':''} aria-label={label} aria-current={current===label?'page':undefined} disabled={busy||!handler||!hasDocuments&&value>1} onClick={handler}><Icon name={icon} size={21}/><span>{label}</span></button>)}</nav><footer>本机</footer></aside>
    <header className="workflow-header"><div className="workflow-breadcrumb"><button className="link" disabled={busy} onClick={onLibrary}><Icon name="left" size={15}/>案件库</button><button className="workflow-case-name" aria-label="案件详情" title={record.title} disabled={busy} onClick={onCase}>{record.title}</button>{document&&<span className="workflow-document-name" title={document.name||document.title}><i>/</i>{document.name||document.title}</span>}</div><div className="workflow-header-actions"><span className={saved?'workflow-saved':'workflow-unsaved'}>{document?(document.workingFileId||document.workingFile?'修订稿':'原件版本')+' · ':''}{saved?'已保存':'等待保存确认'}</span>{hasDocuments&&(actions||<Button className="workflow-records" onClick={()=>setHistory(true)}>核验记录</Button>)}</div></header>
    <nav ref={steps} className="workflow-steps" aria-label="六阶段流程">{workflowStages.map((label,index)=>{const step=index+1,state=step===stage?'current':states[index]||'pending',needsDocument=!hasDocuments&&step>1;return <div key={label} className="workflow-step-slot"><button type="button" className={`workflow-step ${state}`} aria-current={state==='current'?'step':undefined} disabled={busy||!onStage||needsDocument} title={needsDocument?'添加待核文书后可使用':state==='done'?`${label} · 已完成`:state==='warning'?`${label} · 仍有待核事项`:label} onClick={()=>onStage(step)}><span className="workflow-step-symbol">{state==='done'?<Icon name="check" size={15}/>:state==='warning'?<Icon name="issue" size={15}/>:step}</span><span>{label}</span></button>{index<5&&<Icon name="right" className="workflow-step-divider" size={13}/>}</div>;})}</nav>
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
