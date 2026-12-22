const asList=value=>Array.isArray(value)?value:[];
const text=value=>typeof value==='string'?value.trim():'';
const canonical=value=>Array.isArray(value)?value.map(canonical):value&&typeof value==='object'?Object.fromEntries(Object.keys(value).sort().map(key=>[key,canonical(value[key])])):value;
const stable=value=>JSON.stringify(canonical(value));

export const approvalStorageKey=(caseId,documentId)=>`lawverify.claim-approval.v1:${encodeURIComponent(caseId)}:${encodeURIComponent(documentId)}`;

export function approvalIdentity(record,document,upstream){
  const context=document.reviewContext||{};
  const plan=upstream.decomposition?.planBinding;
  return stable([record.id,document.id,document.workingFile?.hash||document.workingFileId||document.file?.hash||document.sha256||document.asset,
    upstream.sourceKey,context.confirmedAt||context,plan||asList(upstream.checks).map(row=>[row.candidate_id,row.anchors,row.claim?.binding])]);
}

export function readApprovalDraft(storage,key,identity,document=null){
  try{
    const draft=JSON.parse(storage.getItem(key)||'null');
    if(draft?.identity===identity&&draft.entries&&typeof draft.entries==='object'&&!Array.isArray(draft.entries))return draft;
    // 人工编辑后只迁移同一文书和方案、且未受本轮编辑影响的草稿；每项仍须匹配新绑定。
    if(document?.claimEdits&&draft?.entries&&typeof draft.entries==='object'&&!Array.isArray(draft.entries)){
      const previous=JSON.parse(draft.identity),current=JSON.parse(identity),oldRevision=previous.at(-1)?.edit_revision||0,newRevision=current.at(-1)?.edit_revision;
      if(Number.isInteger(newRevision)&&newRevision>oldRevision&&stable(previous.slice(0,-1))===stable(current.slice(0,-1))){
        const affected=new Set(document.claimEdits.operations.slice(oldRevision,newRevision).flatMap(op=>op.affectedCheckIds||[]));
        return {identity,entries:Object.fromEntries(Object.entries(draft.entries).filter(([id])=>!affected.has(id))),lastSelected:affected.has(draft.lastSelected)?null:draft.lastSelected,
          ...(draft.specialties?{specialties:Object.fromEntries(Object.entries(draft.specialties).filter(([,value])=>!affected.has(value.checkId)))}:{})};
      }
    }
  }catch{/* 已损坏或不匹配的本地办理草稿不参与批准。 */}
  return {identity,entries:{},lastSelected:null};
}

export function saveApprovalDraft(storage,key,identity,update,document=null){
  const next=update(readApprovalDraft(storage,key,identity,document));
  storage.setItem(key,JSON.stringify(next));
  return next;
}

export const approvalRowIdentity=row=>stable([row.candidate_id,row.claim?.binding||null,row.anchors,asList(row.sources).map(source=>[source.id,source.version])]);
export function approvalEntry(draft,row){
  const entry=draft.entries[row.candidate_id];
  return entry?.binding===approvalRowIdentity(row)?entry:null;
}

export function canApproveClaim(row){
  if(!row||row.manualOnly||row.state==='UNRESOLVED'||row.state==='VERIFIED'&&!row.fragmentId||row.claim&&!row.claim.binding)return false;
  return Boolean(row.candidate_id&&text(row.statement)&&asList(row.anchors).length&&row.anchors.every(anchor=>Number.isInteger(anchor.start)&&Number.isInteger(anchor.end)&&anchor.start>=0&&anchor.end>anchor.start&&text(anchor.quote)));
}

export function boundCheckChoice(row,choice){
  return {...choice,anchors:row.anchors,...(row.claim?{claimBinding:row.claim.binding}:{})};
}

export function currentCheckChoice(row,choice){
  return choice&&stable(choice.anchors)===stable(row.anchors)&&(!row.claim||choice.claimBinding===row.claim.binding)?choice:null;
}

export function approvalIssue(row,choice,{materialTypes,caseInfo,procedureSources}){
  if(!canApproveClaim(row))return '该主张尚无可确认的原文与核验绑定。';
  if(!choice?.approved)return '';
  if(!currentCheckChoice(row,choice))return '当前主张原文或绑定已变化，请重新选择专项配置。';
  if(!text(choice.issue)||row.statement.length>4000)return '请填写有效的核验事项或争点。';
  const procedures=asList(choice.procedureSourceIds);
  if(procedures.length){
    if(!text(choice.matter)||!text(caseInfo.plaintiff)||!text(caseInfo.defendant)||!['原告','被告'].includes(caseInfo.side)||procedures.length>10||procedures.some(id=>!procedureSources.some(source=>source.id===id)))return '请补齐一审专项对照事项、当事人及对应原件。';
  }else{
    if(!asList(choice.kinds).length||choice.kinds.some(kind=>kind==='未分类'||!materialTypes.includes(kind)))return '请选择必要的证据类型。';
    if((choice.first||choice.last)&&(!choice.first||!choice.last||choice.first>choice.last))return '请确认完整且有效的起止日期。';
    if(choice.evidenceId&&!asList(row.sources).some(source=>source.id===choice.evidenceId))return '所选来源已变化，请选择当前候选原件。';
    if(choice.completePeriod&&(!choice.evidenceId||!choice.account||!choice.channel||!choice.first||!choice.last))return '完整期间检查需要原件、账户、渠道及起止日期。';
    if(choice.eventKind&&(!choice.matter||!Object.values(choice.facts||{}).some(value=>text(value))))return '请填写事件事项及已核实事实。';
  }
  if(Object.values(choice.facts||{}).some(value=>text(value)&&!row.statement.includes(text(value))))return '已填写的事实未能在对应检查项原文中找到，请更正或清空。';
  return '';
}

