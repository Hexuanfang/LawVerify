import {useEffect,useMemo,useRef,useState} from 'react';
import {Button,FileBadge,Icon,Modal} from '../components/ui.jsx';
import {SuperDocCanvas} from '../components/SuperDocCanvas.jsx';
import {WorkflowResizeHandle} from '../components/WorkflowShell.jsx';
import {WorkflowSourceDrawer} from '../components/WorkflowSourceDrawer.jsx';
import {useLocalFile} from '../lib/files.js';
import {ClaimEditDialog} from './ClaimEditDialog.jsx';
import {businessLabel,reviewDisplayMessage} from '../lib/harness.js';
import {approvalEntry,approvalTotals,canApproveClaim,effectiveApprovalDraft,loadClaimRows} from '../lib/claim-approval.js';
import {claimTitle,pendingEditReview} from '../lib/claim-adjustment.js';
import './review-setup-summary.css';

const labels={'E-SUBJ':'主体','E-CLAIM':'诉请','E-FACT':'事实','E-CALC':'计算','E-EVID':'证据提及','E-PURP':'证明目的','E-LAW':'法律提及','E-CASE':'案例提及','E-FOCUS':'争点','E-PROC':'程序事项','E-CROSS':'专项文书对照','E-ERR':'原审判项及请求'};
const sections={unresolved:'待解析范围',missing:'缺项候选',relations:'主张关系',groups:'关系组',sources:'必要来源计划',edits:'编辑记录'};
const edits={MERGE:'合并主张',SPLIT:'拆分主张',ATTRIBUTION:'纠正归属',REMOVE:'移除独立主张',RESTORE:'恢复独立主张',CONFIGURE:'调整必要来源'};
const sourceKinds={DOCUMENT:'文书原文',CASE_EVIDENCE:'案内证据',PROCEDURE_SOURCE:'程序文书',STATUTE:'法条',PRECEDENT:'类案'};
const PAGE_SIZE=50;

function pageClaim(row){
  const claim=row.candidate?.claim||{check_id:row.check_id,binding:row.binding,speaker:row.speaker,polarity:row.polarity,modality:row.modality,element_type:row.element_type};
  return {...(row.candidate||{}),candidate_id:row.check_id,statement:row.statement,kind:businessLabel(row.candidate?.kind||labels[row.element_type],'文书内容'),
    anchors:row.candidate?.anchors||row.anchors,sourceAnchors:row.anchors,claim:{...claim,binding:row.binding},sources:row.candidate?.sources||[],suggested_kinds:row.candidate?.suggested_kinds||[],
    state:row.state,fragmentId:row.fragmentId,manualOnly:!row.candidate,manualEditId:row.manual_edit_id,editAudit:row.editAudit,originalOnly:row.originalOnly===true};
}

