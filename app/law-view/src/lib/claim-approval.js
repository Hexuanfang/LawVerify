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

export function restoreApprovalDraft(draft,identity,document=null){
  try{
    if(draft?.identity===identity&&draft.entries&&typeof draft.entries==='object'&&!Array.isArray(draft.entries))return draft;
    // 同一工作稿、材料范围和已确认方案的准备产物可以重新生成。每项仍须匹配当前原文及来源绑定。
    if(draft?.entries&&typeof draft.entries==='object'&&!Array.isArray(draft.entries)){
      const previous=JSON.parse(draft.identity),current=JSON.parse(identity),oldRevision=previous.at(-1)?.edit_revision||0,newRevision=current.at(-1)?.edit_revision;
      if(stable(previous.slice(0,-1))===stable(current.slice(0,-1))&&!(Number.isInteger(newRevision)&&newRevision<oldRevision)){
        const affected=new Set(Number.isInteger(newRevision)&&newRevision>oldRevision?(document?.claimEdits?.operations||[]).slice(oldRevision,newRevision).flatMap(op=>op.affectedCheckIds||[]):[]);
        const specialties=Object.fromEntries(Object.entries(draft.specialties||{}).filter(([,value])=>
          !affected.has(value.checkId)&&!value.requiredCheckIds?.some(id=>affected.has(id))));
        for(const [id,value] of Object.entries(specialties)){
          const rule=(value.parameters||value.comparison)?.ruleSpecialtyId;
          if(rule&&!specialties[rule])delete specialties[id];
        }
        return {identity,entries:Object.fromEntries(Object.entries(draft.entries).filter(([id])=>!affected.has(id))),lastSelected:affected.has(draft.lastSelected)?null:draft.lastSelected,
          ...(draft.specialties?{specialties}:{}),
          ...(draft.saleBindings?{saleBindings:Object.fromEntries(Object.entries(draft.saleBindings).filter(([id])=>specialties[id]))}:{})};
      }
    }
  }catch{/* 已损坏或不匹配的本地办理草稿不参与批准。 */}
  return {identity,entries:{},lastSelected:null};
}

export function readApprovalDraft(storage,key,identity,document=null){
  let draft;
  try{draft=JSON.parse(storage.getItem(key)||'null');}catch{/* 损坏的本地草稿由有效的案卷记录恢复。 */}
  return restoreApprovalDraft(draft,identity,document);
}

export function saveApprovalDraft(storage,key,identity,update,document=null){
  const next=update(readApprovalDraft(storage,key,identity,document));
  storage.setItem(key,JSON.stringify(next));
  return next;
}

export const approvalRowIdentity=row=>stable([row.candidate_id,row.originalScope?null:row.claim?.binding||null,row.anchors,asList(row.sources).map(source=>[source.id,source.version])]);
export function approvalEntry(draft,row){
  const entry=draft.entries[row.candidate_id];
  return entry?.binding===approvalRowIdentity(row)?entry:null;
}

export function canApproveClaim(row){
  if(!row||row.manualOnly||!row.originalScope&&(row.state==='UNRESOLVED'||row.state==='VERIFIED'&&!row.fragmentId)||row.claim&&!row.claim.binding)return false;
  return Boolean(row.candidate_id&&text(row.statement)&&asList(row.anchors).length&&row.anchors.every(anchor=>Number.isInteger(anchor.start)&&Number.isInteger(anchor.end)&&anchor.start>=0&&anchor.end>anchor.start&&text(anchor.quote)));
}

// 只按同一原件内的同一文字范围合并显示。内部标点、金额及相隔的重复陈述继续独立办理。
const edgePunctuation=/^[\s。！？!?；;，,、．.]+|[\s。！？!?；;，,、．.]+$/gu;
function occurrenceIdentity(row){
  const anchors=asList(row.sourceAnchors||row.anchors);
  const occurrences=[];
  for(const anchor of anchors){
    const quote=anchor.quote;
    if(typeof quote!=='string'||!Number.isInteger(anchor.start)||!Number.isInteger(anchor.end)||anchor.end-anchor.start!==quote.length)return null;
    const core=quote.replace(edgePunctuation,'');
    if(!core)return null;
    const offset=quote.indexOf(core);
    const origin=anchor.origin||'WORKING_DOCUMENT';
    occurrences.push([origin,anchor.attachment_id||'',origin==='ATTACHMENT'?anchor.block_id||anchor.attachment_region_id||'':'',anchor.start+offset,anchor.start+offset+core.length,core]);
  }
  if(!occurrences.length)return null;
  occurrences.sort((a,b)=>stable(a).localeCompare(stable(b)));
  return stable([row.originalOnly===true,row.manualEditId||null,occurrences]);
}

