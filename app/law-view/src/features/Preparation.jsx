import { useEffect, useState } from 'react';
import { Button, Icon } from '../components/ui.jsx';
import { preparationPhaseName, preparationPhaseAmount, preparationPhaseDetail } from '../components/TaskProgress.jsx';
import { ReviewSetup } from './ReviewSetup.jsx';
import {materialStatus} from '../lib/material-scope.js';
import { workingDocumentLabel } from '../lib/case-documents.js';
import { reviewDisplayMessage } from '../lib/harness.js';

function ContextList({contexts,record,online,onConfirm,onApplySettings,running,stage,onStage,onContinue,selectedDocumentId,selectedClaimId,onDocumentPick,onDraftChange,onClaimPage,onClaimEdit,onRetryDecomposition,reviewer}){
  const documents=contexts.map(({result})=>record.documents.find(row=>row.id===result.documentId)).filter(Boolean);
  const selected=documents.some(doc=>doc.id===selectedDocumentId)?selectedDocumentId:documents[0]?.id;
  const settingsApplied=id=>{const ctx=documents.find(doc=>doc.id===id)?.reviewContext;return ctx?.confirmed===true&&ctx.sourceKey===contexts.find(({result})=>result.documentId===id)?.result.document.upstream.sourceKey;};
  const awaiting=contexts.filter(({result})=>!settingsApplied(result.documentId)||documents.find(doc=>doc.id===result.documentId)?.reviewContext?.claimConfirmationPending===true);
  const effectiveStage=stage===3&&!settingsApplied(selected)?2:stage;
  useEffect(()=>{if(effectiveStage!==stage)onStage(effectiveStage);},[effectiveStage,stage,onStage]);
  const selectedDocument=documents.find(doc=>doc.id===selected);
  const selectedDecomposition=contexts.find(({result})=>result.documentId===selected)?.result.document.upstream.decomposition;
  const planBinding=selectedDecomposition?.planBinding;
  const [rangeSummary,setRangeSummary]=useState(null);
  useEffect(()=>{
    if(!selectedDocument||!planBinding||!selectedDecomposition?.unresolvedCount||!onClaimPage||running)return;
    let active=true;
    onClaimPage(selectedDocument,{kind:'unresolved',planBinding,offset:0,limit:1})
      .then(page=>{if(active&&Number.isInteger(page.unresolvedRangeCount)&&page.unresolvedRangeCount>=0)setRangeSummary({documentId:selected,planDigest:planBinding.planDigest,count:page.unresolvedRangeCount});})
      .catch(()=>{/* 保留原始诊断记录计数，等待当前准备结果重新读取。 */});
    return()=>{active=false;};
  },[record.id,selected,planBinding?.planDigest,selectedDecomposition?.unresolvedCount,running]);
  function continueConfirmed(){
    const current=documents.find(doc=>doc.id===selected);
    if(current&&settingsApplied(selected)&&current.reviewContext?.claimConfirmationPending!==true&&!['historical','opponent'].includes(current.reviewContext?.caseDetails?.documentPurpose)){onContinue(selected);return;}
    const next=awaiting[0];if(next){onDocumentPick(next.result.documentId);onStage(settingsApplied(next.result.documentId)?3:2);}else onContinue();
  }
  return <div className={effectiveStage===3?'prep-contexts claims-context':'prep-contexts settings-context page setup-plan-page'}>
    {effectiveStage===2&&<header className="settings-heading"><div><h1>核验方案</h1><p className="muted">{workingDocumentLabel(documents.find(doc=>doc.id===selected)||{})}</p></div></header>}
    {contexts.map(({result})=>{
      const document=documents.find(row=>row.id===result.documentId),upstream=result.document.upstream;
      const decomposition=upstream.decomposition;
      const count=rangeSummary&&document&&rangeSummary.documentId===document.id&&rangeSummary.planDigest===decomposition?.planBinding?.planDigest?rangeSummary.count:null;
      const displayUpstream=count==null?upstream:{...upstream,decomposition:{...decomposition,unresolvedRangeCount:count}};
      const retryable=online&&['PARTIAL','UNAVAILABLE'].includes(decomposition?.stages?.D5)&&decomposition.unresolvedCount>0;
      return document&&<section key={result.documentId} className="prep-context-document" hidden={document.id!==selected}>
        {effectiveStage===3&&result.document.selection?.unscreened>0&&<div className="workflow-risk-banner">{result.document.selection.unscreened} 段在线筛选未返回，已纳入待核范围。</div>}
        {effectiveStage===3&&retryable&&onRetryDecomposition&&<div className="workflow-risk-banner between"><span>仍有 {count==null?`${decomposition.unresolvedCount} 条待解析记录`:`${count} 处待解析范围`}，可重新处理未闭合批次。</span><Button disabled={running} onClick={()=>onRetryDecomposition(document)}>重试未闭合批次</Button></div>}
        <ReviewSetup key={upstream.sourceKey+':'+(document.claimEdits?.digest||'')+':'+(decomposition?.planBinding?.planDigest||'')+':'+(document.reviewContext?.confirmedAt||'')} record={record} document={document} selectedClaimId={document.id===selected?selectedClaimId:null} upstream={displayUpstream} online={online} busy={running} onSave={onConfirm} onApplySettings={onApplySettings} stage={document.id===selected?effectiveStage:2} onStage={onStage} onContinue={continueConfirmed} onDraftChange={onDraftChange} onClaimPage={onClaimPage} onClaimEdit={onClaimEdit} reviewer={reviewer}/>
      </section>;
    })}
  </div>;

}

