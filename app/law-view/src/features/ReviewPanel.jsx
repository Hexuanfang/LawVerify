import {businessLabel,reviewDisplayMessage,resolvedSaleCalculation} from '../lib/harness.js';
import {claimExecutionLabel,claimReviewAction,interruption} from '../lib/claim-review-action.js';
import {claimTitle} from '../lib/claim-adjustment.js';
import { useRef, useState } from 'react';
import { Button, Icon } from '../components/ui.jsx';
import { claimReferences, evidenceLabel, isLegalKind, nextCitation, referenceScope } from '../lib/review-references.js';
import { canPass, closed, needsSupply, referenceMark, referenceRisk } from '../lib/review.js';
import { SupplementTaskPanel } from './SupplementTaskPanel.jsx';
import { taskLocation } from '../lib/supplement-tasks.js';
import { SupplementPanel } from './SupplementPanel.jsx';
import { ReferenceMatrix } from './ReferenceMatrix.jsx';
import { claimDecisionCurrent, claimReviewFragmentReady } from '../lib/harness.js';
import { nativeAvailable } from '../lib/native.js';
import { caseDocuments, workingDocumentLabel } from '../lib/case-documents.js';
import {SaleResults} from './SaleBalance.jsx';

function MainAction({children,hint,onClick,disabled=false}){
  return <div className="step-footer"><Button primary data-review-primary onClick={onClick} disabled={disabled}>{children}<Icon name="right"/></Button>{hint&&<small>{hint}</small>}</div>;
}

function KeyGap({children,title='关键缺口'}){
  return <section className="key-gap"><h3><Icon name="issue" size={16}/>{title}</h3><div>{children}</div></section>;
}

function NoteStep({item,onNote,onClose}){
  const [note,setNote]=useState(item.note||'');
  const saved=useRef(item.note||'');
  function save(){
    if(note===saved.current)return;
    onNote(note);saved.current=note;
  }
  function finish(){save();onClose();}
  return <div className="workflow-body note-workflow"><div className="workflow-title"><h2>核验备注</h2><button className="link" onClick={finish}>返回当前核验</button></div>
    <div className="note-claim"><b>{item.title}</b><blockquote className="whole-quote">{item.text}</blockquote></div>
    <label className="field">备注内容<textarea aria-label="核验备注" maxLength={1000} value={note} onChange={event=>setNote(event.target.value)} onBlur={save} rows={6} placeholder="记录本句核验过程中需要关注的事项"/></label>
    <MainAction onClick={finish} hint="备注随本句保存，可通过正文末尾的备注标签重新查看。">保存备注并返回核验</MainAction>
  </div>;
}

