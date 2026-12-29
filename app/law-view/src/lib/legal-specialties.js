import {approvalDecisionEntry,approvalEntry,approvalRowIdentity,canApproveClaim,specialtyChoice} from './claim-approval.js';
import {displayDate,validDate as date} from './date-input.js';

export const legalLabels={rule_applicability:'法条适用',structured_argument:'要件涵摄与争点攻防',case_comparison:'正反类案研究'};
const factFields=['date','amount','identifier','currency','subject','counterparty','matter','case_number','rate'];
const identity=value=>String(value||'').normalize('NFKC').replace(/\s/gu,'');
const words=value=>[...new Set((value||'').split(/[、，,\n]+/u).map(part=>part.trim()).filter(Boolean))];
const requireValue=(value,label,limit=160)=>{
  if(!value?.trim()||value.trim().length>limit)throw new Error('请核对'+label+'。');
  return value.trim();
};
const factKey=ref=>JSON.stringify({checkId:ref.checkId,field:ref.field});

export function legalTargets(rows,upstream){
  return rows.filter(row=>canApproveClaim(row)&&!row.originalScope).flatMap(row=>{
    const patterns={rule_applicability:/第[一二三四五六七八九十百千万零0-9]+条|根据.*法/u,
      structured_argument:/争议焦点|诉讼请求|答辩请求|抗辩/u,case_comparison:/类案|指导案例|裁判观点/u};
    // 诉请可作为同一争点的入口，法源、事实、授权仍分别确认。
    const request=upstream.stage==='first_instance'&&row.claim?.element_type==='E-CLAIM';
    return Object.entries(patterns).filter(([,pattern])=>request||pattern.test(row.statement)).map(([kind])=>{
      const match=upstream.specialtyCandidates?.find(item=>item.kind===kind&&item.checkId===row.candidate_id);
      return {kind,row,id:match?.id||kind+':'+row.candidate_id};
    });
  });
}

// 仅供界面预填。多条引用不猜选，版本、时效、条文内容和审批状态仍由核验流程处理。
const numeral='[一二三四五六七八九十百千万〇零0-9０-９]+';
const article='第\\s*'+numeral+'\\s*条';
const namedLaw=/(?:《([^《》\n]{1,80}(?:法典|法|条例|规定|解释|规则|办法|细则))》|(?:^|依据|根据|适用|依照|按照|参照|[，。；\s])((?:中华人民共和国)?民法典))/u;
const provision=article+'(?:之'+numeral+')?(?:\\s*第[（(]?'+numeral+'[）)]?\\s*[款项目])*';
const citationPattern=new RegExp(namedLaw.source+'\\s*('+provision+')','u');
const allArticles=new RegExp(article,'gu');
const additionalArticle=new RegExp('条\\s*[、，,和及至]\\s*'+numeral+'条','u');

export function draftCitation(statement){
  const text=statement||'';
  const match=text.match(citationPattern);
  if(!match)return {};
  if((text.match(/《/gu)||[]).length>1||text.match(allArticles).length!==1||additionalArticle.test(text))return {};
  const name=match[1]||match[2];
  return {name:name==='民法典'?'中华人民共和国民法典':name,provision:match[3]};
}

export function newLegalElement(elements,checkId){
  let number=1;
  while(elements.some(item=>item.id==='element-'+number))number++;
  return {id:'element-'+number,analysisCheckId:checkId,facts:[]};
}

