import { needsSupply } from './review.js';
import { supplementTaskState, taskLocation } from './supplement-tasks.js';
import { pendingEditReview } from './claim-adjustment.js';
import { isReviewTarget } from './harness.js';

export const auditLabels={REVIEW_CONFLICT:'反证',SUPPLEMENT:'待补证',REVERIFY:'待重核',REVIEW:'待复核'};

// 同一段可能有多个主张，禁止按段落顺序或相似正文推断操作对象。
export function auditTasks(record){
  const result=[];
  const items=new Map(record.items.map(item=>[item.id,item]));
  for(const document of record.documents){
    if(!isReviewTarget(document))continue;
    const receipt=record.harnessReceipts?.[document.id];
    const tasks=receipt?.recheck?.tasks;
    if(!Array.isArray(tasks))continue;
    const checks=new Map((receipt.claimReview?.checks||[]).map(row=>[row.check_id,row]));
    const stale=Boolean(document.evidenceScopeStale||pendingEditReview(record,document)||
      (document.workingFile?.hash||document.workingFileId||document.file?.hash||document.sha256||receipt.document?.sha256)!==receipt.document?.sha256);
    const counts=new Map();
    for(const task of tasks)counts.set(task?.check_id,(counts.get(task?.check_id)||0)+1);
    const seen=new Set();
    for(const task of tasks){
      if(!task?.check_id||seen.has(task.check_id)||!Object.hasOwn(auditLabels,task.action))continue;
      seen.add(task.check_id);
      const row=checks.get(task.check_id);
      const item=items.get(document.id+':'+task.fragment_id);
      const claim=counts.get(task.check_id)===1&&row&&item&&row.fragment_id===task.fragment_id&&row.anchors?.length&&
        row.anchors.some(anchor=>anchor.quote&&item.text.includes(anchor.quote))&&
        JSON.stringify(row.anchors)===JSON.stringify(task.anchors)?row:null;
      const decision=claim&&receipt.claimDecisions?.[claim.check_id];
      const reviewed=Boolean(decision?.decisionId&&decision.runId===receipt.historyRunId&&decision.claimBinding===claim?.binding);
      const supplement=claim&&record.supplementTasks?.find(entry=>entry.documentId===document.id&&taskLocation(record,entry)?.claim===claim);
      result.push({id:document.id+':'+task.check_id,document,item,claim,stale,action:task.action,
        label:auditLabels[task.action],reviewed,supplement,
        title:claim?.statement||task.anchors?.[0]?.quote||item?.text||'请核对原文定位'});
    }
  }
  return result;
}

export function taskOverview(record){
  const audit=auditTasks(record);
  const rows=(record.supplementTasks||[]).map(task=>({task,state:supplementTaskState(record,task)}));
  const legacy=record.items.filter(item=>needsSupply(item)&&!audit.some(row=>row.item===item)&&
    !rows.some(({task})=>task.documentId===item.docId&&task.fragmentId===item.fragmentId));
  const missing=audit.filter(row=>row.action==='SUPPLEMENT'&&!row.supplement);
  const count=missing.length+legacy.length+rows.filter(row=>row.state!=='done').length;
  const pendingAudit=audit.filter(row=>!row.supplement&&row.action!=='SUPPLEMENT');
  const reviewCount=pendingAudit.filter(row=>!row.stale&&row.action!=='REVERIFY').length;
  const recheckCount=pendingAudit.length-reviewCount;
  return {audit,rows,legacy,missing,count,reviewCount,recheckCount};
}