function RoutineStep({record,item,onSupply,onPause,onPass,onReopen,onCitation,onRetain,onEdit,busy,reference,otherActions,onContinue,needsClaimReview,claimReviewReason,onPrepareClaims}){
  const [reason,setReason]=useState(''),[showReason,setShowReason]=useState(false);
  const preset=commonReviewReasons.includes(reason)?reason:'';
  const missing=needsSupply(item),firstRisk=item.refs.find(ref=>referenceRisk(item,ref)),claimsReady=claimReviewFragmentReady(record,item),allowed=canPass(item)&&claimsReady&&(!firstRisk||item.refs.every(ref=>item.confirmedRefs?.includes(ref.id)));
  const opposition=item.refs.find(ref=>ref.source?.relation==='OPPOSE'&&!referenceMark(item,ref));
  const needsReason=allowed&&!missing&&!opposition;
  const calculation=resolvedSaleCalculation(record.harnessReceipts?.[item.docId],item);
  const focusReason=calculation?.reason||(missing?item.reason:firstRisk?.reason)||item.reason||item.refs[0]?.reason||'查看对应证据，确认本句是否获得支持。';
  const gaps=calculation?[]:(item.harnessResult?.evidence?.claims||[]).flatMap(claim=>claim.missing||[]).map(value=>typeof value==='string'?value:JSON.stringify(value)).filter(value=>value!==focusReason);
  const interrupted=!missing&&interruption(item.harnessResult);
  if(interrupted||needsClaimReview||item.harnessResult?.conclusion?.status==='INVALID_INPUT'){
    const resume=interrupted&&onContinue;
    return <><h2>{interrupted?.statusLabel||'主张待核对'}</h2>
      <KeyGap>{interrupted?.reason||claimReviewReason||'这段原文的主张范围还未确认，请先核对拆解结果。'}</KeyGap>
      <MainAction disabled={busy||!(resume||onPrepareClaims)} onClick={resume||onPrepareClaims} hint={resume?interrupted.hint:undefined}>{resume?'继续核验':'核对主张'}</MainAction>
      {reference}{otherActions}</>;
  }
  if(item.status==='waiting'&&!missing)return <><h2>本句仍待复核</h2><KeyGap>{reviewDisplayMessage(item.reason)||'需要继续确认当前引用及核验事实。'}</KeyGap>{reference}{otherActions}<MainAction onClick={onReopen}>继续核验本句</MainAction></>;
  const specialized=item.harnessResult?.review?.first_instance||item.harnessResult?.review?.appeal_comparison||item.harnessResult?.review?.arbitration;
  const primary=opposition?{label:'查看冲突',action:()=>onCitation({kind:opposition.kind,refId:opposition.id})}:missing?{label:'补充凭证',action:onSupply}:allowed?{label:'确认并继续',action:()=>onPass(reason.trim())}:!claimsReady?{label:'查看待复核主张',action:()=>document.querySelector('.claim-review-section')?.scrollIntoView({block:'start',behavior:'smooth'})}:{label:'核对下一处引用',action:()=>onCitation(nextCitation(item))};
  const alternatives=[{label:'修改正文',action:onEdit},{label:'暂存待核',action:()=>onPause(reason.trim(),'review'),disabled:!reason.trim()},{label:'确认保留',action:()=>onRetain(reason.trim()),disabled:!reason.trim()},{label:'核验备注',action:()=>onCitation({kind:'note'})}];
  return <><h2>当前核验意见</h2>{calculation?<p className="lead">全案复算已核实。{reviewDisplayMessage(focusReason)}</p>:missing||firstRisk||gaps.length?<KeyGap><p>{reviewDisplayMessage(focusReason)}</p>{gaps.length>0&&<ul>{gaps.map((value,index)=><li key={index}>{value}</li>)}</ul>}</KeyGap>:<p className="lead">{reviewDisplayMessage(focusReason)}</p>}
    {specialized&&<details className="secondary"><summary>专项文书一致性 · {specialized.status==='COMPLETE'?'已完成':'待复核'}</summary>{(specialized.checks||[]).map(check=><div className="evidence-box" key={check.check_id}><b>{check.filing_type||'文书对照'} · {check.verdict==='SUPPORTED'?'一致':check.verdict==='CONTRADICTED'?'存在矛盾':'待核'}</b><p>{check.anchor?.quote}</p>{(check.references||[]).map((ref,index)=><p key={index}>{ref.locator?.location?.position||'关联原文'} · {ref.quote}</p>)}</div>)}</details>}
    {item.supplement&&<div className="evidence-box"><b>新增依据 · {item.supplement.title}</b><p>{item.supplement.detail}</p></div>}
    {reference||<blockquote className="whole-quote">{item.text}</blockquote>}
    <div className="claim-decision-area fragment-decision"><div className="claim-reason-control"><span className="claim-reason-label">{needsReason?'律师复核理由（必填）':'律师意见 · 选择或自行填写'}</span><div className="claim-reason-actions"><select aria-label="选择常用理由" value={preset} disabled={busy} onChange={event=>{setReason(event.target.value);setShowReason(false);}}><option value="">{reason&&!preset?'已填写自定义意见':'选择常用理由'}</option>{commonReviewReasons.map(value=><option key={value}>{value}</option>)}</select>{!needsReason&&<Button icon="edit" disabled={busy} aria-expanded={showReason} onClick={()=>setShowReason(value=>!value)}>{showReason?'收起意见':'填写意见'}</Button>}</div>{(showReason||needsReason)&&<textarea autoFocus={!needsReason} placeholder="也可直接填写复核理由" aria-label="律师复核理由" rows={2} maxLength={1000} value={reason} disabled={busy} onChange={event=>setReason(event.target.value)}/>}</div>
      <div className="claim-primary-actions"><div className="review-action-row"><Button primary data-review-primary disabled={busy||needsReason&&!reason.trim()} onClick={primary.action}>{primary.label}</Button><details className="review-action-menu"><summary>其他操作 <Icon name="down" size={13}/></summary><div>{alternatives.map(({label,action,disabled})=><Button key={label} disabled={busy||disabled} onClick={event=>{event.currentTarget.closest('details').open=false;action();}}>{label}</Button>)}</div></details></div><small className="muted">确认后自动进入当前范围中的下一待处理事项。</small></div>
    </div>
  </>;
}

