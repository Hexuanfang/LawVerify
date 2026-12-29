import {approvalDecisionEntry,approvalEntry,approvalRowIdentity,canApproveClaim,specialtyChoice} from './claim-approval.js';
import {arbitrationDetails,arbitrationLabels} from './arbitration.js';
import {displayDate,validDate} from './date-input.js';

export const deadlineFields=[
  {key:'case_number',label:'原审案号',field:'case_number'},
  {key:'appellant',label:'上诉人',field:'subject'},
  {key:'decision',label:'裁判类型依据'},
  {key:'service',label:'送达日期及签收回证'},
];
export const judgmentKinds=['民事判决书','民事裁定书'];
export const serviceKinds=['送达回证','民事送达回证'];
export const appealValues={outcome:'裁判结果',amount:'金额',party:'当事人',beneficiary:'受益人',responsibility:'责任'};
export const appealKinds={statement:'原审陈述',change_request:'改判请求',opponent_request:'对方请求',new_request:'新增请求',new_evidence:'新证据'};
const identity=value=>value.normalize('NFKC').replace(/\s/gu,'');
const uniqueQuote=(source,quote)=>Boolean(quote&&source?.text?.split(quote).length===2);
export const closedDateList=value=>[...new Set((value||'').split(/[\s,，、]+/u).filter(Boolean))].sort();
export const maxClosedDates=366;

function originalField(source,label){
  const lines=(source?.text||'').split(/\r?\n/u);
  const values=lines.map(line=>line.match(new RegExp('^[ \\t]*'+label+'[ \\t]*[：:][ \\t]*(.+)$','u')))
    .filter(Boolean);
  return values.length===1?values[0][1].trim():'';
}

export function deadlineEvidence(selected,originalNumber,rule){
  const {case_number,appellant,decision,service,target}=selected;
  const number=case_number?.value;
  if(!number||!originalNumber||identity(number)!==identity(originalNumber))
    throw new Error('请核对核验方案与上诉状中的原审案号。');
  const judgment=decision?.source,receipt=service?.source;
  if(!judgment?.id||!receipt?.id||case_number.source?.id!==judgment.id||target?.source?.id!==judgment.id||
     appellant?.source?.id!==receipt.id||receipt.id===judgment.id)
    throw new Error('请为原审案号、裁判类型和上诉期限选择同一裁判，为上诉人和送达日期选择同一回证。');
  if([judgment,receipt].some(source=>identity(originalField(source,'案号'))!==identity(number)))
    throw new Error('裁判和送达回证须载明同一原审案号。');
  const type=originalField(judgment,'裁判类型');
  if(!judgmentKinds.includes(type)||type!==decision.materialKind||!decision.row.statement.includes(type)||
     originalField(judgment,'可上诉')!=='是')
    throw new Error('请核对裁判类型和可上诉性。');
  if(!appellant.value||originalField(receipt,'受送达人')!==appellant.value||
     originalField(receipt,'送达文书')!==type||originalField(receipt,'送达方式')!=='直接送达'||
     originalField(receipt,'签收状态')!=='已签收')
    throw new Error('请核对受送达人、送达文书、直接送达方式和已签收状态。');
  const served=originalField(receipt,'送达日期');
  if(!validDate(served)||!service.row.statement.includes(served))throw new Error('请核对回证与上诉状中的送达日期。');
  if(rule&&(served<rule.effectiveFrom||served>rule.effectiveUntil))throw new Error('签收日超出所选规则的有效期。');
  return {type,served,recipient:appellant.value};
}

export function deadlineRule(form){
  const {ruleId,sourceUrl,effectiveFrom,effectiveUntil,calendarVersion,calendarFrom,calendarUntil}=form;
  const closedDates=closedDateList(form.closedDates);
  const judgmentDays=Number(form.judgmentDays),rulingDays=Number(form.rulingDays);
  if(!ruleId?.trim()||!calendarVersion?.trim()||ruleId.length>160||calendarVersion.length>160)throw new Error('请填写规则标识及日历版本。');
  const url=URL.canParse(sourceUrl)?new URL(sourceUrl):null;
  if(!url||url.protocol!=='https:'||url.username||url.password||sourceUrl.length>400)throw new Error('请填写公开 HTTPS 规则出处。');
  if(![judgmentDays,rulingDays].every(days=>Number.isInteger(days)&&days>=1&&days<=365))throw new Error('请核对判决和裁定的期限天数。');
  if(![effectiveFrom,effectiveUntil,calendarFrom,calendarUntil].every(validDate)||effectiveFrom>effectiveUntil||calendarFrom>calendarUntil||
    closedDates.length>maxClosedDates||closedDates.some(value=>!validDate(value)||value<calendarFrom||value>calendarUntil))
    throw new Error('请核对规则、日历起止日期和休假日。');
  if(!form.ordinaryDomestic||!form.sourceReviewed||!form.calendarReviewed)throw new Error('请确认适用范围、期限规则和休假日历。');
  return {approved:true,ordinaryDomestic:true,sourceReviewed:true,calendarReviewed:true,
    ruleId:ruleId.trim(),sourceUrl:sourceUrl.trim(),effectiveFrom,effectiveUntil,judgmentDays,rulingDays,
    calendarVersion:calendarVersion.trim(),calendarFrom,calendarUntil,closedDates};
}

