import { caseDocuments } from './case-documents.js';
import { claimDecisionCurrent } from './harness.js';
import { claimTitle } from './claim-adjustment.js';
import { closed,evidenceConflict,statusLabels } from './review.js';
import { reviewFindings } from './review-findings.js';

export const fragmentReviewId='';
const riskOrder=['conflict','missing','legal','incomplete','review','supported','confirmed','retained'];

export const claimStatusLabels={SUPPORTED:'待律师确认',CONTRADICTED:'存在冲突 · 待处理',MISSING_EVIDENCE:'缺少证据',NEEDS_REVIEW:'待复核',INCOMPLETE:'执行未完成'};

function rowsForCase(record,documents){
  const statuses=new Map(documents.map(row=>[row.document.id,row]));
  const claimsByDocument=new Map();
  return record.items.flatMap(item=>{
    const receipt=record.harnessReceipts?.[item.docId];
    if(!claimsByDocument.has(item.docId)){
      const fragments=new Map();
      for(const claim of receipt?.claimReview?.checks||[]){
        const claims=fragments.get(claim.fragment_id)||[];
        claims.push(claim);
        fragments.set(claim.fragment_id,claims);
      }
      claimsByDocument.set(item.docId,fragments);
    }
    const claims=claimsByDocument.get(item.docId).get(item.fragmentId)||[];
    const stale=Boolean(statuses.get(item.docId)?.stale),referenceOnly=statuses.get(item.docId)?.state==='reference';
    if(!claims.length||stale){
      const done=!stale&&closed(item),conflict=!stale&&!done&&item.status!=='pending'&&(
        evidenceConflict(item.harnessResult)||Object.values(item.marks||{}).includes('矛盾'));
      const state=stale?'warn':done?'ok':conflict?'error':item.status==='pending'?'pending':'warn';
      return [{item,id:item.id,title:item.title,done,state,stale,referenceOnly,
        label:stale?'当前版本待核验':conflict?'存在冲突 · 待处理':statusLabels[item.status]||'待核验'}];
    }
    const rows=claims.map(claim=>{
      const done=claimDecisionCurrent(receipt,claim),state=done?'ok':claim.status==='CONTRADICTED'?'error':claim.status==='SUPPORTED'?'pending':'warn';
      return {item,claim,id:claim.check_id,title:claimTitle(statuses.get(item.docId)?.document,claim),done,state,stale,referenceOnly,
        label:`${claim.original_only?'原文核验 · ':''}${done?'律师已确认':claimStatusLabels[claim.status]||'待核'}`};
    });
    if(rows.every(row=>row.done))rows.push({item,id:item.id,title:`整段及引用 · ${item.title}`,fragmentOnly:true,
      done:closed(item),state:closed(item)?'ok':'pending',stale,referenceOnly,label:closed(item)?'整段已确认':'待整段及引用复核'});
    return rows;
  });
}

export function claimDirectoryRows(record,documentId,scope='doc'){
  return rowsForCase(record,caseDocuments(record,true)).filter(row=>scope!=='doc'||row.item.docId===documentId);
}

function directoryGroups(record,rows,mode){
  if(mode==='problem')return [['存在冲突','error'],['待处理','warn'],['待核验','pending'],['已确认','ok']]
    .map(([title,state])=>({title,rows:rows.filter(row=>row.state===state)}));
  if(mode==='material'){
    const byMaterial=new Map();
    for(const row of rows)for(const ref of row.item.refs||[]){
      const group=byMaterial.get(ref.material)||[];
      group.push({...row,ref});
      byMaterial.set(ref.material,group);
    }
    return record.materials.map(material=>({title:material.title,rows:byMaterial.get(material.id)||[]}));
  }
  return [...new Set(rows.map(row=>row.item.section||'文书正文'))]
    .map(title=>({title,rows:rows.filter(row=>(row.item.section||'文书正文')===title)}));
}

function uniqueClaims(rows){
  const seen=new Set();
  return rows.filter(row=>{
    const key=JSON.stringify([row.item.id,row.claim?.check_id||null]);
    if(seen.has(key))return false;
    seen.add(key);
    return true;
  });
}