const claimStates={SUPPORTED:'证据支持',CONTRADICTED:'存在冲突',MISSING_EVIDENCE:'缺少证据',NEEDS_REVIEW:'待复核',INCOMPLETE:'执行未完成'};

const commonReviewReasons=['已核对原文及必要依据，确认本项。','必要依据尚需补充。','需重新核对原文或来源。'];

function SourceStatus({claim,legal=false}){
  const rows=(claim?.source_results||[]).filter(source=>['STATUTE','PRECEDENT'].includes(source.source_kind)===legal);
  if(!rows.length)return null;
  return <div className="claim-source-list">{rows.map(source=>{
    const supported=source.status==='SUPPORTED';
    const label=supported&&legal?'已核对出处':claimStates[source.status]||businessLabel(source.status);
    return <div key={source.requirement_id}>
      <span>{businessLabel(source.source_kind,'关联来源')}{source.required&&<small>必要</small>}</span>
      <span className={supported?'ok':'warn'}>{label}{source.reference_ids?.length?` · ${source.reference_ids.length} 处`:''}</span>
    </div>;
  })}</div>;
}

function EvidenceList({refs,record,onSource,onCitation}){
  return <div className="review-evidence-list">{refs.map(ref=>{
    const material=record.materials.find(row=>row.id===ref.material);
    const label=evidenceLabel(ref);
    return <button key={ref.id} type="button" className="review-evidence-row"
      onClick={()=>material?onSource(ref):onCitation({kind:'evidence',refId:ref.id})}>
      <span className="review-evidence-title"><span className="evidence-role" data-relation={ref.source?.relation}>{label}</span>
        <b>{material?.title||material?.name||ref.title}</b><Icon name="right" size={14}/></span>
      {ref.quote&&<span className="review-evidence-text">{ref.quote}</span>}
      <small>{[ref.position,material?'查看原件':'对照引用'].filter(Boolean).join(' · ')}</small>
    </button>;
  })}</div>;
}