// 仅在显示时省略段落后的内部编号，原始定位数据保持不变。
export const sourcePosition=source=>text(source.locator?.location?.position).replace(/\s*·\s*evidence-\d+$/i,'')||'原文片段';

export const approvalGroupMembers=row=>row?.members||[row].filter(Boolean);

export function groupClaimRows(rows){
  const grouped=new Map();
  for(const row of rows){
    const key=occurrenceIdentity(row)||`candidate:${row.candidate_id}`;
    const group=grouped.get(key)||[];group.push(row);grouped.set(key,group);
  }
  return Array.from(grouped.values(),members=>{
    if(members.length===1)return members[0];
    const primary=members.find(row=>canApproveClaim(row)&&!row.originalScope&&row.claim)||members.find(canApproveClaim)||members[0];
    const display=members.reduce((longest,row)=>row.statement.length>longest.statement.length?row:longest,primary);
    const sources=Array.from(new Map(members.flatMap(row=>asList(row.sources)).map(source=>[stable([source.id,source.version]),source])).values());
    return {...primary,statement:display.statement,anchors:display.anchors,kind:[...new Set(members.map(row=>row.kind).filter(Boolean))].join('、'),sources,members};
  });
}

export function approvalGroupDecision(row,draft,pending=true){
  const members=approvalGroupMembers(row).filter(canApproveClaim);
  if(!members.length)return 'unavailable';
  if(!pending)return 'confirmed';
  const decisions=members.map(member=>approvalEntry(draft,member)?.decision);
  if(decisions.some(decision=>decision!=='approved'&&decision!=='deferred'))return 'pending';
  return decisions.includes('deferred')?'deferred':'approved';
}

export function savedGroupDecision(group,context){
  const members=approvalGroupMembers(group).filter(canApproveClaim);
  if(!members.length)return 'unavailable';
  if(!context?.originalApproval&&!context?.claimApproval)return 'confirmed';
  const decisions=members.map(row=>{
    const original=!row.claim||row.originalScope;
    const entry=(original?context.originalApproval:context.claimApproval)?.[row.candidate_id];
    return entry?.binding===(original?approvalRowIdentity(row):row.claim.binding)?entry?.decision:null;
  });
  if(decisions.includes('deferred'))return 'deferred';
  return decisions.some(value=>value==='approved'||value==='confirmed')?'confirmed':'unconfirmed';
}

export function approvalGroupTotals(rows,draft){
  const counts={approved:0,deferred:0,unavailable:0,pending:0};
  for(const row of rows)counts[approvalGroupDecision(row,draft)]++;
  return {total:rows.length,eligible:rows.length-counts.unavailable,...counts};
}

// 方案按原文位置合并办理，回执和审批绑定仍按每个检查 ID 保存。
export function savedApprovalProgress(context){
  if(!context||context.claimConfirmationPending)return null;
  const entries=Object.values({...context.claimApproval,...context.originalApproval});
  const approved=entries.filter(row=>['approved','confirmed'].includes(row.decision)).length;
  const summary=context.claimApprovalSummary;
  if(summary?.eligible>0)return {done:summary.approved,total:summary.eligible,grouped:true,approvedChecks:approved};
  // 旧案卷只保存逐项绑定，无法从绑定恢复原文分组。
  return entries.length?{done:approved,total:entries.length,grouped:false,approvedChecks:approved}:null;
}

export function boundCheckChoice(row,choice){
  return {...choice,anchors:row.anchors,...(row.claim&&!row.originalScope?{claimBinding:row.claim.binding}:{})};
}

export function approvalDecisionEntry(row,decision,choice){
  return {binding:approvalRowIdentity(row),decision,choice:boundCheckChoice(row,{...choice,...(decision==='deferred'||row.originalScope?{approved:false}:{})})};
}

export function currentCheckChoice(row,choice){
  return choice&&stable(choice.anchors)===stable(row.anchors)&&(!row.claim||row.originalScope||choice.claimBinding===row.claim.binding)?choice:null;
}

export function subjectRegistration(row,materials){
  if(row.originalScope||row.claim?.element_type!=='E-SUBJ')return null;
  const statement=text(row.statement);
  if(!/^(?:申请人|被申请人|原告|被告)\s*[:：]\s*[^\n]+$/u.test(statement))return null;
  // 只预选唯一逐字对应的登记行。原件或绑定变化后仍需重新批准。
  const matches=asList(row.sources).filter(source=>materials[source.materialId]?.kind==='当事人登记表'&&
    text(source.text)===statement);
  return matches.length===1?{approved:true,evidenceId:matches[0].id,kinds:['当事人登记表']}:null;
}

