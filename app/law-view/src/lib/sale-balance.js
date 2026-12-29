import {approvalDecisionEntry, approvalEntry, approvalRowIdentity, canApproveClaim, sameEvidenceGroup, specialtyChoice} from './claim-approval.js';
import {procedureResults,deadlineDetails,deadlineFields,deadlineRule,deadlineEvidence,judgmentKinds,serviceKinds} from './appeal.js';
import {arbitrationLabels} from './arbitration.js';
import {automaticResults,legalLabels,legalResults} from './legal-specialties.js';
import {displayDate,displayMessageDates} from './date-input.js';

export const saleFields = [
  {key:'number', label:'买卖合同编号', field:'identifier'},
  {key:'buyer', label:'买方', field:'subject'},
  {key:'cutoff', label:'核算截止日', field:'date'},
  {key:'due', label:'已到期货款依据'},
  {key:'paid', label:'已分配付款依据'},
];
export const loanFields = [
  {key:'number',label:'借款编号',field:'identifier'},
  {key:'borrower',label:'借款人',field:'subject'},
  {key:'cutoff',label:'核算截止日',field:'date'},
  {key:'principal',label:'合同本金依据'},
  {key:'ledger',label:'放款及还本依据'},
];
export const calculationLabels={sale_balance:'货款余额复算',loan_balance:'借款本金余额复算',loan_interest:'借款利息复算',appeal_deadline:'上诉期限复算'};
const saleRule = {approved:true, template:'due_less_allocated_payments', currency:'CNY'};
const loanKind=kind=>kind==='loan_balance'||kind==='loan_interest';
export function loanFormFields(kind,rows){
  const cutoff=kind==='loan_interest'?'计息截止日':'余额截止日';
  const hasCutoff=rows.some(row=>row.statement.trim().startsWith(cutoff));
  const fields=loanFields.map(field=>field.key==='cutoff'&&hasCutoff?{...field,label:cutoff}:field);
  if(kind==='loan_interest'&&rows.some(row=>/^\s*年利率\s*[:：]/u.test(row.statement)))
    fields.push({key:'rate',label:'合同年利率依据'});
  return fields;
}
export function kindFor(key,kind){
  if(kind==='appeal_deadline')return ['appellant','service'].includes(key)?'送达回证':'民事判决书或裁定书';
  if(loanKind(kind))return ['ledger','cutoff'].includes(key)?'放款及还款流水':'借款合同';
  return key==='paid'?'货款分配流水':'买卖合同';
}
const calculationGaps = {
  CALCULATION_SOURCE_PREREQUISITES_REQUIRED:'必要凭证尚未核实，请核对买卖合同和货款分配流水。',
  CALCULATION_FACT_PREREQUISITES_REQUIRED:'请核实合同编号、买方和核算截止日。',
  CALCULATION_DATE_UNCONFIRMED:'核算截止日未确认到日。',
  CALCULATION_TARGET_REQUIRED:'余额原文未能唯一定位。',
  CALCULATION_TARGET_TYPE_MISMATCH:'余额原文格式不符合复算要求。',
  CALCULATION_ISSUE_SCOPE_MISMATCH:'关联检查项须属于同一争点。',
};

export function saleTargets(rows, upstream) {
  const candidates = new Map((upstream.specialtyCandidates || [])
    .filter(row => row.kind === 'sale_balance').map(row => [row.checkId,row.id]));
  return rows.filter(row => canApproveClaim(row) && !row.originalScope && /^\s*货款余额\s*[：:]/u.test(row.statement))
    .map(row => ({row, id:candidates.get(row.candidate_id) || 'sale_balance:'+row.candidate_id}));
}

export function loanTargets(rows,upstream){
  return rows.filter(row=>canApproveClaim(row)&&!row.originalScope).flatMap(row=>{
    const kind=/^\s*借款本金余额\s*[：:]/u.test(row.statement)?'loan_balance':
      /^\s*利息合计\s*[：:]/u.test(row.statement)?'loan_interest':null;
    if(!kind)return [];
    const candidate=upstream.specialtyCandidates?.find(item=>item.kind===kind&&item.checkId===row.candidate_id);
    return [{row,kind,id:candidate?.id||kind+':'+row.candidate_id}];
  });
}

