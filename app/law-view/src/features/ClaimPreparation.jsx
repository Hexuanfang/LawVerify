import {useEffect,useMemo,useRef,useState} from 'react';
import {Button,FileBadge,Icon} from '../components/ui.jsx';
import {SuperDocCanvas} from '../components/SuperDocCanvas.jsx';
import {WorkflowSourceDrawer} from '../components/WorkflowSourceDrawer.jsx';
import {useLocalFile} from '../lib/files.js';
import {ClaimEditDialog} from './ClaimEditDialog.jsx';
import {SaleBalanceSetup} from './SaleBalance.jsx';
import {loanTargets,saleTargets} from '../lib/sale-balance.js';
import {appealTargets} from '../lib/appeal.js';
import {AppealSetup} from './AppealSetup.jsx';
import {arbitrationTargets} from '../lib/arbitration.js';
import {ArbitrationSetup} from './ArbitrationSetup.jsx';
import {LegalSetup} from './LegalSetup.jsx';
import {legalTargets} from '../lib/legal-specialties.js';
import {businessLabel} from '../lib/harness.js';
import {approvalEntry,approvalGroupMembers,approvalGroupDecision,approvalGroupTotals,groupClaimRows,canApproveClaim,effectiveApprovalDraft,loadClaimRows} from '../lib/claim-approval.js';
import {claimTitle,pendingEditReview} from '../lib/claim-adjustment.js';
import './review-setup-summary.css';

const labels={'E-SUBJ':'主体','E-CLAIM':'诉请','E-FACT':'事实','E-CALC':'计算','E-EVID':'证据提及','E-PURP':'证明目的','E-LAW':'法律提及','E-CASE':'案例提及','E-FOCUS':'争点','E-PROC':'程序事项','E-CROSS':'专项文书对照','E-ERR':'原审判项及请求'};
const edits={MERGE:'合并主张',SPLIT:'拆分主张',ATTRIBUTION:'纠正归属',REMOVE:'移除独立主张',RESTORE:'恢复独立主张',CONFIGURE:'调整必要来源'};
const PAGE_SIZE=50;

function pageClaim(row){
  const claim=row.candidate?.claim||{check_id:row.check_id,binding:row.binding,speaker:row.speaker,polarity:row.polarity,modality:row.modality,element_type:row.element_type};
  return {...(row.candidate||{}),candidate_id:row.check_id,statement:row.statement,kind:businessLabel(row.candidate?.kind||labels[row.element_type],'文书内容'),
    anchors:row.candidate?.anchors||row.anchors,sourceAnchors:row.anchors,claim:{...claim,binding:row.binding},sources:row.candidate?.sources||[],suggested_kinds:row.candidate?.suggested_kinds||[],
    state:row.state,fragmentId:row.fragmentId,manualOnly:!row.candidate&&!row.originalScope,originalScope:row.originalScope===true,manualEditId:row.manual_edit_id,editAudit:row.editAudit,originalOnly:row.originalOnly===true};
}

function PageControls({offset,total,onOffset,disabled=false}){
  if(total<=PAGE_SIZE)return null;
  return <div className="claim-page-controls"><button type="button" className="icon-btn" aria-label="上一页" disabled={disabled||offset===0} onClick={()=>onOffset(Math.max(0,offset-PAGE_SIZE))}><Icon name="left" size={14}/></button>
    <small>{total?`${offset+1}–${Math.min(offset+PAGE_SIZE,total)} / ${total}`:'0 项'}</small><button type="button" className="icon-btn" aria-label="下一页" disabled={disabled||offset+PAGE_SIZE>=total} onClick={()=>onOffset(offset+PAGE_SIZE)}><Icon name="right" size={14}/></button></div>;
}

