import { authorizationOnly } from './review.js';
import {calculationLabels} from './sale-balance.js';
import {displayMessageDates} from './date-input.js';

// 只消费本地 document_review 回执，保留实际核验范围、证据原文与服务端限制。
const stateLabel={COMPLETE:'已执行',REVIEW_REQUIRED:'需复核',INCOMPLETE:'未完成',INVALID_INPUT:'输入无效',INVALID:'无效',PARTIAL:'部分完成',NOT_REQUESTED:'未执行专项',NOT_CONFIGURED:'未配置',SOURCE_LINKED:'已定位',SUPPORTED:'支持',CONTRADICTED:'存在矛盾'};
const label=value=>businessLabel(value,'未返回');
const array=value=>Array.isArray(value)?value:[];
const incompleteResult=result=>['INCOMPLETE','INVALID_INPUT'].includes(result?.conclusion?.status);
const executionLabels={TIMEOUT:'模型调用超时',DOCUMENT_REVIEW_DEADLINE:'整篇核验时限耗尽',HARNESS_UNAVAILABLE:'智能深度核验请求失败',
  DOCUMENT_REVIEW_INTERRUPTED:'核验中断',INVALID_SPLIT:'事实拆解校验失败',MODEL_TRANSFER_NOT_ALLOWED:'未获在线模型授权',
  MCP_EGRESS_NOT_AUTHORIZED:'未获法源查询授权',SOURCE_UNAVAILABLE:'法源暂不可用',
  MODEL_REQUEST_UNCONFIRMED:'有请求待确认扣费，请在任务中心核对扣费',
  MCP_GATEWAY_STATUS_UNKNOWN:'法源请求状态待确认，请在任务中心核对扣费',
  AI_CONCURRENCY_LIMIT:'云端并发已满，请稍后继续核验',
  CASE_BALANCE_INSUFFICIENT:'账户积分不足',CASE_BUDGET_EXCEEDED:'已达到案卷预算上限',
  UNPROCESSED_FRAGMENT:'本段尚未执行核验',MODEL_OUTPUT_INCOMPLETE:'模型输出中断',
  INVALID_MODEL_RESPONSE:'模型返回格式不符合要求',NETWORK_ERROR:'云端响应未完整返回'};

const businessLabels={...stateLabel,...executionLabels,
  ALL_SUPPORTED:'事实均获支持',
  'E-SUBJ':'主体','E-CLAIM':'诉讼请求','E-REQUEST':'诉讼请求','E-FACT':'事实陈述','E-CALC':'金额与计算','E-EVID':'证据提及','E-PURP':'证明目的','E-LAW':'法律依据','E-LEGAL':'法律依据','E-CASE':'案例提及','E-FOCUS':'争点','E-PROC':'程序事项','E-CROSS':'专项文书对照','E-ERR':'原审判项及请求',
  DOCUMENT:'文书原文',CASE_EVIDENCE:'案内证据',PROCEDURE_SOURCE:'程序文书',STATUTE:'法条',PRECEDENT:'类案',
  VERIFIED:'已复核',UNRESOLVED:'待复核',UNAVAILABLE:'暂不可用',MISSING_EVIDENCE:'缺少证据',PENDING:'待核验',UNKNOWN:'待确认',NOT_SUPPORTED:'依据不足',BOUND:'已确认',NOT_APPLICABLE:'不适用',ALL_CHECKED_SUPPORTED:'系统核验支持',NO_VERIFIABLE_CONTENT:'无可核验事项',
  PLAINTIFF:'原告',DEFENDANT:'被告',APPLICANT:'申请人',RESPONDENT:'被申请人',APPELLANT:'上诉人',APPELLEE:'被上诉人',OTHER:'其他',
  DEPENDENCY_NOT_RESOLVED:'关联主张尚未核实。',REQUIRED_SOURCE_OR_DEPENDENCY_UNRESOLVED:'必要依据或关联主张尚未核实。',
  NO_ANCHORED_FIRST_PASS_CANDIDATE:'首次拆解未生成可定位的主张。',
  D5_CHECK_NOT_RELEASED:'主张拆解未通过独立复核。系统保留了原文，但未执行这项独立核验。',
  PROCEDURE_TARGET_NOT_UNIQUELY_LOCATED:'未能唯一定位要回应的诉请或原审文书。',
  CLAIM_RESULT_MISSING:'未找到能与这项主张一一对应的核验结果。',
  LEGAL_APPLICATION_REVIEW:'已核对引文出处。请结合案情判断能否支持整项主张。',
  CLAIM_PARTIAL_MATCH:'已核对相关证据，但证据只覆盖主张的一部分。请对照原文确认范围。',
  CLAIM_SCOPE_DIFFERENT:'已比对同段证据，未找到范围一致的表述。请核对主张与原文。',
  CLAIM_ALIGNMENT_INCOMPLETE:'本轮自动比对未完成，已保留返回的段落和证据。可在智能核验中继续处理。',
  CLAIM_SUPPLEMENT_REVIEW:'已自动补核并找到相关证据，请判断证据能否完整支持本项。',
  CLAIM_SUPPLEMENT_CONFLICT:'自动补核发现案内证据与主张有冲突，请核对原件。',
  CLAIM_SUPPLEMENT_GAP:'已自动核对关联材料，仍没有足够依据。请补充能证明本项的凭证。',
  CLAIM_NO_CANDIDATE:'本轮未找到可用于核验的必要凭证。请检查材料范围或补充凭证。',
  CLAIM_CANDIDATE_PENDING:'本轮未能完整核对候选材料，请先检查引用和核验范围。',
  RESULT_MAPPING_AMBIGUOUS:'同一结果对应多项主张，暂时无法确定归属。',
  SOURCE_RESULT_NOT_EXECUTED:'本项来源尚未核验。',
  CHECK_REVALIDATION_FAILED:'返回结果未通过原文和来源复验，不能用于确认。',
  CLAIM_NOT_MAPPED:'无法将主张定位到唯一的原文片段。',
  DISPATCH_EVIDENCE_BUDGET_PENDING:'本轮未能核对全部候选证据。',
  REFERENCE_REVALIDATION_FAILED:'引用与当前案卷材料不一致，请核对原件。',
  INDEPENDENT_REVIEW_OR_DEPENDENCY_UNRESOLVED:'独立复核或必要依据仍待核实。',
  MODEL_UNRESOLVED:'模型未完成该段拆解。',
  UNCONFIRMED_MODEL_CANDIDATE_RETAINED_AS_ORIGINAL:'候选主张尚未确认，已保留原文。',
  RATE_LIMITED:'法源供应商限流或额度受限',VERSION_CONFLICT:'案卷版本已变化，请重新打开已保存的最新版本。',
  amount:'金额',date:'日期',subject:'主体',counterparty:'相对方',identifier:'交易或合同编号',currency:'币种',matter:'事实事项',case_number:'案号',rate:'利率',
  SUPPORTS:'支持关系',CONTRADICTS:'存在矛盾',CONFLICTS_WITH:'存在矛盾',DEPENDS_ON:'事实或法律前提',QUALIFIES:'条件关系',DUPLICATE:'重复主张',SAME_EVENT:'同一事件',
  RESPONDS_TO:'回应关系',REFERS_TO:'引用关系',CALC_INPUT:'计算依据',ALTERNATIVE_TO:'备位请求',REQUIRES:'必要前提',
  RESPONSE:'抗辩与回应',EVIDENCE:'证据与证明目的',REQUEST:'诉讼请求',SUBJECT:'主体信息',ISSUE:'争议焦点',PRIOR_ERROR:'原审裁判事项',
  PRESENT:'已识别',ABSENT:'暂未识别',UNCERTAIN:'待确认',RECORDED:'已记录',CANDIDATE:'待确认候选'};