export function PreparationPage({record,task,online,busy,onConfirm,onApplySettings,onContinue,onRetry,onCancel,onMaterials,stage=2,onStage,selectedDocumentId,selectedClaimId,onDocumentPick,onDraftChange,onClaimPage,onClaimEdit,onRetryDecomposition,reviewer}){
  const running=['running','pausing'].includes(task.state),ready=task.state==='ready'||task.state==='blocked';
  const contexts=(task.results||[]).filter(({result})=>result.document?.upstream);
  if(ready&&contexts.some(({result})=>result.documentId===selectedDocumentId))return <ContextList contexts={contexts} record={record} online={online} onConfirm={onConfirm} onApplySettings={onApplySettings} running={busy} stage={stage} onStage={onStage} onContinue={onContinue} selectedDocumentId={selectedDocumentId} selectedClaimId={selectedClaimId} onDocumentPick={onDocumentPick} onDraftChange={onDraftChange} onClaimPage={onClaimPage} onClaimEdit={onClaimEdit} onRetryDecomposition={onRetryDecomposition} reviewer={reviewer}/>;
  const document=record.documents.find(row=>row.id===selectedDocumentId)||record.documents[0];
  const phase=task.progress?.phase,amount=preparationPhaseAmount(phase);
  const preview=task.progress?.riskPreview;
  const workingHash=document?.workingFile?.hash||document?.file?.hash;
  const risks=task.caseId===record.id&&preview?.documentId===document?.id&&preview?.documentVersion===workingHash?preview?.items||[]:[];
  const heading=stage===3?'主张批准':'核验方案';
  const status=task.state==='error'?'处理未完成':task.state==='paused'?'已暂停':phase?preparationPhaseName(phase.stage):stage===3?'正在读取主张':'正在生成系统推荐方案';
  const materials=record.materials.filter(row=>row.evidenceScope!=='exclude');
  const gaps=materials.filter(row=>materialStatus(row).tone==='warn').length;
  return <div className="prep-contexts settings-context page setup-plan-page">
    <header className="settings-heading"><div><h1>{heading}</h1><p className="muted">{workingDocumentLabel(document||{})}</p></div></header>
    <section className="prep-context-document"><div className="review-setup settings-form plan-settings">
      <div className="settings-body"><div className="settings-columns cols"><div className="settings-main">
        <section className="plan-card panel"><header className="panel-head between"><div><h3>{stage===3?'待核主张':'系统推荐方案'}</h3><p>{stage===3?'读取已确认方案的待核主张。':'根据案卷和文书用途确认关键设置。'}</p></div><span className={'status '+(running?'blue':'amber')}>{running?'处理中':'待确认'}</span></header>
          <div className="pad stack" role={task.state==='error'?'alert':'status'}><b>{status}</b>{task.error?<p className="warn">{reviewDisplayMessage(task.error)}</p>:phase&&<p className="muted">{preparationPhaseDetail(phase.stage)}</p>}{running&&(amount?<progress className="prototype-native-progress" aria-label="当前阶段进度" value={amount.done} max={amount.total||1}/>:<progress className="prototype-native-progress" aria-label="当前阶段进行中"/>)}{amount&&<small>{amount.done} / {amount.total} {amount.label}</small>}</div>
          {risks.length>0&&<div className="pad stack" role="region" aria-label="首批风险线索"><div><b>首批风险线索</b><p className="muted">来自当前工作稿，待证据核验。</p></div>{risks.map((risk,index)=><div className="list-row" key={`${risk.blockId}-${index}`}><div><b>{risk.label}</b>{risk.section&&<small> · {risk.section}</small>}<p>{risk.quote}</p></div></div>)}</div>}
        </section>
      </div><aside className="settings-aside stack"><section className="plan-card plan-summary panel"><header className="panel-head"><h3>方案摘要</h3></header><div className="pad"><div className="list-row"><div><b>当前工作稿</b><p>{workingDocumentLabel(document||{})}</p></div>{document&&<span className="status green">已入卷</span>}</div><div className="list-row"><div><b>证据范围</b><p>{materials.length} 份 · {gaps} 份待补录</p></div></div></div></section><section className="plan-usage panel"><header className="panel-head"><h3>本轮用量</h3></header><div className="pad"><div className="between"><span>实际用量</span><b>{online?'以云端实际用量为准':'本机资料'}</b></div></div></section></aside></div></div>
      <footer className="settings-actions flow-footer"><div className="plan-footer-label"><b>{stage===3?'核对主张':'当前方案待确认'}</b><small>{document&&workingDocumentLabel(document)}</small></div><div className="plan-footer-action">{running?<Button disabled={!task.cancellable||task.state==='pausing'} onClick={onCancel}>{task.state==='pausing'?'正在暂停…':'暂停'}</Button>:<><Button disabled={busy} onClick={onMaterials}>整理材料</Button><Button primary disabled={busy} icon="arrow" onClick={onRetry}>继续办理</Button></>}</div></footer>
    </div></section>
  </div>;
}
