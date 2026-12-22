import {businessLabel,reviewDisplayMessage} from '../lib/harness.js';
import { useRef, useState } from 'react';
import { Button, FileBadge, Icon } from '../components/ui.jsx';
import { capabilityRows, canPass, closed, dateLabel, dateChangePlan, dateShift, extractReceiptDate, needsSupply, priorityItem, referenceMark, referenceRisk, verdicts, proposeDates } from '../lib/review.js';
import { SupplementTaskPanel } from './SupplementTaskPanel.jsx';
import { taskLocation } from '../lib/supplement-tasks.js';
import { SupplementPanel } from './SupplementPanel.jsx';
import { ReferenceMatrix } from './ReferenceMatrix.jsx';
import { claimDecisionCurrent, claimReviewFragmentReady } from '../lib/harness.js';
import { nativeAvailable } from '../lib/native.js';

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

function Scope({record,item}){
  const rows=capabilityRows(record,item);
  let summary;
  if(item.materialChange||item.materialChanges?.length)summary='材料修正 · 关联结论待复核';
  else if(closed(item))summary=item.status==='pass'?'已核内容获得支持 · 对应事实有卷内材料支持':'已记录本轮保留的核验限制';
  else if(item.id==='due'&&item.step==='receipt')summary='新增依据待确认 · 影响两项日期和两句正文';
  else if(item.id==='due'&&item.step==='impact')summary='新增事实已确认 · 2 项日期等待集中复核';
  else if(item.id==='due'&&item.dateChecks)summary='两项日期已确认 · '+(item.step==='references'?'剩余引用待核':'卷内引用已核对');
  else if(item.id==='loss'&&item.linkedDate)summary='关联起算日已同步 · 金额及法源仍待核';
  else summary=item.harnessResult?.conclusion?.status||item.reason||'核对当前表述及其对应依据';
  const actual=item.harnessResult,caseReview=record.harnessReceipts?.[item.docId]?.caseReview;
  const statements=(caseReview?.statements||[]).filter(row=>row.fragment_id===item.fragmentId);
  const checkIds=new Set(statements.map(row=>row.check_id).filter(Boolean));
  return <details className="scope-details"><summary><span><small>核验范围与初核依据 {record.demo?'· 示例':''}</small><b>{summary}</b></span><span className="link">查看范围 <Icon name="down" size={13}/></span></summary><div className="scope-list">{rows.map(row=><div key={row[0]}><b>{row[0]}</b><span>{row[1]}</span><small>{row[2]}</small></div>)}</div>
    <details className="secondary initial-review"><summary>查看原始初核依据与要件明细</summary>{record.demo?<><p>系统初核为虚构示例，查看卷内事实、关联要点和未执行专项。</p><ul>{item.refs.map(ref=><li key={ref.id}>{ref.position} · {ref.reason}</li>)}</ul></>:<><p>系统初核 · {businessLabel(actual?.conclusion?.status,'未返回')}</p>{actual?.evidence?.claims?.map(claim=><section key={claim.claim_id}><b>{claim.statement||'文书主张'} · {businessLabel(claim.verdict)}</b><p>{reviewDisplayMessage(claim.reason)}</p></section>)}{actual?.review?.checks?.map(check=><section key={check.check_id}><b>{check.statement||'核验事项'} · {check.all_necessary_supported?'证据支持':'需复核'}</b>{check.sources?.map((source,index)=><p key={index}>{businessLabel(source.verdict)} · {reviewDisplayMessage(source.reason)||'关联来源'}</p>)}</section>)}{actual?.review?.issues?.map(issue=><section key={issue.issue_id}><b>争点 · {issue.title||'待核争点'}</b><p>要件涵摄 {businessLabel(issue.reasoning?.status,'未执行')} · 法条适用 {(issue.applicability||[]).length} 项 · 类案比较 {businessLabel(issue.case_comparison?.status,'未执行')}</p></section>)}{(caseReview?.facts||[]).filter(fact=>checkIds.has(fact.check_id)).map(fact=><section key={fact.fact_id}><b>关联事实</b><p>{fact.value||reviewDisplayMessage(fact.reason)} · {businessLabel(fact.status)}</p></section>)}{(caseReview?.conflicts||[]).filter(conflict=>conflict.check_ids?.some(id=>checkIds.has(id))).map((conflict,index)=><section key={index}><b>跨材料冲突 · {businessLabel(conflict.field,'事实内容')}</b><p>{reviewDisplayMessage(conflict.reason)||businessLabel(conflict.status,'需复核')}</p></section>)}{(caseReview?.calculations||[]).map((calculation,index)=><section key={index}><b>全案专项复算 · {calculation.title||businessLabel(calculation.kind,'复算事项')}</b><p>{reviewDisplayMessage(calculation.reason)||businessLabel(calculation.status)}</p></section>)}</>}</details>
  </details>;
}

function GuideProgress({step}){
  const index=step==='receipt'?0:step==='impact'?1:2;
  return <ol className="guide-steps">{['确认收票事实','复核关联日期','确认引用与整句'].map((label,n)=><li key={label} className={n===index?'active':n<index?'complete':''}><span>{n<index?<Icon name="check" size={12}/>:n+1}</span>{label}</li>)}</ol>;
}