// 仅用于展示业务枚举和系统诊断信息，不改变案卷原文或核验回执。
export function businessLabel(value,fallback='待核实'){
  if(typeof value!=='string'||!value.trim())return fallback;
  if(Object.hasOwn(businessLabels,value))return businessLabels[value];
  if(/^[A-Z][A-Z0-9_-]+$|^[a-z][a-z0-9]*_[a-z0-9_]+$|^(?:check|claim|source|block|fragment|region|rule|case|doc|material|fact|issue|group|rel)[-_:][a-z0-9_:-]+$/.test(value)||/^[a-f0-9]{16,}$|^[a-f0-9]{8}(?:-[a-f0-9]+){4}$/i.test(value))return fallback;
  return value;
}

export function reviewDisplayMessage(message){
  if(typeof message!=='string')return message;
  if(Object.hasOwn(businessLabels,message))return businessLabels[message];
  if(/^[A-Z][A-Z0-9_-]+$/.test(message))return '当前核验尚未完成，请查看待核事项或重试。';
  return displayMessageDates(message)
    .replaceAll('网络连接中断','云端响应未完整返回')
    .replaceAll('本机 Harness Python 不可用。','本机智能深度核验服务不可用。')
    .replaceAll('Harness 案卷上限','智能深度核验案卷上限')
    .replaceAll('Harness 快照正文','智能深度核验快照正文')
    .replaceAll('Harness 请求失败','智能深度核验请求失败')
    .replaceAll('Harness 核验未完成，请确认缺口。','智能深度核验未完成，请确认缺口。');
}

export function providerProblems(verification){
  const names={yuandian:'元典',pkulaw:'北大法宝'};
  const reasons={RATE_LIMITED:'限流或额度受限',SOURCE_UNAVAILABLE:'暂不可用',NOT_FOUND:'未找到对应法源',
    TIMEOUT:'查询超时',ACCESS_DENIED:'访问受限',NOT_CONFIGURED:'未配置',
    MODEL_REQUEST_UNCONFIRMED:'有请求待对账',MCP_GATEWAY_STATUS_UNKNOWN:'请求状态待确认',
    AI_CONCURRENCY_LIMIT:'网关并发已满',CASE_BALANCE_INSUFFICIENT:'积分不足',CASE_BUDGET_EXCEEDED:'超过案卷预算'};
  return array(verification?.providers).flatMap(({provider,status})=>
    Object.hasOwn(names,provider)&&Object.hasOwn(reasons,status)?[names[provider]+reasons[status]]:[]);
}

function executionCodes(result,raw=false){
  if(!incompleteResult(result))return [];
  const legal=result.legal_references;
  const rows=array(legal?.items).filter(row=>row.status==='INCOMPLETE'||row.verification?.source_status==='SOURCE_UNAVAILABLE');
  const represented=new Set(rows.map(row=>row.citation_id).filter(Boolean));
  const codes=[result.error,...array(result.evidence?.issues).map(issue=>issue.code),
    ...array(legal?.issues).filter(issue=>!represented.has(issue.citation_id)).map(issue=>issue.code),
    ...rows.flatMap(row=>{
      const verification=row.verification;
      const issue=array(legal?.issues).find(entry=>row.citation_id&&entry.citation_id===row.citation_id);
      const code=verification?.error||issue?.code||verification?.source_status||row.reason;
      if(raw)return [code,...array(verification?.providers).map(provider=>provider.status).filter(status=>status!=='LOCATED')];
      const problems=providerProblems(verification);
      return problems.length&&['RATE_LIMITED','SOURCE_UNAVAILABLE','TIMEOUT'].includes(code)?problems:[code,...problems];
    })].filter(Boolean);
  return codes;
}

export function executionProblems(result){
  return [...new Set(executionCodes(result).map(code=>businessLabel(code,'本段核验未完成，请查看任务详情')))];
}

// 只自动恢复明确的传输故障及其后续阻断。权限、预算、输入和材料缺失须单独处理。
export function needsConnectionRecovery(receipt){
  if(receipt?.summary?.complete!==false||!receipt.history_run_id||receipt.reuse?.claimSelection)return false;
  const missing=array(receipt.items).filter(row=>incompleteResult(row.result));
  const transient=new Set(['NETWORK_ERROR','TIMEOUT','MCP_GATEWAY_STATUS_UNKNOWN','MODEL_OUTPUT_INCOMPLETE',
    'HTTP_502','HTTP_503','HTTP_504','MODEL_REQUEST_UNCONFIRMED']);
  const codes=missing.map(row=>executionCodes(row.result,true));
  // 仅对模型漏拆且有明确漏段的任务做有限续跑，保留配置、预算和无效拆分错误。
  if(missing.length===1&&codes[0].length===1&&codes[0][0]==='UNPROCESSED_FRAGMENT'){
    const evidence=missing[0].result.evidence;
    return evidence?.issues?.[0]?.stage==='split'&&array(evidence.unprocessed_spans).length>0;
  }
  return codes.length>0&&codes.every(row=>row.length&&row.every(code=>transient.has(code)))&&
    codes.some(row=>row.some(code=>code!=='MODEL_REQUEST_UNCONFIRMED'));
}