export function appealTargets(rows,upstream){
  return rows.filter(row=>canApproveClaim(row)&&!row.originalScope).flatMap(row=>{
    const kind=/^\s*上诉期限\s*[：:]/u.test(row.statement)?'appeal_deadline':
      row.claim?.element_type==='E-ERR'||/原审判项|原审判决|一审判决|上诉请求|改判|撤销原判|发回重审/u.test(row.statement)?'appeal_comparison':null;
    if(!kind)return [];
    const match=upstream.specialtyCandidates?.find(item=>item.kind===kind&&item.checkId===row.candidate_id);
    return [{kind,row,id:match?.id||kind+':'+row.candidate_id}];
  });
}

// 只预填单行、单项、金额唯一的判项。完整性和对照目标仍须逐项确认。
export function dispositionSuggestion(row,original,number){
  if(!number||identity(originalField(original,'案号'))!==identity(number))return {};
  const quote=originalField(original,'判决如下');
  const match=quote.match(/^(?:原告|被告)(?:支付|偿还|返还|赔偿)(货款|借款|本金|利息|违约金|赔偿金)(\d+(?:\.\d{1,2})?)元[。.]?$/u);
  if(!match||!uniqueQuote(original,quote))return {};
  const [,matter,amount]=match;
  const items=[{id:'1',matter,quote,values:{amount}}];
  const request=row.claim?.element_type==='E-CLAIM'&&/^请求改判|^改判/u.test(row.statement);
  const statement=row.claim?.element_type==='E-ERR';
  const amounts=[...row.statement.matchAll(/(\d+(?:\.\d{1,2})?)元/gu)];
  const values=(request||statement)&&amounts.length===1&&row.statement.includes(matter)?{amount:amounts[0][1]}:{};
  return {originalId:original.id,items,values,checkKind:request?'change_request':'statement'};
}

function confirmedValues(values,quote){
  const result={};
  for(const key of Object.keys(appealValues)){
    const value=values?.[key]?.trim();
    if(!value)continue;
    if(value.length>120||!identity(quote).includes(identity(value)))throw new Error('判项值须出现在对应原文中。');
    result[key]=value;
  }
  return result;
}

export function comparisonParameters(row,form,sources,originalNumber){
  const source=(id,quote,kinds)=>{
    const matches=sources.filter(item=>item.id===id);
    if(matches.length!==1||!kinds.includes(matches[0].kind)||!uniqueQuote(matches[0],quote))throw new Error('请核对来源类型和唯一原文摘录。');
    return {evidenceId:id,quote};
  };
  const original=sources.find(item=>item.id===form.originalId);
  if(!originalNumber?.trim()||!original?.text?.split('\n').some(line=>/^\s*案号\s*[：:]/u.test(line)&&identity(line.split(/[：:]/u).slice(1).join(':'))===identity(originalNumber)))
    throw new Error('请核对原审案号和裁判书。');
  const items=form.items.map(item=>{
    const id=item.id.trim(),matter=item.matter.trim(),quote=item.quote.trim();
    if(!id||id.length>80||!matter||matter.length>120||!quote||quote.length>4000||!uniqueQuote(original,quote))throw new Error('请填写判项编号、事项及唯一摘录。');
    return {id,matter,quote,values:confirmedValues(item.values,quote)};
  });
  const ids=new Set(items.map(item=>item.id));
  if(!items.length||items.length>30||ids.size!==items.length)throw new Error('请核对判项数量及重复编号。');
  const checkKind=form.checkKind;
  const targets=checkKind==='new_request'?[]:form.targets.filter(id=>ids.has(id));
  if(!appealKinds[checkKind]||checkKind!=='new_request'&&!targets.length||targets.length>12)throw new Error('请确认对照类型及目标判项。');
  const values=confirmedValues(form.values,row.statement);
  if(checkKind==='statement'&&!Object.keys(values).length)throw new Error('请确认当前陈述中的判项值。');
  const extra=form.sources.map(item=>source(item.id,item.quote.trim(),[item.kind]));
  if(checkKind==='new_evidence'&&!extra.length)throw new Error('请绑定新证据原文。');
  const parameters={original:source(form.originalId,items[0].quote,judgmentKinds),items,complete:form.complete===true,checkKind,targets,values,sources:extra};
  if(form.correction?.enabled){
    const {id,items:updates,complete}=form.correction;
    const corrected=updates.filter(item=>item.quote.trim()).map(item=>{
      const quote=item.quote.trim();
      if(!ids.has(item.id))throw new Error('请选择补正对应的原审判项。');
      source(id,quote,['补正裁定书']);
      return {id:item.id,quote,values:confirmedValues(item.values,quote)};
    });
    if(!corrected.length||new Set(corrected.map(item=>item.id)).size!==corrected.length)throw new Error('请确认补正判项。');
    parameters.correction={enabled:true,source:source(id,corrected[0].quote,['补正裁定书']),items:corrected,complete:complete===true};
  }
  return parameters;
}