function DateChanges({before,after}){
  const pattern=/\d{4} 年 \d{1,2} 月 \d{1,2} 日/g;
  const source=[...before.matchAll(pattern)], next=[...after.matchAll(pattern)];
  if(source.length!==next.length)return <p><del>{before}</del><br/><ins>{after}</ins></p>;
  let position=0;
  const parts=source.flatMap((match,index)=>{
    const leading=before.slice(position,match.index);
    position=match.index+match[0].length;
    const updated=next[index][0];
    return [<span key={'leading-'+index}>{leading}</span>,match[0]===updated?<span key={'date-'+index}>{updated}</span>:<span key={'date-'+index}><del>{match[0]}</del>{' '}<ins>{updated}</ins></span>];
  });
  return <p>{parts}{before.slice(position)}</p>;
}

function ReceiptStep({item,onSource,onReceipt,onPause,onSupply}){
  const [date,setDate]=useState(item.receiptDate||extractReceiptDate(item.supplement?.detail||'')),[hold,setHold]=useState(false),[reason,setReason]=useState('');
  if(!item.supplement)return <><h2>缺少实际收票凭证</h2><KeyGap>需要发票签收回执、电子送达记录或接收人确认。</KeyGap><MainAction onClick={onSupply} hint="登记后复核两项日期，交付与验收结论可沿用。">登记补充材料</MainAction></>;
  return <>
    <GuideProgress step="receipt"/><h2>确认实际收票日</h2><p className="lead">确认一次，后续日期和关联正文将一起复核。</p>
    <div className="evidence-box focus-evidence"><div className="between"><b>新增依据 · {item.supplement.title}</b><button className="link" onClick={()=>onSource({material:item.supplement.material,page:item.supplement.page,quote:item.supplement.detail})}>定位原件 <Icon name="right" size={13}/></button></div><p>{item.supplement.detail}</p><label className="inline-field focus-confirm">实际收票日 <input aria-label="实际收票日" type="date" value={date} onChange={event=>setDate(event.target.value)}/><small>{date?'请对照原件确认接收方及收票日期':'未提取到唯一日期，请填写已核实日期'}</small></label></div>
    <h3 className="section-label">一次确认的影响 <small>2 项日期 · 2 处正文</small></h3>
    <div className="impact-list"><div><span>付款到期日 <small>第 3 句</small></span><strong>待收票确认</strong></div><div><span>损失起算日 <small>第 3、5 句</small></span><strong>随到期日复核</strong></div><div><span>交付与验收 <small>第 2、3 句</small></span><strong className="ok">沿用原结论</strong></div><div><span>损失计算依据 <small>第 5 句</small></span><strong className="warn">仍缺支付情况及计算标准</strong></div></div>
    <details className="secondary" open={hold} onToggle={event=>setHold(event.currentTarget.open)}><summary>回执不足以确认</summary><label className="field">待补原因<textarea rows="2" value={reason} onChange={event=>setReason(event.target.value)} placeholder="例如接收方身份待核"/></label></details>
    <MainAction disabled={hold?!reason.trim():!date} onClick={()=>hold?onPause(reason,'receipt'):onReceipt(date)} hint={hold?'保存补证待办，之后从补证清单返回。':'带入两项日期候选和关联正文，供你集中确认。'}>{hold?'保存补证待办，继续下一句':'确认收票事实，查看关联变化'}</MainAction>
  </>;
}

function ImpactStep({record,item,onSource,onAdopt,onPause,busy,error}){
  const proposal=proposeDates(item.receiptDate);
  const [due,setDue]=useState(item.dateChecks?.due||proposal.due),[loss,setLoss]=useState(item.dateChecks?.loss||proposal.loss),[hold,setHold]=useState(false),[reason,setReason]=useState('');
  let plan=[];try{plan=dateChangePlan(record.items,due,loss);}catch{}
  const oldDates=item.text.match(/\d{4} 年 \d{1,2} 月 \d{1,2} 日/g)||[];
  return <><GuideProgress step="impact"/><h2>核对两项日期变化</h2><p className="lead">收票事实已确认，采纳后同步两句正文。</p>
    <div className="evidence-box"><div className="between"><b>已确认收票 · {dateLabel(item.receiptDate)}</b><button className="link" onClick={()=>onSource(item.refs.find(ref=>ref.id==='payment'))}>查看合同第三条 <Icon name="right" size={13}/></button></div><p>验收 2025 年 3 月 18 日，合同约定两项条件满足后 30 日内付款。</p><small>候选按连续自然日计算；顺延、约定例外及起算规则需由律师确认。</small></div>
    <div className="date-comparison"><div className="comparison-head"><span>核验要点</span><span>正文日期</span><span>拟修改日期</span></div><div><b>付款到期日</b><del>{oldDates[1]}</del><input aria-label="确认付款到期日" type="date" value={due} onChange={event=>{setDue(event.target.value);setLoss(dateShift(event.target.value,1));}}/></div><div><b>损失起算日</b><del>{oldDates[2]}</del><input aria-label="确认损失起算日" type="date" value={loss} onChange={event=>setLoss(event.target.value)}/></div></div>
    <h3 className="section-label">关联正文修改 <small>第 3、5 句</small></h3><div className="change-preview">{plan.map(change=><div key={change.id}><b>{record.items.find(row=>row.id===change.id).title}</b><DateChanges before={change.before} after={change.after}/></div>)}</div><p className="muted">同步已确认的日期，金额及计算标准仍待核。</p>
    <details className="secondary"><summary>日期推算依据、规则和例外</summary><p className="muted">条件成就候选日 {dateLabel(proposal.condition)}，加 30 个自然日，次日起算。合同例外及顺延需要人工核实；此候选为卷内交互示例。</p></details>
    <details className="secondary" open={hold} onToggle={event=>setHold(event.currentTarget.open)}><summary>日期仍待核实</summary><label className="field">待核原因<textarea value={reason} onChange={event=>setReason(event.target.value)} rows="2" maxLength={500}/></label></details>{!plan.length&&!hold&&<p className="warn">请填写有效日期，起算日应晚于到期日；若正文锚点已变更，请使用正文修改。</p>}{error&&<p className="error">{error}</p>}
    <MainAction disabled={busy||(hold?!reason.trim():!plan.length)} onClick={()=>hold?onPause(reason,'impact'):onAdopt(plan,due,loss)} hint={hold?'已确认收票事实会保留。':'原位更新工作稿及关联正文，再核对引用用途。'}>{busy?'正在更新工作稿…':hold?'保存待核，继续下一句':'确认两项日期并同步正文'}</MainAction>
  </>;
}