export function claimDirectory(record,documentId,mode='doc',filter='all',query='',native=false,options={}){
  const documents=caseDocuments(record,true),caseRows=rowsForCase(record,documents);
  if(options.type||options.sort){
    // 拆解待核范围可跳转到同一原文，但不应覆盖该段自身的证据核验结论。
    const findings=new Map(reviewFindings(record,caseDocuments(record,native))
      .filter(row=>!row.decompositionGap)
      .map(row=>[JSON.stringify([row.itemId,row.claimId||null]),row]));
    for(const row of caseRows){
      const found=findings.get(JSON.stringify([row.item.id,row.claim?.check_id||null]));
      if(!row.fragmentOnly){
        row.needsClaimReview=found?.needsClaimReview;
        row.claimReviewReason=found?.claimReviewReason;
        row.statusLabel=found?.statusLabel;
      }
      row.systemCategory=row.fragmentOnly
        ? (row.done ? (row.item.status==='retained'?'retained':'confirmed') : 'review')
        : found?.category||(row.state==='error'?'conflict':row.state==='warn'?'review':'supported');
      row.category=row.done?'confirmed':row.systemCategory;
    }
  }
  const all=caseRows.filter(row=>mode!=='doc'||row.item.docId===documentId);
  const term=query.trim().toLowerCase();
  const filtered=all.filter(row=>(filter==='all'||(filter==='done'?row.done:!row.done))&&(!options.type||options.type==='all'||options.type===row.category)&&
    [row.title,row.item.text,row.item.section,row.claim?.speaker].filter(Boolean).join(' ').toLowerCase().includes(term));
  if(options.sort==='risk')filtered.sort((a,b)=>riskOrder.indexOf(a.category)-riskOrder.indexOf(b.category));
  const groups=(mode==='doc'&&options.sort==='risk'?[{title:'风险优先',rows:filtered}]:directoryGroups(record,filtered,mode)).filter(group=>group.rows.length);
  const risks=uniqueClaims(['error','warn'].flatMap(state=>caseRows.filter(row=>row.state===state&&!row.done&&!row.stale&&!row.referenceOnly&&
    (row.claim||row.item.status!=='pending'))));
  return {all,filtered,groups,risks,navigation:uniqueClaims(groups.flatMap(group=>group.rows)),
    current:(native?documents:caseDocuments(record,false)).find(row=>row.document.id===documentId),
    done:all.filter(row=>row.done).length};
}

export function activeDirectoryIndex(rows,itemId,claimId){
  return rows.findIndex(row=>row.item.id===itemId&&(row.fragmentOnly?claimId===fragmentReviewId:!row.claim||row.claim.check_id===claimId));
}

export const rowClaimId=row=>row.fragmentOnly?fragmentReviewId:row.claim?.check_id??null;

export function nextContinuousReview(before,after,documentId,itemId,claimId,preferences={},skip=[]){
  const {mode='doc',filter='pending',query='',type='all',sort='risk',native=true,stopAtBoundary=false}=preferences;
  const options={type,sort};
  const eligible=row=>!row.done&&!row.stale&&!row.referenceOnly&&!skip.includes(row.item.id)&&
    !(row.item.status==='waiting'&&(!row.claim||(after.supplementTasks||[]).some(task=>task.documentId===row.item.docId&&task.claimId===row.claim.check_id&&!task.attachments?.length)))&&
    !(row.item.id===itemId&&rowClaimId(row)===(claimId??null));
  const current=claimDirectory(after,documentId,mode,filter,query,native,options).navigation.filter(eligible);
  const previous=claimDirectory(before,documentId,mode,filter,query,native,options).navigation;
  const position=activeDirectoryIndex(previous,itemId,claimId);
  const following=previous.slice(position+1).map(row=>current.find(candidate=>candidate.item.id===row.item.id&&rowClaimId(candidate)===rowClaimId(row))).find(Boolean);
  if(following||current.length)return following||current[0];
  if(stopAtBoundary&&(mode!=='doc'||filter!=='pending'||query.trim()||type!=='all'))return null;
  const pending=claimDirectory(after,documentId,'doc','pending','',native,{sort}).navigation.filter(eligible);
  if(pending.length)return pending[0];
  for(const {document,state} of caseDocuments(after,native)){
    if(document.id===documentId||state!=='review')continue;
    const row=claimDirectory(after,document.id,'doc','pending','',native,{sort}).navigation.find(eligible);
    if(row)return row;
  }
  return null;
}

export function nextRiskRow(rows,itemId,claimId){
  const index=activeDirectoryIndex(rows,itemId,claimId);
  return rows[index+1]||rows[0];
}
