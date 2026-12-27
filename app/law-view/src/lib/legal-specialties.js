import {approvalDecisionEntry,approvalEntry,approvalRowIdentity,canApproveClaim,specialtyChoice} from './claim-approval.js';

export const legalLabels={rule_applicability:'法条适用',structured_argument:'要件涵摄与争点攻防',case_comparison:'正反类案研究'};
const factFields=['date','amount','identifier','currency','subject','counterparty','matter','case_number','rate'];
const identity=value=>String(value||'').normalize('NFKC').replace(/\s/gu,'');
const words=value=>[...new Set((value||'').split(/[、，,\n]+/u).map(part=>part.trim()).filter(Boolean))];
const requireValue=(value,label,limit=160)=>{
  if(!value?.trim()||value.trim().length>limit)throw new Error('请核对'+label+'。');
  return value.trim();
};
const date=value=>/^\d{4}-\d{2}-\d{2}$/.test(value)&&Number.isFinite(Date.parse(value))&&new Date(value).toISOString().slice(0,10)===value;
const factKey=ref=>JSON.stringify({checkId:ref.checkId,field:ref.field});

export function legalTargets(rows,upstream){
  return rows.filter(row=>canApproveClaim(row)&&!row.originalScope).flatMap(row=>{
    const patterns={rule_applicability:/第[一二三四五六七八九十百千万零0-9]+条|根据.*法/u,
      structured_argument:/争议焦点|诉讼请求|答辩请求|抗辩/u,case_comparison:/类案|指导案例|裁判观点/u};
    return Object.entries(patterns).filter(([,pattern])=>pattern.test(row.statement)).map(([kind])=>{
      const match=upstream.specialtyCandidates?.find(item=>item.kind===kind&&item.checkId===row.candidate_id);
      return {kind,row,id:match?.id||kind+':'+row.candidate_id};
    });
  });
}

export function factOptions(rows){
  return rows.filter(row=>canApproveClaim(row)&&!row.originalScope).flatMap(row=>factFields.flatMap(field=>{
    const values=[...new Set((row.factCandidates?.[field]||[]).filter(value=>value&&row.statement.includes(value)))];
    return values.map(value=>({row,ref:{checkId:row.candidate_id,field},value,id:JSON.stringify([row.candidate_id,field,value])}));
  }));
}

function citation(values){
  return {lawId:requireValue(values.lawId,'法源标识'),name:requireValue(values.name,'法规名称',500),
    provision:requireValue(values.provision,'条款'),version:requireValue(values.version,'法条版本'),text:requireValue(values.text,'法条原文',4000)};
}

function ruleConfiguration(form,choose){
  const sourceUrl=requireValue(form.sourceUrl,'规则来源',400);
  const url=URL.canParse(sourceUrl)?new URL(sourceUrl):null;
  if(!url||url.protocol!=='https:'||url.username||url.password||!form.sourceReviewed)throw new Error('请核对公开 HTTPS 来源、规则版本及适用时点。');
  if(!date(form.from)||!date(form.until)||form.from>=form.until)throw new Error('请核对规则有效区间。');
  const rule={approved:true,sourceReviewed:true,sourceUrl,from:form.from,until:form.until,version:requireValue(form.version,'评审版本'),
    citation:citation(form.citation)};
  const factRefs={start:choose(form.start,true),...(form.end?{end:choose(form.end,true)}:{})};
  if(form.transition?.enabled){
    if(!date(form.transition.eventDate))throw new Error('请核对过渡规则适用日期。');
    rule.transition={enabled:true,...citation(form.transition),eventDate:form.transition.eventDate};
  }
  for(const key of ['conditions','exceptions']){
    rule[key]=(form[key]||[]).map(item=>({factRef:choose(item.fact),equals:requireValue(item.equals,'条件值',500)}));
  }
  return {rule,factRefs};
}