function ReferenceStep({item,reference,onConfirm,onPause}){
  const refs=item.refs.filter(ref=>!item.confirmedRefs?.includes(ref.id));
  const negative=refs.some(ref=>referenceMark(item,ref)&&referenceMark(item,ref)!==verdicts[ref.kind]?.[0]);
  const [hold,setHold]=useState(false),[reason,setReason]=useState('');
  return <><GuideProgress step="references"/><h2>核对剩余依据的用途</h2><p className="lead">{item.dateChecks?'日期已复核，':''}当前还有 {refs.length} 份依据需确认用途，已核对的引用可沿用。</p>
    <KeyGap title={negative?'须先处理引用疑点':'当前核验范围'}>{negative?'存在已标记有疑点的引用。请先核对该判断，或保存待核原因。':'卷内法条与案例均为虚构示例。外部权威法源和独立类案检索仍未执行。'}</KeyGap>{reference}
    <details className="secondary" open={hold} onToggle={event=>setHold(event.currentTarget.open)}><summary>仍有引用需要核实</summary><label className="field">待核原因<textarea rows="2" value={reason} onChange={event=>setReason(event.target.value)}/></label></details>
    <MainAction disabled={hold?!reason.trim():negative} onClick={()=>hold?onPause(reason,'references'):onConfirm()} hint={hold?'之后从待复核返回，已确认日期可沿用。':'集中核对卷内用途，之后单独确认整句。'}>{hold?'保存引用待核，继续下一句':refs.length?`确认 ${refs.length} 份引用用途`:'继续确认整句'}</MainAction></>;
}

function LossStep({item,reference,onSource,onSupply,onPause,onRetain,onEdit,onCalculation}){
  const [paid,setPaid]=useState(item.calculation?.paid??''),[basis,setBasis]=useState(item.calculation?.source||'');
  const calculation=item.calculation;
  return <><h2>{calculation?'核对金额复算条件':'补齐损失计算依据'}</h2><p className="lead">{item.linkedDate?'起算日已由关联事实确认，无需重复填写。':'付款条件及计算依据仍需核实。'}</p>
    <KeyGap><div className="gap-row"><span>付款记录及本金余额</span><b>{calculation?calculation.balance+' 元（候选）':'缺付款流水或完整结算记录'}</b></div><div className="gap-row"><span>计算期间、标准</span><b>缺计算表及依据</b></div></KeyGap>
    <h3 className="section-label">关联核验依据</h3><div className="impact-list"><div><span>损失起算日</span><strong className={item.linkedDate?'ok':'warn'}>{item.linkedDate?dateLabel(item.linkedDate):'等待关联复核'}</strong></div><div><span>合同约定价款</span><strong>186,000 元 <button className="link" onClick={()=>onSource({material:'contract',page:1,quote:'186,000 元'})}>出处</button></strong></div></div>
    {item.supplement&&<div className="evidence-box"><b>已登记依据 · {item.supplement.title}</b><p>{item.supplement.detail}</p></div>}
    <details className="secondary"><summary>已有完整付款记录，核对本金余额</summary><div className="form-stack"><label className="field">已付款合计（元）<input type="number" min="0" max="186000" step="0.01" value={paid} onChange={event=>setPaid(event.target.value)}/></label><label className="field">来源及覆盖期间<input value={basis} onChange={event=>setBasis(event.target.value)}/></label><button className="link" disabled={paid===''||Number(paid)<0||Number(paid)>186000||!basis.trim()} onClick={()=>onCalculation({paid,balance:(186000-Number(paid)).toFixed(2),source:basis})}>登记依据并复算</button></div></details>
    <button className="link" onClick={onSupply}>已有材料，登记或选择</button>{reference}<details className="secondary"><summary>其他处理方式</summary><div className="inline-actions"><button className="link" onClick={onEdit}>修改正文</button><button className="link" onClick={()=>onRetain('尚缺付款记录、损失计算期间及标准，无法确认损失金额。'+(item.linkedDate?'已同步起算日 '+dateLabel(item.linkedDate):''))}>本轮确认保留计算缺口</button></div></details>
    <MainAction onClick={item.status==='waiting'?onSupply:()=>onPause('缺付款记录及损失计算期间、标准。','review')} hint={item.status==='waiting'?'登记材料后重新复核。':'保存当前依据和计算缺口，以后从补证清单返回。'}>{item.status==='waiting'?'登记补充材料':'保存补证待办，继续下一句'}</MainAction>
  </>;
}

