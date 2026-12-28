import test from 'node:test';
import assert from 'node:assert/strict';
import {appealTargets,comparisonParameters,deadlineRule,deadlineEvidence,dispositionSuggestion} from '../src/lib/appeal.js';
import {specialtyResults,saleReportLines,compareSaleRounds} from '../src/lib/sale-balance.js';

const form={ruleId:'test',sourceUrl:'https://example.invalid/rule',effectiveFrom:'2025-01-01',effectiveUntil:'2025-12-31',
  judgmentDays:15,rulingDays:10,calendarVersion:'test',calendarFrom:'2025-05-31',calendarUntil:'2025-06-06',
  closedDates:'2025-06-01\n2025-05-31\n2025-06-01',ordinaryDomestic:true,sourceReviewed:true,calendarReviewed:true};
test('期限配置要求有效起止日、可核查规则出处及日历确认',()=>{
  assert.deepEqual(deadlineRule(form).closedDates,['2025-05-31','2025-06-01']);
  for(const change of [{calendarReviewed:false},{effectiveFrom:'2025-02-29'},{sourceUrl:'http://example.invalid'},
    {rulingDays:0},{closedDates:'2025-06-07'},{calendarUntil:'2025-01-01'}])assert.throws(()=>deadlineRule({...form,...change}));
});

test('判项对照须绑定同案唯一原文，补正须指向原判项',()=>{
  const row={candidate_id:'target',statement:'原审判决支付货款100元。',anchors:[{start:0,end:13,quote:'原审判决支付货款100元。'}]};
  const sources=[{id:'a',kind:'民事判决书',text:'案号：A1\n判决如下：支付货款100元。'},
    {id:'b',kind:'补正裁定书',text:'原审案号：A1\n补正如下：支付货款90元。'}];
  const input={originalId:'a',items:[{id:'1',matter:'货款',quote:'支付货款100元。',values:{amount:'100'}}],
    targets:['1'],checkKind:'statement',values:{amount:'100'},sources:[],correction:{enabled:true,id:'b',items:[{id:'1',quote:'支付货款90元。',values:{amount:'90'}}]}};
  assert.equal(appealTargets([row],{})[0].kind,'appeal_comparison');
  assert.equal(comparisonParameters(row,input,sources,'A1').correction.items[0].values.amount,'90');
  for(const change of [{targets:[]},{values:{amount:'90'}},{originalId:'b'},{checkKind:'new_evidence'},
    {correction:{...input.correction,items:[{id:'2',quote:'支付货款90元。'}]}}])
    assert.throws(()=>comparisonParameters(row,{...input,...change},sources,'A1'));
  assert.throws(()=>comparisonParameters(row,input,sources,'A2'));
  assert.throws(()=>comparisonParameters(row,input,[{...sources[0],text:sources[0].text+'支付货款100元。'},sources[1]],'A1'));
});

test('期限绑定要求裁判与签收回证同案、同一上诉人及同一送达日期',()=>{
  const judgment={id:'j',text:'案号：A1\n裁判类型：民事判决书\n可上诉：是'};
  const receipt={id:'s',text:'案号：A1\n受送达人：甲\n送达文书：民事判决书\n送达方式：直接送达\n签收状态：已签收\n送达日期：2025-05-16'};
  const selected={case_number:{value:'A1',source:judgment},target:{source:judgment},
    decision:{materialKind:'民事判决书',source:judgment,row:{statement:'裁判类型：民事判决书'}},
    appellant:{value:'甲',source:receipt},service:{source:receipt,row:{statement:'送达日期：2025-05-16'}}};
  const rule=deadlineRule(form);
  assert.equal(deadlineEvidence(selected,'A1',rule).served,'2025-05-16');
  for(const [from,to] of [['案号：A1','案号：A2'],['受送达人：甲','受送达人：乙'],['已签收','未签收'],
    ['直接送达','邮寄送达'],['民事判决书','民事裁定书'],['2025-05-16','2025-05-15']]){
    const source={...receipt,text:receipt.text.replace(from,to)};
    assert.throws(()=>deadlineEvidence({...selected,service:{...selected.service,source}},'A1',rule));
  }
  assert.throws(()=>deadlineEvidence({...selected,service:{...selected.service,source:{...receipt,id:'s2'}}},'A1',rule));
  assert.throws(()=>deadlineEvidence(selected,'A1',{...rule,effectiveUntil:'2025-05-15'}));
});