export function legalDraft(target,draft){
  const {row,id,kind}=target;
  const saved=draft.specialties?.[id]?.form;
  const linked=Object.entries(draft.specialties||{}).filter(([,item])=>
    item.kind==='rule_applicability'&&item.approved&&item.checkId===row.candidate_id);
  const issue=row.issue?.trim();
  return {
    issue:issue&&issue!==row.kind&&!['法律提及','诉请','文书内容'].includes(issue)?issue:'',
    citation:kind==='rule_applicability'?draftCitation(row.statement):{},
    elements:[newLegalElement([],row.candidate_id)],facts:[],sources:{},
    ruleSpecialtyId:linked.length===1?linked[0][0]:'',...saved
  };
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
  if(form.versionByDate){
    if(!date(rule.citation.version)||rule.citation.version>form.from)throw new Error('请核对法条施行日期和规则起日。');
    rule.versionByDate=true;
  }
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
  if(comparison.authorized&&form.reviewDetails===true)comparison.reviewDetails=true;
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

const resultText={REVIEWED_RULE_MATCH:'规则匹配',NO_APPROVED_RULE_WINDOW:'适用时点待核',EFFECTIVE_DATE_MISMATCH:'施行日期不符',COMPLETE:'已完成',
  ELEMENT_ESTABLISHED:'已成立',REVIEW_REQUIRED:'待复核',INCOMPLETE:'未完成',NEEDS_INPUT:'待补资料',NEEDS_APPROVAL:'待批准'};
const gapText={EVIDENCE_STANDARD_NOT_ESTABLISHED:'证明标准尚待核对',CONTRACT_ELEMENT_REQUIRED:'合同要件尚待补充',
  REQUEST_SCOPE_REQUIRED:'请求范围尚待确认',CONCLUSION_REQUIRED:'结论尚待确认',ADVERSE_RELATED_CASE:'存在反向类案，须复核差异'};
const searchText={CANDIDATES_FOUND:'找到候选',NOT_FOUND:'未检出',AUTHORITY_NO_RECORD:'来源无记录',
  DETAIL_COMPARISON_REQUIRED:'待核对裁判详情',FORMAL_PREREQUISITES_REQUIRED:'待核对适用规则和事实',
  NO_RELATED_CASE_FOUND_IN_SCOPE:'本次范围内未找到相关案例',PARTIAL_COVERAGE:'检索覆盖不完整',
  ISSUE_ANNOTATION_REQUIRED:'待标注争点及原文',DETAIL_REVIEW_REQUIRED:'已核对详情，待标注争点及原文',
  EFFECTIVE_STATUS_UNCONFIRMED:'生效状态待核',AUTHORITATIVE_DETAIL_REQUIRED:'待取得权威裁判全文',
  TIMEOUT:'查询超时',MCP_GATEWAY_STATUS_UNKNOWN:'网关状态待核',MODEL_REQUEST_UNCONFIRMED:'请求待对账',
  HISTORICAL_WINDOW_REQUIRED:'法源缺少有效期间',COMPARED:'已对照'};

function issueComparisons(items,issue){
  if(!issue)return [];
  const results=items.flatMap(item=>item.harnessResult?.review?.issues||[])
    .filter(value=>value.issue_id===issue.issue_id&&(value.case_comparison?.issue_id===issue.issue_id||
      (value.case_comparison?.history_scope==='SOURCE_CONTENT_OMITTED'&&!value.case_comparison.issue_id)))
    .map(value=>value.case_comparison);
  // 同一争点跨段时，缺少本段事实的回执只记录前置条件。真正执行过的检索须唯一。
  const executed=results.filter(value=>Object.keys(value.directions||{}).length);
  if(executed.length)return executed;
  return results.every(value=>value.search_status===results[0]?.search_status&&value.status===results[0]?.status)
    ?results.slice(0,1):[];
}
const researchGaps={
  NO_BOUND_CLAIMS:'没有可关联的已批准主张，本轮未检索。',
  PARTIAL_SCOPE:'本轮仅覆盖部分争点。',
  NO_SAFE_TOPICS:'未能归纳可公开检索的争点，本轮未发出查询。',
  TIME_LIMIT:'已达到本轮检索时限，部分争点未检索。',
  ANALYSIS_UNAVAILABLE:'未取得完整的分析结果。',
  NO_GROUNDED_ELEMENTS:'没有可逐字核对的条文与要件分析。'
};
const searches={statutes:'相关法条',supporting:'支持方向',adverse:'反对方向'};
const providers={pkulaw:'北大法宝',yuandian:'元典'};
const relations={match:'可能符合',conflict:'存在冲突',missing:'缺少事实'};
const support={supported:'证据支持',disputed:'证据有冲突',unverified:'事实待核'};

export function automaticResults(receipt){
  const report=receipt?.caseReview?.automatic_research;
  if(!report)return [];
  const checks=receipt.claimReview?.checks||[];
  return (report.topics?.length?report.topics:[{}]).map((topic,index)=>{
    const details=[],sourceLinks={};
    const target=checks.find(row=>row.check_id===topic.check_ids?.[0]);
    const gaps=[...(index===0?report.gaps||[]:[]),...topic.gaps||[]].map(key=>researchGaps[key]||'分析尚未完成。');
    function source(label,row,excerpt){
      const before=[label,providers[row.provider],row.url?'':row.source_id].filter(Boolean).join(' · ')+(row.url?' · ':'');
      const after=excerpt?' · '+excerpt:'';
      if(row.url)sourceLinks[details.length]={before,url:row.url,after};
      details.push(before+(row.url||'')+after);
    }
    for(const [key,search] of Object.entries(topic.searches||{})){
      const found=key==='statutes'?topic.laws?.length:topic.cases?.some(row=>row.directions.includes(key));
      if(!search.complete)gaps.push(searches[key]+'检索未完成。');
      else if(!found)details.push(searches[key]+'未找到可展示的候选。');
    }
    for(const [lawId,law] of (topic.laws||[]).entries()){
      source(['候选法条 《'+law.name+'》'+law.article,law.validity,law.effective,law.version].filter(Boolean).join(' · '),law,
        law.text.length>160?law.text.slice(0,160)+'…':law.text);
      for(const item of (topic.elements||[]).filter(value=>value.law===lawId)){
        const relation=item.relation==='match'&&item.evidence!=='supported'?'待核实':relations[item.relation];
        details.push(['要件「'+item.quote+'」',item.fact&&'原文「'+item.fact+'」',support[item.evidence],relation,item.reason].filter(Boolean).join(' · '));
      }
    }
    for(const [caseId,lead] of (topic.cases||[]).entries()){
      const direction=lead.directions.length>1?'双向检索':searches[lead.directions[0]];
      const comparison=topic.comparisons?.find(item=>item.case===caseId);
      source([direction+'候选',lead.case_number,lead.court].filter(Boolean).join(' · '),lead,comparison?.quote||lead.excerpt?.slice(0,120));
      if(comparison)details.push('类案对比 · '+comparison.reason);
    }
    if(topic.laws?.length)details.push('候选法条的版本和适用时间仍需复核。');
    if(topic.cases?.length)details.push('支持和反对仅表示检索方向，裁判立场需结合原文复核。');
    const status=topic.elements?.length||topic.comparisons?.length?'争点初析 · 待复核':
      topic.laws?.length||topic.cases?.length?'检索候选 · 待复核':gaps.length?'未完成':'未找到候选';
    return {id:'automatic-research-'+index,kind:'automatic_research',label:topic.topic||'自动法律检索',
      checkId:target?.check_id,checkIds:topic.check_ids||[],target,details,sourceLinks,gaps,
      status};
  });
}

export function legalResults(receipt,items=[]){
  return (receipt?.specialtyConfiguration||[]).filter(row=>legalLabels[row.kind]&&row.state!=='NOT_REQUESTED').map(row=>{
    const target=receipt.claimReview?.checks?.find(check=>check.check_id===row.checkId)||
      receipt.reviewPlan?.checks?.find(check=>check.check_id===row.checkId);
    const issues=(receipt.caseReview?.issues||[]).filter(issue=>issue.check_ids?.includes(row.checkId));
    const issue=issues.length===1?issues[0]:null;
    const findings=row.kind==='rule_applicability'?(issue?.applicability||[]).filter(value=>value.rule_id===row.ruleId):
      row.kind==='structured_argument'?[issue?.reasoning].filter(value=>value&&value.argument_id===row.argumentId):
      issueComparisons(items,issue);
    const result=row.state==='BOUND'&&findings.length===1?findings[0]:null;
    const details=[],sourceLinks={};
    function addSource(parts,url,excerpt){
      const label=parts.filter(Boolean).join(' · ');
      const before=label&&url?label+' · ':label;
      const after=excerpt?(label||url?' · ':'')+excerpt:'';
      if(url)sourceLinks[details.length]={before,url,after};
      details.push(before+(url||'')+after);
    }
    const citation=result?.citation;
    if(citation?.source){
      const source=citation.source;
      addSource([citation.name,citation.provision,date(source.version)?displayDate(source.version):source.version,source.authority],source.url);
      if(source.effective_from)details.push('施行日期 '+displayDate(source.effective_from)+(source.effective_until?' · 截止日（不含） '+displayDate(source.effective_until):''));
      const publication=result.publication_window;
      if(publication){
        addSource(['公布文本',publication.locator,'施行日期 '+displayDate(publication.effective_from)],publication.url);
        addSource(['现行有效法律目录核对至 '+displayDate(publication.verified_through)],publication.directory_url);
      }
      if(result.period)details.push('事实期间 '+displayDate(result.period.first)+' 至 '+displayDate(result.period.last));
      if(source.target_text)details.push(source.target_text);
    }
    if(result?.search_status)details.push('检索状态 '+(searchText[result.search_status]||result.search_status));
    if(result?.history_scope==='SOURCE_CONTENT_OMITTED')details.push('历史轮次仅保留检索状态');
    if(result?.status==='HISTORICAL_WINDOW_REQUIRED')details.push('法源缺少可核实的有效期间，待核对适用时点。');
    if(result?.scope)details.push('检索范围 '+result.scope);
    for(const [direction,report] of Object.entries(result?.directions||{})){
      const label=direction==='supporting'?'支持':'反向';
      details.push(label+' · '+(searchText[report.status]||report.status)+' · 已对照 '+(report.reviewed_relations||0)+' 件');
      for(const candidate of report.candidates||[]){
        const detail=result.detail_checks?.find(item=>item.case_number===candidate.case_number);
        details.push([label,candidate.case_number,candidate.provider,searchText[detail?.status]||detail?.status||'候选'].filter(Boolean).join(' · '));
        if(detail?.source)addSource([detail.court,detail.source.authority,detail.source.version,detail.source.locator],detail.source.url,detail.excerpt);
      }
    }
    for(const element of result?.elements||[])details.push([element.name||element.element_id,resultText[element.status]||'待复核',
      element.burden&&'举证责任 '+element.burden,element.standard&&'证明标准 '+element.standard].filter(Boolean).join(' · '));
    for(const response of result?.responses||[])details.push([response.id,resultText[response.status]||'待复核',...(response.reasons||[])].join(' · '));
    for(const relation of result?.relations||[])details.push([relation.case_number,relation.direction==='supporting'?'支持':'反向',relation.status].filter(Boolean).join(' · '));
    return {...row,label:legalLabels[row.kind],target,details,sourceLinks,gaps:(result?.reasons||[]).map(code=>gapText[code]||code),status:resultText[result?.status||row.state]||'待核',
      reason:result?.reason||row.reason||(!result?'待取得同一争点的有效回执。':'')};
  });
}
