import {businessLabel,reviewDisplayMessage} from '../lib/harness.js';
import { useState } from 'react';
import { Button, Icon, Status } from '../components/ui.jsx';
import { capabilityRows, closed, progress, referenceGroups, referenceMark, needsSupply, priorityItem, dateLabel } from '../lib/review.js';
import { currentReview, nativeAvailable } from '../lib/native.js';
import { claimDecisionCurrent, claimReviewReady, isReviewTarget } from '../lib/harness.js';
import { caseDocuments, documentStateLabels } from '../lib/case-documents.js';
import { WorkflowShell } from '../components/WorkflowShell.jsx';
import { ReviewFindings } from './ReviewFindings.jsx';
import { reportGateTarget } from '../lib/report-navigation.js';
import { reviewFindings } from '../lib/review-findings.js';

const specialtyResultLabels={BOUND:'当前配置已绑定',NEEDS_INPUT:'待补充',NEEDS_APPROVAL:'待批准',STALE:'待重新确认',NOT_REQUESTED:'未选择',SUPPORTED:'支持',CONTRADICTED:'存在矛盾',INDETERMINATE:'待核',COMPLETE:'已执行',PARTIAL:'部分完成',INCOMPLETE:'未完成',REVIEW_REQUIRED:'待复核',REVIEWED_RULE_MATCH:'已审规则匹配'};

function specialtyExecution(record,documentId,configuration,receipt){
  const aggregate=receipt.caseReview||{};
  const calculation=aggregate.calculations?.find(row=>row.calculation_id===configuration.id);
  if(calculation)return calculation.status;
  const issues=[...(aggregate.issues||[]),...record.items.filter(row=>row.docId===documentId).flatMap(row=>row.harnessResult?.review?.issues||[])].filter(row=>row.check_ids?.includes(configuration.checkId));
  if(configuration.kind==='structured_argument')return issues.find(row=>row.reasoning&&(!configuration.argumentId||row.reasoning.argument_id===configuration.argumentId))?.reasoning.status;
  if(configuration.kind==='case_comparison')return issues.find(row=>row.case_comparison)?.case_comparison.status;
  if(configuration.kind==='rule_applicability'){
    const results=issues.flatMap(row=>row.applicability||[]).filter(row=>!configuration.ruleId||row.rule_id===configuration.ruleId);
    return results.length?results.find(row=>row.status!=='REVIEWED_RULE_MATCH')?.status||'REVIEWED_RULE_MATCH':undefined;
  }
  const section=configuration.kind==='appeal_comparison'?'appeal_comparison':configuration.kind?.startsWith('arbitration_')?'arbitration':null;
  if(section){
    const checks=[...issues.flatMap(row=>row.procedure_review?.checks||[]),...record.items.filter(row=>row.docId===documentId).flatMap(row=>row.harnessResult?.review?.[section]?.checks||[])];
    return checks.find(row=>row.check_id===configuration.checkId)?.verdict;
  }
}