export function canResumeReview(record,document){
  const receipt=record.harnessReceipts?.[document?.id];
  const hash=document?.workingFile?.hash||document?.workingFileId||document?.file?.hash||document?.sha256;
  return Boolean(receipt?.historyRunId&&hash&&receipt.document?.sha256===hash&&
    record.items.some(item=>item.docId===document.id&&incompleteResult(item.harnessResult)));
}

export function isReviewTarget(document){
  return document?.reviewContext?.confirmed!==true||!['historical','opponent'].includes(document.reviewContext.caseDetails?.documentPurpose);
}

export function claimDecisionCurrent(receipt,claim){
  const decision=receipt?.claimDecisions?.[claim.check_id];
  return Boolean(decision&&decision.decision==='CONFIRMED'&&decision.runId===receipt.historyRunId&&decision.claimBinding===claim.binding&&decision.decisionId);
}

export function fieldReviewCurrent(receipt,field){
  const decision=receipt?.fieldDecisions?.[field.field_id];
  return Boolean(field.kind==='MISSING_FIELD'&&field.field_id&&field.field&&decision?.decision==='NOT_APPLICABLE'&&
    decision.runId===receipt.historyRunId&&decision.decisionId&&decision.reason?.trim());
}

// 仅当未执行主张的引文与唯一原文段落相符时，才合并带句末标点的拆解记录。
function unresolvedRanges(receipt,items){
  const ranges=new Map();
  const fragments=new Map();
  for(const item of items){
    const id=item.fragmentId;
    fragments.set(id,fragments.has(id)?null:item);
  }
  for(const claim of array(receipt?.claimReview?.checks)){
    const [anchor]=array(claim.anchors);
    if(claim.dispatch_state!=='NOT_EXECUTED'||claim.anchors?.length!==1||
        anchor?.origin!=='WORKING_DOCUMENT'||!anchor.block_id||typeof anchor.quote!=='string'||!anchor.quote||
        (claim.fragment_id&&claim.fragment_id!==anchor.block_id)||
        !Number.isInteger(anchor.start)||anchor.start<0||anchor.end!==anchor.start+anchor.quote.length)continue;
    const item=fragments.get(anchor.block_id);
    const text=item?.text;
    if(typeof text!=='string'||(text!==anchor.quote&&text.replace(/[。！？.!?]$/u,'')!==anchor.quote))continue;
    const key=anchor.block_id;
    ranges.set(key,ranges.has(key)?null:{claim,anchor,item,end:anchor.start+text.length});
  }
  return ranges;
}

// 原始回执、缺项和导出校验保持独立，分组仅用于显示。
export function reviewDiagnosticGroups(receipt,items=[]){
  const groups=new Map();
  const ranges=unresolvedRanges(receipt,items);
  for(const [index,row] of array(receipt?.claimReview?.diagnostics).entries()){
    const [anchor]=array(row.anchor_refs);
    const anchored=['DECOMPOSITION_UNRESOLVED','CLAIM_NOT_EXECUTED'].includes(row.kind) && row.anchor_refs?.length===1 &&
      anchor?.origin==='WORKING_DOCUMENT' && anchor.block_id && Number.isInteger(anchor.start) &&
      Number.isInteger(anchor.end) && anchor.start>=0 && anchor.end>anchor.start;
    const range=anchored&&ranges.get(anchor.block_id);
    const linked=range && anchor.start===range.anchor.start && (anchor.end===range.anchor.end||anchor.end===range.end) &&
      (!row.check_id||row.check_id===range.claim.check_id) &&
      (!anchor.quote||anchor.quote===(anchor.end===range.anchor.end?range.anchor.quote:range.item.text));
    const key=linked?JSON.stringify(['unexecuted',range.claim.check_id]):
      anchored&&row.kind==='DECOMPOSITION_UNRESOLVED'?JSON.stringify([anchor.block_id,anchor.start,anchor.end,row.check_id]):index;
    if(!groups.has(key))groups.set(key,{row,anchor:anchored?anchor:null,reasons:new Set(),quotes:new Set(),
      ...(linked?{claim:range.claim,item:range.item}:{})});
    const group=groups.get(key);
    if(row.reason)group.reasons.add(row.reason);
    if(anchored&&anchor.quote)group.quotes.add(anchor.quote);
  }
  return [...groups.values()];
}

function unresolvedSpecialties(receipt){
  return array(receipt?.caseReview?.professional_conflicts).length>0||array(receipt?.caseReview?.conflicts).length>0||
    array(receipt?.specialtyConfiguration).some(item=>!['BOUND','NOT_REQUESTED'].includes(item.state));
}

export function claimSourcesReady(receipt){
  if(unresolvedSpecialties(receipt))return false;
  const review=receipt?.claimReview;
  if(!review||!Array.isArray(review.checks)||!review.checks.every(claim=>claim.status==='SUPPORTED'))return false;
  const diagnostics=array(review.diagnostics);
  return review.status==='COMPLETE'&&!diagnostics.length||review.status==='PARTIAL'&&diagnostics.length>0&&
    diagnostics.every(field=>fieldReviewCurrent(receipt,field));
}

export function sourceCoverageReady(receipt){
  const audit=receipt?.recheck;
  if(!receipt?.claimReview&&audit==null)return true;
  if(receipt.coverage?.status!=='COMPLETE')return false;
  return audit==null||Array.isArray(audit.tasks)&&Array.isArray(audit.uncovered)&&!audit.uncovered.length;
}

export function claimReviewReady(record,documentId){
  if(record.documents?.find(doc=>doc.id===documentId)?.reviewContext?.claimConfirmationPending===true)return false;
  const receipt=record.harnessReceipts?.[documentId],review=receipt?.claimReview;
  const ledger=record.documents?.find(doc=>doc.id===documentId)?.claimEdits;
  if(ledger&&(review?.binding?.edit_revision!==ledger.revision||review.binding?.edit_digest!==ledger.digest))return false;
  if(!sourceCoverageReady(receipt)||unresolvedSpecialties(receipt))return false;
  if(!review)return true;
  return review.schema_version===1&&claimSourcesReady(receipt)&&review.binding?.document_version===receipt.document?.sha256&&
    review.binding?.index_generation===receipt.scope?.index_generation&&Array.isArray(review.checks)&&
    review.checks.every(claim=>claim.status==='SUPPORTED'&&claimDecisionCurrent(receipt,claim)&&
      record.items.some(item=>item.docId===documentId&&item.fragmentId===claim.fragment_id&&array(claim.anchors).some(anchor=>item.text.includes(anchor.quote))));
}

