import {businessLabel,reviewDisplayMessage} from '../lib/harness.js';
import { useState } from 'react';
import { Button, DropdownMenu, Icon, Status } from '../components/ui.jsx';
import { capabilityRows, closed, progress, referenceGroups, referenceMark, needsSupply, priorityItem, dateLabel } from '../lib/review.js';
import { currentReview, nativeAvailable } from '../lib/native.js';
import { claimDecisionCurrent, claimReviewReady, isReviewTarget } from '../lib/harness.js';
import { caseDocuments, documentStateLabels } from '../lib/case-documents.js';
import { WorkflowShell } from '../components/WorkflowShell.jsx';
import { ClaimDirectory } from './ClaimDirectory.jsx';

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

export function ReportPage({workflow,record:sourceRecord,selection,onDocumentPick,onBack,onDocument,onGo,onExport}){
  const documents=sourceRecord.documents.filter(isReviewTarget),record={...sourceRecord,documents,items:sourceRecord.items.filter(item=>documents.some(doc=>doc.id===item.docId))};
  const totals=progress(record.items), versionReady=documents.length>0&&(!nativeAvailable()||currentReview(sourceRecord));
  const documentRows=caseDocuments(record,nativeAvailable());
  const allowed=versionReady&&totals.total>0&&totals.done===totals.total&&record.documents.every(doc=>record.items.some(row=>row.docId===doc.id)&&claimReviewReady(record,doc.id));
  const claimReports=documentRows.map(({document:doc,stale})=>({doc,stale,receipt:record.harnessReceipts?.[doc.id]})).filter(row=>row.receipt?.claimReview);
  const [docId,setDocId]=useState(record.documents[0]?.id||''),[busy,setBusy]=useState(false),[feedback,setFeedback]=useState('');
  const [directoryMode,setDirectoryMode]=useState('doc'),[directoryFilter,setDirectoryFilter]=useState('all');
  const claimRows=claimReports.flatMap(({doc,receipt,stale})=>receipt.claimReview.checks.map(claim=>({doc,receipt,claim,stale,confirmed:!stale&&claimDecisionCurrent(receipt,claim)})));
  const confirmedClaims=claimRows.filter(row=>row.confirmed).length;
  const claimCount=claimRows.length;
  const versionIdentityReady=documents.length>0&&(!nativeAvailable()||documentRows.every(({document,stale})=>{const receipt=record.harnessReceipts?.[document.id],hash=document.workingFile?.hash||document.workingFileId||document.file?.hash||document.sha256;return !stale&&Boolean(hash&&receipt?.document?.sha256===hash&&receipt?.scope?.index_generation);}));
  const coverageReady=versionIdentityReady&&documentRows.every(({document})=>{const receipt=record.harnessReceipts?.[document.id];return !receipt?.claimReview||receipt.coverage?.status==='COMPLETE';});
  const sourcesReady=versionIdentityReady&&claimReports.every(({receipt,stale})=>!stale&&receipt.claimReview.status==='COMPLETE'&&receipt.claimReview.checks.every(claim=>claim.status==='SUPPORTED'));
  const auditReady=versionIdentityReady&&claimRows.every(row=>row.confirmed);
  const fragmentsReady=totals.total>0&&totals.total===totals.done&&record.documents.every(doc=>record.items.some(row=>row.docId===doc.id));
  const checks=[['当前工作稿和索引有效',versionIdentityReady],['原文覆盖完整',coverageReady],['独立主张必要来源已核',sourcesReady],['全部律师复核记录完成',auditReady],['整段及引用复核完成',fragmentsReady]];
  const directoryDoc=sourceRecord.documents.find(doc=>doc.id===selection?.documentId)||sourceRecord.documents[0];
  const pending=record.items.filter(item=>!closed(item)), retained=record.items.filter(item=>item.status==='retained'),passed=record.items.filter(item=>item.status==='pass'),target=priorityItem(record.items),missing=pending.filter(needsSupply);
  const coverage=record.demo?[...new Set(record.items.flatMap(item=>capabilityRows(record,item).map(row=>row[0])))].map(name=>{
    const rows=record.items.map(item=>capabilityRows(record,item).find(row=>row[0]===name)).filter(Boolean);
    const counts=rows.reduce((result,row)=>({...result,[row[1]]:(result[row[1]]||0)+1}),{});
    return [name,Object.entries(counts).map(([status,count])=>`${count} 句${status}`).join(' · ')];
  }):(record.harnessCoverage||[]).map(([name,status,description])=>{
    if(!sourceRecord.documents.some(doc=>!isReviewTarget(doc)))return [name,status,description];
    const counts=record.items.map(item=>item.coverage?.find(row=>row[0]===name)?.[1]).filter(Boolean).reduce((result,value)=>({...result,[value]:(result[value]||0)+1}),{});
    return [name,Object.entries(counts).map(([value,count])=>`${count} 项${value}`).join(' · ')||'未返回',description];
  });
  function handleGate(index){
    if(index===0){workflow.onStage(4);return;}
    if(index===1){workflow.onStage(3);return;}
    if(index===2||index===3){const row=claimRows.find(row=>!row.stale&&row.claim.fragment_id&&(index===2?row.claim.status!=='SUPPORTED':!row.confirmed));if(row){onGo(`${row.doc.id}:${row.claim.fragment_id}`,null,row.claim.check_id);return;}workflow.onStage(3);return;}
    if(target)onGo(target.id);else workflow.onStage(5);
  }
  async function exportFormat(format){setBusy(true);setFeedback('');try{const path=await onExport(docId,format,coverage);setFeedback(path?'Word 已保存至 '+path:'Word 已生成，请查看浏览器下载。');}catch(error){setFeedback('导出失败，'+error.message);}finally{setBusy(false);}}
  const row=item=><article className="report-entry" key={item.id}><div className="between"><div className="report-entry-title"><small>{record.documents.find(doc=>doc.id===item.docId)?.title} · 第 {record.items.filter(row=>row.docId===item.docId).indexOf(item)+1} 句</small><h3>{item.title}</h3><Status status={item.status}/></div><button className="link" onClick={()=>onGo(item.id)}>定位正文 <Icon name="right"/></button></div><p>{closed(item)?item.reason||'已核对对应事实与引用。':item.text}</p>{!closed(item)&&item.reason&&<p className="warn">{item.reason}</p>}{item.dateChecks&&<p className="ok">关联日期已复核 · {dateLabel(item.dateChecks.due)} / {dateLabel(item.dateChecks.loss)} · 交付与验收沿用原结论</p>}{item.linkedDate&&<p className="muted">关联起算日已同步 · {dateLabel(item.linkedDate)}</p>}{item.supplement&&<p className="muted">补证依据 · {item.supplement.title}{item.supplement.pending?' · 待解析':''}</p>}<div className="report-ref-tags">{referenceGroups(item).map(group=><span className={'citation '+group.kind} key={group.kind}>{group.label} {group.refs.filter(ref=>referenceMark(item,ref)).length}/{group.refs.length}</span>)}</div><details className="secondary"><summary>引用依据与核验记录</summary>{referenceGroups(item).map(group=><section key={group.kind}><h4>{group.label} {group.refs.length} 处</h4>{group.refs.map(ref=><div className="report-source" key={ref.id}><span>{record.materials.find(row=>row.id===ref.material)?.title||ref.title||'未匹配原件'} · {ref.position}</span><span className="muted">{referenceMark(item,ref)||'待核对'}</span><button className="link" onClick={()=>onGo(item.id,{kind:ref.kind,refId:ref.id})}>查看出处 →</button></div>)}</section>)}{item.supplement&&<p>{item.supplement.detail||'原文件已登记，待解析。'}</p>}{item.note&&<p>核验备注 · {item.note}</p>}{item.harnessResult&&<p>系统初核 · {businessLabel(item.harnessResult.conclusion?.status)}</p>}</details></article>;
  return <WorkflowShell {...workflow} busy={busy}>
    <div className="prototype-report-layout"><div className="report-directory-holder"><ClaimDirectory record={sourceRecord} doc={directoryDoc} itemId={selection?.itemId} claimId={selection?.claimId} onPick={onGo} onDocument={onDocumentPick} onCase={workflow.onCase} busy={busy} native={nativeAvailable()} mode={directoryMode} setMode={setDirectoryMode} filter={directoryFilter} setFilter={setDirectoryFilter}/></div><main className="prototype-report-content">
      <header className="prototype-report-heading"><div><h1>核验报告</h1><p>{record.title} · {directoryDoc?.name||directoryDoc?.title||'案卷'} · {record.documents.length} 份待核文书</p></div><div className="top-actions"><Button onClick={onBack}>返回</Button>{record.documents.length>1&&<select aria-label="选择导出文书" value={docId} onChange={event=>setDocId(event.target.value)}>{record.documents.map(doc=><option value={doc.id} key={doc.id}>{doc.name}</option>)}</select>}<DropdownMenu.Root><DropdownMenu.Trigger asChild><Button primary disabled={!allowed||busy||!docId}>{busy?'生成中…':'导出 Word'}<Icon name="down" size={14}/></Button></DropdownMenu.Trigger><DropdownMenu.Portal><DropdownMenu.Content className="menu-panel" sideOffset={6}><DropdownMenu.Item onSelect={()=>exportFormat('annotated')}><b>导出带批注 Word</b><small>保留正文及核验说明</small></DropdownMenu.Item><DropdownMenu.Item onSelect={()=>exportFormat('clean')}><b>导出清洁版 Word</b><small>文末附核验报告</small></DropdownMenu.Item></DropdownMenu.Content></DropdownMenu.Portal></DropdownMenu.Root></div></header>{feedback&&<p className="notice" role="status">{feedback}</p>}
      <div className={'workflow-risk-banner report-gate-banner '+(allowed?'success':'')} role="status">{allowed?'导出条件已满足 · 可生成 Word':'暂不可导出 · 仍有文书、主张或待核范围需要处理'}</div>
      <section className="prototype-metrics report-metrics"><div><span>独立主张</span><strong>{claimCount} <small>项</small></strong></div><div><span>律师已确认</span><strong className="ok">{confirmedClaims} <small>项</small></strong></div><div><span>系统待处理</span><strong className="warn">{claimRows.filter(row=>row.stale||row.claim.status!=='SUPPORTED').length} <small>项</small></strong></div><div><span>整段复核</span><strong>{totals.done} / {totals.total}</strong></div></section>
      <div className="prototype-report-grid"><section className="prototype-report-card"><h2>逐主张核验结果</h2><div className="prototype-report-columns"><span>系统结果</span><span>律师处理</span><span/></div>{claimRows.length?claimRows.map(({doc,claim,stale,confirmed})=><div className="prototype-report-row" key={doc.id+claim.check_id}><div><b>{claim.statement}</b><small className={'workflow-tag '+(claim.status==='SUPPORTED'?'success':claim.status==='CONTRADICTED'?'danger':'warning')}>{claim.status==='SUPPORTED'?'系统支持':claim.status==='CONTRADICTED'?'存在冲突':claim.status==='MISSING_EVIDENCE'?'缺少证据':'待核验'}</small></div><span className={confirmed?'ok':'muted'}>{stale?'当前稿待重核':confirmed?'已确认':'待复核'}</span><button className="link" disabled={stale||!claim.fragment_id} onClick={()=>onGo(`${doc.id}:${claim.fragment_id}`,null,claim.check_id)}>查看原文 <Icon name="right" size={13}/></button></div>):record.items.map(item=><div className="prototype-report-row" key={item.id}><div><b>{item.title}</b><Status status={item.status}/></div><span className="muted">{closed(item)?'已处理':'待复核'}</span><button className="link" onClick={()=>onGo(item.id)}>查看原文 <Icon name="right" size={13}/></button></div>)}</section><section className="prototype-report-card export-conditions"><h2>导出条件</h2>{checks.map(([title,passed],index)=><div className="export-check-row" key={title}><Icon name={passed?'check':'issue'} className={passed?'ok':'warn'} size={17}/><span>{title}</span>{!passed&&<button className="link" onClick={()=>handleGate(index)}>处理 <Icon name="right" size={13}/></button>}</div>)}<Button primary disabled={allowed} onClick={()=>{const index=checks.findIndex(([,passed])=>!passed);handleGate(index<0?0:index);}}>返回待核事项 <Icon name="right" size={14}/></Button></section></div>
      <details className="extra-report-detail"><summary>查看完整核验报告与历史依据</summary>
      <section className="report-summary"><div className="between"><h2>{allowed?'全部主张已处理':totals.pending?`还有 ${totals.pending} 句待完成`:'仍有文书或独立主张待核'}</h2><b>人工核验进度 {totals.done} / {totals.total} 句</b></div><progress value={totals.done} max={totals.total||1}/><div className="report-counts"><span>已完成 {totals.done}</span><span>待补证 {missing.length}</span><span>待复核 {pending.filter(item=>!needsSupply(item)&&item.status!=='pending').length}</span><span>待核验 {pending.filter(item=>item.status==='pending').length}</span></div><div className="report-summary-bottom"><span className="ok">{totals.passed} 句整句通过</span><span>{totals.retained} 句确认保留</span>{retained.length>0&&<a href="#retained-results">查看保留理由 ↓</a>}{target&&<Button primary onClick={()=>onGo(target.id)}>继续处理 · {target.title}</Button>}</div>{missing.length>0&&<div className="report-gaps"><b>还缺材料</b>{missing.map(item=><button key={item.id} className="link" onClick={()=>onGo(item.id)}>{item.title} · {item.reason||'登记补充材料'}<Icon name="right" size={14}/></button>)}</div>}</section>
      {!!documentRows.length&&<section className="report-summary report-document-status"><h2>分文书核验状态</h2>{documentRows.map(({document,state,partial,stale,counts,claims,confirmed,diagnostics})=><div className="report-document-row" key={document.id}><div><b>{document.title||document.name}</b><small>{stale?'等待当前版本回执':`${counts.done}/${counts.total} 句完成`}{!stale&&claims?` · 独立主张 ${confirmed}/${claims}`:''}{!stale&&diagnostics?` · ${diagnostics} 处待核范围`:''}</small></div><span className={'document-state '+state}><i/>{partial?'部分完成':documentStateLabels[state]}</span><Button onClick={()=>onDocument(document.id)}>{state==='complete'?'查看文书':'继续处理'}</Button></div>)}</section>}
      {coverage.length>0&&<section className="report-summary scope-report"><h2>当前核验范围 {record.demo&&<small>示例</small>}</h2><p>汇总已检查、待复核与未执行事项。</p><div className="scope-grid">{coverage.map(row=><div key={row[0]}><b>{row[0]}</b><span>{row[1]}</span>{row[2]&&<small>{row[2]}</small>}</div>)}</div></section>}
      <SpecialtyReport record={record}/>
      {claimReports.length>0&&<section className="report-summary"><h2>独立主张核验与复核</h2>{claimReports.map(({doc,receipt,stale})=><details className="secondary" key={doc.id} open><summary>{doc.title||doc.name} · {stale?'历史回执，当前版本待核':`已确认 ${receipt.claimReview.checks.filter(row=>claimDecisionCurrent(receipt,row)).length}/${receipt.claimReview.checks.length} 项`}</summary>
        {receipt.claimReview.checks.map(claim=><div className="report-source" key={claim.check_id}><span>{claim.statement} · {claim.status==='SUPPORTED'?'证据支持':claim.status==='CONTRADICTED'?'存在冲突':claim.status==='MISSING_EVIDENCE'?'缺少依据':'待复核'}</span><span>{stale?'待更新':claimDecisionCurrent(receipt,claim)?'已确认':'待确认'}</span>{!stale&&claim.fragment_id&&<button className="link" onClick={()=>onGo(`${doc.id}:${claim.fragment_id}`)}>定位正文 →</button>}</div>)}
        {!!receipt.claimReview.diagnostics?.length&&<details className="secondary"><summary>待核范围（{receipt.claimReview.diagnostics.length} 项）</summary>{receipt.claimReview.diagnostics.map((row,index)=><p key={index} className="warn">{row.kind==='MISSING_FIELD'?'字段待确认':row.kind==='DECOMPOSITION_UNRESOLVED'?'拆解待解析':row.kind==='HARNESS_DISCOVERED_CLAIM'?'新主张待独立复核':'未完成调度'} · {row.anchor_refs?.map(anchor=>anchor.quote).filter(Boolean).join(' / ')||row.reason}</p>)}</details>}</details>)}</section>}
      {pending.length>0&&<><h2 className="report-section-heading">未处理事项 <small>{pending.length} 句</small></h2>{pending.map(row)}</>}{retained.length>0&&<><h2 id="retained-results" className="report-section-heading">确认保留的结论 <small>{retained.length} 句 · 导出时记录保留理由</small></h2>{retained.map(row)}</>}{passed.length>0&&<><h2 className="report-section-heading">整句已通过 <small>{passed.length} 句</small></h2>{passed.map(row)}</>}
      {!record.items.length&&<p className="empty">尚无核验回执，请导入真实核验结果后生成报告。</p>}
      </details></main>
  </div></WorkflowShell>;
}