function SpecialtyReport({record}){
  const documents=record.documents.map(document=>[document,record.harnessReceipts?.[document.id]]).filter(([,receipt])=>receipt?.specialtyConfiguration?.some(row=>row.state!=='NOT_REQUESTED'));
  if(!documents.length)return null;
  return <section className="report-summary scope-report"><h2>专项配置及实际核验结果</h2><p>配置状态与本轮实际核验回执分别显示。</p>{documents.map(([document,receipt])=><div key={document.id} className="specialty-repeat"><h3>{document.title||document.name}</h3>{receipt.specialtyConfiguration.filter(row=>row.state!=='NOT_REQUESTED').map(row=>{
    const actual=specialtyExecution(record,document.id,row,receipt);
    const calculation=receipt.caseReview?.calculations?.find(value=>value.calculation_id===row.id);
    return <div key={row.id} className="specialty-repeat-item"><div className="between"><b>{row.label||businessLabel(row.kind,'专项核验')}</b><span className={row.state==='BOUND'?'muted':'warn'}>{specialtyResultLabels[row.state]||businessLabel(row.state)}</span></div><p>{reviewDisplayMessage(row.reason)||'实际核验结果'}{actual?` · ${specialtyResultLabels[actual]||businessLabel(actual)}`:row.state==='BOUND'?' · 未返回该专项执行结果':''}</p>
      {calculation&&<>{calculation.calculated!=null&&<p>复算结果 {calculation.calculated}{calculation.asserted!=null?` · 文书填写 ${calculation.asserted}`:''}{calculation.difference!=null?` · 差额 ${calculation.difference}`:calculation.difference_days!=null?` · 日期差 ${calculation.difference_days} 天`:''}</p>}{calculation.reason&&<p className="muted">{reviewDisplayMessage(calculation.reason)}</p>}{calculation.references?.map((reference,index)=><p key={index} className="muted setup-excerpt">{reference.title||'关联原件'} · {reference.quote||reference.text||''}</p>)}</>}
    </div>;
  })}</div>)}</section>;
}