function AnalysisStep({record,reference,onSource,onRetain,onPause,onEdit}){
  const compare=record.materials.find(row=>row.id==='receiptCase');
  return <><h2>核对类案参考范围</h2><p className="lead">确认引用案例与本案付款条件是否相符。</p><KeyGap>引用案例的付款条件与本案不同，权威出处及独立正反类案查询尚未执行。</KeyGap><h3 className="section-label">同一争点 · 两份卷内示例</h3><div className="impact-list"><div><span>泊川机电案 <small>同样有收票条件</small></span>{compare&&<button className="link" onClick={()=>onSource({material:compare.id,page:1,quote:compare.pages[0][3]})}>核对原文</button>}</div><div><span>东汀机电案 <small>仅以验收为付款条件</small></span><strong className="warn">关键区别</strong></div></div>{reference}<details className="secondary"><summary>其他处理方式</summary><div className="inline-actions"><button className="link" onClick={onEdit}>修改正文</button><button className="link" onClick={()=>onPause('权威案例出处仍待核实。','review')}>暂存待核</button></div></details><MainAction onClick={()=>onRetain('仅核对卷内示例案例用途，权威出处、引文核验及正反类案检索未完成。')} hint="记录保留范围并更新核验进度。">确认保留法源限制，继续</MainAction></>;
}

function RoutineStep({record,item,onSupply,onPause,onPass,onReopen,onCitation,onRetain,reference,otherActions}){
  const [retain,setRetain]=useState(false),[reason,setReason]=useState(item.reason||'');
  const missing=needsSupply(item),firstRisk=item.refs.find(ref=>referenceRisk(item,ref)),claimsReady=claimReviewFragmentReady(record,item),allowed=canPass(item)&&claimsReady&&(!firstRisk||item.refs.every(ref=>item.confirmedRefs?.includes(ref.id)));
  const focusReason=(missing?item.reason:firstRisk?.reason)||item.reason||item.refs[0]?.reason||'查看对应证据，确认本句是否获得支持。';
  const gaps=(item.harnessResult?.evidence?.claims||[]).flatMap(claim=>claim.missing||[]).map(value=>typeof value==='string'?value:JSON.stringify(value)).filter(value=>value!==focusReason);
  if(item.status==='waiting'&&!missing)return <><h2>本句仍待复核</h2><KeyGap>{item.reason||'需要继续确认当前引用及核验事实。'}</KeyGap>{reference}{otherActions}<MainAction onClick={onReopen}>继续核验本句</MainAction></>;
  const specialized=item.harnessResult?.review?.first_instance||item.harnessResult?.review?.appeal_comparison||item.harnessResult?.review?.arbitration;
  return <><h2>{missing?'核对缺失依据':'核对重点'}</h2>{missing||firstRisk||gaps.length?<KeyGap><p>{focusReason}</p>{gaps.length>0&&<ul>{gaps.map((value,index)=><li key={index}>{value}</li>)}</ul>}</KeyGap>:<p className="lead">{focusReason}</p>}
    {specialized&&<details className="secondary"><summary>专项文书一致性 · {specialized.status==='COMPLETE'?'已完成':'待复核'}</summary>{(specialized.checks||[]).map(check=><div className="evidence-box" key={check.check_id}><b>{check.filing_type||'文书对照'} · {check.verdict==='SUPPORTED'?'一致':check.verdict==='CONTRADICTED'?'存在矛盾':'待核'}</b><p>{check.anchor?.quote}</p>{(check.references||[]).map((ref,index)=><p key={index}>{ref.locator?.location?.position||'关联原文'} · {ref.quote}</p>)}</div>)}</details>}
    {item.supplement&&<div className="evidence-box"><b>新增依据 · {item.supplement.title}</b><p>{item.supplement.detail}</p></div>}
    {item.refs.length?reference:<blockquote className="whole-quote">{item.text}</blockquote>}
    <details className="secondary" open={retain} onToggle={event=>setRetain(event.currentTarget.open)}><summary>说明保留理由</summary><label className="field">保留理由<textarea rows={3} maxLength={1000} value={reason} onChange={event=>setReason(event.target.value)}/></label></details>{otherActions}
    {retain?<MainAction disabled={!reason.trim()} onClick={()=>onRetain(reason)}>保留并下一条</MainAction>:missing?item.status==='waiting'?<MainAction onClick={onSupply}>登记补充材料</MainAction>:<><button className="link" onClick={onSupply}>已有材料，登记或选择</button><MainAction onClick={()=>onPause(item.reason||'需补充对应依据。')}>保存补证待办，继续下一句</MainAction></>:allowed?<MainAction onClick={()=>onPass('律师已核对当前陈述及关联引用。')} hint="保存结论，自动进入下一条待核。">确认引用并通过本句</MainAction>:!claimsReady?<MainAction onClick={()=>document.querySelector('.claim-review-section')?.scrollIntoView({block:'start',behavior:'smooth'})} hint="待核依据和独立主张的律师决定均需完成。">查看待复核主张</MainAction>:<MainAction onClick={()=>onCitation({kind:'all'})} hint="先核对异常引用，再确认整句或说明保留理由。">逐项核对引用</MainAction>}
  </>;
}

const claimStates={SUPPORTED:'证据支持',CONTRADICTED:'存在冲突',MISSING_EVIDENCE:'缺少证据',NEEDS_REVIEW:'待复核',INCOMPLETE:'执行未完成'};

const commonReviewReasons=['已核对原文及必要依据，确认本项。','必要依据尚需补充。','需重新核对原文或来源。'];