export function claimReviewFragmentReady(record,item){
  if(record.documents?.find(doc=>doc.id===item?.docId)?.reviewContext?.claimConfirmationPending===true)return false;
  const receipt=record.harnessReceipts?.[item?.docId];
  const ledger=record.documents?.find(doc=>doc.id===item?.docId)?.claimEdits;
  if(ledger&&(receipt?.claimReview?.binding?.edit_revision!==ledger.revision||receipt?.claimReview?.binding?.edit_digest!==ledger.digest))return false;
  return array(receipt?.claimReview?.checks).filter(claim=>claim.fragment_id===item.fragmentId)
    .every(claim=>claim.status==='SUPPORTED'&&claimDecisionCurrent(receipt,claim));
}

export function recordClaimDecision(record,documentId,claim,decision){
  const receipt=record.harnessReceipts?.[documentId];
  const ledger=record.documents?.find(doc=>doc.id===documentId)?.claimEdits;
  if(ledger&&(receipt?.claimReview?.binding?.edit_revision!==ledger.revision||receipt?.claimReview?.binding?.edit_digest!==ledger.digest))throw new Error('主张编辑版本已变化，请重新核验。');
  if(!receipt?.claimReview||decision.run_id!==receipt.historyRunId||decision.checkId!==claim.check_id||
    decision.claimBinding!==claim.binding||decision.targetType!=='CLAIM'||!decision.decision_id)throw new Error('人工复核回执与当前主张不符。');
  const claimDecisions={...receipt.claimDecisions,[claim.check_id]:{decisionId:decision.decision_id,runId:decision.run_id,
    claimBinding:decision.claimBinding,decision:decision.decision,reason:decision.reason}};
  return {...record,harnessReceipts:{...record.harnessReceipts,[documentId]:{...receipt,claimDecisions}}};
}

export function claimReviewNote(record,item){
  const receipt=record.harnessReceipts?.[item.docId];
  return array(receipt?.claimReview?.checks).filter(claim=>claim.fragment_id===item.fragmentId).map(claim=>{
    const decision=receipt.claimDecisions?.[claim.check_id];
    const state=claim.status==='SUPPORTED'?'证据支持':claim.status==='CONTRADICTED'?'存在冲突':claim.status==='MISSING_EVIDENCE'?'缺少证据':'待核';
    return `独立主张 ${claim.statement} · ${state} · ${claimDecisionCurrent(receipt,claim)?'律师已确认 '+decision.reason:'待复核'}`;
  }).join('；');
}

export function reviewCaseCause(record){
  const values=[...new Set(record.documents.filter(doc=>isReviewTarget(doc)&&doc.reviewContext?.confirmed).map(doc=>doc.reviewContext.case?.type).filter(value=>value&&value!=='待识别'))];
  return values.length===1?values[0]:record.type;
}

export function pendingEvidenceCompletion(record,document){
  const receipt=record.harnessReceipts?.[document?.id],ctx=document?.reviewContext;
  if(!receipt?.historyRunId||!ctx?.confirmed||ctx.claimConfirmationPending||!ctx.modelTransfer||
      document.evidenceScopeStale||!isReviewTarget(document)||canResumeReview(record,document))return false;
  const hash=document.workingFile?.hash||document.workingFileId||document.file?.hash||document.sha256;
  return Boolean(hash&&receipt.document?.sha256===hash&&receipt.claimReview?.checks?.some(row=>{
    const approval=ctx.claimApproval?.[row.check_id];
    return row.reason==='CLAIM_SCOPE_DIFFERENT'&&row.alignment?.relation==='NONE'&&!row.supplement&&
      !row.alignment.blocked&&row.binding&&approval?.binding===row.binding&&['approved','confirmed'].includes(approval.decision);
  }));
}

export function pendingReviewDocuments(record){
  return record.documents.filter(isReviewTarget).filter(document=>{
    const hash=document.workingFile?.hash||document.workingFileId||document.file?.hash||document.sha256;
    const receipt=record.harnessReceipts?.[document.id];
    return document.phase==='awaiting'||!hash||receipt?.document?.sha256!==hash||!record.items.some(item=>item.docId===document.id)||
      Boolean(document.claimEdits&&(receipt?.claimReview?.binding?.edit_revision!==document.claimEdits.revision||receipt.claimReview?.binding?.edit_digest!==document.claimEdits.digest));
  });
}

export function needsRevisionReview(record,document){
  const receipt=record.harnessReceipts?.[document?.id];
  if(document?.claimEdits&&(receipt?.claimReview?.binding?.edit_revision!==document.claimEdits.revision||receipt?.claimReview?.binding?.edit_digest!==document.claimEdits.digest))return true;
  const hash=document?.workingFile?.hash||document?.workingFileId;
  const invalidated=document?.phase==='awaiting'&&record.items.some(item=>item.docId===document.id&&item.status==='pending'&&item.harnessResult===null);
  return Boolean(hash&&(invalidated||receipt?.document?.sha256&&receipt.document.sha256!==hash));
}

export function revisionReviewRequestMatches(request,record,online,inputKey){
  const document=record.documents.find(row=>row.id===request?.documentId);
  return Boolean(request&&document&&record.id===request.caseId&&request.online===online&&typeof inputKey==='string'&&request.inputKey===inputKey&&
    (document.workingFile?.hash||document.workingFileId)===request.hash&&needsRevisionReview(record,document));
}

export function revisedReviewItem(item){
  return {...item,status:'pending',refs:[],marks:{},confirmedRefs:[],level:null,harnessResult:null,coverage:[],
    reason:'正文已修订，等待重新核验。'};
}

const sameValue=(left,right)=>JSON.stringify(left)===JSON.stringify(right);