export function approvalTotals(rows,draft){
  let approved=0,deferred=0,unavailable=0,pending=0;
  for(const row of rows){
    if(!canApproveClaim(row)){unavailable++;continue;}
    const decision=approvalEntry(draft,row)?.decision;
    if(decision==='approved')approved++;
    else if(decision==='deferred')deferred++;
    else pending++;
  }
  return {total:rows.length,eligible:approved+deferred+pending,approved,deferred,pending,unavailable};
}

export function finalizeClaimChoices(rows,draft,validation){
  if(approvalTotals(rows,draft).pending)throw new Error('仍有待批准主张，请逐项完成或登记待核。');
  const choices={};
  for(const row of rows){
    const entry=approvalEntry(draft,row);
    if(!canApproveClaim(row)||entry?.decision!=='approved'||!entry.choice?.approved)continue;
    const issue=approvalIssue(row,entry.choice,validation);
    if(issue)throw new Error(issue);
    choices[row.candidate_id]=entry.choice;
  }
  return choices;
}

function editedOutputs(document,upstream){
  const context=document.reviewContext||{};
  const binding=upstream.decomposition?.planBinding,operations=document.claimEdits?.operations||[];
  const auto=new Map(),pendingEdits=new Set(binding?.pending_edit_ids||[]);
  if(!context.claimConfirmationPending||context.sourceKey!==upstream.sourceKey)return auto;
  for(const operation of operations.slice(context.claimEditApprovalRevision||0)){
    for(const id of operation.affectedCheckIds||[])auto.delete(id);
    if(operation.documentVersion!==binding?.documentVersion||operation.indexGeneration!==binding?.indexGeneration||pendingEdits.has(operation.editId))continue;
    for(const output of operation.approvedOutputs||[])auto.set(output.checkId,output);
  }
  return auto;
}

export function editedApprovalChoice(document,upstream,row){
  const output=editedOutputs(document,upstream).get(row.candidate_id);
  return output&&output.binding===row.claim?.binding&&output.choice?boundCheckChoice(row,output.choice):null;
}

// 正式范围和弹窗的明确批准仅在实际新清单仍保持对应绑定时继承；局部未放行事项保持待核。
export function effectiveApprovalDraft(rows,draft,document,upstream,checkValue,choiceIssue=()=>''){
  const context=document.reviewContext||{};
  if(!context.claimConfirmationPending||context.sourceKey!==upstream.sourceKey)return draft;
  const auto=editedOutputs(document,upstream);
  const entries={...draft.entries};
  for(const row of rows){
    if(!row.claim||!canApproveClaim(row)||approvalEntry(draft,row))continue;
    const prior=context.claimApproval?.[row.candidate_id];
    const inherited=prior?.binding===row.claim.binding&&['approved','deferred','confirmed'].includes(prior.decision);
    const output=auto.get(row.candidate_id),explicit=output?.binding===row.claim.binding;
    if(!inherited&&!explicit)continue;
    const decision=inherited&&prior.decision==='deferred'?'deferred':'approved';
    const choice=boundCheckChoice(row,{...(explicit&&output.choice?output.choice:checkValue(row)),...(!inherited&&!output?.choice||decision==='deferred'?{approved:false}:{})});
    if(choice.approved&&choiceIssue(row))continue;
    entries[row.candidate_id]={binding:approvalRowIdentity(row),decision,choice,inherited:inherited&&prior.decision==='confirmed'};
  }
  return {...draft,entries};
}

export function claimApprovalBindings(rows,draft){
  return Object.fromEntries(rows.filter(row=>row.claim&&canApproveClaim(row)).flatMap(row=>{
    const entry=approvalEntry(draft,row);
    return entry&&['approved','deferred'].includes(entry.decision)?[[row.candidate_id,{binding:row.claim.binding,decision:entry.inherited?'confirmed':entry.decision}]]:[];
  }));
}

// 分批读取现有原生分页接口，供真实总数、跨页批准与全范围筛选使用。
export async function loadClaimRows(document,binding,onPage,onProgress=()=>{},active=()=>true){
  const rows=[],ids=new Set();let total=null;
  while(active()&&(total===null||rows.length<total)){
    const page=await onPage(document,{kind:'claims',planBinding:binding,offset:rows.length,limit:100,query:'',state:'all'});
    if(!active())return null;
    if(stable(page.planBinding)!==stable(binding)||page.offset!==rows.length||!Number.isInteger(page.total)||page.total<0||total!==null&&page.total!==total||!Array.isArray(page.rows)||page.rows.length>100||rows.length+page.rows.length>page.total||!page.rows.length&&rows.length<page.total)throw new Error('主张清单已变化或分页不完整，请重新读取。');
    total=page.total;
    for(const row of page.rows){if(!row.check_id||ids.has(row.check_id))throw new Error('主张清单包含重复标识，请重新读取。');ids.add(row.check_id);rows.push(row);}
    onProgress(rows.length,total);
  }
  return active()?rows:null;
}