function ClaimReviewRow({claim,receipt,busy,onDecision,onCitation,onLocateClaim,item,record,onSource,onEdit,onSupply,onRelated,drafts,onDraft,onClaimRecheck,onClaimStructure}){
  const draftKey=`${receipt.historyRunId}:${claim.check_id}`;
  const reason=drafts?.[draftKey]??'';
  const preset=commonReviewReasons.includes(reason)?reason:'';
  const [showReason,setShowReason]=useState(Boolean(reason&&!preset));
  const confirmed=claimDecisionCurrent(receipt,claim);
  const editable=nativeAvailable()&&Boolean(receipt.historyRunId&&onDecision);
  const refIds=new Set((claim.source_results||[]).flatMap(source=>source.reference_ids||[]));
  const matched=item.refs.filter(ref=>refIds.has(ref.source?.evidence_id)||refIds.has(ref.id));
  const related=(receipt.claimReview?.checks||[]).filter(row=>row.check_id!==claim.check_id&&row.group_ids?.some(id=>claim.group_ids?.includes(id)));
  const kind=claim.original_only?'原文核验事项':businessLabel(claim.element_type,'文书内容');
  async function submit(decision){if(await onDecision(claim,decision,reason))onDraft?.(draftKey,undefined);}
  const missing=claim.status==='MISSING_EVIDENCE'||claim.source_results?.some(source=>source.required&&source.source_kind==='CASE_EVIDENCE'&&source.status!=='SUPPORTED'&&source.status!=='CONTRADICTED');
  const primary=confirmed?'reopen':claim.status==='SUPPORTED'?'confirm':claim.status==='CONTRADICTED'?'edit':missing?'supplement':onClaimRecheck?'recheck':'edit';
  const actions=[['edit','修订本句',onEdit],['supplement','登记补证',()=>onSupply()],['recheck','定向重核',onClaimRecheck&&(()=>onClaimRecheck(claim))],['structure','编辑主张',onClaimStructure],['defer','登记待复核',()=>submit('NEEDS_REVIEW')]].filter(([id,,action])=>action&&id!==primary&&!(confirmed&&id==='defer'));
  return <section className="claim-review-detail prototype-claim-detail">
    <h2 className="claim-statement">{claim.statement}</h2>
    <div className="claim-attributes">{[kind,businessLabel(claim.speaker,'归属待核'),claim.polarity==='NEGATE'?'否定陈述':claim.polarity==='AFFIRM'?'肯定陈述':'',claim.modality==='CONDITIONAL'?'附条件陈述':claim.modality==='REPORTED'?'转述':claim.modality==='ASSERTED'?'直接陈述':''].filter(Boolean).map((value,index)=><span key={index}>{value}</span>)}</div>
    <div className="claim-result-states"><div><small>执行状态</small><b>{claim.dispatch_state==='APPROVED_EXECUTED'?'已批准 · 已执行':claim.dispatch_state==='ORDINARY_EXECUTED'?'普通核验 · 已执行':claim.dispatch_state==='NOT_EXECUTED'?'未执行':claim.approval_state==='APPROVED'?'已批准检查':'普通核验'}</b></div><div><small>系统结论</small><b className={claim.status==='CONTRADICTED'?'error':claim.status==='SUPPORTED'?'ok':'warn'}>{claimStates[claim.status]||'待核'}</b></div></div>
    {claim.reason&&<div className={'claim-risk '+(claim.status==='CONTRADICTED'?'conflict':'')}><b>{claimStates[claim.status]||'待核事项'}</b><p>{reviewDisplayMessage(claim.reason)}</p></div>}
    {!!claim.anchors?.length&&<div className="claim-origin compact"><div className="between"><small>原文锚点 {claim.anchors.length} 处</small>{claim.anchors.some(anchor=>!anchor.origin||anchor.origin==='WORKING_DOCUMENT')&&<button className="link" type="button" onClick={()=>onLocateClaim(claim)}>定位原文 <Icon name="right" size={13}/></button>}</div>{claim.anchors.filter(anchor=>anchor.quote!==claim.statement).map((anchor,index)=><blockquote key={index}>{anchor.quote}</blockquote>)}</div>}
    <h3>实际核验依据</h3>{!claim.source_results?.length&&<p className="muted">本轮未返回独立来源条目，请核对原文及整段引用。</p>}<div className="claim-source-list">{(claim.source_results||[]).map(source=><div key={source.requirement_id}><span>{({DOCUMENT:'文书原文',CASE_EVIDENCE:'案内证据',PROCEDURE_SOURCE:'专项文书',STATUTE:'法条',PRECEDENT:'类案'})[source.source_kind]||businessLabel(source.source_kind,'关联来源')}{source.required&&<small>必要</small>}</span><span className={source.status==='SUPPORTED'?'ok':'warn'}>{claimStates[source.status]||businessLabel(source.status)}{source.reference_ids?.length?` · ${source.reference_ids.length} 处`:''}</span></div>)}</div>
    {matched.map(ref=><div key={ref.id} className="claim-source-card"><div className="claim-source-heading">{ref.material?<FileBadge name={record.materials.find(material=>material.id===ref.material)?.name||ref.title}/>:<span className={'source-icon '+ref.kind}><Icon name={ref.kind==='law'?'book':ref.kind==='case'?'court':'file'} size={19}/></span>}<div><b>{record.materials.find(material=>material.id===ref.material)?.title||ref.title}</b><small>{ref.position}</small></div></div>{ref.quote&&<p className="claim-source-quote">{ref.quote}</p>}<div className="claim-source-actions">{ref.material?<button className="link" onClick={()=>onSource(ref)}>并排查看原件 <Icon name="right" size={13}/></button>:<button className="link" onClick={()=>onCitation({kind:ref.kind,refId:ref.id})}>查看出处</button>}</div></div>)}
    {!!item.refs.length&&<button className="link" onClick={()=>onCitation({kind:'all'})}>对照本段全部引用 <Icon name="right" size={13}/></button>}
    {!!related.length&&<div className="claim-related"><h3>关联主张</h3>{related.map(row=><button type="button" className="link" key={row.check_id} onClick={()=>onRelated(row)}>{row.statement} <Icon name="right" size={13}/></button>)}</div>}
    <div className="claim-decision-area">{receipt.claimDecisions?.[claim.check_id]?.reason&&<p className="muted">最近律师决定 · {receipt.claimDecisions[claim.check_id].reason}</p>}
    <div className="claim-reason-control"><span className="claim-reason-label">律师复核理由（必填）</span><div className="claim-reason-actions">
      <select aria-label="选择常用理由" value={preset} disabled={!editable||busy} onChange={event=>{if(event.target.value){onDraft?.(draftKey,event.target.value);setShowReason(false);}}}><option value="">{reason&&!preset?'已填写自定义意见':'选择常用理由'}</option>{commonReviewReasons.map(value=><option key={value}>{value}</option>)}</select>
      <Button icon="edit" disabled={!editable||busy} aria-expanded={showReason} onClick={()=>setShowReason(value=>!value)}>{showReason?'收起意见':'填写意见'}</Button>
    </div>{showReason&&<textarea aria-label="律师复核理由" rows={2} value={reason} disabled={!editable||busy} maxLength={2000} placeholder="记录核对依据及处理理由…" onChange={event=>onDraft?.(draftKey,event.target.value)}/>}</div>
    {!editable&&<p className="muted">在桌面工作台保存独立主张复核决定。</p>}
    <div className="claim-primary-actions"><div className="review-action-row">{primary==='confirm'||primary==='reopen'?<Button primary data-review-primary disabled={!editable||busy||!reason.trim()} onClick={()=>submit(confirmed?'NEEDS_REVIEW':'CONFIRMED')}>{confirmed?'撤销本项确认':'确认本项，继续下一项'}</Button>:<Button primary data-review-primary disabled={busy} onClick={primary==='edit'?onEdit:primary==='supplement'?()=>onSupply():()=>onClaimRecheck(claim)}>{primary==='edit'?'修订本句':primary==='supplement'?'登记补证':'定向重核'}</Button>}<details className="review-action-menu"><summary>其他操作 <Icon name="down" size={13}/></summary><div>{actions.map(([id,label,action])=><Button key={id} disabled={busy||id==='defer'&&(!editable||!reason.trim())||id==='recheck'&&!claim.fragment_id} onClick={event=>{event.currentTarget.closest('details').open=false;action();}}>{label}</Button>)}</div></details></div>{!confirmed&&<small className="muted">确认后自动继续当前范围的待处理事项。</small>}</div></div>
  </section>;
}

