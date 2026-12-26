export function pendingEditReview(record,document){
  const ledger=document?.claimEdits,receipt=record.harnessReceipts?.[document?.id];
  return Boolean(ledger?.revision&&receipt&&Object.keys(receipt).length&&(receipt.claimReview?.binding?.edit_digest!==ledger.digest||
    document.phase==='awaiting'&&receipt.reuse?.claimSelection?.edit_revision===ledger.revision));
}

export function claimTitle(document,row){
  const id=row.candidate_id||row.check_id,binding=row.claim?.binding||row.binding;
  const title=document?.claimTitles?.[id];
  return title?.binding===binding&&title?.title?title.title:row.statement;
}

export function firstAffectedReview(record,documentId,receipt){
  const scope=receipt.reuse?.claimSelection;
  if(!scope)return null;
  const affected=new Set(scope.affected_check_ids||[]);
  const claims=receipt.claim_review?.checks||[];
  const items=record.items.filter(item=>item.docId===documentId);
  const pending=claims.find(claim=>affected.has(claim.check_id)&&claim.fragment_id&&items.some(item=>item.fragmentId===claim.fragment_id));
  if(pending)return {itemId:items.find(item=>item.fragmentId===pending.fragment_id).id,claimId:pending.check_id};
  const rerun=new Set(scope.executed_fragment_ids||scope.rerun_fragment_ids||[]);
  const item=items.find(row=>rerun.has(row.fragmentId));
  return item?{itemId:item.id,claimId:null}:null;
}