export function ReportPage({workflow,record:sourceRecord,selection,onDocument,onGo,onExport,onGate}){
  const documents=sourceRecord.documents.filter(isReviewTarget),record={...sourceRecord,documents,items:sourceRecord.items.filter(item=>documents.some(doc=>doc.id===item.docId))};
  const versionReady=documents.length>0&&(!nativeAvailable()||currentReview(sourceRecord));
  const documentRows=caseDocuments(record,nativeAvailable());
  const currentRows=documentRows.filter(row=>!row.stale),currentItems=currentRows.flatMap(row=>row.items);
  const totals=progress(currentItems);
  const findings=reviewFindings(record,documentRows);
  const allowed=versionReady&&currentRows.length===documentRows.length&&totals.total>0&&totals.done===totals.total&&record.documents.every(doc=>currentItems.some(row=>row.docId===doc.id)&&claimReviewReady(record,doc.id));
  const claimReports=documentRows.map(({document:doc,stale})=>({doc,stale,receipt:record.harnessReceipts?.[doc.id]})).filter(row=>row.receipt?.claimReview);
  const [docId,setDocId]=useState(record.documents.find(doc=>doc.id===selection?.documentId)?.id||record.documents[0]?.id||''),[format,setFormat]=useState('annotated'),[busy,setBusy]=useState(false),[feedback,setFeedback]=useState('');
  const claimRows=claimReports.flatMap(({doc,receipt,stale})=>receipt.claimReview.checks.map(claim=>({doc,receipt,claim,stale,confirmed:!stale&&claimDecisionCurrent(receipt,claim)})));
  const confirmedClaims=claimRows.filter(row=>row.confirmed).length;
  const claimCount=claimRows.filter(row=>!row.stale).length;
  const originalOnlyCount=claimRows.filter(row=>!row.stale&&row.claim.original_only).length;
  const versionIdentityReady=documents.length>0&&currentRows.length===documentRows.length&&(!nativeAvailable()||documentRows.every(({document})=>{const receipt=record.harnessReceipts?.[document.id],hash=document.workingFile?.hash||document.workingFileId||document.file?.hash||document.sha256;return Boolean(hash&&receipt?.document?.sha256===hash&&receipt?.scope?.index_generation);}));
  const coverageReady=versionIdentityReady&&documentRows.every(({document})=>{const receipt=record.harnessReceipts?.[document.id];return !receipt?.claimReview||receipt.coverage?.status==='COMPLETE';});
  const sourcesReady=versionIdentityReady&&claimReports.every(({receipt,stale})=>!stale&&receipt.claimReview.status==='COMPLETE'&&receipt.claimReview.checks.every(claim=>claim.status==='SUPPORTED'));
  const auditReady=versionIdentityReady&&claimRows.every(row=>row.confirmed);
  const fragmentsReady=totals.total>0&&totals.total===totals.done&&record.documents.every(doc=>currentItems.some(row=>row.docId===doc.id));
  const checks=[['当前工作稿和索引有效',versionIdentityReady],['原文覆盖完整',coverageReady],['独立主张必要来源已核',sourcesReady],['全部律师复核记录完成',auditReady],['整段及引用复核完成',fragmentsReady]];
  const directoryDoc=sourceRecord.documents.find(doc=>doc.id===selection?.documentId)||sourceRecord.documents[0];
  const pending=currentItems.filter(item=>!closed(item)), retained=currentItems.filter(item=>item.status==='retained'),passed=currentItems.filter(item=>item.status==='pass'),target=priorityItem(currentItems),missing=pending.filter(needsSupply);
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
  function handleGate(index){const target=reportGateTarget(record,documentRows,claimRows,index,nativeAvailable());if(target)onGate(target);}
  async function exportFormat(format){setBusy(true);setFeedback('');try{const path=await onExport(docId,format,coverage);setFeedback(path?'Word 已保存至 '+path:'Word 已生成，请查看浏览器下载。');}catch(error){setFeedback('导出失败，'+error.message);}finally{setBusy(false);}}
  const row=item=><article className="report-entry" key={item.id}><div className="between"><div className="report-entry-title"><small>{record.documents.find(doc=>doc.id===item.docId)?.title} · 第 {record.items.filter(row=>row.docId===item.docId).indexOf(item)+1} 句</small><h3>{item.title}</h3><Status status={item.status}/></div><button className="link" onClick={()=>onGo(item.id)}>定位正文 <Icon name="right"/></button></div><p>{closed(item)?item.reason||'已核对对应事实与引用。':item.text}</p>{!closed(item)&&item.reason&&<p className="warn">{item.reason}</p>}{item.dateChecks&&<p className="ok">关联日期已复核 · {dateLabel(item.dateChecks.due)} / {dateLabel(item.dateChecks.loss)} · 交付与验收沿用原结论</p>}{item.linkedDate&&<p className="muted">关联起算日已同步 · {dateLabel(item.linkedDate)}</p>}{item.supplement&&<p className="muted">补证依据 · {item.supplement.title}{item.supplement.pending?' · 待解析':''}</p>}<div className="report-ref-tags">{referenceGroups(item).map(group=><span className={'citation '+group.kind} key={group.kind}>{group.label} {group.refs.filter(ref=>referenceMark(item,ref)).length}/{group.refs.length}</span>)}</div><details className="secondary"><summary>引用依据与核验记录</summary>{referenceGroups(item).map(group=><section key={group.kind}><h4>{group.label} {group.refs.length} 处</h4>{group.refs.map(ref=><div className="report-source" key={ref.id}><span>{record.materials.find(row=>row.id===ref.material)?.title||ref.title||'未匹配原件'} · {ref.position}</span><span className="muted">{referenceMark(item,ref)||'待核对'}</span><button className="link" onClick={()=>onGo(item.id,{kind:ref.kind,refId:ref.id})}>查看出处 →</button></div>)}</section>)}{item.supplement&&<p>{item.supplement.detail||'原文件已登记，待解析。'}</p>}{item.note&&<p>核验备注 · {item.note}</p>}{item.harnessResult&&<p>系统初核 · {businessLabel(item.harnessResult.conclusion?.status)}</p>}</details></article>;
  return <WorkflowShell {...workflow} busy={busy}>
    <div className="prototype-report-layout"><main className="prototype-report-content">
      <header className="prototype-report-heading"><div><h1>核验报告</h1><p>{record.title} · {directoryDoc?.name||directoryDoc?.title||'案卷'} · {record.documents.length} 份待核文书</p></div></header>{feedback&&<p className="notice report-export-feedback" role="status">{feedback}</p>}
      <div className={'workflow-risk-banner report-gate-banner '+(allowed?'success':'')} role="status"><Icon name={allowed?'check':'issue'} size={20}/><div><b>{allowed?'全部待核文书均满足正式导出条件':'当前案卷仍有正式导出阻断项'}</b><p>{allowed?'可选择带批注版或清洁版 Word。':`优先处理：${checks[firstBlock]?.[0]||'当前文书核验'}`}</p></div></div>
      <section className="prototype-metrics report-metrics"><div><strong>{documentRows.length}</strong><span>份文书</span></div><div><strong className="ok">{documentRows.filter(row=>row.state==='complete').length}</strong><span>份复核完成</span></div><div><strong className="warn">{claimCount-confirmedClaims}</strong><span>项主张待复核</span></div><div><strong>{totals.done} / {totals.total}</strong><span>整段复核</span></div></section>
      <div className="prototype-report-grid"><div className="report-findings-column">
      {!!documentRows.length&&<section className="report-summary report-document-status"><h2>各文书核验状态</h2>{documentRows.map(({document,state,partial,stale,counts,claims,confirmed,diagnostics})=><div className="report-document-row" key={document.id}><div className="report-document-info"><span className={'document-state '+state}><i/>{partial?'部分完成':documentStateLabels[state]}</span><b>{document.title||document.name}</b><small>{document.name&&document.name!==document.title?document.name+' · ':''}{stale?'等待当前版本回执':`${counts.done}/${counts.total} 句完成`}{!stale&&claims?` · 独立主张 ${confirmed}/${claims}`:''}{!stale&&diagnostics?` · ${diagnostics} 处待核范围`:''}</small></div><Button onClick={()=>onDocument(document.id)}>{state==='complete'?'查看文书':'继续处理'}</Button></div>)}</section>}
      <ReviewFindings findings={findings} onGo={onGo} onDocument={onDocument}/></div><section className="prototype-report-card export-conditions"><header><h2>正式导出条件</h2><p className="muted">{checks.filter(([,passed])=>passed).length} / {checks.length} 项满足</p></header>{checks.map(([title,passed],index)=><div className="export-check-row" key={title}><Icon name={passed?'check':'issue'} className={passed?'ok':'warn'} size={17}/><div><b>{title}</b><small className="muted">{passed?'已满足':'待处理'}</small></div>{!passed&&(index===firstBlock?<small className="warn">优先</small>:<button className="link" onClick={()=>handleGate(index)}>处理 <Icon name="right" size={13}/></button>)}</div>)}</section></div>
      <details className="extra-report-detail"><summary>查看完整核验报告与历史依据</summary>
      <section className="report-summary"><div className="between"><h2>{allowed?'全部主张已处理':totals.pending?`还有 ${totals.pending} 句待完成`:'仍有文书或独立主张待核'}</h2><b>人工核验进度 {totals.done} / {totals.total} 句</b></div><progress value={totals.done} max={totals.total||1}/><div className="report-counts"><span>已完成 {totals.done}</span><span>待补证 {missing.length}</span><span>待复核 {pending.filter(item=>!needsSupply(item)&&item.status!=='pending').length}</span><span>待核验 {pending.filter(item=>item.status==='pending').length}</span></div><div className="report-summary-bottom"><span className="ok">{totals.passed} 句整句通过</span><span>{totals.retained} 句确认保留</span>{retained.length>0&&<a href="#retained-results">查看保留理由 ↓</a>}{target&&<Button primary onClick={()=>onGo(target.id)}>继续处理 · {target.title}</Button>}</div>{missing.length>0&&<div className="report-gaps"><b>还缺材料</b>{missing.map(item=><button key={item.id} className="link" onClick={()=>onGo(item.id)}>{item.title} · {item.reason||'登记补充材料'}<Icon name="right" size={14}/></button>)}</div>}</section>

      {coverage.length>0&&<section className="report-summary scope-report"><h2>当前核验范围 {record.demo&&<small>示例</small>}</h2><p>汇总已检查、待复核与未执行事项。</p><div className="scope-grid">{coverage.map(row=><div key={row[0]}><b>{row[0]}</b><span>{row[1]}</span>{row[2]&&<small>{row[2]}</small>}</div>)}</div></section>}
      <SpecialtyReport record={{...record,documents:currentRows.map(row=>row.document),items:currentItems}}/>
      {claimReports.length>0&&<section className="report-summary"><h2>{originalOnlyCount?'主张及原文事项核验与复核':'独立主张核验与复核'}</h2>{claimReports.map(({doc,receipt,stale})=><details className="secondary" key={doc.id} open><summary>{doc.title||doc.name} · {stale?'历史回执，当前版本待核':`已确认 ${receipt.claimReview.checks.filter(row=>claimDecisionCurrent(receipt,row)).length}/${receipt.claimReview.checks.length} 项`}</summary>
        {receipt.claimReview.checks.map(claim=><div className="report-source" key={claim.check_id}><span>{claim.original_only?'原文核验事项 · ':''}{claim.statement} · {stale?'历史结果，待更新':claim.dispatch_state==='NOT_EXECUTED'?'未执行':claim.status==='SUPPORTED'?'证据支持':claim.status==='CONTRADICTED'?'存在冲突':claim.status==='MISSING_EVIDENCE'?'缺少依据':claim.status==='INCOMPLETE'?'未完成':'待复核'}</span><span>{stale?'待更新':claimDecisionCurrent(receipt,claim)?'已确认':'待确认'}</span>{!stale&&claim.fragment_id&&<button className="link" onClick={()=>onGo(`${doc.id}:${claim.fragment_id}`,null,claim.check_id)}>定位正文 →</button>}</div>)}
        {!!receipt.claimReview.diagnostics?.length&&<details className="secondary"><summary>待核范围（{receipt.claimReview.diagnostics.length} 项）</summary>{receipt.claimReview.diagnostics.map((row,index)=><p key={index} className="warn">{row.kind==='MISSING_FIELD'?'字段待确认':row.kind==='DECOMPOSITION_UNRESOLVED'?'拆解待解析':row.kind==='HARNESS_DISCOVERED_CLAIM'?'新主张待独立复核':'未完成调度'} · {row.anchor_refs?.map(anchor=>anchor.quote).filter(Boolean).join(' / ')||row.reason}</p>)}</details>}</details>)}</section>}
      {pending.length>0&&<><h2 className="report-section-heading">未处理事项 <small>{pending.length} 句</small></h2>{pending.map(row)}</>}{retained.length>0&&<><h2 id="retained-results" className="report-section-heading">确认保留的结论 <small>{retained.length} 句 · 导出时记录保留理由</small></h2>{retained.map(row)}</>}{passed.length>0&&<><h2 className="report-section-heading">整句已通过 <small>{passed.length} 句</small></h2>{passed.map(row)}</>}
      {!currentItems.length&&<p className="empty">当前版本尚无可用核验回执，请完成文书核验。</p>}
      </details></main>
      <footer className="report-action-bar"><div className="report-footer-status"><div><b>{allowed?'全部导出条件已满足':'正式导出条件待满足'}</b><small>{checks.filter(([,passed])=>passed).length} / {checks.length} 项满足 · 以当前版本有效回执及律师复核记录为准</small></div>{!allowed&&firstBlock>=0&&<Button primary disabled={busy} onClick={()=>handleGate(firstBlock)}>优先处理</Button>}</div><div className="top-actions"><select aria-label="选择导出文书" value={docId} onChange={event=>setDocId(event.target.value)}>{record.documents.map(doc=><option value={doc.id} key={doc.id}>{doc.name} · {doc.workingFileId?'当前工作稿':'原版文书'}</option>)}</select><select aria-label="导出格式" value={format} onChange={event=>setFormat(event.target.value)}><option value="annotated">带批注 Word</option><option value="clean">清洁版 Word</option></select><Button primary icon="download" disabled={!allowed||busy||!docId} onClick={()=>exportFormat(format)}>{busy?'生成中…':'导出 Word'}</Button></div></footer>
  </div></WorkflowShell>;
}
