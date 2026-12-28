import {approvalDecisionEntry,approvalEntry,approvalRowIdentity,canApproveClaim,specialtyChoice} from './claim-approval.js';
import {displayDate,validDate as date} from './date-input.js';

export const arbitrationLabels={arbitration_claim:'仲裁协议与请求对照',arbitration_period:'仲裁程序期限',arbitration_objection:'仲裁异议时间对照'};
export const agreementKinds=['仲裁协议','仲裁条款','仲裁补充协议','合同'];
export const noticeKinds=['仲裁受理通知书','仲裁答辩通知书','仲裁反请求通知书'];
const clean=value=>(value||'').normalize('NFKC').replace(/\s/gu,'');
const list=value=>[...new Set((value||'').split(/[\n、，,]+/u).map(item=>item.trim()).filter(Boolean))];
const field=(source,label)=>source.text.split('\n').map(line=>line.trim()).find(line=>line.startsWith(label+'：')||line.startsWith(label+':'))?.slice(label.length+1).trim();

export function arbitrationTargets(rows,upstream){
  return rows.filter(row=>canApproveClaim(row)&&!row.originalScope).flatMap(row=>{
    const kind=/仲裁.*异议|首次开庭/u.test(row.statement)?'arbitration_objection':
      /仲裁.*期限|答辩期限|反请求期限/u.test(row.statement)?'arbitration_period':
      /仲裁协议|仲裁请求|反请求|^请求[^。；]*仲裁委员会/u.test(row.statement)?'arbitration_claim':null;
    if(!kind)return [];
    const match=upstream.specialtyCandidates?.find(item=>item.kind===kind&&item.checkId===row.candidate_id);
    return [{kind,row,id:match?.id||kind+':'+row.candidate_id}];
  });
}

export function arbitrationConfiguration(target,form,sources,number){
  const {kind,row}=target;
  const source=(id,quote,kinds)=>{
    const options=sources.filter(item=>item.id===id);
    const item=options[0];
    if(options.length!==1||!kinds.includes(item.kind)||!quote?.trim()||quote.length>4000||item.text.split(quote).length!==2)
      throw new Error('请核对来源类型和唯一原文摘录。');
    return item;
  };
  const ref=(item,quote)=>({evidenceId:item.id,quote});
  const docket=item=>{
    if(!number||clean(field(item,'仲裁案号'))!==clean(number))throw new Error('请核对原件与方案中的仲裁案号。');
  };
  const required=value=>{if(!value?.trim()||value.length>160)throw new Error('请补齐仲裁事项、主体及机构。');return value.trim();};
  const grounded=(text,values)=>{
    if(!values.length||values.length>20||values.some(value=>!clean(text).includes(clean(required(value)))))throw new Error('请核对原文中的主体、机构及事项。');
    return values;
  };
  if(kind==='arbitration_claim'){
    const parties=grounded(row.statement,list(form.parties));
    const matter=required(form.matter);
    const institution=form.institution?.trim();
    grounded(row.statement,[matter,...(institution?[institution]:[])]);
    const agreements=form.agreements.map(entry=>{
      const item=source(entry.sourceId,entry.quote,agreementKinds);
      const id=required(entry.id);
      const parties=grounded(entry.quote,list(entry.parties));
      const matters=grounded(entry.quote,list(entry.matters));
      const institution=required(entry.institution);
      grounded(entry.quote,[institution]);
      if(id.length>80)throw new Error('协议编号最多 80 字。');
      return {id,source:ref(item,entry.quote),parties,matters,institution,...(entry.supersedes?{supersedes:entry.supersedes}:{})};
    });
    const ids=new Set(agreements.map(item=>item.id));
    if(!agreements.length||agreements.length>20||ids.size!==agreements.length||
      agreements.some(item=>item.supersedes&&(!ids.has(item.supersedes)||item.supersedes===item.id)))
      throw new Error('请核对协议编号和替代关系。');
    return {parameters:{agreements,parties,matter,institution,counterclaim:!!form.counterclaim},primary:agreements[0].source.evidenceId};
  }
  if(kind==='arbitration_objection'){
    const submission=source(form.submissionId,form.submissionQuote,['仲裁异议提交记录']);
    const hearing=source(form.hearingId,form.hearingQuote,['仲裁庭审记录']);
    docket(submission);docket(hearing);
    if(!date(field(submission,'提交日期'))||!date(field(hearing,'首次开庭日期')))throw new Error('请核对提交和首次开庭日期。');
    return {parameters:{submission:ref(submission,form.submissionQuote),hearing:ref(hearing,form.hearingQuote)},primary:submission.id};
  }
  const notice=source(form.noticeId,form.noticeQuote,noticeKinds);
  const rule=source(form.ruleId,form.ruleQuote,['机构仲裁规则']);
  docket(notice);
  const institution=required(form.institution),recipient=required(form.recipient),period=required(form.period);
  const version=required(form.version),days=Number(form.days),served=field(notice,'送达日期');
  if(!rule.isolated||!form.reviewed||!date(served)||!date(form.from)||!date(form.until)||served<form.from||served>=form.until||
    !Number.isInteger(days)||days<1||days>365||version.length>100)throw new Error('请核对隔离规则、版本、有效期、送达日和期限天数。');
  if(field(notice,'送达对象')!==recipient||field(notice,'仲裁机构')!==institution||field(rule,'仲裁机构')!==institution||
    field(rule,'规则版本')!==version||field(rule,'生效日期')!==form.from||
    ![period,'送达次日','自然日','节假日不顺延'].every(value=>form.ruleQuote.includes(value))||
    !new RegExp('(^|[^0-9])'+days+'\\s*日','u').test(form.ruleQuote))
    throw new Error('请核对通知与机构规则原文的主体、期限和计日方式。');
  if(form.assertedDeadline&&(!date(form.assertedDeadline)||!row.statement.includes(form.assertedDeadline)))throw new Error('文书期限须来自当前原文。');
  return {parameters:{notice:ref(notice,form.noticeQuote),institution,recipient,period,assertedDeadline:form.assertedDeadline||''},
    rule:{approved:true,source:ref(rule,form.ruleQuote),version,from:form.from,until:form.until,days},primary:notice.id};
}

