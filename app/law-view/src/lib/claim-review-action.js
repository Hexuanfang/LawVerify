import {reviewDisplayMessage} from './harness.js';

export function claimExecutionLabel(claim){
  if(claim.supplement?.assessment_complete)return '已自动补核';
  if(claim.dispatch_state==='ORDINARY_EXECUTED')return claim.alignment?.reused?'已复用比对结果':'普通核验 · 已执行';
  if(claim.dispatch_state==='APPROVED_EXECUTED')return '已批准 · 已执行';
  if(claim.dispatch_state==='NOT_EXECUTED')return '未执行';
  return claim.approval_state==='APPROVED'?'已批准检查':'普通核验';
}

// 按独立主张的实际执行情况分流。段落返回、批准范围均不代表主张已核实。
export function claimReviewAction(claim,result,confirmed=false){
  const sources=claim.source_results||[];
  const reason=reviewDisplayMessage(claim.reason);
  const unexecuted=claim.dispatch_state==='NOT_EXECUTED';
  if(confirmed)return {id:'reopen',label:'撤销本项确认'};
  if(claim.reason==='D5_CHECK_NOT_RELEASED'||claim.reason==='CLAIM_NOT_MAPPED'||!claim.fragment_id){
    return {id:'prepare',label:'核对主张',reason:reason||'这项主张尚未定位到原文。',
      hint:claim.reason==='D5_CHECK_NOT_RELEASED'?'请先核对拆解范围，联网后可重试未闭合批次。':'请先核对主张与原文的对应位置。'};
  }
  if(claim.status==='CONTRADICTED'||sources.some(source=>source.status==='CONTRADICTED')){
    return {id:'edit',label:'修订本句',reason:reason||'核验依据之间存在冲突。'};
  }
  if(claim.status==='MISSING_EVIDENCE'||sources.some(source=>source.required&&source.source_kind==='CASE_EVIDENCE'&&source.status==='MISSING_EVIDENCE')){
    return {id:'supplement',label:'补充凭证',reason:reason||'这项主张缺少必要的案内证据。'};
  }
  if(claim.status==='INCOMPLETE'||(unexecuted&&['INCOMPLETE','INVALID_INPUT'].includes(result?.conclusion?.status))||
     ['CHECK_REVALIDATION_FAILED','REFERENCE_REVALIDATION_FAILED','MODEL_OUTPUT_INCOMPLETE','NETWORK_ERROR','UNPROCESSED_FRAGMENT'].includes(claim.reason)){
    return {id:'retry',label:'重试核验',reason:reviewDisplayMessage(result?.error)||reason||'上次核验未能返回完整结果。'};
  }
  if(claim.reason==='CLAIM_SUPPLEMENT_GAP')return {id:'supplement',label:'补充凭证',reason};
  if(['LEGAL_APPLICATION_REVIEW','CLAIM_PARTIAL_MATCH','CLAIM_SUPPLEMENT_REVIEW'].includes(claim.reason)){
    return {id:'compare',label:claim.reason==='LEGAL_APPLICATION_REVIEW'?'查看引文出处':'对照关联证据',reason};
  }
  if(['CLAIM_SCOPE_DIFFERENT','RESULT_MAPPING_AMBIGUOUS','CLAIM_CANDIDATE_PENDING'].includes(claim.reason)){
    return {id:'prepare',label:'核对主张',reason};
  }
  if(claim.reason==='CLAIM_ALIGNMENT_INCOMPLETE')return {id:'retry',label:'重试核验',reason};
  if(claim.alignment?.blocked)return {id:'prepare',label:'返回核对主张',reason:reason||'核验已暂停，请检查账户和费用上限。'};
  if(unexecuted){
    const sameQuote=claim.reason==='CLAIM_RESULT_MISSING'&&result?.evidence?.claims?.some(row=>
      row.quote&&claim.anchors?.some(anchor=>anchor.quote===row.quote)&&row.statement&&row.statement!==claim.statement);
    return {id:'complete',label:'补充核验',reason:sameQuote?
      '段落已核验，但返回的表述与本项主张不同，系统未能确认二者一一对应。':reason||'本项尚未单独核验。',
      hint:'先查看影响范围，确认后再核验。'};
  }
  if(claim.status==='SUPPORTED'&&sources.every(source=>!source.required||source.status==='SUPPORTED')){
    return {id:'confirm',label:'确认本项，继续下一项',hint:'确认后自动继续当前范围的待处理事项。'};
  }
  return {id:'recheck',label:'定向重核',reason,hint:'先查看影响范围，确认后再核验。'};
}