export function rebindRevisionContext(document,previous,result,changes){
  const context=document.reviewContext,old=previous?.document?.upstream,current=result?.document?.upstream;
  if(!context?.confirmed||!old||!current?.sourceKey||context.sourceKey!==old.sourceKey||context.sourceKey===current.sourceKey||
     !previous.indexGeneration||previous.indexGeneration!==result.indexGeneration)return null;
  const independent=Boolean(old.decomposition&&current.decomposition);
  const specialtySelected=Object.values(context.specialties||{}).some(row=>row.approved||row.requested);
  const stableFields=['documentType','suggestedStage','stage','suggestedCase','materials','caseNumbers','procedureSources','caseDetailsCandidates','suggestedTemplate',
    ...(!independent||specialtySelected?['specialtyCandidates']:[])];
  if(stableFields.some(key=>!sameValue(old[key],current[key])))return null;
  if(context.eventDate&&!sameValue(old.dates,current.dates))return null;
  // 法源标识发生变化时，由核验信息页重新确认查询许可。
  const numeral='[零〇一二三四五六七八九十百千万两0-9０-９]+';
  const article=`第${numeral}条(?:之${numeral})?(?:[ \\t]*第${numeral}款)?(?:[ \\t]*第${numeral}项)?`;
  const referencePattern=new RegExp(['《[^》\\n]+》','民法典|民事诉讼法|仲裁法|劳动合同法|合同法|著作权法|民法分则',article,
    '指导(?:性)?案例\\s*第?[0-9０-９]+\\s*号','[（(][0-9０-９]{4}[）)][^\\s，。；：、()（）《》“”]{1,40}?[0-9０-９]号'].join('|'),'gu');
  const referenceSigns=text=>text.match(referencePattern)||[];
  if(changes.some(({before,after})=>!sameValue(referenceSigns(before),referenceSigns(after))))return null;
  const checks=Object.entries(context.checks||{}).filter(([,check])=>check.approved===true);
  const rebound={...context.checks};
  const relativeAnchors=anchors=>anchors.map(anchor=>[anchor.start-anchors[0].start,anchor.end-anchors[0].start,anchor.quote]);
  for(const [id,check] of checks){
    const prior=array(old.checks).find(row=>row.candidate_id===id);
    const next=array(current.checks).find(row=>row.candidate_id===id);
    if(independent&&prior?.claim){
      if(specialtySelected||check.claimBinding!==prior.claim.binding||!sameValue(check.anchors,prior.anchors))return null;
      delete rebound[id];
      const matches=array(current.checks).filter(row=>row.claim&&row.fragment_id===prior.fragment_id&&row.statement===prior.statement&&
        !prior.claim.group_ids?.length&&!row.claim.group_ids?.length&&['element_type','speaker','polarity','modality'].every(key=>row.claim[key]===prior.claim[key])&&
        sameValue(relativeAnchors(row.anchors),relativeAnchors(prior.anchors))&&sameValue(row.sources,prior.sources));
      if(matches.length===1){const match=matches[0];rebound[match.candidate_id]={...check,anchors:match.anchors,claimBinding:match.claim.binding};}
      continue;
    }
    if(!prior||!next||!sameValue(check.anchors,next.anchors)||!sameValue(prior,next))return null;
  }
  return {...context,sourceKey:current.sourceKey,...(independent?{checks:rebound}:{})};
}

export function claimExecutionSummary(review){
  const checks=array(review?.checks);
  const pending=checks.filter(row=>row.dispatch_state==='NOT_EXECUTED');
  const blocked=pending.filter(row=>row.reason==='D5_CHECK_NOT_RELEASED').length;
  const unbound=pending.filter(row=>row.reason==='CLAIM_RESULT_MISSING');
  const target=unbound.filter(row=>row.source_results?.some(source=>source.required&&source.reason==='PROCEDURE_TARGET_NOT_UNIQUELY_LOCATED')).length;
  const missing=unbound.length-target;
  const different=pending.filter(row=>row.reason==='CLAIM_SCOPE_DIFFERENT').length;
  const other=pending.length-blocked-unbound.length-different;
  const parts=[blocked&&`${blocked} 项拆解待复核`,missing&&`${missing} 项未匹配到结果`,different&&`${different} 项比对范围不一致`,
    target&&`${target} 项待定位对照文书`,other&&`${other} 项未执行`].filter(Boolean);
  return parts.length?`共 ${checks.length} 项独立主张，${parts.join('，')}。`:'';
}

export function reviewReceiptMessage(receipt,{resuming=false}={}){
  const reused=array(receipt.reuse?.reused_fragment_ids).length;
  const rerun=receipt.reuse?.rerun_fragment_ids;
  const selection=receipt.reuse?.claimSelection;
  let scopeMessage='';
  if(selection){
    const supplements=array(selection.supplement_task_ids).length;
    if(supplements)scopeMessage+=`关联 ${supplements} 项补证待办。`;
    if(selection.full_scope_required){
      scopeMessage+=`重核范围为全文 ${selection.required_fragment_ids.length} 个片段。`;
    }else if(selection.requested_check_ids.length){
      scopeMessage+=`指定 ${selection.requested_check_ids.length} 项主张。`;
    }
    scopeMessage+=`实际收到 ${array(selection.executed_fragment_ids).length} 个重核片段回执，${array(selection.pending_fragment_ids).length} 个未返回。`;
  }
  const reuseMessage=scopeMessage+(reused?`已复用 ${reused} 项。`:resuming?'本轮未复用历史片段。':'')+
    (resuming&&Array.isArray(rerun)?`本轮${receipt.summary?.complete?'':'需'}重核 ${rerun.length} 项。`:'');
  const conflicts=array(receipt.case_review?.conflicts).length;
  const impactMessage=conflicts?`全案发现 ${conflicts} 项冲突。`:'';
  if(receipt.summary?.complete){
    const pending=claimExecutionSummary(receipt.claim_review);
    const progress=pending?'段落核验已返回。'+pending:receipt.claim_review?.status==='PARTIAL'?'段落核验已返回，独立主张仍有待核事项。':'核验已完成，';
    const checks=array(receipt.claim_review?.checks);
    const linked=checks.filter(row=>row.result_refs?.length&&!row.supplement&&row.dispatch_state==='ORDINARY_EXECUTED').length;
    const checked=checks.filter(row=>row.supplement?.assessment_complete).length;
    const auto=(linked?`已关联 ${linked} 项已有结果。`:'')+(checked?`已自动补核 ${checked} 项。`:'');
    return `${progress}${reuseMessage}${auto}${impactMessage}请优先查看冲突和待核事项。`;
  }
  const items=array(receipt.items),missing=items.filter(row=>incompleteResult(row.result));
  const reasons=new Map();
  for(const row of missing)for(const reason of executionProblems(row.result))reasons.set(reason,(reasons.get(reason)||0)+1);
  const chargeReasons=['MODEL_REQUEST_UNCONFIRMED','MCP_GATEWAY_STATUS_UNKNOWN'].map(code=>executionLabels[code]);
  const blocked=reasons.get(executionLabels.MODEL_REQUEST_UNCONFIRMED)||0;
  const pending=receipt.pending_charge_count??chargeReasons.some(reason=>reasons.has(reason));
  const details=[...reasons].filter(([reason])=>!chargeReasons.includes(reason))
    .sort((a,b)=>b[1]-a[1]).slice(0,3).map(([reason,count])=>`${reason} ${count} 项`);
  if(blocked)details.unshift(`${blocked} 项因前序请求待对账而暂停`);
  const detail=details.join('、');
  const next=pending?`${Number.isInteger(pending)?pending+' 笔请求待确认。':''}请先在任务中心核对扣费。`:'可继续核验。';
  return `本轮 ${items.length} 项，${missing.length} 项未完成。${reuseMessage}${impactMessage}${detail?detail+'。':''}已保存回执，${next}`;
}

