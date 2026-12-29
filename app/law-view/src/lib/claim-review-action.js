import {executionProblems,reviewDisplayMessage} from './harness.js';
import {evidenceConflict} from './review.js';

export function claimExecutionLabel(claim){
  if(claim.supplement?.assessment_complete)return '已自动补核';
  if(claim.reason==='CLAIM_SCOPE_DIFFERENT'&&claim.alignment?.relation==='NONE')return '已比对 · 范围不一致';
  if(claim.dispatch_state==='ORDINARY_EXECUTED')return claim.alignment?.reused?'已复用比对结果':'普通核验 · 已执行';
  if(claim.dispatch_state==='APPROVED_EXECUTED')return '已批准 · 已执行';
  if(claim.dispatch_state==='NOT_EXECUTED')return '未执行';
  return claim.approval_state==='APPROVED'?'已批准检查':'普通核验';
}

export function interruption(result){
  if(result?.conclusion?.status!=='INCOMPLETE')return null;
  return {id:'resume',label:'继续核验',statusLabel:'核验中断',category:'incomplete',
    reason:executionProblems(result).join('、')||reviewDisplayMessage(result.error)||'上次核验未能返回完整结果。',
    hint:'继续当前文书的未完成部分，保留有效结果。'};
}

// 主张与同段证据分开判断。同段反证提示核对，不替主张签发结论。
const releaseGaps={
  CONTEXT_ONLY:'这段文字可能只提供上下文，请核对是否需要单独核验。',
  DUPLICATE_OCCURRENCE:'这项表述可能与其他主张重复，请核对原文位置。',
  WRONG_CATEGORY:'两次拆解对主张类型的判断不同，请核对分类。',
  INCOMPLETE_SCOPE:'摘录可能缺少前提或限定语，请核对完整原句。',
  SEMANTIC_CONFLICT:'两次拆解对原文含义的判断不一致，请核对陈述主体、条件及肯否。',
  INSUFFICIENT_SOURCE:'还不能确定核验这项主张需要哪些依据。',
  ANCHOR_NOT_CONFIRMED:'复核结果未能逐字定位到同一处原文，请核对摘录范围。',
  UNRESOLVED_ATTRIBUTES_OR_DEPENDENCY:'已定位原文，陈述属性、必要来源或前提尚未通过独立复核。'
};
export function claimReviewAction(claim,result,confirmed=false,refs=[]){
  const sources=claim.source_results||[];
  const reason=claim.reason==='D5_CHECK_NOT_RELEASED'&&Object.hasOwn(releaseGaps,claim.release_gap)?
    releaseGaps[claim.release_gap]:reviewDisplayMessage(claim.reason);
  const unexecuted=claim.dispatch_state==='NOT_EXECUTED';
  const prepare={id:'prepare',label:'核对主张',category:'incomplete',statusLabel:'主张待核对',reason};
  if(confirmed)return {id:'reopen',label:'撤销本项确认'};
  if(claim.reason==='D5_CHECK_NOT_RELEASED'||claim.reason==='CLAIM_NOT_MAPPED'||!claim.fragment_id){
    return {...prepare,reason:reason||'这项主张尚未定位到原文。',
      hint:claim.reason==='D5_CHECK_NOT_RELEASED'?'请先核对拆解范围，联网后可重试未闭合批次。':'请先核对主张与原文的对应位置。'};
  }
  const interrupted=interruption(result);
  if(interrupted&&(unexecuted||claim.status==='INCOMPLETE'))return interrupted;
  if(result?.conclusion?.status==='INVALID_INPUT'||claim.alignment?.blocked||
    ['CLAIM_SCOPE_DIFFERENT','RESULT_MAPPING_AMBIGUOUS','CLAIM_CANDIDATE_PENDING'].includes(claim.reason))return prepare;
  if(['CHECK_REVALIDATION_FAILED','REFERENCE_REVALIDATION_FAILED'].includes(claim.reason)){
    return {id:'recheck',label:'定向重核',category:'incomplete',statusLabel:'原结果已失效',reason,hint:'先查看影响范围，确认后再核验。'};
  }
  const rows=result?.evidence?.claims||[];
  const evidence=refs.filter(ref=>ref.kind==='evidence'&&ref.source?.status!=='CANDIDATE_ONLY');
  const conflict=claim.status==='CONTRADICTED'||sources.some(source=>source.status==='CONTRADICTED');
  const segmentConflict=unexecuted&&(evidenceConflict(result)||evidence.some(ref=>ref.source?.relation==='OPPOSE'));
  if(conflict||segmentConflict){
    const targetMissing=sources.some(source=>source.required&&source.reason==='PROCEDURE_TARGET_NOT_UNIQUELY_LOCATED');
    return {id:'compare',label:'查看冲突',category:'conflict',statusLabel:conflict?'存在冲突':'同段有反证',
      hint:targetMissing?'尚未唯一定位回应对象，请对照原诉请或原审文书。':undefined,
      reason:conflict?reason||'核验依据之间存在冲突。':'本段存在相反证据，请核对是否涉及本项主张。'};
  }
  if(claim.status==='MISSING_EVIDENCE'||claim.reason==='CLAIM_SUPPLEMENT_GAP'||sources.some(source=>source.required&&source.source_kind==='CASE_EVIDENCE'&&source.status==='MISSING_EVIDENCE')){
    return {id:'supplement',label:'补充凭证',category:'missing',reason:reason||'这项主张缺少必要的案内证据。'};
  }
  if(!unexecuted&&claim.status==='SUPPORTED'&&sources.every(source=>!source.required||source.status==='SUPPORTED')){
    return {id:'confirm',label:'确认本项，继续下一项',category:'supported',hint:'确认后自动继续当前范围的待处理事项。'};
  }
  if(claim.reason==='LEGAL_APPLICATION_REVIEW'||sources.some(s=>s.required&&['STATUTE','PRECEDENT'].includes(s.source_kind)&&s.status!=='SUPPORTED')||
      ['E-LAW','E-CASE'].includes(claim.element_type)&&refs.some(r=>['law','case'].includes(r.kind))){
    return {id:'legal',label:claim.reason==='LEGAL_APPLICATION_REVIEW'?'查看引文出处':'查看法源',category:'legal',reason};
  }
  const support=evidence.some(ref=>ref.source?.relation==='SUPPORT')||rows.some(row=>['SUPPORTED','PARTIAL'].includes(row.verdict));
  if(support||['CLAIM_PARTIAL_MATCH','CLAIM_SUPPLEMENT_REVIEW'].includes(claim.reason)||evidence.length&&!unexecuted){
    return {id:'compare',label:'核对证据',category:'review',statusLabel:unexecuted?'证据待核对':undefined,
      reason:unexecuted&&claim.reason==='CLAIM_RESULT_MISSING'?'本段已有证据，尚未确定能否支持这项主张的完整表述。':reason};
  }
  if(evidence.length||rows.some(row=>row.verdict==='NOT_FOUND')){
    return {id:'compare',label:'查看证据缺口',category:'review',statusLabel:'证据待核对',
      reason:'本段尚未找到直接支持这项主张的证据，请核对已有材料。'};
  }
  return prepare;
}