export function specialtyChoice(previous,choice){
  if(!previous?.requiredSources?.length)return choice;
  if(previous.evidenceId!==choice.evidenceId)throw new Error('主要来源已变化，请先核对必要证据组。');
  return {...choice,requiredSources:previous.requiredSources,...(previous.purpose?{purpose:previous.purpose}:{})};
}

export function sameEvidenceGroup(a,b){
  return text(a.purpose)===text(b.purpose)&&stable(a.requiredSources??[])===stable(b.requiredSources??[]);
}

export function approvalIssue(row,choice,{materialTypes,caseInfo,procedureSources,materials}){
  if(!canApproveClaim(row))return '该主张尚无可确认的原文与核验绑定。';
  if(!choice?.approved)return '';
  if(!currentCheckChoice(row,choice))return '当前主张原文或绑定已变化，请重新选择专项配置。';
  if(!text(choice.issue)||row.statement.length>4000)return '请填写有效的核验事项或争点。';
  if(choice.purpose!=null&&(typeof choice.purpose!=='string'||choice.purpose.length>500))return '主要来源证明目的最多 500 字。';
  const procedures=asList(choice.procedureSourceIds);
  const group=asList(choice.requiredSources);
  if(choice.requiredSources!=null&&!Array.isArray(choice.requiredSources))return '请重新核对必要证据组及主要来源。';
  if(group.length){
    const ids=[choice.evidenceId,...group.map(item=>item?.evidenceId)];
    if(procedures.length||group.length>10||new Set(ids).size!==ids.length||ids.some(id=>!text(id)||asList(row.sources).filter(source=>source.id===id).length!==1))
      return '请重新核对必要证据组及主要来源。';
    if(group.some(item=>item.purpose!=null&&(typeof item.purpose!=='string'||item.purpose.length>500)))
      return '请核对各项证明目的，每项最多 500 字。';
    if(materials&&ids.some(id=>{
      const kind=materials[row.sources.find(source=>source.id===id)?.materialId]?.kind;
      return !materialTypes.includes(kind)||kind==='未分类';
    }))return '必要证据组中仍有材料待分类。';
  }
  if(procedures.length){
    if(text(choice.matter).length>160||text(choice.issue).length>500)return '对照事项最多 160 字，争点最多 500 字。';
    if(text(caseInfo.plaintiff)===text(caseInfo.defendant))return '请分别确认原告与被告身份。';
    if(new Set(procedures).size!==procedures.length||procedures.some(id=>procedureSources.filter(source=>source.id===id).length!==1))return '专项文书原文无法唯一定位，请重新选择。';
    if(!text(choice.matter)||!text(caseInfo.plaintiff)||!text(caseInfo.defendant)||!['原告','被告'].includes(caseInfo.side)||procedures.length>10||procedures.some(id=>!procedureSources.some(source=>source.id===id)))return '请补齐一审专项对照事项、当事人及对应原件。';
  }else{
    if(!asList(choice.kinds).length||choice.kinds.some(kind=>kind==='未分类'||!materialTypes.includes(kind)))return '请选择必要的证据类型。';
    if((choice.first||choice.last)&&(!choice.first||!choice.last||choice.first>choice.last))return '请确认完整且有效的起止日期。';
    if(choice.evidenceId&&asList(row.sources).filter(source=>source.id===choice.evidenceId).length!==1)return '所选来源已变化，请选择当前候选原件。';
    if(choice.evidenceId&&materials){
      const kind=materials[row.sources.find(source=>source.id===choice.evidenceId)?.materialId]?.kind;
      if(!kind||!choice.kinds.includes(kind))return '主要来源的材料类型已变化，请重新确认。';
    }
    if(choice.completePeriod&&(!choice.evidenceId||!choice.account||!choice.channel||!choice.first||!choice.last))return '完整期间检查需要原件、账户、渠道及起止日期。';
    if(choice.completePeriod&&materials){
      const material=materials[row.sources.find(source=>source.id===choice.evidenceId)?.materialId];
      if(!material||material.account!==choice.account||material.channel!==choice.channel)return '请核对与材料一致的账户及渠道。';
    }
    if(choice.eventKind&&(!choice.matter||!['amount','date','identifier','currency'].some(field=>text(choice.facts?.[field]))))return '请填写事件事项及已核实事实。';
  }
  if(Object.values(choice.facts||{}).some(value=>text(value)&&!row.statement.includes(text(value))))return '已填写的事实未能在对应检查项原文中找到，请更正或清空。';
  return '';
}

export const APPROVAL_BATCH_SIZE=5;