test('报告按同一原文比较期限，待填写及过期绑定不能显示为一致',()=>{
  const kind='appeal_deadline',anchor={start:0,end:9,quote:'上诉期限：待复算'};
  const config={id:'a',kind,checkId:'c',state:'BOUND'};
  const calculation={kind,calculation_id:'a',target_check_id:'c',status:'SUPPORTED',anchor,
    inputs:{case_number:'A1',appellant:'甲',decision_type:'民事判决书',served_on:'2025-05-16',days:15,nominal:'2025-05-31'},
    rule_id:'test',rule_version:'v1',calendar_version:'v1',calculated:'2025-06-03',asserted:null};
  const document={sha256:'draft'};
  const current={document,historyRunId:'next',specialtyConfiguration:[config],caseReview:{calculations:[calculation]}};
  const previous={run_id:'old',document_sha256:'draft',receipt:{document,specialty_configuration:[config],
    case_review:{calculations:[{...calculation,calculated:'2025-06-02'}]}}};
  assert.equal(compareSaleRounds(current,previous)[0].change,'复算截止日由 2025/06/02 变为 2025/06/03');
  assert.match(saleReportLines(current)[0],/文书期限待核.*签收.*顺延至 2025\/06\/03/);
  assert.doesNotMatch(saleReportLines(current)[0],/期限一致/);
  previous.receipt.case_review.calculations[0].inputs={...calculation.inputs,appellant:'乙'};
  assert.equal(compareSaleRounds(current,previous)[0].change,'');
  current.specialtyConfiguration=[{...config,state:'STALE'}];
  assert.doesNotMatch(saleReportLines(current)[0],/2025\/06\/03/);
});

test('单项原判预填须区分原判金额与改判金额，不能代替完整性确认',()=>{
  const source={id:'a',text:'案号：A1\n判决如下：被告支付货款100元。'};
  const row={claim:{element_type:'E-CLAIM'},statement:'请求改判被告支付货款60元'};
  const form=dispositionSuggestion(row,source,'A1');
  assert.equal(form.checkKind,'change_request');
  assert.equal(form.items[0].values.amount,'100');
  assert.equal(form.values.amount,'60');
  assert.equal(form.complete,undefined);
  assert.deepEqual(dispositionSuggestion(row,source,'A2'),{});
  assert.deepEqual(dispositionSuggestion(row,{...source,text:source.text+'\n判决如下：被告支付利息10元。'},'A1'),{});
  assert.deepEqual(appealTargets([{...row,statement:'原审案号：A1'}],{}),[]);
});

test('两轮原审判项对照按原文定位，审批前不得展示旧结论',()=>{
  const document={sha256:'draft'};
  const target={check_id:'c',statement:'请求改判',anchors:[{start:1,end:5,quote:'请求改判'}]};
  const config={id:'a',kind:'appeal_comparison',checkId:'c',state:'BOUND'};
  const current={document,historyRunId:'next',specialtyConfiguration:[config],claimReview:{checks:[target]},
    caseReview:{issues:[{procedure_review:{checks:[{check_id:'c',code:'CHANGE_REQUESTED'}]}}]}};
  const previous={run_id:'old',document_sha256:'draft',receipt:{document,specialty_configuration:[{...config,state:'NEEDS_APPROVAL'}],claim_review:current.claimReview}};
  assert.equal(compareSaleRounds(current,previous)[0].change,'待批准 → 已关联改判请求');
  previous.receipt.claim_review={checks:[{...target,anchors:[{...target.anchors[0],start:2}]}]};
  assert.deepEqual(compareSaleRounds(current,previous),[]);
});