function argumentConfiguration(form,choose,selectRow,template){
  const allowedEffects=words(form.allowedEffects);
  if(!allowedEffects.length||allowedEffects.length>15||!form.elements.length||form.elements.length>25)throw new Error('请登记要件和规则允许的法律效果。');
  const elements=form.elements.map(item=>{
    const facts=item.facts.map(id=>choose(id));
    if(!facts.length)throw new Error('每项要件须绑定事实。');
    const element={id:requireValue(item.id,'要件标识'),name:requireValue(item.name,'要件名称',500),
      burden:requireValue(item.burden,'举证责任'),standard:requireValue(item.standard,'证明标准',500),
      analysisCheckId:selectRow(item.analysisCheckId).candidate_id,factRefs:facts};
    if(item.review?.confirmed){
      const review=item.review;
      if(!review.sources?.length||!['authenticity','legality','relevance','probative_value'].every(key=>['CONFIRMED','DISPUTED','UNVERIFIED'].includes(review[key])))
        throw new Error('请核对要件依据及评审维度。');
      element.review=review;
    }
    return element;
  });
  if(new Set(elements.map(item=>item.id)).size!==elements.length)throw new Error('要件标识重复。');
  const parameters={ruleSpecialtyId:form.ruleSpecialtyId,allowedEffects,elements};
  if(['sale','loan'].includes(template))parameters.matter=requireValue(form.matter,'合同或借款事项');
  for(const key of ['request','conclusion']){
    const input=form[key];
    if(!input?.checkId)continue;
    const row=selectRow(input.checkId);
    const subjects=words(input.subjects),effect=requireValue(input.effect,'请求或结论效果');
    if(!subjects.length||![...subjects,effect].every(value=>row.statement.includes(value)))throw new Error('请求或结论须可在当前原文回查。');
    const value={checkId:row.candidate_id,subjects,effect};
    if(input.amount){
      if(!/^(0|[1-9]\d*)(\.\d+)?$/.test(input.amount)||!row.statement.includes(input.amount)||!/^[A-Z]{3}$/.test(input.currency))throw new Error('请确认原文金额和币种代码。');
      Object.assign(value,{amount:input.amount,currency:input.currency});
    }
    if(input.first||input.last){
      if(!date(input.first)||!date(input.last)||input.first>input.last||![input.first,input.last].every(day=>row.statement.includes(day)))throw new Error('请核对原文期间。');
      Object.assign(value,{first:input.first,last:input.last});
    }
    parameters[key]=value;
  }
  parameters.responses=(form.responses||[]).map(item=>({kind:item.kind,checkId:selectRow(item.checkId).candidate_id,
    ...(item.responseCheckId?{responseCheckId:selectRow(item.responseCheckId).candidate_id}:{}),factRefs:(item.facts||[]).map(id=>choose(id))}));
  if(new Set(parameters.responses.map(item=>item.checkId)).size!==parameters.responses.length)throw new Error('抗辩检查项重复。');
  return {parameters};
}

export function comparisonConfiguration(form,choose,policy){
  const factRefs=form.facts.map(id=>choose(id));
  if(!factRefs.length)throw new Error('请选择与争点关联的事实。');
  const comparison={ruleSpecialtyId:form.ruleSpecialtyId,factRefs,scope:requireValue(form.scope,'公开检索范围',256),
    question:requireValue(form.question,'比较法律问题',500),authorized:policy.online&&form.authorized===true};
  for(const direction of ['supporting','adverse']){
    const value=requireValue(form[direction],'公开检索词',300);
    if(/\d{11,}/u.test(identity(value))||policy.privateValues.some(item=>identity(item)&&identity(value).includes(identity(item))))throw new Error('检索词含本案身份或账户信息。');
    comparison[direction]=value;
  }
  if(comparison.supporting===comparison.adverse)throw new Error('请分别确认支持与反向检索词。');
  const numbers=new Set();
  comparison.annotations=(form.annotations||[]).map(item=>{
    const number=identity(item.number);
    if(!/^\(\d{4}\)[\u3400-\u9fff0-9]{2,22}\d+号$/u.test(number)||numbers.has(number)||policy.privateValues.some(value=>identity(value)===number))
      throw new Error('请核对外部案号，排除本案及重复号码。');
    numbers.add(number);
    const decisionQuote=requireValue(item.decisionQuote,'裁判理由摘录',4000);
    const facts={};
    for(const [id,value] of Object.entries(item.facts||{})){
      if(!value.trim())continue;
      if(!form.facts.includes(id)||!identity(decisionQuote).includes(identity(value)))throw new Error('类案事实须来自裁判理由摘录。');
      facts[factKey(choose(id))]=value.trim();
    }
    return {number,court:requireValue(item.court,'裁判法院',256),version:requireValue(item.version,'公开裁判版本'),
      kind:item.kind,direction:item.direction,decisionQuote,facts,limitations:words(item.limitations),guidingCurrent:!!item.guidingCurrent};
  });
  return {comparison};
}