function DetailsList({document,binding,onPage,onClose,initial,claimId,claims}){
  const [kind,setKind]=useState(initial),[offset,setOffset]=useState(0),[page,setPage]=useState(null),[error,setError]=useState('');
  useEffect(()=>{
    let active=true;setPage(null);setError('');
    onPage(document,{kind,offset,limit:PAGE_SIZE,planBinding:binding,...(claimId&&['relations','groups','sources'].includes(kind)?{checkId:claimId}:{})})
      .then(value=>{if(active)setPage(value);},issue=>{if(active)setError(issue.message);});
    return ()=>{active=false;};
  },[kind,offset,binding.planDigest,document.id,claimId]);
  return <Modal open onClose={onClose} title="拆解核验范围" className="claim-edit-modal">
    <div className="claim-edit-content"><div className="claim-detail-tabs" role="group" aria-label="拆解明细类型">{Object.entries(sections).map(([key,label])=><button type="button" key={key} aria-pressed={key===kind} onClick={()=>{setKind(key);setOffset(0);}}>{label}</button>)}</div>
      {error?<p role="alert" className="error">{error}</p>:!page?<p role="status" className="muted">正在读取当前拆解明细…</p>:<><p className="muted">{sections[kind]} · 共 {page.total} 项</p><div className="claim-diagnostic-list">{page.rows.map((row,index)=><article key={row.requirement_id||row.missing_id||row.relation_id||row.group_id||index}>
        <b>{edits[row.action]||sourceKinds[row.source_kind]||businessLabel(row.field||row.group_kind||row.relation_type,sections[kind])}</b>
        {row.purpose&&<p>{row.purpose}</p>}{row.reason&&<p>{reviewDisplayMessage(row.reason)}</p>}{row.target_reference&&<p>{row.target_reference}</p>}{row.expected_location&&<p>{row.expected_location}</p>}
        {row.start!=null&&<small>已记录原文位置</small>}{row.required!=null&&<small>{row.required?'必要来源':'补充来源'} · {businessLabel(row.review_state||row.state)}</small>}
        {row.member_check_ids&&<small>关联 {row.member_check_ids.length} 项主张</small>}{row.source_check_id&&<><small>两项主张存在关联</small>{[row.source_check_id,row.target_check_id].map(id=>claims.find(claim=>claim.candidate_id===id)).filter(Boolean).map(claim=><p key={claim.candidate_id}>{claim.statement}</p>)}</>}
        {row.reviewer&&<small>{row.reviewer} · {new Date(row.createdAt).toLocaleString('zh-CN')} · {row.state==='UNRESOLVED'?'编辑待重新确认':'已记录'} · 影响 {row.affectedCheckIds?.length||0} 项</small>}
      </article>)}</div>{page.total===0&&<p className="empty">当前范围没有明细。</p>}<PageControls offset={offset} total={page.total} onOffset={setOffset}/></>}
    </div><div className="dialog-actions"><Button onClick={onClose}>关闭</Button></div>
  </Modal>;
}

function PageControls({offset,total,onOffset,disabled=false}){
  if(total<=PAGE_SIZE)return null;
  return <div className="claim-page-controls"><button type="button" className="icon-btn" aria-label="上一页" disabled={disabled||offset===0} onClick={()=>onOffset(Math.max(0,offset-PAGE_SIZE))}><Icon name="left" size={14}/></button>
    <small>{total?`${offset+1}–${Math.min(offset+PAGE_SIZE,total)} / ${total}`:'0 项'}</small><button type="button" className="icon-btn" aria-label="下一页" disabled={disabled||offset+PAGE_SIZE>=total} onClick={()=>onOffset(offset+PAGE_SIZE)}><Icon name="right" size={14}/></button></div>;
}

