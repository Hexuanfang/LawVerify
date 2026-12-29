import {useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react';
import {Button,FileBadge,Icon} from '../components/ui.jsx';
import {VerificationDocument,useVerificationDocument} from './VerificationDocument.jsx';
import {WorkflowSourceDrawer} from '../components/WorkflowSourceDrawer.jsx';
import {ApprovalBatch} from './ApprovalBatch.jsx';
import {locateAnchors} from '../lib/word.js';
import {ClaimEditDialog} from './ClaimEditDialog.jsx';
import {SaleBalanceSetup} from './SaleBalance.jsx';
import {loanTargets,saleTargets} from '../lib/sale-balance.js';
import {appealTargets} from '../lib/appeal.js';
import {AppealSetup} from './AppealSetup.jsx';
import {arbitrationTargets} from '../lib/arbitration.js';
import {ArbitrationSetup} from './ArbitrationSetup.jsx';
import {LegalSetup} from './LegalSetup.jsx';
import {legalTargets} from '../lib/legal-specialties.js';
import {businessLabel,pendingEvidenceCompletion} from '../lib/harness.js';
import {APPROVAL_BATCH_SIZE,sourcePosition,batchCandidates,approvalEntry,approvalGroupMembers,approvalGroupDecision,savedGroupDecision,approvalGroupTotals,groupClaimRows,canApproveClaim,effectiveApprovalDraft,loadClaimRows} from '../lib/claim-approval.js';
import {claimTitle,pendingEditReview} from '../lib/claim-adjustment.js';
import './review-setup-summary.css';

const labels={'E-SUBJ':'主体','E-CLAIM':'诉请','E-FACT':'事实','E-CALC':'计算','E-EVID':'证据提及','E-PURP':'证明目的','E-LAW':'法律提及','E-CASE':'案例提及','E-FOCUS':'争点','E-PROC':'程序事项','E-CROSS':'专项文书对照','E-ERR':'原审判项及请求'};
const edits={MERGE:'合并主张',SPLIT:'拆分主张',ATTRIBUTION:'纠正归属',REMOVE:'移除独立主张',RESTORE:'恢复独立主张',CONFIGURE:'调整必要来源'};
export const PAGE_SIZE=50;

function pageClaim(row){
  const claim=row.candidate?.claim||{check_id:row.check_id,binding:row.binding,speaker:row.speaker,polarity:row.polarity,modality:row.modality,element_type:row.element_type};
  return {...(row.candidate||{}),candidate_id:row.check_id,statement:row.statement,kind:businessLabel(row.candidate?.kind||labels[row.element_type],'文书内容'),
    anchors:row.candidate?.anchors||row.anchors,sourceAnchors:row.anchors,claim:{...claim,binding:row.binding},sources:row.candidate?.sources||[],suggested_kinds:row.candidate?.suggested_kinds||[],
    state:row.state,fragmentId:row.fragmentId,manualOnly:!row.candidate&&!row.originalScope,originalScope:row.originalScope===true,manualEditId:row.manual_edit_id,editAudit:row.editAudit,originalOnly:row.originalOnly===true};
}

export function PageControls({offset,total,onOffset,disabled=false}){
  if(total<=PAGE_SIZE)return null;
  return <div className="claim-page-controls"><button type="button" className="icon-btn" aria-label="上一页" disabled={disabled||offset===0} onClick={()=>onOffset(Math.max(0,offset-PAGE_SIZE))}><Icon name="left" size={14}/></button>
    <small>{total?`${offset+1}–${Math.min(offset+PAGE_SIZE,total)} / ${total}`:'0 项'}</small><button type="button" className="icon-btn" aria-label="下一页" disabled={disabled||offset+PAGE_SIZE>=total} onClick={()=>onOffset(offset+PAGE_SIZE)}><Icon name="right" size={14}/></button></div>;
}

export function useClaimRows(document,upstream,checks,referenceOnly,onClaimPage){
  const [loadedPage,setLoadedPage]=useState(null),[pageError,setPageError]=useState(''),[progress,setProgress]=useState(null),[retry,setRetry]=useState(0);
  const decomposition=upstream.decomposition||null,binding=decomposition?.planBinding;
  const full=Boolean(binding&&onClaimPage&&!referenceOnly);
  const loadedRows=loadedPage?.documentId===document.id&&loadedPage.digest===binding?.planDigest?loadedPage.rows:null;
  useEffect(()=>{
    if(!full)return;
    let active=true;setLoadedPage(null);setPageError('');setProgress(null);
    loadClaimRows(document,binding,onClaimPage,(done,total)=>{if(active)setProgress({done,total});},()=>active)
      .then(rows=>{if(active&&rows)setLoadedPage({documentId:document.id,digest:binding.planDigest,rows:rows.map(pageClaim)});},issue=>{if(active)setPageError(issue.message||String(issue));});
    return ()=>{active=false;};
  },[full,binding?.planDigest,document.id,retry]);
  const loadingPage=full&&loadedRows===null&&!pageError;
  const rows=useMemo(()=>referenceOnly||pageError?[]:full?[...(loadedRows||[]),...checks.filter(row=>!row.claim&&!loadedRows?.some(claim=>claim.candidate_id===row.candidate_id))]:checks,[full,loadedRows,checks,referenceOnly,pageError]);
  return {rows,full,binding,decomposition,loadingPage,pageError,progress,retry:()=>setRetry(value=>value+1)};
}

export function ClaimPreparation({online,settings,legal,arbitration,appeal,sale,record,document,upstream,checks,selected,setSelected,checkValue,draft:rawDraft,pending,referenceOnly,onDecide,onSourceChange,onApproveBatch,onApproveAll,onFinalize,onReopen,choiceIssue,renderChoiceEditor,validateChoice,busy,saving,error,onContinue,onSettings,onClaimPage,onClaimEdit,reviewer}){
  const [query,setQuery]=useState(''),[located,setLocated]=useState(null),[source,setSource]=useState(null),[mobile,setMobile]=useState('detail');
  const planning=Boolean(settings);
  useEffect(()=>{setMobile('detail');setSource(null);},[planning]);
  const [offset,setOffset]=useState(0),[action,setAction]=useState(null);
  const [session,setSession]=useState(null),[editor,setEditor]=useState(null);
  const {document:workingDocument,file,loading}=useVerificationDocument();
  const autoFinalized=useRef(null);
  const [changingBatch,setChangingBatch]=useState(false);
  useEffect(()=>{
    if(!changingBatch)return;
    // 避免连续点击本批按钮时误批下一批或刚切回的单项。
    const timer=setTimeout(()=>setChangingBatch(false),450);
    return ()=>clearTimeout(timer);
  },[changingBatch]);
  const {rows,full,binding,decomposition,loadingPage,pageError,progress,retry}=useClaimRows(document,upstream,checks,referenceOnly,onClaimPage);
  useEffect(()=>setOffset(0),[binding?.planDigest,document.id]);
  const draft=effectiveApprovalDraft(rows,rawDraft,document,upstream,checkValue,choiceIssue);
  const displayRows=useMemo(()=>groupClaimRows(rows),[rows]);
  const totals=approvalGroupTotals(displayRows,draft);
  const adjustmentPending=pendingEditReview(record,document);
  const completeEvidence=online&&!pending&&!adjustmentPending&&pendingEvidenceCompletion(record,document);
  const affectedIds=new Set((document.claimEdits?.operations||[]).slice(document.reviewContext?.claimEditApprovalRevision||0).flatMap(op=>op.affectedCheckIds||[]));
  const affectedApprovalRows=rows.filter(row=>affectedIds.has(row.candidate_id)&&canApproveClaim(row));
  const decision=row=>pending?approvalGroupDecision(row,draft):savedGroupDecision(row,document.reviewContext);
  const unconfirmed=pending?0:displayRows.filter(row=>decision(row)==='unconfirmed').length;
  const approved=pending?totals.approved:displayRows.filter(row=>decision(row)==='confirmed').length;
  const handled=pending?totals.approved+totals.deferred:totals.eligible-unconfirmed;
  const scopeTotal=pending?totals.eligible:handled;
  const list=displayRows.filter(row=>approvalGroupMembers(row).some(member=>`${claimTitle(document,member)} ${member.statement} ${member.kind||''} ${member.claim?.speaker||''}`.toLowerCase().includes(query.trim().toLowerCase())));
  const pageOffset=Math.min(offset,Math.max(0,Math.floor((list.length-1)/PAGE_SIZE)*PAGE_SIZE));
  const canBatch=!planning&&pending&&!referenceOnly&&!adjustmentPending&&(full||!decomposition?.previewOmittedCount);
  const batch=canBatch&&session&&session.identity===rawDraft.identity&&session.query===query&&session.file===file?session:null;
  useEffect(()=>{if(session&&!batch)setSession(null);},[session,batch]);
  function setupTargets(members){
    const appellate=appeal?appealTargets(members,upstream).filter(item=>item.kind==='appeal_deadline'?appeal.deadline:appeal.comparison):[];
    const arbitral=arbitration?arbitrationTargets(members,upstream).filter(item=>item.kind==='arbitration_claim'?arbitration.claims:arbitration.amounts):[];
    const amounts=sale?(sale.template==='loan'?loanTargets:saleTargets)(members,upstream):[];
    const laws=legal?legalTargets(members,upstream):[];
    return {appellate,arbitral,amounts,laws};
  }
  function ordinaryGroups(){
    const groups=batchCandidates(list,draft,checkValue,upstream);
    const targets=setupTargets(groups.flatMap(approvalGroupMembers));
    const separate=new Set(Object.values(targets).flat().map(item=>item.row.candidate_id));
    return groups.filter(group=>!approvalGroupMembers(group).some(row=>separate.has(row.candidate_id)));
  }
  const candidates=canBatch&&!batch&&totals.pending>1?ordinaryGroups():[];
  const api=editor?.file===file?editor?.api:null;
  const pendingGroups=canBatch&&!batch&&totals.pending?list.filter(group=>decision(group)==='pending'):[];
  const [approvingAll,setApprovingAll]=useState(false),[allNotice,setAllNotice]=useState('');
  const lookup=useRef(null);
  useLayoutEffect(()=>()=>lookup.current?.abort(),[api,rawDraft.identity,document.id,query,planning]);
  useEffect(()=>setAllNotice(''),[query,rawDraft.identity,planning]);
  const active=batch?.focus||list.find(row=>approvalGroupMembers(row).some(member=>member.candidate_id===selected))||(pending&&list.find(row=>decision(row)==='pending'))||list[pageOffset]||null;
  const activeId=active?.candidate_id,activeDecision=active?decision(active):null;
  const directoryRef=useRef(null),detailRef=useRef(null);
  useLayoutEffect(()=>{
    const directory=directoryRef.current;
    if(!directory||directory.closest('[hidden]'))return;
    const current=directory.querySelector('[aria-current="true"]');
    if(current&&directory.contains(window.document.activeElement))current.focus({preventScroll:true});
    current?.scrollIntoView({block:'nearest',inline:'nearest'});
  },[activeId,mobile,planning,document.id]);
  useLayoutEffect(()=>{
    if(detailRef.current)detailRef.current.scrollTop=0;
  },[activeId,planning,document.id]);
  const activeMembers=approvalGroupMembers(active),activeEligible=activeMembers.some(canApproveClaim);
  const {appellate:[appellate],arbitral:[arbitral],amounts,laws}=setupTargets(activeMembers);
  const target=arbitral||appellate||amounts[0];
  const setup=arbitral?arbitration:appellate?appeal:sale;
  const Specialty=arbitral?ArbitrationSetup:target?.kind==='appeal_comparison'?AppealSetup:SaleBalanceSetup;
  const activeIndex=list.findIndex(row=>row.candidate_id===activeId);
  const effectiveOffset=activeIndex>=0?Math.floor(activeIndex/PAGE_SIZE)*PAGE_SIZE:pageOffset;
  const pageRows=list.slice(effectiveOffset,effectiveOffset+PAGE_SIZE);
  const quotes=useMemo(()=>(active?.anchors||active?.sourceAnchors||[]).map(anchor=>anchor.quote).filter(Boolean),[activeId,binding?.planDigest]);
  const location=located&&located.id===activeId?located.found:null;
  const sourceName=id=>record.materials.find(row=>row.id===id)?.title||upstream.materials.find(row=>row.id===id)?.name||'入卷材料';
  const editTargets=active?[approvalGroupMembers(active).find(row=>row.candidate_id===activeId)||approvalGroupMembers(active)[0]]:[];
  const navigatingBlocked=approvingAll||busy||saving||loadingPage;
  const locked=navigatingBlocked||Boolean(pageError);
  const sourceBound=Object.values(draft.saleBindings||{}).some(bindings=>bindings[activeId]);
  const canSetSource=pending&&activeDecision!=='deferred'&&activeEligible&&!target&&active.claim&&!active.originalScope&&!sourceBound;
  const configuredLaws=laws.filter(item=>legal.specialties?.[item.id]?.approved||legal.specialties?.[item.id]?.requested);
  const lawEditor=(item,children)=> <LegalSetup key={item.id} target={item} rows={rows} policy={legal}
    draft={{...draft,specialties:legal.specialties}} locked={locked} pending={pending} onSave={legal.onSave} onRemove={legal.onRemove}>{children}</LegalSetup>;
  const optionalLaws=pending&&activeDecision==='pending'?laws.filter(item=>!configuredLaws.includes(item)).map(item=>lawEditor(item)):[];
  const rangeWarnings=[decomposition?.unresolvedCount?(decomposition.unresolvedRangeCount==null?`${decomposition.unresolvedCount} 条待解析记录`:`${decomposition.unresolvedRangeCount} 处待解析范围`):null,decomposition?.unmappedCount?`${decomposition.unmappedCount} 项待补充核验`:null,decomposition?.missingFieldCount?`${decomposition.missingFieldCount} 项缺项候选`:null,!full&&decomposition?.previewOmittedCount?`${decomposition.previewOmittedCount} 项超出当前预览`:null,binding?.pending_edit_ids?.length?`${binding.pending_edit_ids.length} 条历史编辑待重新确认`:null].filter(Boolean);
  const allHandled=!loadingPage&&!pageError&&totals.pending===0;
  const issue=active&&pending?approvalGroupMembers(active).filter(row=>canApproveClaim(row)&&decision(row)==='pending').map(choiceIssue).find(Boolean)||'':'';
  const autoReady=!planning&&pending&&adjustmentPending&&allHandled&&!locked&&affectedApprovalRows.length>0&&affectedApprovalRows.every(row=>decision(row)==='approved');
  useEffect(()=>{
    if(!autoReady||autoFinalized.current===rawDraft.identity)return;
    autoFinalized.current=rawDraft.identity;
    onFinalize(rows,draft);
  },[autoReady,rawDraft.identity]);
  function pick(row,changePane=true){
    if(!row)return;
    if(batch?.groups.some(group=>group.candidate_id===row.candidate_id)){focusBatch(row);return;}
    setSession(null);
    setSelected(row.candidate_id);if(row.candidate_id!==activeId)setLocated(null);setSource(null);if(changePane)setMobile('detail');}
  function changePage(value){setOffset(value);pick(list[value],false);}
  function advance(excludeId=null){
    const search=[...list.slice(Math.max(0,activeIndex+1)),...list.slice(0,Math.max(0,activeIndex+1))];
    const next=search.find(row=>row.candidate_id!==excludeId&&decision(row)==='pending');
    if(next){pick(next);return;}
    const alternative=displayRows.find(row=>row.candidate_id!==excludeId&&decision(row)==='pending');
    if(alternative){setQuery('');setOffset(0);pick(alternative);return;}
    setQuery('');if(active)pick(active,false);
  }
  async function handleApproveAll(){
    if(locked||changingBatch||!api||!pendingGroups.length||lookup.current)return;
    const controller=new AbortController();
    lookup.current=controller;
    setApprovingAll(true);setAllNotice('');
    try{
      let count=0;
      const result=await onApproveAll(rows,pendingGroups,activeId,async quote=>{
        // 大文书分段让出主线程，查找期间不改变当前原文选区。
        if(count++%12===0)await new Promise(resolve=>setTimeout(resolve,0));
        controller.signal.throwIfAborted();
        if(location===false&&quotes.includes(quote))return false;
        return (await locateAnchors(api,quote)).length>0;
      },controller.signal);
      if(!result||controller.signal.aborted)return;
      setChangingBatch(true);
      setAllNotice(`已批准 ${result.approved} 组。`+(result.remaining
        ?`另有 ${result.remaining} 组需逐项核对。`
        :totals.pending>result.approved?'清除搜索可查看其他待批准主张。':'可开始智能核验。'));
    }finally{lookup.current=null;setApprovingAll(false);}
  }
  async function handleDecision(value){
    setAllNotice('');
    if(changingBatch||!active||locked||value==='approved'&&(location!==true||issue))return;
    if(await onDecide(active,value)){if(value==='editing')setMobile('detail');else advance(active.candidate_id);}
  }
  function openBatch(){
    if(locked||!api||candidates.length<2)return;
    const individual=list.filter(group=>decision(group)==='pending').length-candidates.length;
    setSession({identity:rawDraft.identity,file,query,filtered:Boolean(query.trim()),queue:candidates,total:candidates.length,
      groups:candidates.slice(0,APPROVAL_BATCH_SIZE),focus:candidates[0],offset:0,individual});
    setSource(null);setMobile('detail');
  }
  function focusBatch(row){
    setSession({...batch,focus:row});
    setMobile('detail');
  }
  async function submitBatch(selectedGroups){
    if(locked||changingBatch||!batch||!api)return;
    if(selectedGroups.length&&!await onApproveBatch(rows,selectedGroups))return;
    setChangingBatch(true);
    const offset=batch.offset+batch.groups.length;
    const groups=batch.queue.slice(offset,offset+APPROVAL_BATCH_SIZE);
    if(groups.length){
      setSession({...batch,offset,groups,focus:groups[0],individual:batch.individual+batch.groups.length-selectedGroups.length});
      return;
    }
    setSession(null);
    const done=new Set(selectedGroups.map(group=>group.candidate_id));
    const pendingGroup=row=>!done.has(row.candidate_id)&&decision(row)==='pending';
    const next=list.find(pendingGroup)||displayRows.find(pendingGroup);
    if(next&&!list.includes(next)){setQuery('');setOffset(0);}
    if(next)setSelected(next.candidate_id);
  }
  useEffect(()=>{
    function keydown(event){
      if(locked||batch||action||source||event.ctrlKey||event.altKey||event.metaKey||event.repeat||event.isComposing||
        event.target.closest?.('input,textarea,select,summary,[contenteditable=true]')||
        directoryRef.current?.closest('[hidden]')||window.document.querySelector('[role="dialog"]'))return;
      const inList=directoryRef.current?.contains(event.target);
      if(event.target.closest?.('button')&&!inList&&!event.target.closest('.approval-navigation'))return;
      if(event.key==='ArrowDown'||event.key==='ArrowUp'){
        if(planning&&!inList)return;
        event.preventDefault();pick(list[activeIndex+(event.key==='ArrowDown'?1:-1)],!planning);
      }else if(!planning&&event.key.toLowerCase()==='a'&&pending&&active&&activeDecision==='pending'&&activeEligible&&location===true&&!issue){
        event.preventDefault();handleDecision('approved');
      }
    }
    window.addEventListener('keydown',keydown);return ()=>window.removeEventListener('keydown',keydown);
  });
  const statusLabel={approved:'已批准',confirmed:'范围已确认',deferred:'已登记待核',unavailable:'无法批准',pending:'待批准',unconfirmed:'未纳入原审批'};
  const statusClass={approved:'ok',confirmed:'ok',deferred:'warn',unavailable:'warn',pending:'pending',unconfirmed:'warn'};
  const labelFor=row=>decision(row)==='approved'&&approvalGroupMembers(row).filter(canApproveClaim).every(member=>approvalEntry(draft,member)?.inherited)?'范围已确认':statusLabel[decision(row)];
  const sourceCard=row=><div className="claim-source-card" key={row.id}><div className="claim-source-heading"><FileBadge name={sourceName(row.materialId)} kind={record.materials.find(material=>material.id===row.materialId)?.kind}/><div><b>{sourceName(row.materialId)}</b><small>{sourcePosition(row)}</small></div></div><p>{row.text}</p><button type="button" className="link" disabled={!record.materials.some(material=>material.id===row.materialId)} onClick={()=>setSource(row)}>并排查看原件 <Icon name="right" size={13}/></button></div>;
  return <div className={`claim-preparation-layout doc-workspace approval-workspace prep-mobile-${mobile} continuous-approval${planning?' planning':''}${source?' source-open':''}`}>
    {!planning&&<header className={'approval-commit'+(pending&&!allHandled?' is-pending':'')}>
      <div className="approval-commit-status" aria-live="polite">
        <b>{pageError?'主张读取失败':loadingPage?'正在读取主张':`已批准 ${approved} / ${scopeTotal} 组`}</b>
        <small>{pageError?'请重新读取或调整方案':pending&&!allHandled?`还有 ${totals.pending} 组待处理`:pending?'核验范围待提交':'当前核验范围已确认'}</small>
      </div>
      <div className="actions"><Button onClick={onSettings} disabled={navigatingBlocked}>调整方案</Button>
        {candidates.length>1&&<Button className="approval-bulk-action" icon="layers" title="每批最多 5 组，核对后再批准" disabled={locked||!api} onClick={openBatch}>分批核对 · {candidates.length} 组</Button>}
        <Button primary disabled={locked||pending&&!allHandled} onClick={pending?()=>onFinalize(rows,draft):()=>onContinue(completeEvidence)}>{pending?(referenceOnly?'确认专项对照':adjustmentPending?'确认批准，预览定向重核':'开始智能核验'):(adjustmentPending?'确认定向重核':completeEvidence?'联网补核未匹配主张':'继续办理')}<Icon name="right"/></Button>
      </div>
    </header>}
    <aside className="claim-directory prep-claim-directory review-side">
      <header className="claim-directory-heading side-head"><div className="between"><h2>{planning?'待核主张':'主张批准'}</h2>{!planning&&<small>{loadingPage?`${progress?.done||0}/${progress?.total??'—'}`:pageError?'—':`${handled}/${scopeTotal}`}</small>}</div>{!planning&&scopeTotal>0&&<progress aria-label="主张批准进度" max={scopeTotal} value={handled}/>}{!loadingPage&&!pageError&&<small>{displayRows.length} 组主张 · {rows.length} 项{planning&&!binding?'候选':'核验'}</small>}</header>
      <label className="claim-directory-search"><Icon name="search" size={15}/><input aria-label="搜索主张候选" onKeyDown={event=>{
        if(event.nativeEvent.isComposing)return;
        if(event.key==='Escape'){setQuery('');setOffset(0);}
        if(event.key==='Enter'){event.preventDefault();if(!locked&&active)directoryRef.current?.querySelector('[aria-current="true"]')?.focus();}
      }} disabled={approvingAll||saving&&Boolean(batch)} value={query} onChange={event=>{setSession(null);setQuery(event.target.value);setOffset(0);setSelected(null);}} placeholder="搜索主张或原文"/></label>
      <nav ref={directoryRef} className="claim-directory-list issue-list side-scroll" aria-label="拆解主张目录" aria-busy={loadingPage}>
        {pageError&&<div className="claim-directory-empty"><p role="alert" className="error">{pageError}</p><button type="button" className="link" onClick={retry}>重新读取</button></div>}
        {loadingPage&&<p className="claim-directory-empty" role="status">读取真实主张与来源绑定…</p>}
        {!loadingPage&&!pageError&&pageRows.map((row,index)=><div key={row.candidate_id} className="claim-select-row"><button type="button" className={`claim-directory-row ${activeId===row.candidate_id?'selected':''}`} aria-current={activeId===row.candidate_id?'true':undefined} disabled={locked} onClick={()=>{pick(row);if(planning)setMobile('doc');}}><div>{planning?<small className="claim-position">{String(effectiveOffset+index+1).padStart(2,'0')}</small>:<small className={'approval-status '+statusClass[decision(row)]}>{labelFor(row)}</small>}<b title={row.statement}>{claimTitle(document,row)}</b><small>{approvalGroupMembers(row).length>1&&`${approvalGroupMembers(row).length} 项核验 · `}{row.originalOnly?'原文核验事项':businessLabel(row.kind,'文书内容')}</small></div></button></div>)}
        {!loadingPage&&!pageError&&!list.length&&<p className="claim-directory-empty">{planning&&!rows.length?(referenceOnly?'专项对照文书无需批准主张。':'确认方案后读取主张。'):'当前范围没有对应主张。'}</p>}
      </nav>
      <PageControls offset={effectiveOffset} total={list.length} disabled={locked} onOffset={changePage}/>
      <footer><small>{planning?'选择主张查看原文':batch?'选择批外主张返回逐项':'↑ ↓ 切换主张'}</small></footer>
    </aside>
    {!planning&&<section className="claim-preparation-summary">
      <div className="approval-overview claim-scope-details">
        {referenceOnly&&<span>当前文书仅供专项对照</span>}
        {pending&&totals.deferred>0&&<span><b>{totals.deferred}</b> 已登记待核</span>}
        {unconfirmed>0&&<span><b>{unconfirmed}</b> 组未纳入原审批</span>}
        {totals.unavailable>0&&<span><b>{totals.unavailable}</b> 无法批准</span>}
        {!pending&&<Button disabled={navigatingBlocked} onClick={onReopen}>重新批准</Button>}
      </div>
      {!!rangeWarnings.length&&<div className="workflow-risk-banner">{rangeWarnings.join(' · ')}。相关范围保留实际待核状态。</div>}
    </section>}
    {document.id===workingDocument?.id&&<VerificationDocument onReady={instance=>setEditor({file,api:instance.activeEditor.doc})} quotes={quotes} location={location}
      onLocated={found=>setLocated(previous=>previous&&previous.id===activeId&&previous.found===found?previous:{id:activeId,found})}
      tone={!planning&&['approved','confirmed'].includes(activeDecision)?'green':'amber'}/>}
    {batch?<ApprovalBatch key={batch.offset} batch={batch} api={api} activeId={activeId} location={location} locked={locked} changingBatch={changingBatch} error={error}
      onFocus={focusBatch} onSubmit={submitBatch} onExit={()=>{setSession(null);setSelected(activeId);}}/>:
    settings||<aside className="claim-preparation-inspector evidence-side"><header className="side-head claim-approval-heading"><div className="between"><h2>核对主张</h2>{active&&<span className={'status '+(activeDecision==='approved'||activeDecision==='confirmed'?'green':activeDecision==='pending'?'blue':'amber')}>{labelFor(active)}</span>}</div><small>{active?`${activeIndex+1} / ${list.length} · ${active.originalOnly?'原文核验事项':businessLabel(active.kind,'文书内容')}`:pageError||loadingPage?'—':'0 / 0'}</small>{active&&full&&active.sourceAnchors&&onClaimEdit&&<div className="claim-edit-tools">{active.originalOnly?<Button icon="refresh" disabled={locked} onClick={()=>setAction('RESTORE')}>恢复主张</Button>:<><Button icon="edit" disabled={locked} onClick={()=>setAction('MODIFY')}>修改主张</Button><Button icon="close" disabled={locked} onClick={()=>setAction('REMOVE')}>删除主张</Button></>}</div>}</header>
      <div ref={detailRef} className="claim-preparation-detail finding-body">{active?<><h3>核验项（{activeMembers.length}）</h3>
        {activeMembers.map(member=><blockquote key={member.candidate_id} className="claim-approval-original">
          {activeMembers.length>1&&<small>{member.originalOnly?'原文核验事项':businessLabel(member.kind,'文书内容')}</small>}
          {member.statement}
        </blockquote>)}{claimTitle(document,active)!==active.statement&&<p className="muted">显示标题 · {claimTitle(document,active)}</p>}{active.originalOnly&&<p className="notice">已移除独立显示，原文和必要来源继续按原有覆盖规则核验。</p>}

        {target&&<Specialty key={target.id} target={target} rows={rows} materials={setup.materials} checks={document.reviewContext?.checks||{}}
          draft={{...draft,specialties:setup.specialties}} locked={locked} pending={pending} onSave={setup.onSave}
          originalNumber={setup.originalNumber} arbitrationNumber={setup.arbitrationNumber} procedureSources={upstream.procedureSources}
          onRemove={setup.onRemove} onSource={setSource}/>}
        {configuredLaws.map((item,index)=>lawEditor(item,!canSetSource&&index===0?optionalLaws:null))}
        <div className="divider"/>
        {canSetSource&&<fieldset disabled={locked||activeDecision!=='pending'}>{renderChoiceEditor(active,checkValue(active),
          values=>onSourceChange(active,values),setSource,activeDecision==='approved',
          optionalLaws)}</fieldset>}
        {active.sources?.length>0?<section className="matched-materials">
          <h3>相关材料 <small>{active.sources.length} 处</small></h3>
          {active.sources.slice(0,2).map(sourceCard)}
          {active.sources.length>2&&<details className="secondary"><summary>查看其余 {active.sources.length-2} 处</summary>{active.sources.slice(2).map(sourceCard)}</details>}
        </section>:<p className="muted">暂未找到相关材料。</p>}
        {activeMembers.some(row=>row.originalScope)&&<p className="warn">独立复核尚未完成，批准后按原文及必要来源进行核验。</p>}{!activeEligible?<p className="warn">{active.state==='UNRESOLVED'?'原文范围尚无法可靠绑定，当前主张保留待核。':'当前主张没有有效的原文与核验绑定，保留待核。'}</p>:pending?<>{location===false&&<p className="warn">无法唯一定位原文，可登记待核并继续下一项。</p>}{issue&&<p className="warn" role="status">{issue}</p>}</>:<p className="muted">{activeDecision==='unconfirmed'?'本组未纳入原审批范围。':activeDecision==='deferred'?'本组已登记待核。':activeMembers.some(row=>checkValue(row).approved)?'已保存专项检查配置。':'已确认普通核验范围。'}</p>}
      </>:pageError||loadingPage?null:<div className="empty"><h3>{allHandled&&pending?'当前可批准主张均已处理':'当前筛选没有主张'}</h3><p>{totals.pending?'继续其他待批准项。':'未放行范围及实际核验结果将按现有规则呈现。'}</p></div>}
      {error&&<p role="alert" className="error">{error}</p>}</div>
      <footer className="approval-footer approval-decision decision">
        {list.length>1&&<div className="approval-navigation"><Button icon="left" aria-label="上一主张候选" disabled={locked||activeIndex<=0} onClick={()=>pick(list[activeIndex-1])}>上一项</Button><Button aria-label="下一主张候选" disabled={locked||activeIndex<0||activeIndex>=list.length-1} onClick={()=>pick(list[activeIndex+1])}>下一项 <Icon name="right" size={14}/></Button></div>}
        {pending&&active&&activeEligible&&['approved','deferred'].includes(activeDecision)&&<Button disabled={locked||changingBatch} onClick={()=>handleDecision('editing')}>{activeDecision==='approved'?'撤销此项批准':'撤销待核登记'}</Button>}
        {pending&&activeDecision==='pending'&&<div className="approval-actions" aria-busy={approvingAll}>
          <Button primary icon="check" disabled={locked||changingBatch||location===null&&loading} onClick={()=>handleDecision(location===true&&!issue?'approved':'deferred')}>{location===true&&!issue?'批准并继续':'登记待核'}</Button>
          {pendingGroups.length>1&&<Button className="approve-all" icon="layers" disabled={locked||changingBatch||!api}
            title={query.trim()?'批准搜索结果中所有可核验的主张':'批准当前文书中所有可核验的主张'}
            onClick={handleApproveAll}>{approvingAll?'正在核对原文…':'批准并继续所有'}</Button>}
        </div>}
        {pending&&<small className="approval-footer-note" role="status">{allNotice||(allHandled?'已处理全部主张，可启动核验。':
          pendingGroups.length>1?`${query.trim()?'筛选结果':'当前文书'}待批准 ${pendingGroups.length} 组，批量操作会跳过异常项。`:
          activeDecision==='pending'&&location===true&&!issue?'批准表示将此项纳入核验。按 A 批准并继续。':'批准范围后，仍需复核核验结论。')}</small>}
      </footer>
    </aside>}
    <div className="prep-mobile-navigation">{[['claims','主张目录'],['doc','工作稿'],['detail',planning?'核验方案':batch?'本批主张':'当前主张']].map(([id,title])=><button type="button" key={id} aria-pressed={mobile===id} onClick={()=>setMobile(id)}>{title}</button>)}</div>
    {source&&<WorkflowSourceDrawer key={source.id} material={record.materials.find(row=>row.id===source.materialId)} quote={source.text} page={source.locator?.location?.pages?.[0]||source.locator?.page||1} onClose={()=>setSource(null)}/>}
    {action&&editTargets.length>0&&<ClaimEditDialog action={action} targets={editTargets} planBinding={binding} reviewer={reviewer} document={document} hasReceipt={Boolean(record.harnessReceipts?.[document.id])} approveOutputs={!active.originalScope&&location===true&&canApproveClaim(active)} pendingApproval={pending} initialChoice={checkValue(editTargets[0])} renderChoiceEditor={renderChoiceEditor} validateChoice={validateChoice} onSubmit={async(value,commit)=>{const saved=await onClaimEdit(document,value,commit);if(commit&&value.action==='RENAME'&&pending&&location===true&&!issue&&await onDecide(active,'approved'))advance(active.candidate_id);return saved;}} onClose={()=>setAction(null)}/>}
  </div>;
}
