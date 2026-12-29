import {displayMessageDates} from '../lib/date-input.js';
import { useEffect, useState } from 'react';
import { Button, Icon, Modal } from '../components/ui.jsx';
import {LegalSourceLink} from '../components/LegalSourceLink.jsx';
import {sourceUrls} from '../lib/source-url.js';
import { capabilityRows, progress } from '../lib/review.js';
import { currentReview, evidenceTaskAudit, nativeAvailable, lookupCase } from '../lib/native.js';
import { claimDecisionCurrent, claimReviewReady, claimSourcesReady, fieldReviewCurrent, isReviewTarget, sourceCoverageReady } from '../lib/harness.js';
import { caseDocuments, documentStateLabels, workingDocumentLabel } from '../lib/case-documents.js';
import { WorkflowShell } from '../components/WorkflowShell.jsx';
import { ReviewFindings } from './ReviewFindings.jsx';
import {SaleComparison, SaleResults} from './SaleBalance.jsx';
import {ReviewHistory} from './ReviewHistory.jsx';
import {CaseFindings} from './CaseFindings.jsx';
import { reportGateTarget } from '../lib/report-navigation.js';
import { reviewFindings } from '../lib/review-findings.js';
import { claimDirectoryRows } from '../lib/claim-directory.js';
import { pendingReportSupplements } from '../lib/supplement-tasks.js';

async function publicationIssue(caseId,{documentId,runId}){
  try{
    const audit=await evidenceTaskAudit(caseId,runId,{stateOnly:true});
    if(audit.runId===runId&&audit.state==='completed')return null;
    return {documentId,message:'核验任务未完成发布，请重新核验当前版本。'};
  }catch(error){
    // 旧案卷和升级前的历史可能没有对应的任务审计，发布时仍由后端校验原件及复核记录。
    if(['案卷任务审计不可用。','核验运行记录不存在。'].includes(error.message))return null;
    return {documentId,message:'无法核对核验任务的发布状态，请重新打开报告。'};
  }
}

function CandidateLookup({record,document,items,revision,canQuery}){
  const [result,setResult]=useState(null),[busy,setBusy]=useState(false);
  const receipt=record.harnessReceipts?.[document.id];
  const candidates=items.flatMap(item=>item.harnessResult?.review?.issues||[]).flatMap(issue=>{
    const comparison=issue.case_comparison;
    if(!comparison?.directions)return [];
    return Object.values(comparison.directions).flatMap(direction=>direction.candidates?.slice(0,1)||[])
      .filter(row=>row.provider==='pkulaw'&&comparison.detail_checks?.some(check=>check.case_number===row.case_number&&check.status==='AUTHORITATIVE_DETAIL_REQUIRED'))
      .map(row=>({runId:receipt.historyRunId,issueId:issue.issue_id,number:row.case_number}));
  });
  const savedLinks=new Set(items.flatMap(item=>sourceUrls(item.note)));
  const canLookup=Boolean(canQuery&&candidates.length&&record.maxPoints&&revision);
  if(!canLookup&&!savedLinks.size)return null;
  async function fetchCandidate(candidate){
    setBusy(true);
    try{setResult(await lookupCase(record.id,revision,document,candidate,record.maxPoints));}
    catch(error){setResult({error:error.message});}
    finally{setBusy(false);}
  }
  return <section className="panel pad">
    {Array.from(savedLinks,url=><p key={url}>复核备注中的原文链接 · <LegalSourceLink url={url}/></p>)}
    {canLookup&&<>
      {candidates.map(row=><Button key={row.number} disabled={busy||!!result} onClick={()=>fetchCandidate(row)}>补查裁判全文 · {row.number}</Button>)}
      <p>仅发送候选案号，按法源查询计费，受案卷积分上限约束。</p>
    </>}
    {busy&&<p>正在查询…</p>}
    {result?.error&&<p role="alert">{result.error}</p>}
    {result?.number&&<div><b>{result.court} · {result.number}</b><p><LegalSourceLink url={result.url}/></p><p>{result.version}</p>
      <p>{result.truncated?'供应商标记为截断':result.text?'返回正文，待核验完整性':'供应商未返回完整正文'}</p>
      <p>{result.reasoning}</p><p>{result.disposition}</p><p>{result.text}</p></div>}
  </section>;
}

