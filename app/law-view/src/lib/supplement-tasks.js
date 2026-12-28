import { claimDecisionCurrent, isReviewTarget } from './harness.js';
import { closed } from './review.js';

export const supplementStates={waiting:'待取得凭证',parsing:'待解析或补录',scope:'待纳入核验范围',recheck:'待定向重核',restore:'待恢复核验原文',review:'待律师复核',location:'待重新定位',done:'已完成'};
const history=(event,detail)=>({event,detail,at:new Date().toISOString()});
const materialHash=material=>material?.file?.hash||material?.sha256||material?.fileId||'';

export function attachmentBinding(record,task){
  return [...(task.attachments||[])].sort().map(id=>{
    const material=record.materials.find(row=>row.id===id);
    return [id,materialHash(material),material?.parseRevision||0,material?.evidenceScope||'auto',[...(material?.evidenceExcludedPages||[])].sort((a,b)=>a-b)];
  });
}

export function taskLocation(record,task){
  const receipt=record.harnessReceipts?.[task.documentId];
  const items=record.items.filter(item=>item.docId===task.documentId);
  if(!task.claimId&&task.fragmentId){
    const matches=items.filter(row=>row.fragmentId===task.fragmentId&&row.text===task.text);
    return matches.length===1?{item:matches[0]}:null;
  }
  const checks=receipt?.claimReview?.checks||[];
  const direct=task.claimId?checks.filter(claim=>claim.check_id===task.claimId&&claim.binding===task.claimBinding):[];
  if(direct.length>1)return null;
  const matches=checks.filter(claim=>JSON.stringify(claim.anchors||[])===JSON.stringify(task.anchors||[]));
  const claim=direct[0]||(matches.length===1&&task.anchors?.length?matches[0]:null);
  if(!claim)return null;
  const fragments=items.filter(row=>row.fragmentId===claim.fragment_id);
  if(fragments.length!==1)return null;
  const item=fragments[0];
  if(!task.claimId&&!claim.anchors?.some(anchor=>anchor.quote&&item.text?.includes(anchor.quote)))return null;
  return {item,claim};
}

function attachmentState(record,task){
  if(!task.attachments?.length)return 'waiting';
  const materials=task.attachments.map(id=>record.materials.find(row=>row.id===id));
  if(materials.some(row=>!row||!['ready','error'].includes(row.status)||!row.regions?.some(region=>region.text?.trim())))return 'parsing';
  if(materials.some(row=>row.evidenceScope==='exclude'))return 'scope';
  return null;
}

function supplementChecked(record,task,documentId){
  const checked=task.checked?.[documentId];
  return typeof checked?.runId==='string'&&/^[a-zA-Z0-9-]{1,80}$/.test(checked.runId)&&
    JSON.stringify(checked.binding)===JSON.stringify(attachmentBinding(record,task));
}

export function pendingSupplementTasks(record,document){
  const receipt=record.harnessReceipts?.[document?.id];
  if(!receipt?.historyRunId)return [];
  return (record.supplementTasks||[]).filter(task=>task.attachments?.length&&task.affectedDocuments?.includes(document.id)&&
    !supplementChecked(record,task,document.id));
}

export function supplementTaskState(record,task){
  const state=attachmentState(record,task);if(state)return state;
  if(task.affectedDocuments?.some(id=>{
    const doc=record.documents.find(row=>row.id===id),receipt=record.harnessReceipts?.[id];
    return doc&&isReviewTarget(doc)&&(!receipt?.historyRunId||doc.phase==='awaiting'||doc.evidenceScopeStale||!supplementChecked(record,task,id));
  }))return 'recheck';
  if(!record.items.some(item=>item.docId===task.documentId))return 'restore';
  const location=taskLocation(record,task);if(!location)return 'location';
  const receipt=record.harnessReceipts?.[task.documentId];
  return closed(location.item)&&(!location.claim||claimDecisionCurrent(receipt,location.claim))?'done':'review';
}

export function supplementReportLines(record,documentId){
  const runId=record.harnessReceipts?.[documentId]?.historyRunId;
  return (record.supplementTasks||[]).filter(task=>task.documentId===documentId).map(task=>{
    const location=taskLocation(record,task);
    const checked=task.checked?.[documentId];
    const current=runId&&checked?.runId===runId&&supplementChecked(record,task,documentId);
    const names=(task.attachments||[]).map(id=>record.materials.find(row=>row.id===id)?.title||id);
    return ['补证办理',location?.claim?.statement||location?.item.text||'原文位置待核',task.requirement,
      names.length?'凭证 '+names.join('、'):'',current?'本轮已重核':'',supplementStates[supplementTaskState(record,task)]]
      .filter(Boolean).join('；');
  });
}

export function pendingReportSupplements(record){
  const targets=new Set(record.documents.filter(isReviewTarget).map(doc=>doc.id));
  return (record.supplementTasks||[]).filter(task=>
    task.affectedDocuments?.some(id=>targets.has(id))&&supplementTaskState(record,task)!=='done');
}

