import { workspace } from './native.js';

export async function reviewHistoryList(caseId,documentId){
  const rows=await workspace('listEvidenceReviews',{caseId,review:{documentId}});
  if(!Array.isArray(rows))throw new Error('无法读取历次核验列表。');
  return rows.filter(row=>row&&typeof row.run_id==='string'&&
    (row.document_id===documentId||row.status==='INVALID'&&!row.document_id));
}

function validRows(rows){
  return Array.isArray(rows)&&rows.every(row=>row&&typeof row==='object'&&!Array.isArray(row));
}

export async function reviewHistoryDetail(caseId,documentId,summary){
  if(summary.status==='INVALID'||summary.document_id!==documentId)throw new Error('该轮回执不可用。');
  const data=await workspace('getEvidenceReview',{caseId,review:{runId:summary.run_id}});
  const claims=data?.receipt?.claim_review?.checks??[];
  if(!data||data.case_id!==caseId||data.document_id!==documentId||data.run_id!==summary.run_id||
      data.revision!==summary.revision||data.status!==summary.status||data.document_sha256!==summary.document_sha256||
      data.receipt?.document?.sha256!==summary.document_sha256||!validRows(data.receipt?.items)||
      !validRows(claims)||claims.some(claim=>!validRows(claim.anchors??[]))){
    throw new Error('核验历史与当前所选文书或轮次不符，请重新打开列表。');
  }
  return data;
}

export function historySources(record,claim){
  const fragment=record.receipt.items.find(item=>item.fragment_id===claim.fragment_id);
  const evidence=fragment?.result?.evidence?.claims||[];
  const results=(claim.result_refs||[]).filter(ref=>ref.fragment_id===claim.fragment_id);
  const evidenceIds=new Set(results.filter(ref=>ref.kind==='EVIDENCE_CLAIM').map(ref=>ref.result_id));
  const sourceIds=new Set((claim.source_results||[]).flatMap(row=>row.reference_ids||[]));
  const references=evidence.flatMap(row=>(row.references||[]).filter(ref=>evidenceIds.has(row.claim_id)||sourceIds.has(ref.evidence_id)));
  if(Array.isArray(claim.supplement?.references))references.push(...claim.supplement.references);
  const legalIds=new Set(results.filter(ref=>ref.kind==='LEGAL_REFERENCE').map(ref=>ref.result_id));
  const legal=(fragment?.result?.legal_references?.items||[]).filter(ref=>legalIds.has(ref.citation_id)||sourceIds.has(ref.citation_id));
  return {references,legal};
}

// 仅比较同一稿件、同一检查项及相同原文锚点。来源和人工意见是对照内容，不能用作匹配键。
function identity(record,claim){
  if(!record.document_sha256||!claim.check_id||!claim.statement||!Array.isArray(claim.anchors)||!claim.anchors.length||
      claim.anchors.some(anchor=>!anchor))return null;
  const anchors=claim.anchors.map(a=>[a.origin,a.block_id,a.attachment_id,a.attachment_region_id,a.start,a.end,a.quote]);
  if(anchors.some(([origin,block,attachment,,start,end,quote])=>!origin||(!block&&!attachment)||
      !Number.isInteger(start)||!Number.isInteger(end)||start<0||end<=start||!quote))return null;
  return JSON.stringify([record.document_sha256,claim.check_id,claim.statement,claim.element_type,
    claim.speaker,claim.polarity,claim.modality,anchors]);
}

export function compareReviewHistory(previous,current){
  const left=previous.receipt.claim_review?.checks||[],right=current.receipt.claim_review?.checks||[];
  if(previous.case_id!==current.case_id||previous.document_id!==current.document_id)throw new Error('不能比较不同文书的核验记录。');
  const pairs=new Map(),unmatched=[];
  for(const [record,claims,side] of [[previous,left,'previous'],[current,right,'current']]){
    for(const claim of claims){
      const key=identity(record,claim);
      if(!key){unmatched.push({[side]:claim});continue;}
      if(!pairs.has(key))pairs.set(key,{previous:[],current:[]});
      pairs.get(key)[side].push(claim);
    }
  }
  const matched=[];
  for(const pair of pairs.values()){
    if(pair.previous.length===1&&pair.current.length===1){
      matched.push({previous:pair.previous[0],current:pair.current[0]});
    }else{
      for(const side of ['previous','current'])for(const claim of pair[side])unmatched.push({[side]:claim});
    }
  }
  return {matched,unmatched};
}