function identifyMaterial(record,reference){
  const identity=reference.document_id??reference.documentId??reference.material_id;
  const name=reference.path??reference.title??reference.name??reference.locator?.title;
  const matches=record.materials.filter(source=>identity&&(source.id===identity||source.documentId===identity));
  if(matches.length===1)return matches[0].id;
  const named=record.materials.filter(source=>name&&(source.path===name||source.name===name||source.title===name||name.split(/[\\/]/).at(-1)===source.name));
  return named.length===1?named[0].id:null;
}

export function referencePage(ref){
  const source=ref.verification?.source||ref;
  const locator=source.locator||ref.locator||{};
  const value=Number(locator.page||locator.page_start||locator.pages?.[0]||locator.location?.pages?.[0]||source.page);
  return Number.isInteger(value)&&value>0?value:null;
}

// 片段初核只看到本段凭证。仅在完整回执确认同一原文、检查项和计算结果后，
// 用全案复算解释本段的缺证提示，保留原始片段回执以便追溯。
export function resolvedSaleCalculation(receipt,item){
  const result=item?.harnessResult;
  const probes=array(result?.evidence?.claims);
  if(result?.conclusion?.status!=='REVIEW_REQUIRED'||probes.length!==1||
    probes[0].verdict!=='INDETERMINATE'||
    probes[0].assessment_complete!==true||probes[0].quote!==item.text)return null;
  const checks=array(receipt?.claimReview?.checks).filter(row=>row.fragment_id===item.fragmentId);
  if(checks.length!==1)return null;
  const check=checks[0];
  if(check.status!=='SUPPORTED'||check.element_type!=='E-CALC'||check.statement!==item.text||
    array(check.source_results).some(source=>source.required&&source.status!=='SUPPORTED'))return null;
  const calculations=array(receipt.caseReview?.calculations).filter(row=>Object.hasOwn(calculationLabels,row.kind)&&
    calculationLabels[row.kind]===probes[0].statement&&row.target_check_id===check.check_id);
  if(calculations.length!==1)return null;
  const calculation=calculations[0];
  const {start,end,quote}=calculation.anchor||{};
  if(calculation.status!=='SUPPORTED'||quote!==item.text||!calculation.reason||
    !array(check.anchors).some(anchor=>anchor.start===start&&anchor.end===end&&anchor.quote===quote)||
    !array(check.result_refs).some(ref=>ref.kind==='CASE_REVIEW'&&ref.result_id===calculation.calculation_id&&ref.fragment_id===item.fragmentId)||
    !array(receipt.specialtyConfiguration).some(row=>row.kind===calculation.kind&&row.id===calculation.calculation_id&&row.checkId===check.check_id&&row.state==='BOUND')||
    !array(calculation.references).length||!array(result.review?.checks).some(row=>row.check_id===check.check_id&&row.all_necessary_supported===true))return null;
  return calculation;
}

function sourcesFor(result,record,candidates=[],supplements=[]){
  const refs=[],seen=new Set();
  function add(ref,kind,reason){
    const source=ref.verification?.source||ref;
    const locator=source.locator||ref.locator||{};
    const location=locator.location||{};
    const quote=source.quote||source.text||ref.quote||'';
    const title=ref.identity?.name||ref.identity?.public_case_label||source.title||source.path||source.document_id||ref.title||'未匹配材料';
    const material=identifyMaterial(record,source)||identifyMaterial(record,ref);
    const page=referencePage(ref);
    const position=location.position||(typeof locator.location==='string'?locator.location:null)||locator.text||source.location||ref.identity?.provision||'回执出处';
    const key=JSON.stringify([kind,material||title,page,position,quote]);
    if(seen.has(key))return;seen.add(key);
    refs.push({id:ref.citation_id||`${kind}-${refs.length+1}`,kind,material,title,page,position:String(position),quote:String(quote),reason:[reason||ref.reason,!quote&&ref.anchor?.quote?'文书所引内容：'+ref.anchor.quote:''].filter(Boolean).join(' · '),risk:ref.relation?ref.relation!=='SUPPORT':ref.status==='CANDIDATE_ONLY'||kind!=='evidence'&&ref.status!=='SOURCE_LINKED',source:ref});
  }
  for(const claim of array(result.evidence?.claims))for(const ref of array(claim.references))add(ref,'evidence',claim.reason);
  for(const ref of supplements)add(ref,'evidence','自动补核引用');
  for(const check of array(result.review?.checks))for(const source of array(check.sources))for(const ref of array(source.references))add(ref,'evidence',source.reason||check.reason||source.verdict);
  for(const ref of array(result.legal_references?.items))add(ref,ref.kind==='case'?'case':'law',label(ref.verification?.source_status||ref.status));
  for(const ref of candidates)add({...ref,status:'CANDIDATE_ONLY'},'evidence','首轮召回候选，需核对原文。');
  return refs;
}

