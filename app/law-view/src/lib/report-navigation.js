import { closed } from './review.js';
import { sourceCoverageReady } from './harness.js';

export function reportGateTarget(record,rows,claimRows,index,native){
  const docTarget=(row,stage)=>row?{documentId:row.document.id,stage}:null;
  const invalid=rows.find(({document,stale})=>{
    const receipt=record.harnessReceipts?.[document.id],hash=document.workingFile?.hash||document.workingFileId||document.file?.hash||document.sha256;
    return stale||native&&(!hash||receipt?.document?.sha256!==hash||!receipt?.scope?.index_generation);
  });
  if(index===0||invalid)return docTarget(invalid||rows[0],4);
  if(index===1){
    const row=rows.find(({document})=>!sourceCoverageReady(record.harnessReceipts?.[document.id]))||rows[0];
    if(!row)return null;
    const receipt=record.harnessReceipts?.[row.document.id],items=row.items||[];
    const gaps=receipt?.recheck?.uncovered;
    if(Array.isArray(gaps)&&gaps.length){
      const fragments=gaps[0]?.fragment_ids;
      if(Array.isArray(fragments)&&fragments.length===1){
        const anchored=items.filter(item=>item.fragmentId===fragments[0]);
        if(anchored.length===1)return {documentId:row.document.id,stage:5,itemId:anchored[0].id,claimId:''};
      }
      return docTarget(row,3);
    }
    for(const diagnostic of receipt?.claimReview?.diagnostics||[]){
      const claim=receipt.claimReview.checks?.find(value=>value.check_id===diagnostic.check_id);
      const quotes=(diagnostic.anchor_refs||[]).filter(anchor=>!anchor.origin||anchor.origin==='WORKING_DOCUMENT').map(anchor=>anchor.quote?.trim()).filter(Boolean);
      const anchored=claim?.fragment_id?items.filter(item=>item.fragmentId===claim.fragment_id):quotes.length?items.filter(item=>quotes.every(quote=>item.text?.includes(quote))):[];
      if(anchored.length===1)return {documentId:row.document.id,stage:5,itemId:anchored[0].id,claimId:''};
    }
    return docTarget(row,3);
  }
  if(index===2||index===3){
    if(index===2)for(const row of rows){
      if(row.stale)continue;
      const receipt=record.harnessReceipts?.[row.document.id];
      const conflict=[...(receipt?.caseReview?.professional_conflicts||[]),...(receipt?.caseReview?.conflicts||[])][0];
      const pending=receipt?.specialtyConfiguration?.find(item=>!['BOUND','NOT_REQUESTED'].includes(item.state));
      if(!conflict&&!pending)continue;
      const key=conflict?.check_ids?.[0]||pending?.checkId;
      const claim=receipt.claimReview?.checks?.find(item=>item.check_id===key);
      const matches=claim?row.items.filter(item=>item.fragmentId===claim.fragment_id):[];
      return matches.length===1?{documentId:row.document.id,stage:5,itemId:matches[0].id,claimId:key}:docTarget(row,3);
    }
    const row=claimRows.find(row=>!row.stale&&(index===2?row.claim.status!=='SUPPORTED':!row.confirmed));
    if(row){const item=record.items.find(item=>item.docId===row.doc.id&&item.fragmentId===row.claim.fragment_id);return {documentId:row.doc.id,stage:item?5:3,itemId:item?.id,claimId:row.claim.check_id};}
    const missing=rows.find(({document})=>record.harnessReceipts?.[document.id]?.claimReview?.status!=='COMPLETE'&&record.harnessReceipts?.[document.id]?.claimReview);
    return docTarget(missing||rows[0],3);
  }
  const pending=rows.find(row=>!row.items.length||row.items.some(item=>!closed(item)));
  const item=pending?.items.find(item=>!closed(item));
  return pending?{documentId:pending.document.id,stage:item?5:4,itemId:item?.id,claimId:''}:docTarget(rows[0],5);
}