function ClaimReviewRow({claim,receipt,busy,onDecision,onCitation,onLocateClaim,item,record,onSource,onEdit,onSupply,onRelated,drafts,onDraft,onClaimRecheck,onPrepareClaims,onContinue}){
  const [deferring,setDeferring]=useState(false);
  const draftKey=`${receipt.historyRunId}:${claim.check_id}${deferring?':defer':''}`;
  const reason=drafts?.[draftKey]??'';
  const preset=commonReviewReasons.includes(reason)?reason:'';
  const [showReason,setShowReason]=useState(Boolean(reason&&!preset));
  const confirmed=claimDecisionCurrent(receipt,claim);
  const editable=nativeAvailable()&&Boolean(receipt.historyRunId&&onDecision);
  const {direct,segment,candidates,legal}=claimReferences(item.refs,claim);
  const evidenceCount=direct.length+segment.length+candidates.length;
  const list=refs=><EvidenceList refs={refs} record={record} onSource={onSource} onCitation={onCitation}/>;
  const related=(receipt.claimReview?.checks||[]).filter(row=>row.check_id!==claim.check_id&&row.group_ids?.some(id=>claim.group_ids?.includes(id)));
  const kind=claim.original_only?'原文核验事项':businessLabel(claim.element_type,'文书内容');
  async function submit(decision){
    if(await onDecision(claim,decision,reason)){
      onDraft?.(draftKey,undefined);
      setDeferring(false);
    }
  }
  const recommended=claimReviewAction(claim,item.harnessResult,confirmed,item.refs);
  const recommendation=recommended.id==='resume'&&!onContinue?{...recommended,id:'prepare',label:'核对主张',hint:''}:recommended;
  const primary=deferring?'defer':recommendation.id;
  const deciding=['confirm','reopen','defer'].includes(primary);
  const recheck=onClaimRecheck&&claim.fragment_id?()=>onClaimRecheck(claim,'recheck'):null;
  const handlers={edit:onEdit,supplement:()=>onSupply(),prepare:onPrepareClaims,recheck,resume:onContinue,
    legal:()=>{
      const ref=legal[0];
      onCitation(ref?{kind:ref.kind,refId:ref.id}:{kind:'law'});
    },
    compare:()=>{
      const refs=[...direct,...segment];
      const relation=recommendation.category==='conflict'?'OPPOSE':'SUPPORT';
      const ref=refs.find(row=>row.source?.relation===relation)||refs[0]||candidates[0];
      onCitation({kind:'evidence',refId:ref?.id});
    },
    confirm:()=>submit('CONFIRMED'),reopen:()=>submit('NEEDS_REVIEW'),defer:()=>submit('NEEDS_REVIEW')};
  const actions=[
    ['edit','修订本句',onEdit],['supplement','补充凭证',handlers.supplement],
    ...(['prepare','resume','recheck'].includes(primary)?[]:[['recheck','定向重核',recheck]]),
    ['defer','登记待复核',!confirmed&&editable&&(()=>setDeferring(true))],
  ].filter(([id,,action])=>action&&id!==primary);
  return <section className="claim-review-detail prototype-claim-detail">
    {claimTitle(record.documents.find(doc=>doc.id===item.docId),claim)!==claim.statement&&<h2 className="claim-statement">{claim.statement}</h2>}
    <SaleResults document={record.documents.find(doc=>doc.id===item.docId)} items={record.items.filter(row=>row.docId===item.docId)} receipt={receipt} item={item} claim={claim} materials={record.materials} onSource={onSource}/>
    <div className="claim-attributes">{[kind,businessLabel(claim.speaker,'归属待核'),claim.polarity==='NEGATE'?'否定陈述':claim.polarity==='AFFIRM'?'肯定陈述':'',claim.modality==='CONDITIONAL'?'附条件陈述':claim.modality==='REPORTED'?'转述':claim.modality==='ASSERTED'?'直接陈述':''].filter(Boolean).join(' · ')}</div>
    <div className="claim-result-states">
      <div><small>执行状态</small><b>{claimExecutionLabel(claim)}</b></div>
      <div><small>系统结论</small><b className={claim.status==='CONTRADICTED'?'error':claim.status==='SUPPORTED'?'ok':'warn'}>{claimStates[claim.status]||'待核'}</b></div>
    </div>
    {recommendation.reason&&<div className={'claim-risk '+(claim.status==='CONTRADICTED'?'conflict':'')}><b>{recommendation.statusLabel||claimStates[claim.status]||'待核事项'}</b><p>{recommendation.reason}</p></div>}
    {!!claim.anchors?.length&&<div className="claim-origin compact"><div className="between"><small>原文锚点 {claim.anchors.length} 处</small>{claim.anchors.some(anchor=>!anchor.origin||anchor.origin==='WORKING_DOCUMENT')&&<button className="link" type="button" onClick={()=>onLocateClaim(claim)}>定位原文 <Icon name="right" size={13}/></button>}</div>{claim.anchors.filter(anchor=>anchor.quote!==claim.statement).map((anchor,index)=><blockquote key={index}>{anchor.quote}</blockquote>)}</div>}
    <h3>核验依据</h3><SourceStatus claim={claim}/>
    {!!direct.length&&<><h3>本项引用（{direct.length}）</h3>{list(direct)}</>}
    {!!segment.length&&<><h3>同段证据与反证（{segment.length}）</h3>
      <small>以下材料关联到本段，需核对是否支持当前主张。</small>{list(segment)}</>}
    {!!candidates.length&&<details className="review-candidates" open={!direct.length&&!segment.length}>
      <summary>关联材料（{candidates.length}）<span>待核实</span></summary>
      <small>仅为检索候选，尚未作为本项的核验依据。</small>{list(candidates)}
    </details>}
    {!evidenceCount&&<p className="muted">本段暂无关联证据。</p>}
    {!!evidenceCount&&<button className="link" onClick={()=>onCitation({kind:'evidence'})}>对照本段证据 <Icon name="right" size={13}/></button>}
    {!!related.length&&<div className="claim-related"><h3>关联主张</h3>{related.map(row=><button type="button" className="link" key={row.check_id} onClick={()=>onRelated(row)}>{row.statement} <Icon name="right" size={13}/></button>)}</div>}
    <div className="claim-decision-area">{receipt.claimDecisions?.[claim.check_id]?.reason&&<p className="muted">最近律师决定 · {receipt.claimDecisions[claim.check_id].reason}</p>}
    {deciding&&<div className="claim-reason-control"><span className="claim-reason-label">{deferring?'登记待复核理由':confirmed?'撤销确认理由':'律师复核理由'}（必填）</span><div className="claim-reason-actions">
      <select aria-label="选择常用理由" value={preset} disabled={!editable||busy} onChange={event=>{if(event.target.value){onDraft?.(draftKey,event.target.value);setShowReason(false);}}}><option value="">{reason&&!preset?'已填写自定义意见':'选择常用理由'}</option>{(primary==='confirm'?commonReviewReasons:commonReviewReasons.slice(1)).map(value=><option key={value}>{value}</option>)}</select>
      <Button icon="edit" disabled={!editable||busy} aria-expanded={showReason} onClick={()=>setShowReason(value=>!value)}>{showReason?'收起意见':'填写意见'}</Button>
    </div>{showReason&&<textarea aria-label="律师复核理由" rows={2} value={reason} disabled={!editable||busy} maxLength={2000} placeholder="记录核对依据及处理理由…" onChange={event=>onDraft?.(draftKey,event.target.value)}/>}</div>}
    {!editable&&<p className="muted">在桌面工作台保存独立主张复核决定。</p>}
    <div className="claim-primary-actions">
      <div className="review-action-row">
        <Button primary data-review-primary disabled={busy||!handlers[primary]||deciding&&(!editable||!reason.trim())}
          onClick={handlers[primary]}>{deferring?'登记待复核':recommendation.label}</Button>
        {deferring?<Button disabled={busy} onClick={()=>{setDeferring(false);onDraft?.(draftKey,undefined);}}>取消</Button>:
          <details className="review-action-menu"><summary>其他操作 <Icon name="down" size={13}/></summary>
            <div>{actions.map(([id,label,action])=><Button key={id} disabled={busy} onClick={event=>{
              event.currentTarget.closest('details').open=false;action();
            }}>{label}</Button>)}</div>
          </details>}
      </div>
      {!deferring&&recommendation.hint&&<small className="muted">{recommendation.hint}</small>}
    </div></div>
  </section>;
}