export function bindArbitration(draft,target,configuration,materials){
  const {id,kind,row}=target;
  const key=row.candidate_id;
  const prior=approvalEntry(draft,row);
  const source=row.sources?.find(item=>item.id===configuration.primary);
  const materialKind=materials[source?.materialId]?.kind;
  if(prior?.decision==='deferred'||!materialKind)throw new Error('请确认当前主张与主要来源的关联。');
  const choice=specialtyChoice(prior?.choice,{approved:true,issue:arbitrationLabels[kind],kinds:[materialKind],evidenceId:source.id,facts:{}});
  const entry=approvalDecisionEntry(row,'editing',choice);
  const {parameters,rule}=configuration;
  const specialty={requested:true,approved:true,kind,checkId:key,parameters,...(rule?{rule}:{})};
  return {...draft,entries:{...draft.entries,[key]:entry},specialties:{...draft.specialties,[id]:specialty},
    saleBindings:{...draft.saleBindings,[id]:{[key]:{binding:approvalRowIdentity(row),choice:entry.choice,previous:prior}}}};
}

const resultLabels={AGREEMENT_MATCH:'协议与请求一致',INSTITUTION_MISMATCH:'仲裁机构不一致',PARTY_SCOPE_UNCONFIRMED:'主体范围待核',
  MATTER_OUTSIDE_REVIEWED_SCOPE:'事项超出已核范围',AGREEMENT_SCOPE_UNCONFIRMED:'适用协议待核',AGREEMENT_MISSING:'缺少协议',
  PERIOD_CALCULATED:'期限已复算',PERIOD_MISMATCH:'期限不一致',RULE_VERSION_UNCONFIRMED:'规则版本待核',
  RULE_CONTENT_UNCONFIRMED:'规则内容待核',NOTICE_SCOPE_UNCONFIRMED:'通知范围待核',OBJECTION_TIMING_REVIEW:'异议时间待律师复核',
  OBJECTION_ORDER_MATCH:'提交先后一致',OBJECTION_ORDER_MISMATCH:'提交先后不一致',OBJECTION_CASE_UNCONFIRMED:'仲裁案号待核'};
export function arbitrationDetails(check){
  const details=[];
  if(check.institution)details.push([check.institution,check.parties?.join('、'),check.matters?.join('、')].filter(Boolean).join(' · '));
  if(check.deadline)details.push('送达 '+displayDate(check.event_date)+' · '+check.days+' 日 · 截止 '+displayDate(check.deadline)+' · 机构仲裁规则 '+check.rule_version);
  if(check.timing)details.push('提交 '+displayDate(check.submitted_on)+' · 首次开庭 '+displayDate(check.first_hearing_on)+' · '+
    ({BEFORE:'开庭前提交',AFTER:'开庭后提交',SAME_DAY_UNCONFIRMED:'同日，先后待核'}[check.timing]||'先后待核'));
  if(check.timing)details.push('仅核对提交与开庭的先后，异议效力须另行复核。');
  return {status:resultLabels[check.code]||'待核',details};
}