test('过期或重复判项结果不能写入报告',()=>{
  const check={check_id:'c',code:'MATCH',references:[{quote:'原审内容'}]};
  const receipt={specialtyConfiguration:[{id:'a',kind:'appeal_comparison',checkId:'c',state:'BOUND'}],
    caseReview:{issues:[{procedure_review:{checks:[check]}}]}};
  assert.match(saleReportLines(receipt)[0],/陈述一致.*原审内容/);
  receipt.caseReview.issues[0].procedure_review.checks.push(check);
  assert.equal(specialtyResults(receipt)[0].status,'待核');
  receipt.specialtyConfiguration[0].state='STALE';
  assert.doesNotMatch(saleReportLines(receipt)[0],/原审内容/);
});

test('一审文书对照只展示本轮匹配的原文，缺项和旧绑定不得显示完成',()=>{
  const anchor={start:0,end:4,quote:'反诉请求'};
  const target={check_id:'c',binding:'v1',fragment_id:'p1',statement:anchor.quote,anchors:[anchor]};
  const context={checks:{c:{approved:true,claimBinding:'v1',anchors:[anchor],procedureSourceIds:['claim','answer','counter','list']}}};
  const check={check_id:'c',anchor,verdict:'SUPPORTED',filing_type:'COUNTERCLAIM',matter:'仓储费',
    references:context.checks.c.procedureSourceIds.map(evidence_id=>({evidence_id,document_id:evidence_id,quote:evidence_id+'原文'}))};
  const receipt={claimReview:{checks:[target]}};
  const items=[{fragmentId:'p1',harnessResult:{review:{first_instance:{checks:[check]}}}}];
  const report=()=>saleReportLines(receipt,[],items,context)[0];
  assert.match(report(),/一审文书对照.*对照完成.*反诉请求.*仓储费.*claim原文.*answer原文.*counter原文.*list原文/);
  check.references.pop();
  assert.match(report(),/待核.*所选文书原文未全部核实/);
  context.checks.c.claimBinding='v2';
  assert.doesNotMatch(report(),/claim原文/);
});

test('一审补证前后按同一原文对照，每轮使用各自回执的已核实来源',()=>{
  const anchor={start:0,end:4,quote:'答辩请求'};
  const document={sha256:'draft'};
  const prior={check_id:'old',binding:'v1',fragment_id:'p1',statement:anchor.quote,anchors:[anchor],
    approval_state:'APPROVED',dispatch_state:'APPROVED_EXECUTED',status:'NEEDS_REVIEW',
    result_refs:[{kind:'REVIEW_CHECK',result_id:'old',fragment_id:'p1'}],
    source_results:[{source_kind:'PROCEDURE_SOURCE',required:true,reference_ids:['list']}]};
  const oldCheck={check_id:'old',anchor,filing_type:'DEFENSE',verdict:'INDETERMINATE',missing_sources:['original_claim'],
    references:[{evidence_id:'list'}]};
  const previous={run_id:'first',document_sha256:document.sha256,receipt:{document,claim_review:{checks:[prior]},
    items:[{fragment_id:'p1',result:{review:{first_instance:{checks:[oldCheck]}}}}]}};
  const current={document,historyRunId:'second',claimReview:{checks:[{...prior,check_id:'new',binding:'v2',status:'SUPPORTED'}]}};
  const check={...oldCheck,check_id:'new',verdict:'SUPPORTED',missing_sources:[],references:[{evidence_id:'list'},{evidence_id:'claim'}]};
  const items=[{fragmentId:'p1',harnessResult:{review:{first_instance:{checks:[check]}}}}];
  const context={checks:{new:{approved:true,claimBinding:'v2',anchors:[anchor],procedureSourceIds:['list','claim']}}};
  const compare=()=>compareSaleRounds(current,previous,items,context);
  assert.equal(compare()[0].change,'待核 → 对照完成');
  assert.deepEqual(compare()[0].before.gaps,['缺少起诉状']);
  prior.approval_state='UNAPPROVED';
  assert.deepEqual(compare(),[]);
});
