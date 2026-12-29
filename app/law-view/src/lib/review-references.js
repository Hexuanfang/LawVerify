import { referenceMark, referenceRisk } from './review.js';

export const isLegalKind=kind=>kind==='law'||kind==='case';

// 页签只限定展示范围。保留原始引用 ID，整句确认仍须检查两个页签。
export function referenceScope(refs,kind){
  return refs.filter(ref=>isLegalKind(ref.kind)===isLegalKind(kind));
}

export function evidenceLabel(ref){
  if(ref.source?.status==='CANDIDATE_ONLY')return '候选材料';
  return {OPPOSE:'反证',SUPPORT:'支持证据',CONTEXT:'背景材料'}[ref.source?.relation]||'关联证据';
}

export function claimReferences(refs,claim){
  const ids=new Set((claim.source_results||[]).flatMap(source=>source.reference_ids||[]));
  for(const ref of claim.supplement?.references||[])if(ref.evidence_id)ids.add(ref.evidence_id);
  const citations=new Set((claim.result_refs||[]).filter(ref=>ref.kind==='LEGAL_REFERENCE').map(ref=>ref.result_id));
  const direct=[],segment=[],candidates=[],legal=[];
  for(const ref of refs){
    if(isLegalKind(ref.kind)){
      if(ids.has(ref.id)||citations.has(ref.id))legal.push(ref);
    }else if(ref.source?.status==='CANDIDATE_ONLY')candidates.push(ref);
    else if(ids.has(ref.id)||ref.source?.evidence_id&&ids.has(ref.source.evidence_id))direct.push(ref);
    else segment.push(ref);
  }
  const oppositionFirst=(a,b)=>Number(b.source?.relation==='OPPOSE')-Number(a.source?.relation==='OPPOSE');
  return {direct:direct.sort(oppositionFirst),segment:segment.sort(oppositionFirst),candidates,legal};
}

export function nextCitation(item){
  const next=item.refs.find(ref=>!referenceMark(item,ref)&&ref.source?.relation==='OPPOSE')||
    item.refs.find(ref=>!referenceMark(item,ref)&&referenceRisk(item,ref))||
    item.refs.find(ref=>!referenceMark(item,ref))||item.refs.find(ref=>referenceRisk(item,ref))||item.refs[0];
  return next?{kind:next.kind,refId:next.id}:null;
}