export function bindComparison(draft,target,parameters,kind,number){
  const {id,row}=target;
  const key=row.candidate_id;
  const prior=approvalEntry(draft,row);
  if(prior?.decision==='deferred'||!row.sources.some(source=>source.id===parameters.original.evidenceId))throw new Error('请先核对当前主张与原审裁判的关联。');
  const choice=specialtyChoice(prior?.choice,{approved:true,issue:'原审判项对照 · '+number,kinds:[kind],evidenceId:parameters.original.evidenceId,facts:{}});
  const entry=approvalDecisionEntry(row,'editing',choice);
  const specialty={kind:'appeal_comparison',requested:true,approved:true,checkId:key,parameters};
  const other=Object.entries(draft.specialties||{}).find(([name,item])=>name!==id&&item.approved&&item.kind===specialty.kind);
  if(other){
    const previous=other[1].parameters;
    const decision=params=>JSON.stringify([params.original.evidenceId,params.items,params.complete,params.correction]);
    if(decision(previous)!==decision(parameters))throw new Error('同一文书须使用相同原审判项及补正配置。');
  }
  return {...draft,entries:{...draft.entries,[key]:entry},specialties:{...draft.specialties,[id]:specialty},
    saleBindings:{...draft.saleBindings,[id]:{[key]:{binding:approvalRowIdentity(row),choice:entry.choice,previous:prior}}}};
}

export function deadlineDetails(calculation){
  const input=calculation?.inputs;
  if(!input||[input.case_number,input.appellant,input.decision_type,input.served_on,input.days,input.nominal,
    calculation.calculated,calculation.rule_id,calculation.rule_version,calculation.calendar_version].some(value=>value==null))return [];
  const lines=['原审案号 '+input.case_number+' · 上诉人 '+input.appellant+' · '+input.decision_type,
    '直接送达 · '+input.appellant+' 已签收 '+displayDate(input.served_on)+' · 送达当日不计入 · 期限 '+input.days+' 日 · 期满 '+displayDate(input.nominal),
    (input.nominal!==calculation.calculated?'顺延至 ':'复算截止日 ')+displayDate(calculation.calculated)];
  if(calculation.asserted&&calculation.difference_days!=null)lines.push('文书日期 '+displayDate(calculation.asserted)+' · 差额（复算减文书）'+calculation.difference_days+' 日');
  else lines.push('文书期限待填写');
  lines.push('规则 '+calculation.rule_id+' · '+calculation.rule_version+' · 日历 '+calculation.calendar_version);
  return lines;
}

const comparisonCodes={MATCH:'陈述一致',MISSTATEMENT:'原审陈述不一致',CHANGE_REQUESTED:'已关联改判请求',
  OPPONENT_REQUEST_LINKED:'已关联对方请求',NEW_REQUEST_REVIEW:'新增请求待复核',NEW_EVIDENCE_LINKED:'已关联新证据',
  NEW_EVIDENCE_MISSING:'缺少新证据',DISPOSITION_VALUE_MISSING:'原审判项值缺失',MISSING_DISPOSITION:'缺少原审判项',
  ORIGINAL_CASE_MISMATCH:'原审案号不一致',AMBIGUOUS_TARGET:'目标判项不唯一',TARGET_NOT_FOUND:'目标判项缺失'};