export function ClaimPreparation({legal,arbitration,appeal,sale,record,document,upstream,checks,selected,setSelected,checkValue,draft:rawDraft,pending,referenceOnly,onDecide,onSourceChange,onApproveAll,onFinalize,onReopen,choiceIssue,renderChoiceEditor,validateChoice,busy,saving,error,onContinue,onSettings,onClaimPage,onClaimEdit,reviewer}){
  const [query,setQuery]=useState(''),[zoom,setZoom]=useState(100),[located,setLocated]=useState(null),[source,setSource]=useState(null),[mobile,setMobile]=useState('claims');
  const [loadedPage,setLoadedPage]=useState(null),[offset,setOffset]=useState(0),[pageError,setPageError]=useState(''),[progress,setProgress]=useState(null),[action,setAction]=useState(null),[retry,setRetry]=useState(0);
  const [bulkResult,setBulkResult]=useState(null);
  const {file,loading,error:loadError}=useLocalFile(document,true);
  const autoFinalized=useRef(null);
  const decomposition=upstream.decomposition||null,binding=decomposition?.planBinding;
  const full=Boolean(binding&&onClaimPage);
  const loadedRows=loadedPage?.documentId===document.id&&loadedPage.digest===binding?.planDigest?loadedPage.rows:null;
  useEffect(()=>{
    if(!full)return;
    let active=true;setLoadedPage(null);setPageError('');setProgress(null);setOffset(0);
    loadClaimRows(document,binding,onClaimPage,(done,total)=>{if(active)setProgress({done,total});},()=>active)
      .then(rows=>{if(active&&rows)setLoadedPage({documentId:document.id,digest:binding.planDigest,rows:rows.map(pageClaim)});},issue=>{if(active)setPageError(issue.message||String(issue));});
    return ()=>{active=false;};
  },[full,binding?.planDigest,document.id,retry]);
  const loadingPage=full&&loadedRows===null&&!pageError;
  const rows=useMemo(()=>referenceOnly||pageError?[]:full?[...(loadedRows||[]),...checks.filter(row=>!row.claim&&!loadedRows?.some(claim=>claim.candidate_id===row.candidate_id))]:checks,[full,loadedRows,checks,referenceOnly,pageError]);
  const draft=effectiveApprovalDraft(rows,rawDraft,document,upstream,checkValue,choiceIssue);
  const displayRows=useMemo(()=>groupClaimRows(rows),[rows]);
  const totals=approvalGroupTotals(displayRows,draft);
  const adjustmentPending=pendingEditReview(record,document);
  const affectedIds=new Set((document.claimEdits?.operations||[]).slice(document.reviewContext?.claimEditApprovalRevision||0).flatMap(op=>op.affectedCheckIds||[]));
  const affectedApprovalRows=rows.filter(row=>affectedIds.has(row.candidate_id)&&canApproveClaim(row));
  const decision=row=>approvalGroupDecision(row,draft,pending);
  const list=displayRows.filter(row=>approvalGroupMembers(row).some(member=>`${claimTitle(document,member)} ${member.statement} ${member.kind||''} ${member.claim?.speaker||''}`.toLowerCase().includes(query.trim().toLowerCase())));
  const pageOffset=Math.min(offset,Math.max(0,Math.floor((list.length-1)/PAGE_SIZE)*PAGE_SIZE));
  const active=list.find(row=>approvalGroupMembers(row).some(member=>member.candidate_id===selected))||(pending&&list.find(row=>decision(row)==='pending'))||list[pageOffset]||null;
  const activeId=active?.candidate_id,activeDecision=active?decision(active):null;
  const activeMembers=approvalGroupMembers(active),activeEligible=activeMembers.some(canApproveClaim);
  const appellate=appeal&&appealTargets(activeMembers,upstream).find(item=>item.kind==='appeal_deadline'?appeal.deadline:appeal.comparison);
  const arbitral=arbitration&&arbitrationTargets(activeMembers,upstream).find(item=>item.kind==='arbitration_claim'?arbitration.claims:arbitration.amounts);
  const target=arbitral||appellate||sale&&(sale.template==='loan'?loanTargets:saleTargets)(activeMembers,upstream)[0];
  const setup=arbitral?arbitration:appellate?appeal:sale;
  const Specialty=arbitral?ArbitrationSetup:target?.kind==='appeal_comparison'?AppealSetup:SaleBalanceSetup;
  const activeIndex=list.findIndex(row=>row.candidate_id===activeId);
  const effectiveOffset=activeIndex>=0?Math.floor(activeIndex/PAGE_SIZE)*PAGE_SIZE:pageOffset;
  const pageRows=list.slice(effectiveOffset,effectiveOffset+PAGE_SIZE);
  const quotes=useMemo(()=>(active?.anchors||active?.sourceAnchors||[]).map(anchor=>anchor.quote).filter(Boolean),[activeId,binding?.planDigest]);
  const location=located&&located.id===activeId?located.found:null;
  const sourceName=id=>record.materials.find(row=>row.id===id)?.title||upstream.materials.find(row=>row.id===id)?.name||'入卷材料';
  const editTargets=active?[approvalGroupMembers(active).find(row=>row.candidate_id===activeId)||approvalGroupMembers(active)[0]]:[];
  const navigatingBlocked=busy||saving||loadingPage;
  const locked=navigatingBlocked||Boolean(pageError);
  const showBulk=pending&&!referenceOnly&&(full||!decomposition?.previewOmittedCount);
  const remainingBulkIssues=bulkResult?.identity===rawDraft.identity
    ?rows.filter(row=>bulkResult.needsReview.has(row.candidate_id)&&approvalGroupDecision(row,draft)==='pending'):[];
  const rangeWarnings=[decomposition?.unresolvedCount?(decomposition.unresolvedRangeCount==null?`${decomposition.unresolvedCount} 条待解析记录`:`${decomposition.unresolvedRangeCount} 处待解析范围`):null,decomposition?.unmappedCount?`${decomposition.unmappedCount} 项待补充核验`:null,decomposition?.missingFieldCount?`${decomposition.missingFieldCount} 项缺项候选`:null,!full&&decomposition?.previewOmittedCount?`${decomposition.previewOmittedCount} 项超出当前预览`:null,binding?.pending_edit_ids?.length?`${binding.pending_edit_ids.length} 条历史编辑待重新确认`:null].filter(Boolean);
  const allHandled=!loadingPage&&!pageError&&totals.pending===0;
  const issue=active&&pending?approvalGroupMembers(active).filter(row=>canApproveClaim(row)&&decision(row)==='pending').map(choiceIssue).find(Boolean)||'':'';
  const autoReady=pending&&adjustmentPending&&allHandled&&!locked&&affectedApprovalRows.length>0&&affectedApprovalRows.every(row=>decision(row)==='approved');
  useEffect(()=>{
    if(!autoReady||autoFinalized.current===rawDraft.identity)return;
    autoFinalized.current=rawDraft.identity;
    onFinalize(rows,draft);
  },[autoReady,rawDraft.identity]);
  function pick(row,changePane=true){if(!row)return;setSelected(row.candidate_id);if(row.candidate_id!==activeId)setLocated(null);setSource(null);if(changePane)setMobile('detail');}
  function changePage(value){setOffset(value);pick(list[value],false);}
  function advance(excludeId=null){
    const search=[...list.slice(Math.max(0,activeIndex+1)),...list.slice(0,Math.max(0,activeIndex+1))];
    const next=search.find(row=>row.candidate_id!==excludeId&&decision(row)==='pending');
    if(next){pick(next);return;}
    const alternative=displayRows.find(row=>row.candidate_id!==excludeId&&decision(row)==='pending');
    if(alternative){setQuery('');setOffset(0);pick(alternative);return;}
    setQuery('');if(active)pick(active,false);
  }
  async function handleDecision(value){
    if(!active||locked||value==='approved'&&(location!==true||issue))return;
    if(await onDecide(active,value)){if(value==='editing')setMobile('detail');else advance(active.candidate_id);}
  }
  async function handleApproveAll(){
    if(locked||!showBulk||!totals.pending)return;
    const result=await onApproveAll(rows);
    if(result)setBulkResult({identity:rawDraft.identity,needsReview:new Set(result.needsReview),issues:result.issues});
  }
  useEffect(()=>{
    function keydown(event){
      if(locked||action||source||event.ctrlKey||event.altKey||event.metaKey||event.repeat||event.target.closest?.('input,textarea,select,button,[contenteditable=true]')||window.document.querySelector('[role="dialog"]'))return;
      if(event.key==='ArrowDown'||event.key==='ArrowUp'){
        event.preventDefault();pick(list[activeIndex+(event.key==='ArrowDown'?1:-1)]);
      }else if(event.key.toLowerCase()==='a'&&pending&&active&&activeDecision==='pending'&&activeEligible&&location===true&&!issue){
        event.preventDefault();handleDecision('approved');
      }
    }
    window.addEventListener('keydown',keydown);return ()=>window.removeEventListener('keydown',keydown);
  });
  const statusLabel={approved:'已批准',confirmed:'范围已确认',deferred:'已登记待核',unavailable:'无法批准',pending:'待批准'};
  const statusClass={approved:'ok',confirmed:'ok',deferred:'warn',unavailable:'warn',pending:'pending'};
  const labelFor=row=>decision(row)==='approved'&&approvalGroupMembers(row).filter(canApproveClaim).every(member=>approvalEntry(draft,member)?.inherited)?'范围已确认':statusLabel[decision(row)];
  const sourceCard=row=><div className="claim-source-card" key={row.id}><div className="claim-source-heading"><FileBadge name={sourceName(row.materialId)} kind={record.materials.find(material=>material.id===row.materialId)?.kind}/><div><b>{sourceName(row.materialId)}</b><small>{row.locator?.location?.position||'候选出处'}</small></div></div><p>{row.text}</p><button type="button" className="link" disabled={!record.materials.some(material=>material.id===row.materialId)} onClick={()=>setSource(row)}>并排查看原件 <Icon name="right" size={13}/></button></div>;
  return <div className={`claim-preparation-layout doc-workspace approval-workspace prep-mobile-${mobile} continuous-approval${source?' source-open':''}`}>
    <aside className="claim-directory prep-claim-directory review-side">
      <header className="claim-directory-heading side-head"><div className="between"><h2>主张批准</h2><small>{loadingPage?`${progress?.done||0}/${progress?.total??'—'}`:pending?`${totals.approved+totals.deferred}/${totals.eligible}`:`${displayRows.length}/${displayRows.length}`}</small></div>{totals.eligible>0&&<progress aria-label="主张批准进度" max={totals.eligible} value={pending?totals.approved+totals.deferred:totals.eligible}/>}<small>{displayRows.length} 项独立主张</small></header>
      <label className="claim-directory-search"><input aria-label="搜索主张候选" value={query} onChange={event=>{setQuery(event.target.value);setOffset(0);setSelected(null);}} placeholder="搜索主张或原文"/></label>
      <nav className="claim-directory-list issue-list side-scroll" aria-label="拆解主张目录" aria-busy={loadingPage}>
        {pageError&&<div className="claim-directory-empty"><p role="alert" className="error">{pageError}</p><button type="button" className="link" onClick={()=>setRetry(value=>value+1)}>重新读取</button></div>}
        {loadingPage&&<p className="claim-directory-empty" role="status">读取真实主张与来源绑定…</p>}
        {!loadingPage&&!pageError&&pageRows.map(row=><div key={row.candidate_id} className="claim-select-row"><button type="button" className={`claim-directory-row ${activeId===row.candidate_id?'selected':''}`} disabled={locked} onClick={()=>pick(row)}><div><small className={'approval-status '+statusClass[decision(row)]}>{labelFor(row)}</small><b title={row.statement}>{claimTitle(document,row)}</b><small>{row.originalOnly?'原文核验事项':businessLabel(row.kind,'文书内容')}</small></div></button></div>)}
        {!loadingPage&&!pageError&&!list.length&&<p className="claim-directory-empty">当前范围没有对应主张。</p>}
      </nav>
      <PageControls offset={effectiveOffset} total={list.length} disabled={locked} onOffset={changePage}/>
      <footer><small>本机办理进度 · 当前文书</small></footer>
    </aside>
    <section className="claim-preparation-summary"><div className="between"><div><h1>主张批准</h1><p>{referenceOnly?'当前文书仅供专项对照。':pending?'批准核验范围，实际核验结论将在律师复核时确认。':'当前核验范围已确认。'}</p></div></div>
      <div className="approval-overview"><span>共 <b>{loadingPage?'—':totals.total}</b> 项</span>{pending&&<><span><b>{loadingPage?'—':totals.approved}</b> 已批准</span><span><b>{loadingPage?'—':totals.pending}</b> 待批准</span><span><b>{loadingPage?'—':totals.deferred}</b> 已登记待核</span></>}<span><b>{loadingPage?'—':totals.unavailable}</b> 无法批准</span>{!pending&&<Button disabled={navigatingBlocked} onClick={onReopen}>重新批准</Button>}</div>
      {!!rangeWarnings.length&&<div className="workflow-risk-banner">{rangeWarnings.join(' · ')}。相关范围保留实际待核状态。</div>}
      {pending&&remainingBulkIssues.length>0&&<details className="workflow-risk-banner">
        <summary>{remainingBulkIssues.length} 条主张需补齐专项配置或单独登记待核</summary>
        {remainingBulkIssues.map(row=><button key={row.candidate_id} className="link" type="button" onClick={()=>{setQuery('');pick(row);}}>
          {row.statement} · {bulkResult.issues[row.candidate_id]}
        </button>)}
      </details>}
    </section>
    <section className="claim-preparation-document doc-area"><header className="document-toolbar doc-toolbar"><h2 title={document.name||document.title}><Icon name="file" size={15}/>{document.name||document.title||'工作稿原文'}</h2><div className="top-actions"><button type="button" className="icon-btn" aria-label="缩小字号" disabled={zoom<=80} onClick={()=>setZoom(v=>v-10)}><Icon name="minus"/></button><button className="link" type="button" onClick={()=>setZoom(100)}>{zoom}%</button><button type="button" className="icon-btn" aria-label="放大字号" disabled={zoom>=140} onClick={()=>setZoom(v=>v+10)}><Icon name="plus"/></button><span className={location===false?'warn':'muted'}>{location===true?'已定位原文':location===false?'定位受限':'原文定位'}</span></div></header><div className="document-scroll doc-scroll">{loading&&<p className="empty">正在读取文书原件…</p>}{loadError&&<p className="error">{loadError}</p>}{file&&<SuperDocCanvas key={document.id} file={file} focusText={quotes} onFocusLocated={found=>setLocated(previous=>previous&&previous.id===activeId&&previous.found===found?previous:{id:activeId,found})} showReferences={false} zoom={zoom===100?null:zoom} focusTone={['approved','confirmed'].includes(activeDecision)?'green':'amber'}/>}</div></section>
    <aside className="claim-preparation-inspector evidence-side"><header className="side-head claim-approval-heading"><div className="between"><h2>核对主张</h2>{active&&<span className={'status '+(activeDecision==='approved'||activeDecision==='confirmed'?'green':activeDecision==='pending'?'blue':'amber')}>{labelFor(active)}</span>}</div><small>{active?`${activeIndex+1} / ${list.length} · ${active.originalOnly?'原文核验事项':businessLabel(active.kind,'文书内容')}`:'0 / 0'}</small>{active&&full&&active.sourceAnchors&&onClaimEdit&&<div className="claim-edit-tools">{active.originalOnly?<Button icon="refresh" disabled={locked} onClick={()=>setAction('RESTORE')}>恢复主张</Button>:<><Button icon="edit" disabled={locked} onClick={()=>setAction('MODIFY')}>修改主张</Button><Button icon="close" disabled={locked} onClick={()=>setAction('REMOVE')}>删除主张</Button></>}</div>}</header>
      <div className="claim-preparation-detail finding-body">{active?<><h3>原文表述</h3><blockquote className="claim-approval-original">{active.statement}</blockquote>{claimTitle(document,active)!==active.statement&&<p className="muted">显示标题 · {claimTitle(document,active)}</p>}{active.originalOnly&&<p className="notice">已移除独立显示，原文和必要来源继续按原有覆盖规则核验。</p>}

        {target&&<Specialty key={target.id} target={target} rows={rows} materials={setup.materials} checks={document.reviewContext?.checks||{}}
          draft={{...draft,specialties:setup.specialties}} locked={locked} pending={pending} onSave={setup.onSave}
          originalNumber={setup.originalNumber} arbitrationNumber={setup.arbitrationNumber} procedureSources={upstream.procedureSources}
          onRemove={setup.onRemove} onSource={setSource}/>}
        {legal&&legalTargets(activeMembers,upstream).map(item=><LegalSetup key={item.id} target={item} rows={rows} policy={legal}
          draft={{...draft,specialties:legal.specialties}} locked={locked} pending={pending} onSave={legal.onSave} onRemove={legal.onRemove}/>)}
        <div className="divider"/><h3>{active.sources?.length?"必要来源":"关联来源"}</h3>
        {pending&&activeEligible&&!target&&active.claim&&!active.originalScope&&
          !Object.values(draft.saleBindings||{}).some(bindings=>bindings[active.candidate_id])&&
          <fieldset disabled={locked||activeDecision!=='pending'}>{renderChoiceEditor(active,checkValue(active),
            values=>onSourceChange(active,values),setSource)}</fieldset>}
        {!active.sources?.length&&<p className="muted">暂无已关联候选，{activeEligible?'可按本轮普通核验范围处理。':'当前主张仍待核。'}</p>}{(active.sources||[]).slice(0,2).map(sourceCard)}{active.sources?.length>2&&<details className="secondary"><summary>其他候选来源（{active.sources.length-2} 处）</summary>{active.sources.slice(2).map(sourceCard)}</details>}
        {activeMembers.some(row=>row.originalScope)&&<p className="warn">独立复核尚未完成，批准后按原文及必要来源进行核验。</p>}{!activeEligible?<p className="warn">{active.state==='UNRESOLVED'?'原文范围尚无法可靠绑定，当前主张保留待核。':'当前主张没有有效的原文与核验绑定，保留待核。'}</p>:pending?<>{location===false&&<p className="warn">无法唯一定位原文，可登记待核并继续下一项。</p>}{issue&&<p className="warn" role="status">{issue}</p>}</>:<p className="muted">{activeMembers.some(row=>checkValue(row).approved)?'已保存专项检查配置。':'已确认普通核验范围。'}</p>}
      </>:<div className="empty"><h3>{allHandled&&pending?'当前可批准主张均已处理':'当前筛选没有主张'}</h3><p>{totals.pending?'继续其他待批准项。':'未放行范围及实际核验结果将按现有规则呈现。'}</p></div>}
      {error&&<p role="alert" className="error">{error}</p>}</div>
      <footer className="approval-footer approval-decision decision">
        {list.length>1&&<div className="approval-navigation"><Button icon="left" aria-label="上一主张候选" disabled={locked||activeIndex<=0} onClick={()=>pick(list[activeIndex-1])}>上一项</Button><Button aria-label="下一主张候选" disabled={locked||activeIndex<0||activeIndex>=list.length-1} onClick={()=>pick(list[activeIndex+1])}>下一项 <Icon name="right" size={14}/></Button></div>}
        {pending&&active&&activeEligible&&['approved','deferred'].includes(activeDecision)&&<Button disabled={locked} onClick={()=>handleDecision('editing')}>{activeDecision==='approved'?'撤销此项批准':'撤销待核登记'}</Button>}
        {pending&&activeDecision==='pending'&&<Button primary icon="check" disabled={locked||location===null&&loading} onClick={()=>handleDecision(location===true&&!issue?'approved':'deferred')}>{location===true&&!issue?'批准并继续':'登记待核'}</Button>}
        {pending&&<small className="approval-footer-note">{allHandled?'本轮处理完成，提交后统一绑定核验配置。':'快捷键 A 批准当前项 · ↑ / ↓ 切换主张。'}</small>}
      </footer>
    </aside>
    <div className={'approval-commit flow-footer'+(pending&&!allHandled?' is-pending':'')}>
      <div className="approval-commit-status" aria-live="polite"><b>{pageError?'主张读取失败':loadingPage?'正在读取主张':`已批准 ${pending?totals.approved:document.reviewContext?.claimApprovalSummary?.approved??'—'} / ${totals.eligible} 项`}</b><small>{pageError?'请重新读取或返回核验方案':pending&&!allHandled?'请处理当前文书的待批准主张':pending?'全部可核验事项已处理，可启动本份文书核验':'当前核验范围已确认'}</small></div>
      <div className="actions"><Button onClick={onSettings} disabled={navigatingBlocked}>返回核验方案</Button>
        {showBulk&&<Button className="approval-bulk-action" icon="check" title="批准当前文书各页中可批准的待处理主张" disabled={locked||!totals.pending} onClick={handleApproveAll}>一键全部审批</Button>}
        <Button primary disabled={locked||pending&&!allHandled} onClick={pending?()=>onFinalize(rows,draft):onContinue}>{pending?(referenceOnly?'确认专项对照':adjustmentPending?'确认批准，预览定向重核':'开始智能核验'):(adjustmentPending?'确认定向重核':'继续办理')}<Icon name="right"/></Button>
      </div>
    </div>
    <div className="prep-mobile-navigation">{[['claims','主张目录'],['doc','工作稿'],['detail','当前主张']].map(([id,title])=><button type="button" key={id} aria-pressed={mobile===id} onClick={()=>setMobile(id)}>{title}</button>)}</div>
    {source&&<WorkflowSourceDrawer key={source.id} material={record.materials.find(row=>row.id===source.materialId)} quote={source.text} page={source.locator?.location?.pages?.[0]||source.locator?.page||1} onClose={()=>setSource(null)}/>}
    {action&&editTargets.length>0&&<ClaimEditDialog action={action} targets={editTargets} planBinding={binding} reviewer={reviewer} document={document} hasReceipt={Boolean(record.harnessReceipts?.[document.id])} approveOutputs={!active.originalScope&&location===true&&canApproveClaim(active)} pendingApproval={pending} initialChoice={checkValue(editTargets[0])} renderChoiceEditor={renderChoiceEditor} validateChoice={validateChoice} onSubmit={async(value,commit)=>{const saved=await onClaimEdit(document,value,commit);if(commit&&value.action==='RENAME'&&pending&&location===true&&!issue&&await onDecide(active,'approved'))advance(active.candidate_id);return saved;}} onClose={()=>setAction(null)}/>}
  </div>;
}