export function registerSupplementTask(record,item,claim,{requirement,materialIds=[],newMaterials=[],taskId,relinkClaimId}){
  const previous=(record.supplementTasks||[]).find(task=>task.id===taskId||(!taskId&&task.documentId===item.docId&&task.fragmentId===item.fragmentId&&task.claimId===(claim?.check_id||null)));
  const attachments=[...new Set([...(previous?.attachments||[]),...materialIds,...newMaterials.map(row=>row.id)])];
  const added=attachments.some(id=>!previous?.attachments?.includes(id));
  const sharedChange=newMaterials.length||materialIds.some(id=>record.materials.find(row=>row.id===id)?.status!=='ready');
  const affectedDocuments=[...new Set([...(previous?.affectedDocuments||[]),item.docId,...(sharedChange?record.documents.filter(isReviewTarget).map(doc=>doc.id):[])])];
  const doc=record.documents.find(row=>row.id===item.docId);
  const identity=previous&&!relinkClaimId?{documentId:previous.documentId,fragmentId:previous.fragmentId,claimId:previous.claimId,claimBinding:previous.claimBinding,anchors:previous.anchors,text:previous.text,title:previous.title,documentHash:previous.documentHash}:{documentId:item.docId,fragmentId:item.fragmentId,claimId:claim?.check_id||null,claimBinding:claim?.binding||null,
    anchors:claim?.anchors||[],text:item.text,title:claim?.statement||item.title,documentHash:doc.workingFile?.hash||doc.workingFileId||doc.sha256,
  };
  const task={...previous,...identity,id:previous?.id||crypto.randomUUID(),
    requirement:requirement.trim(),attachments,affectedDocuments,checked:added||relinkClaimId?{}:previous?.checked||{},history:[...(previous?.history||[]),history('REGISTER',requirement.trim()),...(added?[history('ATTACH',attachments)]:[]),...(previous&&relinkClaimId?[history('RELINK',{claimId:previous.claimId,claimBinding:previous.claimBinding,anchors:previous.anchors,documentHash:previous.documentHash})]:[])]};
  return {...record,materials:[...record.materials,...newMaterials],supplementTasks:[...(record.supplementTasks||[]).filter(row=>row.id!==task.id),task],
    documents:record.documents.map(doc=>(added||relinkClaimId)&&affectedDocuments.includes(doc.id)?{...doc,phase:'awaiting',evidenceScopeStale:true}:doc),
    items:record.items.map(row=>row.id===item.id?{...row,status:'waiting',reason:requirement.trim(),marks:{},confirmedRefs:[]}:row)};
}

export function trackSupplementMaterialChanges(record,ids){
  if(!record.supplementTasks?.some(task=>task.attachments.some(id=>ids.includes(id))))return record;
  const documents=record.documents.filter(isReviewTarget).map(doc=>doc.id);
  return {...record,supplementTasks:record.supplementTasks.map(task=>task.attachments.some(id=>ids.includes(id))?{
    ...task,affectedDocuments:[...new Set([...task.affectedDocuments,...documents])],checked:{},history:[...task.history,history('MATERIAL_CHANGED',ids.filter(id=>task.attachments.includes(id)))]
  }:task)};
}

export function recordSupplementRun(record,documentId,receipt,wasInitial,materialScope=[]){
  if(!receipt.summary?.complete||!receipt.history_run_id||record.harnessReceipts?.[documentId]?.historyRunId!==receipt.history_run_id)return record;
  const scope=receipt.reuse?.claimSelection;
  return {...record,supplementTasks:(record.supplementTasks||[]).map(task=>{
    if(!task.affectedDocuments?.includes(documentId)||attachmentState(record,task))return task;
    const filings=scope?.filing_supplements?.[task.id];
    const excluded=materialScope.filter(row=>row.excluded&&task.attachments.includes(row.materialId));
    if(excluded.length){
      const claims=(receipt.claim_review?.checks||[]).filter(row=>row.status==='SUPPORTED'&&
        JSON.stringify(row.anchors)===JSON.stringify(task.anchors));
      if(task.documentId!==documentId||claims.length!==1)return task;
      const references=claims[0].source_results?.filter(row=>row.source_kind==='PROCEDURE_SOURCE'&&row.status==='SUPPORTED')
        .flatMap(row=>row.reference_ids)||[];
      if(excluded.some(row=>!row.locked||!filings?.[row.materialId]?.length||
        !filings[row.materialId].every(id=>references.includes(id))))return task;
    }
    const binding=attachmentBinding(record,task);
    if(!wasInitial&&JSON.stringify(scope?.supplement_bindings?.[task.id])!==JSON.stringify(binding))return task;
    return {...task,checked:{...task.checked,[documentId]:{binding,runId:receipt.history_run_id}},history:[...task.history,history('RECHECK',receipt.history_run_id)]};
  })};
}

export function recordSupplementDecision(record,item,claim,decision,reason){
  return {...record,supplementTasks:(record.supplementTasks||[]).map(task=>{
    const location=taskLocation(record,task);
    if(location?.item.id!==item.id||claim&&location.claim?.check_id!==claim.check_id)return task;
    return {...task,history:[...task.history,history(decision,reason)]};
  })};
}