const filingLabels={COMPLAINT:'起诉请求',DEFENSE:'答辩请求',COUNTERCLAIM:'反诉请求'};
const filingSources={original_claim:'起诉状',original_defense:'答辩状',counterclaim_filing:'反诉状',evidence_list:'证据清单',
  transaction:'交易凭证',payment:'付款凭证'};

function filingResults(receipt,items,context){
  const results=items.flatMap(item=>(item.harnessResult?.review?.first_instance?.checks||[]).map(check=>({check,item})));
  const checks=receipt?.claimReview?.checks||receipt?.reviewPlan?.checks||[];
  const selected=Object.entries(context.checks||{}).filter(([,choice])=>choice.approved&&choice.procedureSourceIds?.length);
  return selected.map(([checkId,choice])=>{
    const targets=checks.filter(row=>row.check_id===checkId);
    const target=targets.length===1?targets[0]:null;
    const matches=results.filter(({check,item})=>check.check_id===checkId&&item.fragmentId===target?.fragment_id);
    const check=matches.length===1&&target?.binding===choice.claimBinding&&
      target.anchors?.some(anchor=>anchor.quote&&anchor.quote===matches[0].check.anchor?.quote&&
        choice.anchors?.some(bound=>bound.quote===anchor.quote&&bound.start===anchor.start&&bound.end===anchor.end))?matches[0].check:null;
    const references=check?.references||[];
    const complete=check?.verdict==='SUPPORTED'&&(!target.status||target.status==='SUPPORTED')&&
      choice.procedureSourceIds.every(id=>references.some(ref=>ref.evidence_id===id));
    const details=check?[filingLabels[check.filing_type],check.matter].filter(Boolean):[];
    const gaps=(check?.missing_sources||[]).map(key=>'缺少'+(filingSources[key]||'必要来源'));
    if(check&&choice.procedureSourceIds.some(id=>!references.some(ref=>ref.evidence_id===id)))gaps.push('所选文书原文未全部核实');
    if(check?.code==='ROLE_ACTION_UNCONFIRMED')gaps.push('当事人身份或请求类型待确认');
    return {id:'filing-'+checkId,kind:'first_instance',checkId,label:'一审文书对照',target,details,gaps,
      status:complete?'对照完成':'待核',calculation:check,reason:check?'':'未取得与当前主张匹配的专项回执。'};
  });
}

export function procedureResults(receipt,items=[],context={}){
  const filings=filingResults(receipt,items,context);
  const findings=(receipt?.caseReview?.issues||[]).flatMap(issue=>issue.procedure_review?.checks||[]);
  const procedures=(receipt?.specialtyConfiguration||[]).filter(row=>(row.kind==='appeal_comparison'||arbitrationLabels[row.kind])&&row.state!=='NOT_REQUESTED').map(row=>{
    const arbitration=Boolean(arbitrationLabels[row.kind]);
    const target=receipt.claimReview?.checks?.find(check=>check.check_id===row.checkId)||
      receipt.reviewPlan?.checks?.find(check=>check.check_id===row.checkId);
    const related=findings.filter(check=>check.check_id===row.checkId);
    const local=items.flatMap(item=>item.harnessResult?.review?.[arbitration?'arbitration':'appeal_comparison']?.checks||[]).filter(check=>check.check_id===row.checkId);
    const matches=related.length?related:local;
    const check=row.state==='BOUND'&&matches.length===1?matches[0]:null;
    const status=check?comparisonCodes[check.code]||'待核':row.state==='NEEDS_APPROVAL'?'待批准':'待核';
    const details=(check?.relations||[]).flatMap(relation=>[
      '判项 '+relation.item_id+' · '+(comparisonCodes[relation.code]||'待核'),
      ...(relation.differences||[]).map(diff=>(appealValues[diff.field]||diff.field)+' · 原审 '+(diff.original??'待核')+' · 当前 '+diff.asserted)
    ]);
    const references=[...(check?.references||[]),...(check?.relations||[]).flatMap(item=>item.superseded?[item.superseded]:[])];
    const result=arbitration&&check?arbitrationDetails(check):{status,details};
    return {...row,label:arbitrationLabels[row.kind]||'原审判项对照',target,...result,gaps:[],calculation:check&&{...check,references},
      reason:check?'':row.reason||'未取得唯一的专项对照结果。'};
  });
  return [...filings,...procedures];
}