// 只纳入整组尚未办理的普通主张。已撤销、改过来源或配置专项的主张留给逐项核对。
export function batchCandidates(groups,draft,checkValue,upstream){
  const individual=new Set(asList(upstream.specialtyCandidates).flatMap(item=>[item.checkId,...asList(item.requiredCheckIds)]));
  for(const bindings of Object.values(draft.saleBindings||{})){
    for(const id of Object.keys(bindings))individual.add(id);
  }
  return groups.filter(group=>approvalGroupMembers(group).every(row=>
    canApproveClaim(row)&&!row.originalScope&&!row.originalOnly&&!row.manualEditId&&
    !individual.has(row.candidate_id)&&!draft.entries[row.candidate_id]&&!checkValue(row).approved
  ));
}

export function selectedBatchEntries(rows,selected,draft,checkValue,validation,upstream){
  const ids=new Set(selected.map(row=>row.candidate_id));
  if(!ids.size||ids.size!==selected.length||ids.size>APPROVAL_BATCH_SIZE)throw new Error('请选择 1 至 5 组主张。');
  const groups=groupClaimRows(rows).filter(row=>ids.has(row.candidate_id));
  const current=batchCandidates(groups,draft,checkValue,upstream);
  const signature=group=>stable(approvalGroupMembers(group).map(row=>[approvalRowIdentity(row),row.statement,row.kind]));
  const displayed=new Map(selected.map(group=>[group.candidate_id,signature(group)]));
  if(current.length!==selected.length||current.some(group=>signature(group)!==displayed.get(group.candidate_id)))
    throw new Error('主张或来源已变化，请重新核对本批。');
  const members=current.flatMap(approvalGroupMembers);
  const batch=bulkApprovalEntries(members,draft,checkValue,validation);
  if(batch.approved!==members.length)throw new Error('本批有项目需要单独核对，请返回逐项处理。');
  return batch.entries;
}

export function bulkApprovalEntries(rows,draft,checkValue,validation){
  const entries=new Map();
  const needsReview=[];
  const issues={};
  for(const row of rows){
    if(!canApproveClaim(row)||['approved','deferred'].includes(approvalEntry(draft,row)?.decision))continue;
    const entry=approvalDecisionEntry(row,'approved',checkValue(row));
    const issue=approvalIssue(row,entry.choice,validation);
    if(issue){needsReview.push(row.candidate_id);issues[row.candidate_id]=issue;}
    else entries.set(row.candidate_id,entry);
  }
  return {entries:Object.fromEntries(entries),approved:entries.size,needsReview,...(needsReview.length?{issues}:{})};
}

// 批准的是核验范围。按显示组整体校验，保留已办理的成员和需要单独处理的组。
export async function approvePendingGroups(groups,draft,checkValue,validation,locate){
  const entries={},remaining=[],locations=new Map();
  let approved=0;
  for(const group of groups){
    if(approvalGroupDecision(group,draft)!=='pending')continue;
    const members=approvalGroupMembers(group).filter(row=>canApproveClaim(row)&&
      !['approved','deferred'].includes(approvalEntry(draft,row)?.decision));
    const result=bulkApprovalEntries(members,draft,checkValue,validation);
    let ready=result.approved===members.length;
    for(const {quote} of members.flatMap(row=>row.anchors)){
      if(!ready)break;
      if(!locations.has(quote))locations.set(quote,await locate(quote));
      ready=locations.get(quote);
    }
    if(!ready){remaining.push(group.candidate_id);continue;}
    Object.assign(entries,result.entries);
    approved++;
  }
  return {entries,approved,remaining};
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
    if(!canApproveClaim(row)||approvalEntry(draft,row))continue;
    if(!row.claim||row.originalScope){
      const prior=context.originalApproval?.[row.candidate_id];
      if(prior?.binding===approvalRowIdentity(row)&&['approved','deferred'].includes(prior.decision))
        entries[row.candidate_id]={...prior,choice:boundCheckChoice(row,{...checkValue(row),...((prior.decision==='deferred'||row.originalScope)?{approved:false}:{})})};
      continue;
    }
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
  return Object.fromEntries(rows.filter(row=>row.claim&&!row.originalScope&&canApproveClaim(row)).flatMap(row=>{
    const entry=approvalEntry(draft,row);
    return entry&&['approved','deferred'].includes(entry.decision)?[[row.candidate_id,{binding:row.claim.binding,decision:entry.inherited?'confirmed':entry.decision}]]:[];
  }));
}

export function originalApprovalBindings(rows,draft){
  return Object.fromEntries(rows.filter(row=>(!row.claim||row.originalScope)&&canApproveClaim(row)).flatMap(row=>{
    const entry=approvalEntry(draft,row);
    return entry&&['approved','deferred'].includes(entry.decision)?[[row.candidate_id,{binding:entry.binding,decision:entry.decision,...(row.originalScope?{anchors:row.anchors}:{})}]]:[];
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