export function ClaimPreparation({record,document,upstream,checks,selected,setSelected,checkValue,draft:rawDraft,pending,referenceOnly,onDecide,onFinalize,onReopen,choiceIssue,renderCheck,renderChoiceEditor,validateChoice,renderSpecialties,busy,saving,error,onContinue,onSettings,screening,onClaimPage,onClaimEdit,onClaimRecheck,reviewer}){
  const [query,setQuery]=useState(''),[filter,setFilter]=useState(pending?'pending':'all'),[zoom,setZoom]=useState(100),[located,setLocated]=useState(null),[source,setSource]=useState(null),[mobile,setMobile]=useState('claims'),[detailWidth,setDetailWidth]=useState(365);
  const [loadedRows,setLoadedRows]=useState(null),[offset,setOffset]=useState(0),[pageError,setPageError]=useState(''),[progress,setProgress]=useState(null),[picked,setPicked]=useState({}),[action,setAction]=useState(null),[details,setDetails]=useState(null),[retry,setRetry]=useState(0),[structure,setStructure]=useState(false);
  const {file,loading,error:loadError}=useLocalFile(document,true);
  const autoFinalized=useRef(null);
  const decomposition=upstream.decomposition||null,binding=decomposition?.planBinding;
  const full=Boolean(binding&&onClaimPage);
  useEffect(()=>{
    if(!full)return;
    let active=true;setLoadedRows(null);setPageError('');setProgress(null);setOffset(0);setPicked({});
    loadClaimRows(document,binding,onClaimPage,(done,total)=>{if(active)setProgress({done,total});},()=>active)
      .then(rows=>{if(active&&rows)setLoadedRows(rows.map(pageClaim));},issue=>{if(active)setPageError(issue.message||String(issue));});
    return ()=>{active=false;};
  },[full,binding?.planDigest,document.id,retry]);
  const loadingPage=full&&loadedRows===null&&!pageError;
  const rows=useMemo(()=>referenceOnly?[]:full?[...(loadedRows||[]),...checks.filter(row=>!row.claim&&!loadedRows?.some(claim=>claim.candidate_id===row.candidate_id))]:checks,[full,loadedRows,checks,referenceOnly]);
  const draft=effectiveApprovalDraft(rows,rawDraft,document,upstream,checkValue,choiceIssue);
  const totals=approvalTotals(rows,draft);
  const adjustmentPending=pendingEditReview(record,document);
  const affectedIds=new Set((document.claimEdits?.operations||[]).slice(document.reviewContext?.claimEditApprovalRevision||0).flatMap(op=>op.affectedCheckIds||[]));
  const affectedApprovalRows=rows.filter(row=>affectedIds.has(row.candidate_id)&&canApproveClaim(row));
  const decision=row=>!canApproveClaim(row)?'unavailable':!pending?'confirmed':approvalEntry(draft,row)?.decision==='approved'?'approved':approvalEntry(draft,row)?.decision==='deferred'?'deferred':'pending';
  const list=rows.filter(row=>(filter==='original'?row.originalOnly:filter==='all'?!row.originalOnly:filter==='approved'&&decision(row)==='confirmed'||decision(row)===filter)&&`${claimTitle(document,row)} ${row.statement} ${row.kind||''} ${row.claim?.speaker||''}`.toLowerCase().includes(query.trim().toLowerCase()));
  useEffect(()=>{if(filter==='all'&&selected&&rows.some(row=>row.candidate_id===selected&&row.originalOnly))setFilter('original');},[filter,selected,rows]);
  const pageOffset=Math.min(offset,Math.max(0,Math.floor((list.length-1)/PAGE_SIZE)*PAGE_SIZE));
  const active=list.find(row=>row.candidate_id===selected)||list[pageOffset]||null;
  const activeId=active?.candidate_id,activeDecision=active?decision(active):null;
  const activeIndex=list.findIndex(row=>row.candidate_id===activeId);
  const effectiveOffset=activeIndex>=0?Math.floor(activeIndex/PAGE_SIZE)*PAGE_SIZE:pageOffset;
  const pageRows=list.slice(effectiveOffset,effectiveOffset+PAGE_SIZE);
  const quotes=useMemo(()=>(active?.anchors||active?.sourceAnchors||[]).map(anchor=>anchor.quote).filter(Boolean),[activeId,binding?.planDigest]);
  const location=located&&located.id===activeId?located.found:null;
  const sourceName=id=>record.materials.find(row=>row.id===id)?.title||upstream.materials.find(row=>row.id===id)?.name||'入卷材料';
  const targets=Object.values(picked),editTargets=action==='MERGE'?targets:[active].filter(Boolean);
  const locked=busy||saving||loadingPage||Boolean(pageError);
  const rangeWarnings=[decomposition?.unresolvedCount?`${decomposition.unresolvedCount} 处待解析范围`:null,decomposition?.unmappedCount?`${decomposition.unmappedCount} 项待补充核验`:null,decomposition?.missingFieldCount?`${decomposition.missingFieldCount} 项缺项候选`:null,!full&&decomposition?.previewOmittedCount?`${decomposition.previewOmittedCount} 项超出当前预览`:null,binding?.pending_edit_ids?.length?`${binding.pending_edit_ids.length} 条历史编辑待重新确认`:null].filter(Boolean);
  const allHandled=!loadingPage&&!pageError&&totals.pending===0;
  const issue=active&&canApproveClaim(active)&&pending?choiceIssue(active):'';
  const autoReady=pending&&adjustmentPending&&allHandled&&!locked&&affectedApprovalRows.length>0&&affectedApprovalRows.every(row=>decision(row)==='approved');
  useEffect(()=>{
    if(!autoReady||autoFinalized.current===rawDraft.identity)return;
    autoFinalized.current=rawDraft.identity;
    onFinalize(rows,draft);
  },[autoReady,rawDraft.identity]);
  function pick(row,changePane=true){if(!row)return;setSelected(row.candidate_id);if(row.candidate_id!==activeId)setLocated(null);setSource(null);if(changePane)setMobile('detail');}
  function toggle(row){setPicked(previous=>{const next={...previous};if(next[row.candidate_id])delete next[row.candidate_id];else next[row.candidate_id]=row;return next;});}
  function changeFilter(value){setFilter(value);setOffset(0);setSelected(null);}
  function changePage(value){setOffset(value);pick(list[value],false);}
  function advance(excludeId=null){
    const search=[...list.slice(Math.max(0,activeIndex+1)),...list.slice(0,Math.max(0,activeIndex+1))];
    const next=search.find(row=>row.candidate_id!==excludeId&&decision(row)==='pending');
    if(next){pick(next);return;}
    const alternative=rows.find(row=>row.candidate_id!==excludeId&&decision(row)==='pending');
    if(alternative){setFilter('pending');setQuery('');setOffset(0);pick(alternative);return;}
    setFilter('all');setQuery('');if(active)pick(active,false);
  }
  function handleDecision(value){
    if(!active||locked||value==='approved'&&(location!==true||issue))return;
    if(onDecide(active,value)){if(value==='editing')setMobile('detail');else advance(active.candidate_id);}
  }
  const statusLabel={approved:'已批准',confirmed:'范围已确认',deferred:'已登记待核',unavailable:'无法批准',pending:'待批准'};
  const statusClass={approved:'ok',confirmed:'ok',deferred:'warn',unavailable:'warn',pending:'pending'};
  const labelFor=row=>approvalEntry(draft,row)?.inherited&&decision(row)==='approved'?'范围已确认':statusLabel[decision(row)];
  const sourceCard=row=><div className="claim-source-card" key={row.id}><div className="claim-source-heading"><FileBadge name={sourceName(row.materialId)} kind={record.materials.find(material=>material.id===row.materialId)?.kind}/><div><b>{sourceName(row.materialId)}</b><small>{row.locator?.location?.position||'候选出处'}</small></div></div><p>{row.text}</p><button type="button" className="link" disabled={!record.materials.some(material=>material.id===row.materialId)} onClick={()=>setSource(row)}>并排查看原件 <Icon name="right" size={13}/></button></div>;
  return <div className={`claim-preparation-layout prep-mobile-${mobile} continuous-approval${source?' source-open':''}`} style={{'--detail-width':`${detailWidth}px`}}>
    <aside className="claim-directory prep-claim-directory">
      <header className="claim-directory-heading"><h2>主张批准</h2><p>{loadingPage?`正在读取 ${progress?.done||0} / ${progress?.total??'—'} 项`:pending?`已处理 ${totals.approved+totals.deferred} / ${totals.eligible} 项`:`已确认核验范围 · ${rows.length} 项`}</p>{pending&&totals.eligible>0&&<progress aria-label="主张批准进度" max={totals.eligible} value={totals.approved+totals.deferred}/>}</header>
      <label className="claim-directory-search"><Icon name="search" size={15}/><input aria-label="搜索主张候选" value={query} onChange={event=>{setQuery(event.target.value);setOffset(0);setSelected(null);}} placeholder="搜索主张、争点或原文"/></label>
      <div className={`claim-directory-filters ${pending?'pending-filters':''}`} role="group" aria-label="候选筛选">{(pending?[['pending',`待批准 ${loadingPage?'—':totals.pending}`],['all','全部'],['approved','已批准'],['deferred','待核'],['unavailable','无法批准']]:[['all','全部'],['approved','范围已确认'],['unavailable','无法批准']]).map(([value,label])=><button type="button" key={value} aria-pressed={filter===value} onClick={()=>changeFilter(value)}>{label}</button>)}</div>
      {rows.some(row=>row.originalOnly)&&<button type="button" className={"claim-original-filter "+(filter==='original'?'is-active':'')} aria-pressed={filter==='original'} onClick={()=>changeFilter(filter==='original'?'all':'original')}>原文核验事项（{rows.filter(row=>row.originalOnly).length}）</button>}{full&&structure&&targets.length>0&&<div className="claim-batch-bar"><small>已选择 {targets.length} 项</small><button type="button" className="link" disabled={locked||targets.length<2} onClick={()=>setAction('MERGE')}>合并</button><button type="button" className="link" disabled={locked||pending||targets.some(row=>!row.fragmentId)} onClick={()=>onClaimRecheck?.(document,targets.map(row=>({checkId:row.candidate_id,binding:row.claim.binding})))}>重核</button><button type="button" className="link" onClick={()=>setPicked({})}>清空</button></div>}
      <nav className="claim-directory-list" aria-label="拆解主张目录" aria-busy={loadingPage}>
        {pageError&&<div className="claim-directory-empty"><p role="alert" className="error">{pageError}</p><button type="button" className="link" onClick={()=>setRetry(value=>value+1)}>重新读取</button></div>}
        {loadingPage&&<p className="claim-directory-empty" role="status">读取真实主张与来源绑定…</p>}
        {!loadingPage&&!pageError&&pageRows.map(row=><div key={row.candidate_id} className="claim-select-row">{structure&&full&&row.sourceAnchors&&!row.originalOnly&&<input type="checkbox" aria-label={'选择主张 '+row.statement} checked={Boolean(picked[row.candidate_id])} disabled={locked||!picked[row.candidate_id]&&targets.length>=20} onChange={()=>toggle(row)}/>}<button type="button" className={`claim-directory-row ${activeId===row.candidate_id?'selected':''}`} disabled={locked} onClick={()=>pick(row)}><div><small className={'approval-status '+statusClass[decision(row)]}>{labelFor(row)}</small><b title={row.statement}>{claimTitle(document,row)}</b><small>{row.originalOnly?'原文核验事项':businessLabel(row.kind,'文书内容')}</small></div></button></div>)}
        {!loadingPage&&!pageError&&!list.length&&<p className="claim-directory-empty">{filter==='pending'?'当前筛选内已处理完毕。':'当前范围没有对应主张。'}</p>}
      </nav>
      <PageControls offset={effectiveOffset} total={list.length} disabled={locked} onOffset={changePage}/>
      <footer><small>本机办理进度 · 当前文书</small>{full&&<button type="button" className="link" onClick={()=>{setStructure(value=>!value);setPicked({});}}>{structure?'退出结构调整':'主张结构调整'}</button>}</footer>
    </aside>
    <section className="claim-preparation-summary"><div className="between"><div><h1>逐项核对主张</h1><p>{referenceOnly?'当前文书仅供专项对照。':pending?'批准核验范围，实际核验结论将在律师复核时确认。':'当前核验范围已确认。'}</p></div><Button onClick={onSettings} disabled={locked}>返回基本方案</Button></div>
      <div className="approval-overview"><span>共 <b>{loadingPage?'—':totals.total}</b> 项</span>{pending&&<><span><b>{loadingPage?'—':totals.approved}</b> 已批准</span><span><b>{loadingPage?'—':totals.pending}</b> 待批准</span><span><b>{loadingPage?'—':totals.deferred}</b> 已登记待核</span></>}<span><b>{loadingPage?'—':totals.unavailable}</b> 无法批准</span>{!pending&&<Button disabled={locked} onClick={onReopen}>重新批准</Button>}</div>
      {!!rangeWarnings.length&&<div className="workflow-risk-banner">{rangeWarnings.join(' · ')}。相关范围保留实际待核状态。{full&&<button type="button" className="link" onClick={()=>setDetails({kind:'unresolved'})}>查看明细</button>}</div>}
      {full&&<details className="claim-scope-details"><summary>拆解范围及来源明细</summary><div className="claim-detail-links">{Object.entries(sections).map(([key,label])=><button type="button" key={key} className="link" onClick={()=>setDetails({kind:key})}>{label}</button>)}</div></details>}
    </section>
    <section className="claim-preparation-document"><header className="document-toolbar"><h2 title={document.name||document.title}><Icon name="file" size={15}/>{document.name||document.title||'工作稿原文'}</h2><div className="top-actions"><button type="button" className="icon-btn" aria-label="缩小字号" disabled={zoom<=80} onClick={()=>setZoom(v=>v-10)}><Icon name="minus"/></button><button className="link" type="button" onClick={()=>setZoom(100)}>{zoom}%</button><button type="button" className="icon-btn" aria-label="放大字号" disabled={zoom>=140} onClick={()=>setZoom(v=>v+10)}><Icon name="plus"/></button><span className={location===false?'warn':'muted'}>{location===true?'已定位原文':location===false?'定位受限':'原文定位'}</span></div></header><div className="document-scroll">{loading&&<p className="empty">正在读取文书原件…</p>}{loadError&&<p className="error">{loadError}</p>}{file&&<SuperDocCanvas key={document.id} file={file} focusText={quotes} onFocusLocated={found=>setLocated(previous=>previous&&previous.id===activeId&&previous.found===found?previous:{id:activeId,found})} showReferences={false} zoom={zoom===100?null:zoom} focusTone={['approved','confirmed'].includes(activeDecision)?'green':'amber'}/>}</div></section>
    <aside className="claim-preparation-inspector"><WorkflowResizeHandle width={detailWidth} onChange={setDetailWidth}/><header className="between"><span>核对主张</span><small>{active?`${activeIndex+1} / ${list.length}`:'0 / 0'}</small></header>
      <div className="claim-preparation-detail">{active?<><div className="between"><h3>原文表述</h3><span className={'approval-status '+statusClass[activeDecision]}>{labelFor(active)}</span></div><blockquote className="claim-approval-original">{active.statement}</blockquote>{claimTitle(document,active)!==active.statement&&<p className="muted">显示标题 · {claimTitle(document,active)}</p>}{active.originalOnly&&<p className="notice">已移除独立显示，原文和必要来源继续按原有覆盖规则核验。</p>}<div className="claim-attributes">{[businessLabel(active.kind,'文书内容'),active.claim?.speaker&&businessLabel(active.claim.speaker,'归属待核'),active.claim?.polarity==='NEGATE'?'否定陈述':active.claim?.modality==='CONDITIONAL'?'附条件陈述':''].filter(Boolean).map((label,index)=><span key={index}>{label}</span>)}</div>
        {full&&active.sourceAnchors&&onClaimEdit&&<div className="claim-edit-tools">{active.originalOnly?<Button disabled={locked} onClick={()=>setAction('RESTORE')}>恢复主张</Button>:<><Button disabled={locked} onClick={()=>setAction('MODIFY')}>修改主张</Button><Button disabled={locked} onClick={()=>setAction('REMOVE')}>删除主张</Button></>}</div>}{structure&&full&&active.sourceAnchors&&!active.originalOnly&&<div className="claim-edit-tools"><Button disabled={locked||!onClaimEdit} onClick={()=>setAction('SPLIT')}>拆分主张</Button><Button disabled={locked||!active.fragmentId||pending||!onClaimRecheck} onClick={()=>onClaimRecheck(document,[{checkId:active.candidate_id,binding:active.claim.binding}])}>局部重核</Button></div>}
        {active.editAudit&&<details className="secondary"><summary>最近编辑记录 · {edits[active.editAudit.action]}</summary><p>{active.editAudit.reason}</p><small>{active.editAudit.reviewer} · {new Date(active.editAudit.createdAt).toLocaleString('zh-CN')}</small></details>}
        <div className="between"><h3>必要来源候选</h3>{full&&active.sourceAnchors&&<button type="button" className="link" onClick={()=>setDetails({kind:'sources',claimId:active.candidate_id})}>查看来源计划</button>}</div>
        {!active.sources?.length&&<p className="muted">暂无已关联候选，{canApproveClaim(active)?'按本轮普通核验范围处理。':'当前主张仍待核。'}</p>}{(active.sources||[]).slice(0,1).map(sourceCard)}{active.sources?.length>1&&<details className="secondary"><summary>其他候选来源（{active.sources.length-1} 处）</summary>{active.sources.slice(1).map(sourceCard)}</details>}
        {!canApproveClaim(active)?<p className="warn">{active.state==='UNRESOLVED'?'独立复核尚未完成，当前主张保留待核。':'当前主张没有有效的原文与核验绑定，保留待核。'}</p>:pending?<>{location===false&&<p className="warn">无法唯一定位原文，可登记待核并继续下一项。</p>}{renderCheck(active)}{issue&&<p className="warn" role="status">{issue}</p>}</>:<p className="muted">{checkValue(active).approved?'已保存专项检查配置。':'已确认普通核验范围。'}</p>}
      </>:<div className="empty"><h3>{allHandled&&pending?'当前可批准主张均已处理':'当前筛选没有主张'}</h3><p>{totals.pending?'切换筛选继续其他待批准项。':'未放行范围及实际核验结果将按现有规则呈现。'}</p></div>}
      {pending&&!referenceOnly&&renderSpecialties&&!locked&&<details className="secondary approval-specialties"><summary>本轮专项规则与参数</summary>{renderSpecialties(rows.filter(canApproveClaim),draft)}</details>}
      {screening&&<details className="secondary"><summary>文书筛选结果</summary>{screening}</details>}{error&&<p role="alert" className="error">{error}</p>}</div>
      <footer className="approval-footer">
        {list.length>1&&<div className="approval-navigation"><Button icon="left" aria-label="上一主张候选" disabled={locked||activeIndex<=0} onClick={()=>pick(list[activeIndex-1])}>上一项</Button><Button aria-label="下一主张候选" disabled={locked||activeIndex<0||activeIndex>=list.length-1} onClick={()=>pick(list[activeIndex+1])}>下一项 <Icon name="right" size={14}/></Button></div>}
        {pending&&active&&canApproveClaim(active)&&['approved','deferred'].includes(activeDecision)&&<Button disabled={locked} onClick={()=>handleDecision('editing')}>{activeDecision==='approved'?'撤销本项批准':'撤销待核登记'}</Button>}
        {pending&&active&&activeDecision==='pending'&&<Button disabled={locked} onClick={()=>handleDecision('deferred')}>登记待核</Button>}
        {pending&&!allHandled&&(activeDecision==='pending'?<Button primary disabled={locked||location!==true||Boolean(issue)} onClick={()=>handleDecision('approved')}>批准并下一项<Icon name="right"/></Button>:<Button primary disabled={locked} onClick={()=>advance()}>继续待批准项<Icon name="right"/></Button>)}
        {pending&&<small className="approval-footer-note">{allHandled?'本轮处理完成，提交后统一绑定核验配置。':'逐项保存本机草稿，确认后自动定位下一项。'}</small>}
      </footer>
    </aside>
    <div className={'approval-commit'+(pending&&!allHandled?' is-pending':'')}><Button primary disabled={locked||pending&&!allHandled} onClick={pending?()=>onFinalize(rows,draft):onContinue}>{pending?(referenceOnly?'确认专项对照':adjustmentPending?'确认批准，预览定向重核':'确认批准，开始智能核验'):(adjustmentPending?'确认定向重核':'继续办理')}<Icon name="right"/></Button></div>
    <div className="prep-mobile-navigation">{[['claims','主张目录'],['doc','工作稿'],['detail','当前主张'],['scope','拆解范围']].map(([id,title])=><button type="button" className={id==='scope'?'claim-mobile-scope':''} key={id} aria-pressed={mobile===id} onClick={()=>setMobile(id)}>{title}</button>)}</div>
    {source&&<WorkflowSourceDrawer key={source.id} material={record.materials.find(row=>row.id===source.materialId)} quote={source.text} page={source.locator?.location?.pages?.[0]||source.locator?.page||1} onClose={()=>setSource(null)}/>}
    {action&&editTargets.length>0&&<ClaimEditDialog action={action} targets={editTargets} planBinding={binding} reviewer={reviewer} document={document} hasReceipt={Boolean(record.harnessReceipts?.[document.id])} approveOutputs={location===true&&canApproveClaim(active)} pendingApproval={pending} initialChoice={checkValue(editTargets[0])} renderChoiceEditor={renderChoiceEditor} validateChoice={validateChoice} onSubmit={async(value,commit)=>{const saved=await onClaimEdit(document,value,commit);if(commit&&value.action==='RENAME'&&pending&&location===true&&!issue&&onDecide(active,'approved'))advance(active.candidate_id);return saved;}} onClose={()=>setAction(null)}/>}
    {details&&full&&<DetailsList document={document} binding={binding} onPage={onClaimPage} onClose={()=>setDetails(null)} initial={details.kind} claimId={details.claimId} claims={rows}/>}
  </div>;
}