export function saleOptions(rows, materials, field, kind='sale_balance') {
  const options = [];
  for (const row of rows) {
    if (!canApproveClaim(row) || row.originalScope) continue;
    if(kind==='appeal_deadline'&&field.key==='case_number'&&!/^\s*(?:原审|一审)案号\s*[:：]/u.test(row.statement))continue;
    if(kind==='appeal_deadline'&&field.key==='appellant'&&!/^\s*上诉人\s*[:：]/u.test(row.statement))continue;
    if(field.key==='decision'&&!/裁判类型|民事判决书|民事裁定书/u.test(row.statement))continue;
    if(field.key==='service'&&!/送达日期|签收日期|签收日/u.test(row.statement))continue;
    if (field.key==='due' && !/已到期货款|到期货款|应付货款/u.test(row.statement)) continue;
    if (kind==='sale_balance'&&field.key==='buyer'&&!/买方/u.test(row.statement)) continue;
    if (field.key==='paid' && !/已分配付款|已付款|已支付|已付货款|实际支付货款/u.test(row.statement)) continue;
    if (loanKind(kind)&&field.key==='number'&&!/^\s*借款编号\s*[:：]/u.test(row.statement))continue;
    if (loanKind(kind)&&field.key==='borrower'&&!/^\s*借款人\s*[:：]/u.test(row.statement))continue;
    if (loanKind(kind)&&field.key==='cutoff'&&!row.statement.trim().startsWith(field.label)&&
        !(field.label==='核算截止日'&&/^\s*(?:余额截止日|计息截止日)\s*[:：]/u.test(row.statement)))continue;
    if (field.key==='principal'&&!/^\s*(?:合同本金|借款本金)\s*[:：]/u.test(row.statement))continue;
    if (field.key==='rate'&&!/^\s*年利率\s*[:：]/u.test(row.statement))continue;
    if (field.key==='ledger'&&!/流水|归还本金|还本|放款/u.test(row.statement))continue;
    const values = field.field ? row.factCandidates?.[field.field] || [] : [''];
    for (const value of values) {
      if (field.field && (!value || !row.statement.includes(value))) continue;
      for (const source of row.sources || []) {
        const materialKind=materials[source.materialId]?.kind;
        const supported=kind==='appeal_deadline'?
          (['appellant','service'].includes(field.key)?serviceKinds:judgmentKinds).includes(materialKind):
          materialKind===kindFor(field.key,kind);
        if(!supported)continue;
        options.push({row, source, value, materialKind, id:JSON.stringify([row.candidate_id,source.id,value])});
      }
    }
  }
  return options;
}

function saleDependencies(specialty) {
  return [specialty.checkId, ...(specialty.requiredCheckIds || [])];
}

// 只更新选择的检查项。专项确认不能替代普通主张的批准。
export function removeSale(draft, target, deferred=false) {
  const specialties={...draft.specialties};
  const saleBindings={...draft.saleBindings};
  const entries={...draft.entries};
  for (const [key,binding] of Object.entries(saleBindings[target.id]||{})) {
    if(Object.entries(saleBindings).some(([id,other])=>id!==target.id&&other[key]))continue;
    const current=entries[key];
    if (!current || current.binding!==binding.binding) continue;
    if (binding.previous) entries[key]={...binding.previous,decision:current.decision};
    else if (current.decision==='editing') delete entries[key];
    else entries[key]={...current,choice:{approved:false,anchors:current.choice.anchors}};
  }
  delete saleBindings[target.id];
  if(target.kind==='rule_applicability'){
    for(const [id,item] of Object.entries(specialties)){
      if((item.parameters||item.comparison)?.ruleSpecialtyId===target.id)specialties[id]={...item,approved:false};
    }
  }
  if (deferred) specialties[target.id]={kind:target.kind||'sale_balance',checkId:target.row.candidate_id,requested:true,approved:false};
  else delete specialties[target.id];
  return {...draft,entries,specialties,saleBindings};
}