function coverageFor(item,caseReview,singleFragment=false){
  const result=item.harnessResult||{},coverage=result.review?.coverage||{},claims=array(result.evidence?.claims),explicit=array(result.legal_references?.items);
  const facts=coverage.facts?.status||result.evidence?.summary?.status||result.evidence?.run_status;
  const conflicts=array(caseReview?.conflicts);
  const ids=new Set(array(result.review?.checks).map(row=>row.check_id));
  // 旧回执只有单段、单项计算时，可以沿用原有的文书级覆盖摘要。
  const calculations=array(caseReview?.calculations).filter(row=>ids.has(row.target_check_id)||
    singleFragment&&!row.target_check_id&&caseReview.calculations.length===1);
  const procedural=result.review?.first_instance||result.review?.appeal_comparison||result.review?.arbitration;
  return [
    ['事实与证据',label(facts),`${claims.length} 项事实核对`],
    ['跨材料一致性',label(procedural?.status||caseReview?.status),procedural?`${array(procedural.checks).length} 项专项文书对照`:`${conflicts.length} 项全案冲突`],
    ['期限复算',label(calculations.find(row=>/deadline|期限/i.test(JSON.stringify(row)))?.status||'NOT_REQUESTED'),'以实际回执中的专项计算为准'],
    ['金额复算',label(calculations.find(row=>['sale_balance','loan_balance','loan_interest'].includes(row.kind)||/amount|interest|金额|利息/i.test(JSON.stringify(row)))?.status||'NOT_REQUESTED'),'以实际回执中的专项计算为准'],
    ['法条引证与适用',label(coverage.statutes?.status||result.legal_references?.status),`${explicit.filter(ref=>ref.kind!=='case').length} 处明确法条引证`],
    ['要件涵摄与攻防',label(coverage.reasoning?.status||'NOT_REQUESTED'),'当前片段要件专项'],
    ['明确案例引证',label(coverage.cases?.explicit_reference_status||'NOT_REQUESTED'),`${explicit.filter(ref=>ref.kind==='case').length} 处明确案例引证`],
    ['争点类案比较',label(coverage.cases?.status||'NOT_REQUESTED'),'独立类案比较执行状态'],
  ];
}

export function summarizeCoverage(items){
  return (items.find(item=>item.coverage?.length)?.coverage||[]).map(([name],index)=>{
    const states=items.map(item=>item.coverage?.[index]?.[1]).filter(Boolean);
    const counts=states.reduce((summary,status)=>({...summary,[status]:(summary[status]||0)+1}),{});
    return [name,Object.entries(counts).map(([status,count])=>`${count} 项${status}`).join(' · ')];
  });
}

// 已保存案卷中的覆盖摘要是展示字段。重新打开时按原回执恢复枚举含义。
export function restoreCoverage(record){
  if(!record.harnessCoverage?.length||!record.items.some(item=>item.harnessResult?.evidence?.summary?.status==='ALL_SUPPORTED'))return record;
  const items=record.items.map(item=>item.harnessResult?.evidence?.summary?.status==='ALL_SUPPORTED'
    ?{...item,coverage:coverageFor(item,record.harnessReceipts?.[item.docId]?.caseReview,
      record.items.filter(row=>row.docId===item.docId).length===1)}:item);
  return {...record,items,harnessCoverage:summarizeCoverage(items)};
}

function relatedCaseFindings(report,checkIds,fragmentId){
  const matches=ids=>array(ids).some(id=>checkIds.has(id));
  const events=array(report?.events).filter(row=>matches(row.check_ids));
  const eventIds=new Set(events.map(row=>row.event_id));
  const conflicts=[...array(report?.conflicts),...array(report?.professional_conflicts)].filter(row=>matches(row.check_ids)||eventIds.has(row.event_id)||
    array(row.event_ids).some(id=>eventIds.has(id)));
  const calculations=array(report?.calculations).filter(row=>checkIds.has(row.target_check_id)||matches(row.check_ids));
  const issues=array(report?.issues).filter(row=>matches(row.check_ids));
  const facts=array(report?.facts).filter(row=>checkIds.has(row.check_id));
  const limitations=array(report?.limitations).filter(row=>checkIds.has(row.check_id)||row.fragment_id===fragmentId||array(row.fragment_ids).includes(fragmentId));
  return {events,conflicts,calculations,issues,facts,limitations};
}

function unchangedCaseFindings(previous,current,result,fragmentId){
  if(!previous||!current||current.status==='INVALID')return false;
  const checkIds=new Set(array(result.review?.checks).map(row=>row.check_id).filter(Boolean));
  const findings=relatedCaseFindings(current,checkIds,fragmentId);
  return !findings.conflicts.length&&!findings.limitations.length&&findings.events.every(row=>row.status==='VERIFIED')&&
    findings.facts.every(row=>row.status==='VERIFIED')&&findings.issues.every(row=>row.status==='COMPLETE')&&
    findings.calculations.every(row=>row.status==='SUPPORTED')&&sameValue(relatedCaseFindings(previous,checkIds,fragmentId),findings);
}

function restoreCaseDetails(result,previous,receipt,prior,fragment){
  // 历史回执只存检索状态。对同一工作稿、索引和片段，沿用上轮已显示的候选及详情。
  if(receipt.reuse?.audit_only!==true||receipt.reuse.source_run_id!==prior?.historyRunId||
    receipt.reuse.reasons?.[fragment]!=='SAME_INPUT_COMPLETED_FRAGMENT'||
    receipt.scope?.index_generation!==prior.scope?.index_generation||
    !result.run_id||previous?.harnessResult?.run_id!==result.run_id)return result;
  const issues=result.review?.issues;
  if(!issues?.length)return result;
  const old=array(previous.harnessResult.review?.issues);
  return {...result,review:{...result.review,issues:issues.map(issue=>{
    const summary=issue.case_comparison;
    if(summary?.history_scope!=='SOURCE_CONTENT_OMITTED')return issue;
    const matches=old.filter(row=>row.issue_id===issue.issue_id&&row.case_comparison?.issue_id===issue.issue_id&&
      row.case_comparison.status===summary.status&&row.case_comparison.search_status===summary.search_status);
    return matches.length===1?{...issue,case_comparison:matches[0].case_comparison}:issue;
  })}};
}