export function ReportPage({embedded=false,onBusyChange,workflow,record:sourceRecord,revision,selection,onDocument,onGo,onExport,onGate,onFieldReview,onTask}){
  const documents=sourceRecord.documents.filter(isReviewTarget),record={...sourceRecord,documents,items:sourceRecord.items.filter(item=>documents.some(doc=>doc.id===item.docId))};
  const versionReady=documents.length>0&&(!nativeAvailable()||currentReview(sourceRecord));
  const documentRows=caseDocuments(record,nativeAvailable());
  const currentRows=documentRows.filter(row=>!row.stale),currentItems=currentRows.flatMap(row=>row.items);
  const totals=progress(currentItems);
  const findings=reviewFindings(record,documentRows);
  const supplements=pendingReportSupplements(sourceRecord);
  const ready=versionReady&&currentRows.length===documentRows.length&&totals.total>0&&totals.done===totals.total&&record.documents.every(doc=>currentItems.some(row=>row.docId===doc.id)&&claimReviewReady(record,doc.id));
  const runs=ready&&nativeAvailable()?documents.map(({id})=>({documentId:id,runId:record.harnessReceipts?.[id]?.historyRunId})).filter(row=>row.runId):[];
  const publicationKey=runs.length?JSON.stringify([record.id,runs]):'';
  const [publication,setPublication]=useState(null);
  useEffect(()=>{
    if(!publicationKey)return;
    let active=true;
    const [caseId,targets]=JSON.parse(publicationKey);
    Promise.all(targets.map(target=>publicationIssue(caseId,target))).then(results=>{
      if(active)setPublication({key:publicationKey,issues:results.filter(Boolean)});
    });
    return ()=>{active=false;};
  },[publicationKey]);
  const checking=Boolean(publicationKey&&publication?.key!==publicationKey);
  const issues=publicationKey&&!checking?publication.issues:[];
  const issue=issues[0];
  const pendingPublication=new Set((checking?runs:issues).map(row=>row.documentId));
  const allowed=ready&&!checking&&!issue&&!supplements.length;
  const claimReports=documentRows.map(({document:doc,stale})=>({doc,stale,receipt:record.harnessReceipts?.[doc.id]})).filter(row=>row.receipt?.claimReview);
  const [docId,setDocId]=useState(record.documents.find(doc=>doc.id===selection?.documentId)?.id||record.documents[0]?.id||''),[format,setFormat]=useState('annotated'),[busy,setBusy]=useState(false),[feedback,setFeedback]=useState('');
  useEffect(()=>{onBusyChange?.(busy);return ()=>onBusyChange?.(false);},[busy,onBusyChange]);
  const [fieldReview,setFieldReview]=useState(null);
  const fields=claimReports.flatMap(({doc,receipt,stale})=>stale||!sourceCoverageReady(receipt)?[]:
    (receipt.claimReview.diagnostics||[]).filter(field=>field.kind==='MISSING_FIELD'&&field.field_id&&field.field).map(field=>({doc,receipt,field,confirmed:fieldReviewCurrent(receipt,field)})));
  const claimRows=claimReports.flatMap(({doc,receipt,stale})=>receipt.claimReview.checks.map(claim=>({doc,receipt,claim,stale,confirmed:!stale&&claimDecisionCurrent(receipt,claim)})));
  const reviewRows=claimDirectoryRows(record,null,'case').filter(row=>!row.stale&&!row.referenceOnly);
  const processedReviews=reviewRows.filter(row=>row.done).length;
  const versionIdentityReady=documents.length>0&&currentRows.length===documentRows.length&&(!nativeAvailable()||documentRows.every(({document})=>{const receipt=record.harnessReceipts?.[document.id],hash=document.workingFile?.hash||document.workingFileId||document.file?.hash||document.sha256;return Boolean(hash&&receipt?.document?.sha256===hash&&receipt?.scope?.index_generation);}));
  const coverageBlocks=documentRows.filter(({document,stale})=>!stale&&!sourceCoverageReady(record.harnessReceipts?.[document.id]));
  const coverageReady=versionIdentityReady&&coverageBlocks.length===0;
  const sourcesReady=versionIdentityReady&&claimReports.every(({receipt,stale})=>!stale&&claimSourcesReady(receipt));
  const auditReady=versionIdentityReady&&claimRows.every(row=>row.confirmed)&&fields.every(row=>row.confirmed);
  const fragmentsReady=totals.total>0&&totals.total===totals.done&&record.documents.every(doc=>currentItems.some(row=>row.docId===doc.id));
  const indexGenerations=[...new Set(Object.values(record.harnessReceipts||{}).map(receipt=>receipt.scope?.index_generation).filter(Boolean))];
  const indexLabel=indexGenerations.length?`${indexGenerations.length} 个有效索引`:'待生成';
  const checks=[['当前工作稿、索引和核验回执有效',versionIdentityReady&&!checking&&!issue],['原文覆盖完整',coverageReady],['独立主张必要来源已核',sourcesReady],['全部律师复核记录完成',auditReady],['整段及引用复核完成',fragmentsReady]];
  const pendingFields=fields.filter(row=>!row.confirmed).length;
  const gateCounts=[documentRows.filter(row=>row.stale).length+issues.length,coverageBlocks.length,claimRows.filter(row=>!row.stale&&row.claim.status!=='SUPPORTED').length+pendingFields,claimRows.filter(row=>!row.stale&&!row.confirmed).length+pendingFields,totals.pending];
  if(supplements.length){
    checks.push(['补证待办已完成',false]);
    gateCounts.push(supplements.length);
  }
  const coverage=record.demo?[...new Set(currentItems.flatMap(item=>capabilityRows(record,item).map(row=>row[0])))].map(name=>{
    const rows=currentItems.map(item=>capabilityRows(record,item).find(row=>row[0]===name)).filter(Boolean);
    const counts=rows.reduce((result,row)=>({...result,[row[1]]:(result[row[1]]||0)+1}),{});
    return [name,Object.entries(counts).map(([status,count])=>`${count} 句${status}`).join(' · ')];
  }):(record.harnessCoverage||[]).map(([name,status,description])=>{
    if(currentRows.length===documentRows.length&&!sourceRecord.documents.some(doc=>!isReviewTarget(doc)))return [name,status,description];
    const counts=currentItems.map(item=>item.coverage?.find(row=>row[0]===name)?.[1]).filter(Boolean).reduce((result,value)=>({...result,[value]:(result[value]||0)+1}),{});
    return [name,Object.entries(counts).map(([value,count])=>`${count} 项${value}`).join(' · ')||'未返回',description];
  });
  const firstBlock=checks.findIndex(([,passed])=>!passed);
  const nextStep=[
    '请检查工作稿、索引和核验回执是否对应当前版本。',
    '请检查尚未覆盖的原文。',
    pendingFields?'请复核文书缺项是否适用。':'请核对主张所需的来源。',
    pendingFields?'请复核文书缺项是否适用。':'请补齐尚未完成的律师复核记录。',
    totals.pending?`还有 ${totals.pending} 项正文及引用需要复核。`:'请完成正文及引用复核。',
    '请处理尚未完成的补证事项。'
  ][firstBlock];
  function handleGate(index){
    if(index===5&&supplements.length){onTask(supplements[0]);return;}
    if(index===0&&issue){onGate({documentId:issue.documentId,stage:3});return;}
    const pending=fields.find(row=>!row.confirmed);
    if(pending&&(index===2||index===3)){setFieldReview({...pending,reason:''});return;}
    const target=reportGateTarget(record,documentRows,claimRows,index,nativeAvailable());if(target)onGate(target);
  }
  async function saveField(){
    setBusy(true);setFeedback('');
    try{await onFieldReview(fieldReview);setFieldReview(null);}
    catch(error){setFeedback(error.message);}
    finally{setBusy(false);}
  }
  async function exportFormat(format){setBusy(true);setFeedback('');try{const path=await onExport(docId,format,coverage);setFeedback(path?'Word 已保存至 '+path:'Word 已生成，请查看浏览器下载。');}catch(error){setFeedback('导出失败，'+error.message);}finally{setBusy(false);}}
  const content=<div className="prototype-report-layout page report-page">
      <header className="prototype-report-heading">
        <h1>核验报告</h1>
        <div className="report-counts">
          <span>已完成 {documentRows.filter(row=>row.state==='complete'&&!pendingPublication.has(row.document.id)).length} / {documentRows.length} 份文书</span>
          <span>律师已处理 {processedReviews+fields.length-pendingFields} 项</span>
          <span>待复核 {reviewRows.length-processedReviews+pendingFields} 项</span>
        </div>
        <div className="report-action-bar">
          {allowed?<div className="inline-export">
            {documents.length>1&&<label className="export-document">导出文书<select aria-label="选择导出的文书" value={docId} disabled={busy} onChange={event=>setDocId(event.target.value)}>
              {documents.map(doc=><option value={doc.id} key={doc.id}>{workingDocumentLabel(doc)}</option>)}
            </select></label>}
            <div className="export-choice">
              <div className="word-options" role="radiogroup" aria-label="选择 Word 导出格式">
                {Object.entries({annotated:'带批注 Word',clean:'清洁版 Word'}).map(([value,title])=>
                  <label key={value}><input type="radio" name="export-format" value={value} checked={format===value} disabled={busy} onChange={()=>setFormat(value)}/><span>{title}</span></label>)}
              </div>
              <Button primary icon="download" disabled={busy||!docId} onClick={()=>exportFormat(format)}>{busy?'生成中…':'导出 Word'}</Button>
            </div>
            <small className="muted">{format==='clean'?'保存当前工作稿并附报告。':'保留核验意见、来源与人工记录。'}</small>
          </div>:<>
            <div className="report-footer-status"><b>{checking?'正在核对导出条件':'满足全部条件后可导出 Word'}</b></div>
            {!checking&&firstBlock>=0&&<Button primary icon="arrow" disabled={busy} onClick={()=>handleGate(firstBlock)}>继续处理</Button>}
          </>}
        </div>
      </header>
      <main className="prototype-report-content">
      {feedback&&<p className="notice report-export-feedback" role="status">{feedback}</p>}
      <div className={'workflow-risk-banner report-gate-banner '+(allowed?'success':'')} role="status">
        <Icon name={allowed?'check':'warning'} size={18}/>
        <div><b>{checking?'正在核对核验任务的发布状态':allowed?'全部待核文书均满足正式导出条件':'当前案卷仍有正式导出阻断项'}</b>
          {issue?.message?<p>{issue.message}</p>:!checking&&!allowed&&nextStep&&<p>{nextStep}</p>}
        </div>
      </div>
      {fields.length>0&&onFieldReview&&<section className="panel"><header className="panel-head"><h2>缺项适用性复核</h2></header>
        {fields.map(row=><div className="report-row" key={row.doc.id+row.field.field_id}><div><b>{workingDocumentLabel(row.doc)} · {row.field.field}</b><p>{displayMessageDates(row.confirmed?row.receipt.fieldDecisions[row.field.field_id].reason:row.field.reason)}</p></div>
          <Button disabled={busy} onClick={()=>setFieldReview({...row,reason:''})}>{row.confirmed?'撤销不适用':'复核缺项'}</Button></div>)}</section>}
      {fieldReview&&<Modal open title="复核缺项适用性" onClose={()=>{if(!busy)setFieldReview(null);}}>
        <div className="body"><b>{workingDocumentLabel(fieldReview.doc)} · {fieldReview.field.field}</b>
          <p>{fieldReview.confirmed?'撤销后将重新等待复核。':'请核对原文。若本项适用于当前文书，请补充正文后重新核验。'}</p>
          <label className="field">复核理由<textarea rows={3} maxLength={1000} value={fieldReview.reason} onChange={event=>setFieldReview({...fieldReview,reason:event.target.value})}/></label>
          {feedback&&<p role="alert">{feedback}</p>}</div>
        <footer><Button disabled={busy} onClick={()=>setFieldReview(null)}>取消</Button><Button primary disabled={busy||!fieldReview.reason.trim()} onClick={saveField}>{fieldReview.confirmed?'撤销确认':'确认不适用'}</Button></footer>
      </Modal>}
      <div className="prototype-report-grid cols"><div className="report-findings-column">
      {!!documentRows.length&&<section className="report-summary report-document-status panel"><header className="panel-head"><h2>各文书状态</h2></header>{documentRows.map(({document,state,partial,stale,counts,claims,confirmed,diagnostics})=><div className="report-document-row" key={document.id}><div className="report-document-info"><span className={'document-state '+state}><i/>{pendingPublication.has(document.id)?'待核对发布状态':partial?'部分完成':documentStateLabels[state]}</span><b>{workingDocumentLabel(document)}</b><small>{stale?'等待当前版本回执':`${claims?confirmed:counts.done}/${claims||counts.total} 项律师已处理`}{!stale&&claims?` · 整段 ${counts.done}/${counts.total}`:''}{!stale&&diagnostics?` · ${diagnostics} 处待核范围`:''}</small></div><span className="report-history-actions">{nativeAvailable()&&!record.demo&&<ReviewHistory caseId={record.id} document={document}/>}<button type="button" className="link" onClick={()=>onDocument(document.id)}><Icon name="arrow" size={15}/> {state==='complete'?'查看复核记录':'继续办理'}</button></span></div>)}</section>}
      {documentRows.map(({document,items,stale})=><CaseFindings key={document.id} record={sourceRecord} document={document} items={items} stale={stale} onGo={onGo} onTask={onTask}/>)}
      {currentRows.map(({document,items})=><CandidateLookup key={document.id} record={record} document={document} items={items} revision={revision} canQuery={allowed&&workflow.online}/>)}
      {currentRows.map(({document,items})=><SaleResults key={document.id} receipt={record.harnessReceipts?.[document.id]}
        materials={record.materials} document={document} items={items} onGo={target=>{
          const item=items.find(row=>row.fragmentId===target.fragment_id);
          if(item)onGo(item.id,null,target.check_id);
        }}/>)}
      {currentRows.map(({document,items})=><SaleComparison key={document.id} caseId={record.id} document={document} items={items} receipt={record.harnessReceipts?.[document.id]}/>)}
      <ReviewFindings findings={findings} title={allowed?'核验发现及处置结果':'风险与待办'} onGo={onGo} onDocument={onDocument}/></div><aside className="stack"><section className="export-conditions panel sticky-gates"><header className="panel-head"><h2>正式导出条件</h2><p>{checks.filter(([,passed])=>passed).length} / {checks.length} 项满足</p></header><div className="pad">{checks.map(([title,passed],index)=><div className={'gate '+(passed?'':'blocked')} key={title}><Icon name={passed?'check':'warning'} className={passed?'ok':'warn'} size={17}/><div><b>{title}</b><small className="muted">{passed?'已满足':gateCounts[index]?`${gateCounts[index]} 项待处理`:'待当前版本有效回执'}</small></div>{!passed&&!checking&&<button className="link" onClick={()=>handleGate(index)}>处理</button>}</div>)}</div></section><section className="panel"><header className="panel-head"><h2>用量与记录</h2></header><div className="pad"><div className="between"><span>案卷索引</span><b>{indexLabel}</b></div><div className="between"><span>实际费用</span><b>{record.demo?'0（演示）':'以云端实际用量为准'}</b></div></div></section></aside></div>
      </main>
    </div>;
  return embedded?content:<WorkflowShell {...workflow} busy={busy}>{content}</WorkflowShell>;
}