export function saveSale(draft, target, selected, checkValue, parameters) {
  const {id,row,kind='sale_balance'} = target;
  const loan=loanKind(kind);
  const deadline=kind==='appeal_deadline';
  const rule=deadline?deadlineRule(parameters):loan?{approved:true,template:'simple_interest_actual_days',currency:'CNY',
    dayBasis:parameters?.dayBasis,rounding:parameters?.rounding}:saleRule;
  if(loan&&(![360,365,366].includes(rule.dayBasis)||!['HALF_UP','HALF_EVEN'].includes(rule.rounding)))
    throw new Error('请选择日基数和舍入方式。');
  if (draft.saleBindings?.[id]) draft=removeSale(draft,target);
  const entries = {...draft.entries};
  const required = new Set();
  const factRefs = {};
  const bindings = {};
  const number=deadline?selected.case_number?.value:selected.number?.value;
  if (!number) throw new Error(deadline?'请确认原审案号。':loan?'请确认借款编号。':'请确认买卖合同编号。');
  if(deadline)deadlineEvidence(selected,parameters.originalNumber,rule);
  const issue = (loan?'借款复算':calculationLabels[kind])+' · '+number;
  const fields=deadline?deadlineFields:loan?loanFields:saleFields;
  const rate=loan&&kind==='loan_interest'&&selected.rate?[{key:'rate'}]:[];
  for (const field of [...fields,...rate,{key:'target'}]) {
    const option = selected[field.key];
    if (!option || !canApproveClaim(option.row) || option.row.originalScope ||
        field.key === 'target' && option.row !== row) throw new Error('请确认当前原文和对应来源。');
    const {row:check,source,value} = option;
    if(loan){
      const expected=kindFor(field.key,kind)==='借款合同'?selected.number.source:selected.cutoff.source;
      if(source.id!==expected.id)throw new Error('请为同一笔借款选用一致的合同和流水原件。');
      for(const [label,expectedValue] of [['借款编号',number],['借款人',selected.borrower?.value]]){
        const matches=source.text?.split(/\r?\n/u).map(line=>line.match(new RegExp('^'+label+'\\s*[:：]\\s*(.+)$','u'))).filter(Boolean);
        if(matches?.length&&(matches.length!==1||matches[0][1].trim()!==expectedValue))
          throw new Error('原件中的'+label+'与所选事实不一致。');
      }
    }
    const key = check.candidate_id;
    const prior = approvalEntry(draft,check);
    if (prior?.decision === 'deferred') throw new Error('请先撤销相关主张的待核登记。');
    const previous = bindings[key] ? entries[key].choice : prior?.choice || checkValue(check);
    if (bindings[key] && previous.evidenceId !== source.id) throw new Error('同一检查项须使用一致的来源。');
    const facts = {...previous.facts};
    if (field.field) {
      if (!value || !check.statement.includes(value)) throw new Error('事实值与当前原文不符。');
      facts[field.field] = value;
      factRefs[field.key] = {checkId:key,field:field.field};
    }
    if (field.key !== 'target') required.add(key);
    const choice = specialtyChoice(previous,{approved:true, issue, ...(deadline?{}:{matter:number}), kinds:[option.materialKind||kindFor(field.key,kind)], evidenceId:source.id, facts});
    entries[key] = approvalDecisionEntry(check,!deadline&&prior?.decision === 'approved' ? 'approved' : 'editing',choice);
    bindings[key] = {binding:approvalRowIdentity(check),choice:entries[key].choice,previous:prior,
      slots:[...(bindings[key]?.slots||[]),field.key]};
  }
  const specialty = {kind, requested:true, approved:true, checkId:row.candidate_id,
    requiredCheckIds:[...required], factRefs, rule};
  for (const [otherId,other] of Object.entries(draft.specialties || {})) {
    if(otherId===id||!other.approved)continue;
    const shared=saleDependencies(other).filter(key=>bindings[key]);
    if(deadline&&other.kind===kind&&JSON.stringify(rule)!==JSON.stringify(other.rule))
      throw new Error('同一文书须使用相同的上诉期限规则和日历。');
    if(loan&&loanKind(other.kind)){
      if(other.rule?.dayBasis!==rule.dayBasis||other.rule?.rounding!==rule.rounding)
        throw new Error('同一文书的借款复算须使用相同日基数和舍入方式。');
      for(const key of shared){
        const prior=draft.saleBindings?.[otherId]?.[key];
        if(!prior||JSON.stringify(prior.choice)!==JSON.stringify(bindings[key].choice))
          throw new Error('共用主张的借款编号、来源或事实不一致。');
        bindings[key].previous=prior.previous;
      }
    }else if(shared.length){
      throw new Error('该检查项已用于另一项专项，请先核对原配置。');
    }
  }
  return {...draft,entries,specialties:{...draft.specialties,[id]:specialty},
    saleBindings:{...draft.saleBindings,[id]:bindings}};
}