export function importHarnessReceipt(receipt,record,documentId,expectedHash,{inheritAudits=false}={}){
  if(!Array.isArray(receipt?.items)||!receipt.items.length)throw new Error('请选择 document_review 生成的 final.json 核验回执。');
  const document=record.documents?.find(row=>row.id===documentId);
  const hash=expectedHash||document?.sha256;
  if(hash&&receipt.document?.sha256!==hash)throw new Error('核验回执与当前待核文书的 SHA-256 不一致，请选择正确的核验结果。');
  const claimReview=receipt.claim_review;
  if((document?.claimEdits||claimReview?.binding?.edit_digest)&&(claimReview?.binding?.edit_revision!==document?.claimEdits?.revision||claimReview?.binding?.edit_digest!==document?.claimEdits?.digest))
    throw new Error('核验回执未绑定当前人工主张编辑，请重新准备并核验。');
  if(claimReview&&(claimReview.schema_version!==1||claimReview.binding?.document_version!==receipt.document?.sha256||
    claimReview.binding?.index_generation!==receipt.scope?.index_generation||!Array.isArray(claimReview.checks)||
    new Set(claimReview.checks.map(row=>row.check_id)).size!==claimReview.checks.length||
    claimReview.checks.some(row=>!row.check_id||typeof row.binding!=='string'||!Array.isArray(row.anchors)||!Array.isArray(row.source_results))))
    throw new Error('主张级核验回执的身份或结构无效。');
  const ids=new Set();
  let nextReviewNumber=document?.nextReviewNumber;
  const rows=receipt.items.map((row,index)=>{
    const fragment=String(row.fragment_id||`fragment-${index}`),text=String(row.text||'').trim();
    const itemId=`${documentId}:${fragment}`;
    const previous=record.items.find(item=>item.id===itemId&&item.text===text);
    const result=restoreCaseDetails(row.result||{},previous,receipt,record.harnessReceipts?.[documentId],fragment);
    if(!text||!result.conclusion?.status)throw new Error(`第 ${index+1} 项缺少正文或核验结论。`);
    if(ids.has(fragment))throw new Error('核验回执存在重复主张标识。');ids.add(fragment);
    const claims=array(result.evidence?.claims),incomplete=incompleteResult(result);
    const reasons=[...executionProblems(result),...claims.flatMap(claim=>[claim.reason,...array(claim.missing).map(value=>typeof value==='string'?value:(value.reason||value.statement||''))])].filter(Boolean);
    const position=row.position;
    const reviewNumber=nextReviewNumber!=null?(previous?.reviewNumber||nextReviewNumber++):undefined;
    const status=incomplete&&!authorizationOnly(result)?'missing':'review';
    const supplements=array(claimReview?.checks).filter(check=>check.fragment_id===fragment).flatMap(check=>array(check.supplement?.references));
    const item={id:itemId,fragmentId:fragment,docId:documentId,title:claims[0]?.statement||`第 ${index+1} 项核验`,section:position?.heading||'文书核验项',text,originalText:previous?.originalText||text,status,refs:sourcesFor(result,record,array(receipt.initial_candidates?.[fragment]),supplements),reason:reasons.join('；')||(incomplete?'智能深度核验未完成，请确认缺口。':label(result.conclusion.status)),harnessResult:result,locator:position,...(reviewNumber?{reviewNumber}:{}),...(previous?.note?{note:previous.note}:{})};
    const reuseReason=receipt.reuse?.reasons?.[fragment];
    const resolved=resolvedSaleCalculation({claimReview,caseReview:receipt.case_review,specialtyConfiguration:receipt.specialty_configuration},item);
    if(resolved)item.reason=resolved.reason;
    const refIdentity=ref=>[ref.id,ref.kind,ref.material,ref.title,ref.page,ref.position,ref.quote,ref.risk];
    const historical=previous?.harnessResult?.run_id&&previous.harnessResult.run_id===result.run_id&&
      receipt.reuse?.source_run_id===record.harnessReceipts?.[documentId]?.historyRunId;
    const closedReuse=historical&&reuseReason==='CURRENT_CLOSED_DEPENDENCIES_AND_REFERENCES_MATCH';
    const resumed=historical&&reuseReason==='SAME_INPUT_COMPLETED_FRAGMENT'||closedReuse&&
      sameValue(array(previous.refs).map(refIdentity),item.refs.map(refIdentity))&&
      unchangedCaseFindings(record.harnessReceipts?.[documentId]?.caseReview,receipt.case_review,result,fragment);
    if(closedReuse&&!resumed)item.reason='本轮关联依据或全案核验结果已变化，请重新确认。';
    const updated=resumed?{...previous,...item,status:previous.status,reason:previous.reason||item.reason}:item;
    return {...updated,coverage:coverageFor(updated,receipt.case_review,receipt.items.length===1)};
  });
  const allItems=record.items.filter(item=>item.docId!==documentId).concat(rows);
  const coverage=summarizeCoverage(allItems);
  const priorReceipt=record.harnessReceipts?.[documentId];
  const claimDecisions=claimReview&&receipt.history_run_id===priorReceipt?.historyRunId&&sameValue(claimReview,priorReceipt?.claimReview)?{...priorReceipt.claimDecisions}:{};
  for(const decision of inheritAudits?array(receipt.inherited_claim_decisions):[]){
    const claim=claimReview?.checks.find(row=>row.check_id===decision.checkId);
    if(claim?.status==='SUPPORTED'&&claim.binding===decision.claimBinding&&decision.run_id===receipt.history_run_id&&decision.decision==='CONFIRMED'&&decision.targetType==='CLAIM'&&decision.decision_id&&decision.inheritedFrom){
      claimDecisions[claim.check_id]={decisionId:decision.decision_id,runId:decision.run_id,claimBinding:decision.claimBinding,decision:decision.decision,reason:decision.reason};
    }
  }
  const summary={document:receipt.document,scope:receipt.scope,snapshot:receipt.snapshot,coverage:receipt.coverage,caseReview:receipt.case_review,reviewPlan:receipt.review_plan,specialtyConfiguration:receipt.specialty_configuration||[],limitations:receipt.limitations||[],historyRunId:receipt.history_run_id,
    ...(receipt.recheck!=null?{recheck:receipt.recheck}:{}),
    ...(receipt.reuse?.claimSelection?{reuse:receipt.reuse}:{}),
    ...(claimReview?{claimReview,claimDecisions,fieldDecisions:receipt.history_run_id===priorReceipt?.historyRunId&&sameValue(claimReview,priorReceipt?.claimReview)?priorReceipt?.fieldDecisions||{}:{}}:{})};
  return {...record,items:allItems,...(record.documents?{documents:record.documents.map(doc=>doc.id===documentId?{
    ...doc,...(nextReviewNumber!=null?{nextReviewNumber}:{}),phase:receipt.summary?.complete===false?'awaiting':'complete',evidenceScopeStale:false,
  }:doc)}:{}),harnessCoverage:coverage,harnessReceipts:{...record.harnessReceipts,[documentId]:summary}};
}
