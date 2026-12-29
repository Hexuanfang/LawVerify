import { useEffect, useState } from 'react';
import { Button } from '../components/ui.jsx';
import { preparationPhaseName, preparationPhaseAmount, preparationPhaseDetail } from '../components/TaskProgress.jsx';
import { TaskHeading } from '../components/TaskHeading.jsx';
import { ReviewSetup } from './ReviewSetup.jsx';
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
  function continueConfirmed(completeEvidence=false){
    const current=documents.find(doc=>doc.id===selected);
    if(current&&settingsApplied(selected)&&current.reviewContext?.claimConfirmationPending!==true&&!['historical','opponent'].includes(current.reviewContext?.caseDetails?.documentPurpose)){onContinue(selected,completeEvidence===true);return;}
    const next=awaiting[0];if(next){onDocumentPick(next.result.documentId);onStage(settingsApplied(next.result.documentId)?3:2);}else onContinue();
  }
  return <div className="prep-contexts claims-context">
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
  const heading=stage===3?'待核主张':'核验方案';
  const status=task.state==='error'?'处理未完成':task.state==='paused'?'已暂停':task.waitingForService?'已保存完成的批次，正在等待云端服务恢复':phase?preparationPhaseName(phase.stage):stage===3?'正在读取主张':'正在生成系统推荐方案';
  const actions=running?<Button disabled={!task.cancellable||task.state==='pausing'} onClick={onCancel}>{task.state==='pausing'?'正在暂停…':'暂停'}</Button>:<><Button disabled={busy} onClick={onMaterials}>整理材料</Button><Button primary disabled={busy} icon="arrow" onClick={onRetry}>继续办理</Button></>;
  const progress=running&&(amount?<progress className="prototype-native-progress" aria-label="当前阶段进度" value={amount.done} max={amount.total||1}/>:<progress className="prototype-native-progress" aria-label="当前阶段进行中"/>);
  const name=workingDocumentLabel(document||{});
  const state=task.state==='pausing'?'正在暂停':task.state==='paused'?'已暂停':task.waitingForService?'等待服务':running?'处理中':'待处理';
  return <section className="claim-reading" aria-label={stage===3?'主张批准':'核验方案'}>
    <TaskHeading title={heading} status={state} tone={running&&!task.waitingForService?'blue':'amber'} documentName={name}>
      {actions}
    </TaskHeading>
    <div className="claim-reading-body">
      <section className="claim-reading-progress" aria-label="处理进度">
        <div role={task.state==='error'?'alert':'status'}>
          <div className="claim-reading-phase"><b>{status}</b>{amount&&<span>{amount.done} / {amount.total} {amount.label}</span>}</div>
          {progress}
          {task.error?<p className="warn">{reviewDisplayMessage(task.error)}</p>:phase&&running&&!task.waitingForService&&<p>{preparationPhaseDetail(phase.stage)}</p>}
        </div>
      </section>
      {risks.length>0&&<section className="claim-reading-risks" aria-label="首批风险线索">
        <header><h2>首批风险线索</h2><span>{risks.length} 条</span></header>
        <p>来自当前工作稿，待证据核验。</p>
        <ol>{risks.map((risk,index)=><li key={`${risk.blockId}-${index}`}>
          <div><b>{risk.label}</b>{risk.section&&<small>{risk.section}</small>}</div>
          <p>{risk.quote}</p>
        </li>)}</ol>
      </section>}
    </div>
  </section>;
}