function saleIssue(specialty, bindings, checks, rows) {
  if (!specialty.approved) return '';
  for (const key of saleDependencies(specialty)) {
    const row = rows.find(item => item.candidate_id === key);
    const choice = checks[key];
    const expected = bindings?.[key];
    if (!row || !choice?.approved || !row.sources?.some(source => source.id === choice.evidenceId)) return '请批准全部关联主张并确认来源。';
    if (bindings && !expected) return '复算绑定不完整，请重新确认。';
    if (expected && (approvalRowIdentity(row) !== expected.binding || !sameEvidenceGroup(choice,expected.choice) ||
        choice.evidenceId!==expected.choice.evidenceId || choice.issue!==expected.choice.issue ||
        choice.matter!==expected.choice.matter || choice.kinds?.[0]!==expected.choice.kinds[0] ||
        Object.entries(expected.choice.facts||{}).some(([key,value])=>choice.facts?.[key]!==value)))
      return '关联原文或来源已变化，请重新确认复算。';
  }
  return '';
}

export function saleConfigurations(specialties, bindings, checks, rows) {
  const current=Object.fromEntries(Object.entries(specialties).map(([id,value]) => {
    if ((!calculationLabels[value.kind]&&value.kind!=='appeal_comparison'&&!arbitrationLabels[value.kind]&&!legalLabels[value.kind]) || !saleIssue(value,bindings?.[id],checks,rows)) return [id,value];
    return [id,{...value,approved:false}];
  }));
  for(const [id,value] of Object.entries(current)){
    if(!['case_comparison','structured_argument'].includes(value.kind))continue;
    const rule=current[(value.parameters||value.comparison)?.ruleSpecialtyId];
    if(!rule?.approved||rule.kind!=='rule_applicability'||checks[rule.checkId]?.issue!==checks[value.checkId]?.issue)
      current[id]={...value,approved:false};
  }
  // 新一轮拆解会重新编号。只停用已失效且被同一配置唯一替代的旧目标，保留历史和主动暂缓项。
  const targets=new Set(rows.map(row=>row.candidate_id));
  const configured=Object.values(current).filter(value=>value.approved&&value.requested&&targets.has(value.checkId));
  for(const [id,value] of Object.entries(current)){
    if(value.approved||!value.requested||!value.parameters||targets.has(value.checkId))continue;
    const replacements=configured.filter(next=>next.kind===value.kind&&
      JSON.stringify(next.parameters)===JSON.stringify(value.parameters)&&
      JSON.stringify(next.rule)===JSON.stringify(value.rule));
    if(replacements.length===1)current[id]={...value,requested:false};
  }
  return current;
}