function ClaimReviewSection({record,item,busy,onDecision,onCitation,onLocateClaim,error,activeClaimId,onSource,onEdit,onSupply,onRelated,drafts,onDraft,onClaimRecheck,onPrepareClaims,onContinue}){
  const receipt=record.harnessReceipts?.[item.docId];
  const claims=receipt?.claimReview?.checks?.filter(row=>row.fragment_id===item.fragmentId)||[];
  if(!claims.length)return null;
  const active=claims.find(claim=>claim.check_id===activeClaimId)||claims.find(claim=>!claimDecisionCurrent(receipt,claim))||claims[0];

  return <section className="claim-review-section prototype-claim-section" aria-label="独立主张复核">
    <ClaimReviewRow key={active.check_id} claim={active} receipt={receipt} busy={busy} onDecision={onDecision} onCitation={onCitation} onLocateClaim={onLocateClaim} item={item} record={record} onSource={onSource} onEdit={onEdit} onSupply={onSupply} onRelated={onRelated} drafts={drafts} onDraft={onDraft} onClaimRecheck={onClaimRecheck} onPrepareClaims={onPrepareClaims} onContinue={onContinue}/>{error&&<p className="error" role="alert">{error}</p>}</section>;
}

export function ReviewPanel(props){
  const {record,item,citation,supply,editing,busy,error,onSource,onCitation,onSupply,onSupplyCancel,onSupplement,onNext,onReport,onEdit,roundEnd,onRecommended,onStartReview,preparationReady,revisionPending}=props;
  if(supply&&nativeAvailable()&&!record.demo&&props.onTaskCommit){
    const task=(record.supplementTasks||[]).find(row=>supply==='task:'+row.id||row.documentId===item?.docId&&row.fragmentId===item?.fragmentId&&row.claimId===(props.activeClaimId||null));
    const target=task?taskLocation(record,task)?.item||item||{id:task.fragmentId,docId:task.documentId,fragmentId:task.fragmentId,text:task.text,title:task.title,reason:task.requirement}:item;
    if(target)return <SupplementTaskPanel key={task?.id||target.id} record={record} item={target} claim={record.harnessReceipts?.[target.docId]?.claimReview?.checks?.find(row=>row.check_id===props.activeClaimId)} task={task} busy={busy} onCancel={onSupplyCancel} onCommit={data=>props.onTaskCommit(target,data)} onContinue={props.onTaskContinue}/>;
  }
  if(revisionPending&&!editing)return <section className="inspector-empty"><Icon name="shield" size={30}/><h2>工作稿已修订，等待重核</h2><p>重核将更新当前版本的引用和核验结论。</p>{item&&<blockquote className="whole-quote">{item.text}</blockquote>}<MainAction disabled={busy} onClick={onStartReview}>{preparationReady?'定向重核':'查看核验准备'}</MainAction>{item&&!closed(item)&&<button className="link" disabled={busy} onClick={onEdit}>继续修改正文</button>}</section>;
  if(!item)return <section className="inspector-empty"><Icon name="shield" size={30}/><h2>当前版本暂无有效回执</h2><p>材料或工作稿变化后需重新准备和核验。</p>{record.documents.length>0&&onStartReview&&<MainAction disabled={busy} onClick={onStartReview}>{preparationReady?'开始智能核验':'继续办理'}</MainAction>}</section>;
  if(supply)return <SupplementPanel canUseCloud={props.canUseCloud} key={`${item.id}:${supply}`} record={record} item={item} editingPending={supply==='pending'} onCancel={onSupplyCancel} onCommit={onSupplement}/>;
  if(citation?.kind==='note')return <NoteStep key={item.id} item={item} onNote={props.onNote} onClose={()=>onCitation(null)}/>;
  if(citation){
    const receipt=record.harnessReceipts?.[item.docId];
    const claim=receipt?.claimReview?.checks?.find(row=>row.check_id===props.activeClaimId&&row.fragment_id===item.fragmentId);
    const legal=isLegalKind(citation.kind);
    const hasRefs=referenceScope(item.refs,citation.kind).length>0;
    return <div className="workflow-body">
      {legal&&<><div className="workflow-title"><h2>法源</h2><button className="link" onClick={()=>onCitation(null)}>返回当前核验</button></div>
        <SourceStatus claim={claim} legal/>
        <SaleResults legalOnly document={record.documents.find(doc=>doc.id===item.docId)} items={record.items.filter(row=>row.docId===item.docId)} receipt={receipt} item={item} claim={claim} materials={record.materials} onSource={onSource}/>
        {hasRefs?<h3>正文直接引用</h3>:<p className="muted">本段未直接引用法条或案例。</p>}</>}
      {hasRefs?<ReferenceMatrix key={JSON.stringify(citation)} hideTitle={legal} record={record} item={item} citation={citation} onSource={onSource} onClose={legal?undefined:()=>onCitation(null)} onMark={props.onMark} onLevel={props.onLevel} onNoteOpen={()=>onCitation({kind:'note'})} onLinkSource={props.onLinkSource} onEdit={()=>{onCitation(null);onEdit();}}/>:!legal&&<><h2>核验依据</h2><KeyGap>{reviewDisplayMessage(claim?.reason||item.reason)||'本段暂无可定位的证据。'}</KeyGap><SourceStatus claim={claim}/><button className="link" onClick={()=>onCitation(null)}>返回当前核验</button></>}
    </div>;
  }
  if(editing)return <div className="workflow-body"><h2>核对正文修改</h2><p className="lead">请在中栏原位修改正文并采纳，之后仍需确认引用和整句。</p>{error&&<p role="alert" className="error">{error}</p>}</div>;
  if(roundEnd){
    const rows=caseDocuments(record,nativeAvailable()).filter(row=>row.state!=='reference');
    const complete=rows.filter(row=>row.state==='complete').length;
    const pending=rows.find(row=>row.document.id!==item.docId&&row.state!=='complete');
    const current=rows.find(row=>row.document.id===item.docId);
    const finished=complete===rows.length&&rows.length>0;
    return <div className="workflow-body review-round-end">
      <Icon name={finished?'pass':'clipboard'} size={30}/>
      <h2>{finished?'本案文书已复核':'当前复核范围已完成'}</h2>
      <p className="lead">{finished?'请在报告中核对导出条件。':current?.state==='review'?'本份文书还有其他事项需要核对。':
        pending?'下一份文书 · '+workingDocumentLabel(pending.document):'请在报告中查看待办事项。'}</p>
      {rows.length>1&&<p className="muted">已复核 {complete} / {rows.length} 份文书</p>}
      <MainAction onClick={onRecommended}>{props.roundAction||'继续案件办理'}</MainAction>
    </div>;
  }
  const materialChange=item.materialChanges?.[0]||item.materialChange;
  const evidence=referenceScope(item.refs,'evidence');
  const reference=evidence.length>0?<ReferenceMatrix key={item.id} record={record} item={item} embedded onSource={onSource} onMark={props.onMark} onLevel={props.onLevel} onNoteOpen={()=>onCitation({kind:'note'})} onLinkSource={props.onLinkSource} onEdit={onEdit}/>:null;
  const otherActions=<details className="secondary review-other"><summary>其他操作</summary><div className="inline-actions">{evidence.length>1&&<button className="link" onClick={()=>onCitation({kind:'evidence'})}>查看全部证据</button>}{(!item.refs.length)&&<button className="link" onClick={()=>onCitation({kind:'note'})}><Icon name="edit" size={13}/>{item.note?.trim()?'核验备注':'添加备注'}</button>}{!closed(item)&&<><button className="link" onClick={onEdit}>修改正文</button></>}</div></details>;
  let content;
  if(materialChange)content=<><h2>确认修改后的材料依据</h2><p className="lead">解析文本已修正，关联正文待复核，原件仍作为依据。</p><div className="evidence-box"><div className="between"><b>{materialChange.title} · 第 {materialChange.page} 页</b><button className="link" onClick={()=>onSource({material:materialChange.material,page:materialChange.page,quote:materialChange.before})}>查看原件</button></div><p><del>{materialChange.before||'原解析文本'}</del></p><p><ins>{materialChange.text}</ins></p></div><div className="impact-list">{record.items.filter(row=>(row.materialChanges||[row.materialChange].filter(Boolean)).some(change=>change.material===materialChange.material&&change.page===materialChange.page)).map(row=><div key={row.id}><span>{row.title}</span><strong className="warn">待复核</strong></div>)}</div><MainAction onClick={props.onMaterialConfirm} hint="一次确认该材料页，沿用其他独立结论。">确认按原件复核关联事项</MainAction></>;
  else if(closed(item))content=<><div className={'diagnosis-card '+(item.status==='pass'?'diagnosis-resolved':'diagnosis-warning')}><h2><Icon name={item.status==='pass'?'pass':'issue'} size={18}/>{item.status==='pass'?'已通过':'已确认保留'}</h2><p>{item.reason||'已确认当前表述及核验结论。'}</p></div>{reference||<blockquote className="whole-quote">{item.text}</blockquote>}<div className="resolved-actions">{!item.refs.length&&<button className="link" onClick={()=>onCitation({kind:'note'})}>{item.note?.trim()?'核验备注':'添加备注'}</button>}<button className="link" onClick={props.onReopen}>重新核验</button></div><MainAction onClick={onNext||onReport}>{onNext?'下一条待核':'查看核验报告'}</MainAction></>;
  else if(item.supplement?.pending)content=<><h2>材料已登记，等待解析</h2><p className="lead">原文件已保存，核验所需内容尚待提取。</p><div className="evidence-box between"><b>{item.supplement.title}</b><button className="link" onClick={()=>onSource({material:item.supplement.material,page:item.supplement.page})}>查看原文件</button></div><MainAction onClick={()=>onSupply('pending')} hint="直接补录已核实的原文，无需再次选择文件。">补录原文，继续复核</MainAction></>;
  else content=<RoutineStep {...props} reference={reference} otherActions={otherActions}/>;
  const hasClaims=(record.harnessReceipts?.[item.docId]?.claimReview?.checks||[]).some(claim=>claim.fragment_id===item.fragmentId);
  const fragmentContent=<><SaleResults evidenceOnly document={record.documents.find(doc=>doc.id===item.docId)} items={record.items.filter(row=>row.docId===item.docId)} receipt={record.harnessReceipts?.[item.docId]} item={item} materials={record.materials} onSource={onSource}/>{content}{(materialChange||item.supplement?.pending)&&!closed(item)&&otherActions}{reference&&!closed(item)&&(materialChange||item.supplement?.pending)&&reference}</>;
  return <div className="workflow-body standard-review">{!props.fragmentOnly&&<ClaimReviewSection record={record} item={item} busy={busy} onDecision={props.onClaimDecision} onCitation={onCitation} onLocateClaim={props.onLocateClaim} error={error} activeClaimId={props.activeClaimId} onSource={onSource} onEdit={onEdit} onSupply={onSupply} onRelated={props.onRelatedClaim} drafts={props.claimDrafts} onDraft={props.onClaimDraft} onClaimRecheck={props.onClaimRecheck} onPrepareClaims={props.onPrepareClaims} onContinue={props.onContinue}/>} {(!hasClaims||props.fragmentOnly)&&fragmentContent}
  </div>;
}