function ClaimReviewSection({record,item,busy,onDecision,onCitation,onLocateClaim,error,activeClaimId,onClaimSelect,onSource,onEdit,onSupply,onRelated,drafts,onDraft,onClaimRecheck,onClaimStructure}){
  const receipt=record.harnessReceipts?.[item.docId];
  const claims=receipt?.claimReview?.checks?.filter(row=>row.fragment_id===item.fragmentId)||[];
  if(!claims.length)return null;
  const active=claims.find(claim=>claim.check_id===activeClaimId)||claims.find(claim=>!claimDecisionCurrent(receipt,claim))||claims[0];

  return <section className="claim-review-section prototype-claim-section" aria-label="独立主张复核">
    <ClaimReviewRow key={active.check_id} claim={active} receipt={receipt} busy={busy} onDecision={onDecision} onCitation={onCitation} onLocateClaim={onLocateClaim} item={item} record={record} onSource={onSource} onEdit={onEdit} onSupply={onSupply} onRelated={onRelated} drafts={drafts} onDraft={onDraft} onClaimRecheck={onClaimRecheck} onClaimStructure={onClaimStructure}/>{error&&<p className="error" role="alert">{error}</p>}</section>;
}

export function ReviewPanel(props){
  const {record,item,citation,supply,editing,busy,error,onSource,onCitation,onSupply,onSupplyCancel,onSupplement,onNext,onReport,onEdit,roundEnd,onRecommended,onImportResult,onStartReview,preparationReady,revisionPending}=props;
  if(supply&&nativeAvailable()&&!record.demo&&props.onTaskCommit){
    const task=(record.supplementTasks||[]).find(row=>supply==='task:'+row.id||row.documentId===item?.docId&&row.fragmentId===item?.fragmentId&&row.claimId===(props.activeClaimId||null));
    const target=task?taskLocation(record,task)?.item||item||{id:task.fragmentId,docId:task.documentId,fragmentId:task.fragmentId,text:task.text,title:task.title,reason:task.requirement}:item;
    if(target)return <SupplementTaskPanel key={task?.id||target.id} record={record} item={target} claim={record.harnessReceipts?.[target.docId]?.claimReview?.checks?.find(row=>row.check_id===props.activeClaimId)} task={task} busy={busy} onCancel={onSupplyCancel} onCommit={data=>props.onTaskCommit(target,data)} onContinue={props.onTaskContinue}/>;
  }
  if(revisionPending&&!editing)return <section className="inspector-empty"><Icon name="shield" size={30}/><h2>工作稿已修订，等待重核</h2><p>重核将更新当前版本的引用和核验结论。</p>{item&&<blockquote className="whole-quote">{item.text}</blockquote>}<MainAction disabled={busy} onClick={onStartReview}>{preparationReady?'局部重核':'查看核验准备'}</MainAction>{item&&!closed(item)&&<button className="link" disabled={busy} onClick={onEdit}>继续修改正文</button>}</section>;
  if(!item)return <section className="inspector-empty"><Icon name="shield" size={30}/><h2>{record.documents.length?(onStartReview?(preparationReady?'启动智能深度核验':'准备文书核验'):'导入本轮核验结果'):'导入待核文书'}</h2><p>{onStartReview?(preparationReady?'启动时核对本文书已保存的核验信息，随后逐段呈现结果。':'等待文书筛选、证据召回及关联完成。'):'使用真实文书及智能深度核验回执生成对应的逐句主张、引用和核验范围。'}</p>{record.documents.length>0&&<MainAction disabled={busy} onClick={onStartReview||onImportResult}>{onStartReview?(preparationReady?'开始智能深度核验':'查看核验准备'):'选择智能深度核验回执'}</MainAction>}</section>;
  if(supply)return <SupplementPanel canUseCloud={props.canUseCloud} key={`${item.id}:${supply}`} record={record} item={item} editingPending={supply==='pending'} onCancel={onSupplyCancel} onCommit={onSupplement}/>;
  if(citation?.kind==='note')return <NoteStep key={item.id} item={item} onNote={props.onNote} onClose={()=>onCitation(null)}/>;
  if(citation)return <div className="workflow-body"><ReferenceMatrix key={JSON.stringify(citation)} record={record} item={item} citation={citation} onSource={onSource} onClose={()=>onCitation(null)} onMark={props.onMark} onLevel={props.onLevel} onNoteOpen={()=>onCitation({kind:'note'})} onLinkSource={props.onLinkSource} onEdit={()=>{onCitation(null);onEdit();}}/></div>;
  if(editing)return <div className="workflow-body"><h2>核对正文修改</h2><p className="lead">请在中栏原位修改正文并采纳，之后仍需确认引用和整句。</p>{error&&<p role="alert" className="error">{error}</p>}</div>;
  if(roundEnd){return <div className="workflow-body"><h2>当前复核范围已完成</h2><p className="lead">继续处理其他待办、下一份文书或查看核验报告。</p><MainAction onClick={onRecommended}>{props.roundAction||'继续案件办理'}</MainAction></div>;}
  const materialChange=item.materialChanges?.[0]||item.materialChange;
  const special=record.demo&&['due','loss','analogy'].includes(item.id)&&!closed(item);
  const reference=item.refs.length>0?<ReferenceMatrix key={item.id} record={record} item={item} embedded hideTitle={special&&item.id==='due'} onSource={onSource} onMark={props.onMark} onLevel={props.onLevel} onNoteOpen={()=>onCitation({kind:'note'})} onLinkSource={props.onLinkSource} onEdit={onEdit}/>:null;
  const otherActions=<details className="secondary review-other"><summary>其他核验操作</summary><div className="inline-actions">{item.refs.length>1&&<button className="link" onClick={()=>onCitation({kind:'all'})}>查看全部引用</button>}{(!item.refs.length||special&&item.id==='due')&&<button className="link" onClick={()=>onCitation({kind:'note'})}><Icon name="edit" size={13}/>{item.note?.trim()?'核验备注':'添加备注'}</button>}{!closed(item)&&<><button className="link" onClick={onEdit}>修改正文</button><button className="link" onClick={props.onFlag}>标记存疑并继续</button><button className="link" onClick={props.onSkip}>暂时跳过</button></>}{item.id==='due'&&record.demo&&!closed(item)&&<><button className="link" onClick={()=>onSupply('new')}>替换回执</button>{item.receiptDate&&<button className="link" onClick={props.onRestartReceipt}>重新核对收票日</button>}{item.dateChecks&&<button className="link" onClick={props.onRestartDates}>调整已保存的日期</button>}</>}</div></details>;
  let content;
  if(materialChange)content=<><h2>确认修改后的材料依据</h2><p className="lead">解析文本已修正，关联正文待复核，原件仍作为依据。</p><div className="evidence-box"><div className="between"><b>{materialChange.title} · 第 {materialChange.page} 页</b><button className="link" onClick={()=>onSource({material:materialChange.material,page:materialChange.page,quote:materialChange.before})}>查看原件</button></div><p><del>{materialChange.before||'原解析文本'}</del></p><p><ins>{materialChange.text}</ins></p></div><div className="impact-list">{record.items.filter(row=>(row.materialChanges||[row.materialChange].filter(Boolean)).some(change=>change.material===materialChange.material&&change.page===materialChange.page)).map(row=><div key={row.id}><span>{row.title}</span><strong className="warn">待复核</strong></div>)}</div><MainAction onClick={props.onMaterialConfirm} hint="一次确认该材料页，沿用其他独立结论。">确认按原件复核关联事项</MainAction></>;
  else if(closed(item))content=<><div className={'diagnosis-card '+(item.status==='pass'?'diagnosis-resolved':'diagnosis-warning')}><h2><Icon name={item.status==='pass'?'pass':'issue'} size={18}/>{item.status==='pass'?'已通过':'已确认保留'}</h2><p>{item.reason||'已确认当前表述及核验结论。'}</p></div>{reference||<blockquote className="whole-quote">{item.text}</blockquote>}<div className="resolved-actions">{!item.refs.length&&<button className="link" onClick={()=>onCitation({kind:'note'})}>{item.note?.trim()?'核验备注':'添加备注'}</button>}<button className="link" onClick={props.onReopen}>重新核验</button></div><MainAction onClick={onNext||onReport}>{onNext?'下一条待核':'查看核验报告'}</MainAction></>;
  else if(item.supplement?.pending)content=<><h2>材料已登记，等待解析</h2><p className="lead">原文件已保存，核验所需内容尚待提取。</p><div className="evidence-box between"><b>{item.supplement.title}</b><button className="link" onClick={()=>onSource({material:item.supplement.material,page:item.supplement.page})}>查看原文件</button></div><MainAction onClick={()=>onSupply('pending')} hint="直接补录已核实的原文，无需再次选择文件。">补录原文，继续复核</MainAction></>;
  else if(record.demo&&item.id==='due'){
    if(item.status==='waiting')content=item.step==='impact'||item.step==='references'?<><h2>{item.step==='impact'?'关联日期仍待核实':'引用仍待核实'}</h2><p className="lead">{item.reason}</p><MainAction onClick={props.onReopen} hint="已确认的收票事实与其他独立结论保留。">{item.step==='impact'?'继续复核两项关联日期':'继续核对本句引用'}</MainAction></>:<><h2>等待可核实的收票回执</h2><p className="lead">{item.reason}</p><button className="link" onClick={props.onRestartReceipt}>重新核对当前回执</button><MainAction onClick={()=>onSupply('new')}>登记新回执</MainAction></>;
    else if(item.step==='impact')content=<ImpactStep record={record} item={item} onSource={onSource} onAdopt={props.onAdopt} onPause={props.onPause} busy={busy} error={error}/>;
    else if(item.step==='references')content=<ReferenceStep item={item} reference={reference} onConfirm={props.onRefsConfirmed} onPause={props.onPause}/>;
    else if(item.step==='whole')content=<><GuideProgress step="whole"/><h2>确认整句</h2><p className="lead">日期与卷内引用用途已复核，通读正文后单独确认整句。</p><blockquote className="whole-quote">{item.text}</blockquote><div className="impact-list"><div><span>付款到期日</span><strong className="ok">{dateLabel(item.dateChecks?.due)||'待核'}</strong></div><div><span>损失起算日</span><strong className="ok">{dateLabel(item.dateChecks?.loss)||'待核'}</strong></div><div><span>交付与验收</span><strong className="ok">已沿用原结论</strong></div></div><p className="limit">外部权威法源和类案检索未执行，限制将随报告保留。</p><MainAction disabled={!canPass(item)} onClick={()=>props.onPass('日期及卷内引用用途已核对；外部权威法源、类案独立检索未执行。')}>确认整句通过，继续下一句</MainAction></>;
    else content=<ReceiptStep item={item} onSource={onSource} onReceipt={props.onReceipt} onPause={props.onPause} onSupply={onSupply}/>;
  }else if(record.demo&&item.id==='loss')content=<LossStep {...props} reference={reference}/>;
  else if(record.demo&&item.id==='analogy')content=<AnalysisStep {...props} reference={reference}/>;
  else content=<RoutineStep {...props} reference={reference} otherActions={otherActions}/>;
  const guided=item.id==='due'&&special;
  const referencesInContent=special&&!materialChange&&!item.supplement?.pending&&(!guided||item.step==='references'&&item.status!=='waiting');
  const hasClaims=(record.harnessReceipts?.[item.docId]?.claimReview?.checks||[]).some(claim=>claim.fragment_id===item.fragmentId);
  const fragmentContent=<>{content}
    {(special||materialChange||item.supplement?.pending)&&!closed(item)&&otherActions}
    {reference&&!closed(item)&&!referencesInContent&&(special||materialChange||item.supplement?.pending)&& (guided?<details className="guide-reference-section"><summary><span><Icon name="book" size={16}/>引用材料</span><small>{item.refs.length} 份 · 已判断 {item.refs.filter(ref=>referenceMark(item,ref)).length} / {item.refs.length}</small></summary>{reference}</details>:reference)}
    <Scope record={record} item={item}/></>;
  return <div className={'workflow-body '+(special?'guided-review':'standard-review')}>{!props.fragmentOnly&&<ClaimReviewSection record={record} item={item} busy={busy} onDecision={props.onClaimDecision} onCitation={onCitation} onLocateClaim={props.onLocateClaim} error={error} activeClaimId={props.activeClaimId} onClaimSelect={props.onClaimSelect} onSource={onSource} onEdit={onEdit} onSupply={onSupply} onRelated={props.onRelatedClaim} drafts={props.claimDrafts} onDraft={props.onClaimDraft} onClaimRecheck={props.onClaimRecheck} onClaimStructure={props.onClaimStructure}/>} {hasClaims&&!props.fragmentOnly?<details className="fragment-review-details" open={claimReviewFragmentReady(record,item)||undefined}><summary>整段及引用复核</summary><div>{fragmentContent}</div></details>:fragmentContent}
  </div>;
}