// 片段计算与全案核验有独立的前置条件。仅回显同一目标原文上的真实片段回执。
function fragmentCalculation(target,items,kind) {
  if (!target?.fragment_id) return null;
  const item=items.find(row=>row.fragmentId===target.fragment_id);
  const matches=(item?.harnessResult?.evidence?.claims||[]).filter(claim=>
    claim.statement===calculationLabels[kind] && claim.assessment_complete===true &&
    ['SUPPORTED','CONTRADICTED'].includes(claim.verdict) && claim.quote &&
    item.text.slice(claim.start,claim.end)===claim.quote &&
    (!target.statement||claim.quote===target.statement));
  return matches.length===1?matches[0]:null;
}

function saleGaps(configuration,items) {
  const ids=new Set(configuration?.requiredCheckIds||[]);
  return items.flatMap(item=>(item.harnessResult?.review?.checks||[])
    .filter(check=>ids.has(check.check_id)&&check.all_necessary_supported===false)
    .map(check=>[item.text,...(check.sources||[]).filter(source=>source.verdict!=='SUPPORTED')
      .map(source=>source.reason)].filter(Boolean).join(' · ')));
}

function loanDetails(calculation){
  const input=calculation?.inputs;
  if(!input||calculation.currency!=='CNY'||[input.number,input.borrower,input.cutoff,input.principal,
    calculation.calculated,calculation.rule_id,calculation.rule_version].some(value=>value==null))return [];
  const details=['借款 '+input.number+' · 借款人 '+input.borrower+' · 截止 '+displayDate(input.cutoff)];
  if(calculation.kind==='loan_balance'){
    if(input.paid==null)return [];
    details.push('实际放款 '+input.principal+' 元 − 归还本金 '+input.paid+' 元 = 本金余额 '+calculation.calculated+' 元');
  }else{
    if(input.annual_rate==null||!input.day_basis||!input.rounding||!calculation.segments?.length||
      calculation.segments.some(segment=>[segment.first,segment.last,segment.days,segment.principal].some(value=>value==null)))return [];
    const rate=calculation.references?.find(ref=>/^\s*年利率\s*[:：]/u.test(ref.quote))?.quote;
    details.push((rate||'年利率 '+input.annual_rate)+' · 日基数 '+input.day_basis+' · '+({HALF_UP:'四舍五入',HALF_EVEN:'四舍六入五成双'}[input.rounding]||input.rounding));
    for(const segment of calculation.segments)details.push(displayDate(segment.first)+' 至 '+displayDate(segment.last)+' 前 · 本金 '+segment.principal+' 元 · '+segment.days+' 天');
    details.push('复算利息 '+calculation.calculated+' 元');
  }
  if(calculation.asserted!=null&&calculation.difference!=null)details.push('文书金额 '+calculation.asserted+' 元 · 差额（复算减文书）'+calculation.difference+' 元');
  details.push('规则 '+calculation.rule_id+' · '+calculation.rule_version);
  return details;
}