export function bindLegal(draft,target,form,rows,policy){
  const {kind,row,id}=target;
  const selected=new Map();
  const selectRow=key=>{
    const check=rows.find(item=>item.candidate_id===key);
    if(!check||check.originalScope||!canApproveClaim(check))throw new Error('请重新选择当前原文。');
    if(!selected.has(key))selected.set(key,{row:check,facts:{}});
    return check;
  };
  const options=factOptions(rows);
  const choose=(key,needsDate=false)=>{
    const option=options.find(item=>item.id===key);
    if(!option||needsDate&&option.ref.field!=='date')throw new Error('请确认事实字段与原文。');
    selectRow(option.ref.checkId);
    const facts=selected.get(option.ref.checkId).facts;
    if(facts[option.ref.field]&&facts[option.ref.field]!==option.value)throw new Error('同一原文的事实字段存在冲突。');
    facts[option.ref.field]=option.value;
    return option.ref;
  };
  selectRow(row.candidate_id);
  const parent=draft.specialties?.[form.ruleSpecialtyId];
  if(kind!=='rule_applicability'&&(!parent?.approved||parent.kind!=='rule_applicability'))throw new Error('请先确认同一争点的法条适用。');
  const issue=kind==='rule_applicability'?requireValue(form.issue,'争点'):draft.entries[parent.checkId]?.choice?.issue;
  if(!issue)throw new Error('请重新确认规则争点。');
  const config=kind==='rule_applicability'?ruleConfiguration(form,choose):kind==='structured_argument'?
    argumentConfiguration(form,choose,selectRow,policy.template):comparisonConfiguration(form,choose,policy);
  const entries={...draft.entries},bindings={};
  for(const [key,item] of selected){
    const prior=approvalEntry(draft,item.row);
    const source=prior?.choice?.evidenceId||form.sources?.[key]||(item.row.sources?.length===1?item.row.sources[0].id:'');
    const material=item.row.sources?.find(value=>value.id===source);
    const type=policy.materials[material?.materialId]?.kind;
    if(prior?.decision==='deferred'||!type||type==='未分类')throw new Error('请先确认关联主张的主要来源及材料类型。');
    const choice=specialtyChoice(prior?.choice,{approved:true,issue,evidenceId:source,kinds:[type],facts:{...prior?.choice?.facts,...item.facts}});
    const shared=Object.values(draft.saleBindings||{}).find(other=>other[key])?.[key];
    if(shared&&JSON.stringify(shared.choice)!==JSON.stringify(approvalDecisionEntry(item.row,'editing',choice).choice))
      throw new Error('关联主张已有不同的争点、事实或来源，请先核对原配置。');
    entries[key]=approvalDecisionEntry(item.row,shared&&prior?.decision==='approved'?'approved':'editing',choice);
    bindings[key]={binding:approvalRowIdentity(item.row),choice:entries[key].choice,previous:shared?shared.previous:prior};
  }
  const specialty={kind,requested:true,approved:true,checkId:row.candidate_id,requiredCheckIds:[...selected.keys()].filter(key=>key!==row.candidate_id),
    form:{...form,...(kind==='case_comparison'?{authorized:config.comparison.authorized}:{})},...config};
  return {...draft,entries,specialties:{...draft.specialties,[id]:specialty},saleBindings:{...draft.saleBindings,[id]:bindings}};
}

const resultText={REVIEWED_RULE_MATCH:'规则匹配',NO_APPROVED_RULE_WINDOW:'适用时点待核',COMPLETE:'已完成',
  REVIEW_REQUIRED:'待复核',INCOMPLETE:'未完成',NEEDS_INPUT:'待补资料',NEEDS_APPROVAL:'待批准'};
const gapText={EVIDENCE_STANDARD_NOT_ESTABLISHED:'证明标准尚待核对',CONTRACT_ELEMENT_REQUIRED:'合同要件尚待补充',
  REQUEST_SCOPE_REQUIRED:'请求范围尚待确认',CONCLUSION_REQUIRED:'结论尚待确认'};
export function legalResults(receipt,items=[]){
  return (receipt?.specialtyConfiguration||[]).filter(row=>legalLabels[row.kind]&&row.state!=='NOT_REQUESTED').map(row=>{
    const target=receipt.claimReview?.checks?.find(check=>check.check_id===row.checkId)||
      receipt.reviewPlan?.checks?.find(check=>check.check_id===row.checkId);
    const issues=(receipt.caseReview?.issues||[]).filter(issue=>issue.check_ids?.includes(row.checkId));
    const issue=issues.length===1?issues[0]:null;
    const findings=row.kind==='rule_applicability'?(issue?.applicability||[]).filter(value=>value.rule_id===row.ruleId):
      row.kind==='structured_argument'?[issue?.reasoning].filter(value=>value&&value.argument_id===row.argumentId):
      items.flatMap(item=>item.harnessResult?.review?.issues||[]).filter(value=>issue&&value.issue_id===issue.issue_id&&value.case_comparison).map(value=>value.case_comparison);
    const result=row.state==='BOUND'&&findings.length===1?findings[0]:null;
    const details=[];
    const citation=result?.citation;
    if(citation?.source){
      const source=citation.source;
      details.push([citation.name,citation.provision,source.version,source.authority,source.url].filter(Boolean).join(' · '));
      if(result.period)details.push('事实期间 '+result.period.first+' 至 '+result.period.last);
      if(source.target_text)details.push(source.target_text);
    }
    if(result?.search_status)details.push('检索状态 '+result.search_status);
    for(const element of result?.elements||[])details.push([element.name||element.element_id,resultText[element.status]||'待复核',
      element.burden&&'举证责任 '+element.burden,element.standard&&'证明标准 '+element.standard].filter(Boolean).join(' · '));
    for(const response of result?.responses||[])details.push([response.id,resultText[response.status]||'待复核',...(response.reasons||[])].join(' · '));
    for(const relation of result?.relations||[])details.push([relation.case_number,relation.direction,relation.status].filter(Boolean).join(' · '));
    return {...row,label:legalLabels[row.kind],target,details,gaps:(result?.reasons||[]).map(code=>gapText[code]||code),status:resultText[result?.status||row.state]||'待核',
      reason:result?.reason||row.reason||(!result?'待取得同一争点的有效回执。':'')};
  });
}