export function saleResults(receipt,items=[],context={}) {
  const calculations = receipt?.caseReview?.calculations || [];
  const configurations=context.specialties||{};
  const candidates=(receipt?.specialtyConfiguration||[]).filter(row=>calculationLabels[row.kind]);
  const targetFor=row=>receipt.claimReview?.checks?.find(check=>check.check_id===row.checkId) ||
    receipt.reviewPlan?.checks?.find(check=>check.check_id===row.checkId);
  // 老回执可能同时保留整段原文编号和拆解后的检查项。只合并原文完全一致的同段候选。
  const originalIds=new Set(candidates.filter(row=>row.state==='BOUND').flatMap(row=>{
    const target=targetFor(row);
    const item=items.find(entry=>entry.fragmentId===target?.fragment_id);
    return item?.text && item.text===target.statement ? [item.fragmentId+'.1'] : [];
  }));
  return candidates.filter(row=>row.state!=='NOT_REQUESTED'||configurations[row.id]?.requested||
    targetFor(row)||!originalIds.has(row.checkId)).map(row => {
    const matches = calculations.filter(item => item.calculation_id === row.id && item.kind === row.kind &&
      item.target_check_id === row.checkId);
    const calculation = row.state === 'BOUND' && matches.length === 1 ? matches[0] : null;
    const state = {NOT_REQUESTED:'未请求', NEEDS_INPUT:'条件不足', NEEDS_APPROVAL:'待批准', STALE:'绑定已失效',
      BOUND:'已绑定，未取得可核对的复算结果'}[row.state] || '状态待核对';
    const failure=calculations.find(item=>item.calculation_id===row.id && item.status==='INDETERMINATE' && !item.target_check_id);
    const subject=row.kind==='appeal_deadline'?'期限':'金额';
    const pendingValue=calculation?.asserted==null&&(loanKind(row.kind)||row.kind==='appeal_deadline');
    const status = calculation ? ({SUPPORTED:pendingValue?'已复算，文书'+subject+'待核':subject+'一致', CONTRADICTED:subject+'不一致', INDETERMINATE:'待核'}[calculation.status] || '待核')
      : row.state==='BOUND' && failure?'待核':state;
    const input = calculation?.inputs;
    const details = row.kind==='appeal_deadline'?deadlineDetails(calculation):loanKind(row.kind)?loanDetails(calculation):input && calculation.currency === 'CNY' && calculation.calculated != null &&
      [input.number,input.buyer,input.first,input.cutoff,input.due,input.paid,calculation.rule_id,calculation.rule_version].every(value=>value!=null) ? [
      '合同 '+input.number+' · 买方 '+input.buyer+' · 核算期间 '+displayDate(input.first)+' 至 '+displayDate(input.cutoff),
      '已到期货款 '+input.due+' 元 − 已分配付款 '+input.paid+' 元 = 复算余额 '+calculation.calculated+' 元',
      calculation.asserted != null && calculation.difference != null ? '文书金额 '+calculation.asserted+' 元 · 差额（复算减文书）'+calculation.difference+' 元' : '文书金额待核',
      '规则 '+calculation.rule_id+' · '+calculation.rule_version,
    ] : [];
    const target = targetFor(row);
    const reason=calculation?.reason || row.reason || (row.state==='BOUND'&&failure?.reason) || '';
    const amount=row.kind==='sale_balance'||loanKind(row.kind);
    const fragment=amount&&row.state==='BOUND'&&!details.length?fragmentCalculation(target,items,row.kind):null;
    const gaps=amount&&reason==='CALCULATION_SOURCE_PREREQUISITES_REQUIRED'?saleGaps(configurations[row.id],items):[];
    const message=row.kind==='appeal_deadline'&&reason.startsWith('CALCULATION_')?'请核对原审裁判、送达回证、上诉人和适用期限规则。':
      loanKind(row.kind)&&reason==='CALCULATION_SOURCE_PREREQUISITES_REQUIRED'?'请核对借款合同、放款及还款流水和必要事实。':
      loanKind(row.kind)&&reason==='CALCULATION_FACT_PREREQUISITES_REQUIRED'?'请核实借款编号、借款人和对应截止日。':calculationGaps[reason]||reason;
    return {...row, status, details, calculation, target, fragment, gaps, reason:message};
  });
}

// 历史核验只读。即使补证后检查项编号变化，也必须在同一工作稿中唯一匹配原文锚点。
export function compareSaleRounds(current,previous,items,context){
  const prior=previous?.receipt;
  const hash=current?.document?.sha256;
  if(!hash||previous?.document_sha256!==hash||prior?.document?.sha256!==hash||
    previous.run_id===current.historyRunId||!previous.run_id)return [];
  const earlier={
    caseReview:prior.case_review,claimReview:prior.claim_review,reviewPlan:prior.review_plan,
    specialtyConfiguration:prior.specialty_configuration,
  };
  const oldItems=(prior.items||[]).map(row=>({fragmentId:row.fragment_id,text:row.text,harnessResult:row.result}));
  // 历史文书对照只使用当轮独立主张回执核实过的原件。补证后绑定会改变。
  const checks={};
  for(const row of earlier.claimReview?.checks||[]){
    if(row.approval_state!=='APPROVED'||row.dispatch_state!=='APPROVED_EXECUTED'||!row.binding||
      !row.result_refs?.some(ref=>ref.kind==='REVIEW_CHECK'&&ref.result_id===row.check_id&&ref.fragment_id===row.fragment_id))continue;
    const sources=(row.source_results||[]).filter(source=>source.source_kind==='PROCEDURE_SOURCE'&&source.required);
    if(sources.length!==1||!sources[0].reference_ids?.length)continue;
    checks[row.check_id]={approved:true,claimBinding:row.binding,anchors:row.anchors,procedureSourceIds:sources[0].reference_ids};
  }
  const oldRows=specialtyResults(earlier,oldItems,{checks});
  const anchorKey=row=>{
    const anchors=row.target?.anchors;
    const anchor=anchors?.length===1?anchors[0]:row.calculation?.anchor;
    if(!anchor?.quote||!Number.isInteger(anchor.start)||!Number.isInteger(anchor.end)||anchor.end<=anchor.start)return null;
    return JSON.stringify([row.kind,anchor.start,anchor.end,anchor.quote]);
  };
  const rows=specialtyResults(current,items,context);
  return rows.flatMap(after=>{
    const key=anchorKey(after);
    if(!key||rows.filter(row=>anchorKey(row)===key).length!==1)return [];
    const matches=oldRows.filter(row=>anchorKey(row)===key);
    if(matches.length!==1)return [];
    const before=matches[0];
    const a=before.calculation,b=after.calculation;
    if(!calculationLabels[after.kind]){
      return [{before,after,change:before.status!==after.status?before.status+' → '+after.status:''}];
    }
    if(after.kind==='appeal_deadline'){
      const sameCase=['case_number','appellant','decision_type'].every(field=>a?.inputs?.[field]&&a.inputs[field]===b?.inputs?.[field]);
      const change=sameCase&&a.calculated&&b.calculated?
        (a.calculated===b.calculated?'复算截止日未变':'复算截止日由 '+displayDate(a.calculated)+' 变为 '+displayDate(b.calculated)):
        before.status!==after.status?before.status+' → '+after.status:'';
      return [{before,after,change}];
    }
    const fields=after.kind==='sale_balance'?['number','buyer','first','cutoff']:['number','borrower','cutoff'];
    if(after.kind==='loan_interest')fields.push('annual_rate','day_basis','rounding');
    const sameScope=a?.inputs&&b?.inputs&&a.currency===b.currency&&a.rule_id===b.rule_id&&
      a.rule_version===b.rule_version&&fields.every(field=>a.inputs[field]!=null&&a.inputs[field]===b.inputs[field]);
    const label=after.kind==='loan_interest'?'复算利息':after.kind==='loan_balance'?'本金余额':'复算余额';
    const change=sameScope&&a.calculated!=null&&b.calculated!=null?
      (a.calculated===b.calculated?label+'未变':label+'由 '+a.calculated+' 元变为 '+b.calculated+' 元'):
      before.status!==after.status?before.status+' → '+after.status:'';
    return [{before,after,change}];
  });
}

export function specialtyResults(receipt,items=[],context={}){
  return [...saleResults(receipt,items,context),...procedureResults(receipt,items,context),...legalResults(receipt,items),...automaticResults(receipt)];
}

export function saleReportLines(receipt,materials=[],items=[],context={}) {
  return specialtyResults(receipt,items,context).map(row => {
    const references = (row.calculation?.references || row.fragment?.references || []).map(ref => {
      const material=materials.find(entry=>entry.id===ref.document_id);
      return [material?.title||material?.name||ref.document_id,ref.locator?.location?.position,ref.quote].filter(Boolean).join(' · ');
    });
    return [(calculationLabels[row.kind]||row.label)+' · '+row.status, row.target?.statement||row.calculation?.anchor?.quote,
      ...row.details, !row.details.length&&displayMessageDates(row.reason),...row.gaps.map(displayMessageDates),
      row.fragment&&'片段复算（全案仍待核） · '+displayMessageDates(row.fragment.reason),...references].filter(Boolean).join('；');
  });
}
