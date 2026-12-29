import test from 'node:test';
import assert from 'node:assert/strict';
import {compareSaleRounds,loanFields,loanFormFields,loanTargets,saleFields,saleOptions,saleTargets,saveSale,removeSale,saleConfigurations,saleResults,saleReportLines} from '../src/lib/sale-balance.js';
import {bulkApprovalEntries,finalizeClaimChoices,restoreApprovalDraft} from '../src/lib/claim-approval.js';
import {importHarnessReceipt} from '../src/lib/harness.js';

const materials={contract:{kind:'买卖合同'},ledger:{kind:'货款分配流水'}};
const validation={materialTypes:Object.values(materials).map(row=>row.kind)};
const rows=['买卖合同编号：S1','买方：甲','核算截止日：2025-03-01','已到期货款：100.00','已付款40元','货款余额：70元']
  .map((statement,index)=>({
    candidate_id:'check-'+index,statement,anchors:[{start:0,end:statement.length,quote:statement}],
    claim:{binding:'binding-'+index},sources:[{id:index===4?'payment':'contract',materialId:index===4?'ledger':'contract',version:'v1'}],
    factCandidates:[{identifier:['S1']},{subject:['甲']},{date:['2025-03-01']}][index],
  }));
const target=saleTargets(rows,{specialtyCandidates:[{id:'sale',kind:'sale_balance',checkId:'check-5'}]})[0];
const selected=Object.fromEntries([...saleFields,{key:'target'}].map((field,index)=>[field.key,saleOptions([rows[index]],materials,field)[0]]));
function configure(){
  return saveSale({entries:{},specialties:{}},target,selected,()=>({}));
}

test('本金和利息共用借款事实，规则冲突阻断，撤销一项保留另一项',()=>{
  const sources={contract:{kind:'借款合同'},ledger:{kind:'放款及还款流水'}};
  const claims=['借款编号：S1','借款人：甲','计息截止日：2025-03-01','合同本金：100000.00','本金流水P1。','利息合计：1755.62元','借款本金余额：80000元']
    .map((statement,index)=>{
      const materialId=[2,4].includes(index)?'ledger':'contract';
      return {...rows[index%6],candidate_id:'loan-'+index,statement,anchors:[{start:0,end:statement.length,quote:statement}],
        sources:[{id:materialId,materialId}]};
    });
  const [interest,principal]=loanTargets(claims,{});
  const options=target=>Object.fromEntries([...loanFields,{key:'target'}].map(field=>[field.key,
    saleOptions(field.key==='target'?[target.row]:claims,sources,field,target.kind)[0]]));
  const rule={dayBasis:365,rounding:'HALF_UP'};
  const first=saveSale({entries:{}},interest,options(interest),()=>({}),rule);
  assert.throws(()=>saveSale(first,principal,options(principal),()=>({}),{...rule,dayBasis:360}),/日基数/);
  const both=saveSale(first,principal,options(principal),()=>({}),rule);
  const approved=bulkApprovalEntries(claims,both,row=>both.entries[row.candidate_id].choice,{materialTypes:Object.values(sources).map(row=>row.kind)});
  const checks=finalizeClaimChoices(claims,approved,{materialTypes:Object.values(sources).map(row=>row.kind)});
  assert.deepEqual(saleConfigurations(both.specialties,both.saleBindings,checks,claims),both.specialties);
  const remaining=removeSale(both,interest);
  assert.ok(remaining.entries['loan-0'].choice.approved);
  assert.deepEqual(removeSale(remaining,principal).entries,{});
  assert.deepEqual(removeSale(removeSale(both,principal),interest).entries,{});
});

test('借款本金与利息分别选择截止日，利率仅用于利息，拒绝混用其他借款流水',()=>{
  const sources={contract:{kind:'借款合同'},ledger:{kind:'放款及还款流水'}};
  const statements=['借款编号：L1','借款人：甲','余额截止日：2025-03-01','计息截止日：2025-02-28',
    '合同本金：100000.00','年利率：12%','实际放款日：2025-01-01','借款本金余额：80000元','利息合计：1755.62元'];
  const claims=statements.map((statement,index)=>{
    const materialId=[2,3,6].includes(index)?'ledger':'contract';
    return {candidate_id:'l'+index,statement,anchors:[{start:0,end:statement.length,quote:statement}],
      sources:[{id:materialId,materialId,text:'借款编号：L1\n借款人：甲\n币种：CNY'}],
      factCandidates:[{identifier:['L1']},{subject:['甲']},{date:['2025-03-01']},{date:['2025-02-28']}][index]};
  });
  const [principal,interest]=loanTargets(claims,{});
  const options=target=>Object.fromEntries([...loanFormFields(target.kind,claims),{key:'target'}].map(field=>[field.key,
    saleOptions(field.key==='target'?[target.row]:claims,sources,field,target.kind)[0]]));
  const rule={dayBasis:365,rounding:'HALF_UP'};
  const first=saveSale({entries:{}},principal,options(principal),()=>({}),rule);
  const both=saveSale(first,interest,options(interest),()=>({}),rule);
  assert.equal(both.specialties[principal.id].factRefs.cutoff.checkId,'l2');
  assert.equal(both.specialties[interest.id].factRefs.cutoff.checkId,'l3');
  assert.ok(!both.specialties[principal.id].requiredCheckIds.includes('l5'));
  assert.ok(both.specialties[interest.id].requiredCheckIds.includes('l5'));
  const mixed=options(interest);
  mixed.ledger={...mixed.ledger,source:{...mixed.ledger.source,text:'借款编号：L2\n借款人：甲'}};
  assert.throws(()=>saveSale(first,interest,mixed,()=>({}),rule),/借款编号/);
  assert.throws(()=>saveSale(first,interest,{...mixed,ledger:null},()=>({}),rule),/来源/);
});

test('复算批准保留普通主张待批准状态，最后提交绑定全部必要原文及来源',()=>{
  assert.deepEqual(saleOptions(rows,materials,saleFields[3]).map(option=>option.row.statement),['已到期货款：100.00']);
  assert.deepEqual(saleOptions(rows,materials,saleFields[4]).map(option=>option.row.statement),['已付款40元']);
  const draft=configure();
  assert.equal(draft.specialties.sale.approved,true);
  assert.ok(Object.values(draft.entries).every(entry=>entry.decision==='editing'));
  const batch=bulkApprovalEntries(rows,draft,row=>draft.entries[row.candidate_id].choice,validation);
  const checks=finalizeClaimChoices(rows,{...draft,entries:batch.entries},validation);
  assert.deepEqual(saleConfigurations(draft.specialties,draft.saleBindings,checks,rows),draft.specialties);
  assert.equal(checks['check-4'].evidenceId,'payment');
  assert.equal(checks['check-0'].facts.identifier,'S1');
  assert.equal(checks['check-0'].claimBinding,'binding-0');
  assert.equal(draft.specialties.sale.requiredCheckIds.length,5);
  assert.equal(draft.specialties.sale.factRefs.cutoff.field,'date');
  const changed={...checks,'check-1':{...checks['check-1'],facts:{subject:'乙'}}};
  assert.equal(saleConfigurations(draft.specialties,draft.saleBindings,changed,rows).sale.approved,false);
  const changedRows=rows.map(row=>({...row,sources:row.sources.map(source=>({...source,version:'v2'}))}));
  assert.equal(saleConfigurations(draft.specialties,draft.saleBindings,checks,changedRows).sale.approved,false);
});

test('专项保留已选证据组，变更证明目的或主要来源须重新确认',()=>{
  const group=[{evidenceId:'receipt',purpose:'核对付款凭证'}];
  const source={id:'receipt',materialId:'ledger',version:'v1'};
  const check={...rows[4],sources:[...rows[4].sources,source]};
  const choices={...selected,paid:{...selected.paid,row:check}};
  const previous={evidenceId:'payment',requiredSources:group,purpose:'核对账户'};
  const draft=saveSale({entries:{}},target,choices,row=>row===check?previous:{});
  const checks=Object.fromEntries(Object.entries(draft.entries).map(([id,entry])=>[id,entry.choice]));
  const current=rows.map(row=>row===rows[4]?check:row);
  assert.deepEqual(checks['check-4'].requiredSources,group);
  assert.equal(checks['check-4'].purpose,previous.purpose);
  assert.equal(saleConfigurations(draft.specialties,draft.saleBindings,checks,current).sale.approved,true);
  for(const change of [{purpose:'核对合同'},{requiredSources:[]},{requiredSources:[{...group[0],purpose:'核对另一笔付款'}]}]){
    const updated={...checks,'check-4':{...checks['check-4'],...change}};
    assert.equal(saleConfigurations(draft.specialties,draft.saleBindings,updated,current).sale.approved,false);
  }
  assert.throws(()=>saveSale({entries:{}},target,{...choices,paid:{...choices.paid,source}},row=>row===check?previous:{}),/证据组/);
});

test('补证后只对照同一工作稿中唯一匹配的原文，允许检查编号变化',()=>{
  const anchor={start:9,end:17,quote:'货款余额：60元'};
  const make=(id,status)=>({
    document:{sha256:'same'},historyRunId:id,
    specialtyConfiguration:[{kind:'sale_balance',id,checkId:id,state:'BOUND'}],
    claimReview:{checks:[{check_id:id,anchors:[anchor]}]},
    caseReview:{calculations:[{kind:'sale_balance',calculation_id:id,target_check_id:id,status,reason:'补充完整流水'}]},
  });
  const current=make('new','SUPPORTED'),old=make('old','INDETERMINATE');
  const previous={run_id:'old',document_sha256:'same',receipt:{document:old.document,
    specialty_configuration:old.specialtyConfiguration,claim_review:old.claimReview,case_review:old.caseReview}};
  assert.equal(compareSaleRounds(current,previous)[0].change,'待核 → 金额一致');
  assert.deepEqual(compareSaleRounds(current,{...previous,document_sha256:'changed'}),[]);
  assert.deepEqual(compareSaleRounds(current,{...previous,run_id:'new'}),[]);
  old.claimReview.checks[0].anchors=[{...anchor,start:10,end:18}];
  assert.deepEqual(compareSaleRounds(current,previous),[]);
});

test('缺少流水、过期事实、暂缓及撤销均不会生成可执行配置',()=>{
  assert.equal(saleOptions(rows,{contract:materials.contract},saleFields[4]).length,0);
  assert.throws(()=>saveSale({entries:{}},target,{...selected,paid:null},()=>({})),/来源/);
  assert.throws(()=>saveSale({entries:{}},target,{...selected,buyer:{...selected.buyer,value:'乙'}},()=>({})),/原文/);
  const draft=configure();
  assert.equal(removeSale(draft,target,true).specialties.sale.approved,false);
  assert.deepEqual(removeSale(draft,target).entries,{});
  const identity=JSON.stringify(['case','doc','hash','source','confirmed',{edit_revision:0}]);
  const next=JSON.stringify(['case','doc','hash','source','confirmed',{edit_revision:1}]);
  const restored=restoreApprovalDraft({...draft,identity},next,{claimEdits:{operations:[{affectedCheckIds:['check-4']}]}});
  assert.deepEqual(restored.specialties,{});
  assert.deepEqual(restored.saleBindings,{});
});

test('报告按专项与检查项双重身份取值，缺失、过期和重复回执不推算金额',()=>{
  const config={kind:'sale_balance',id:'sale',checkId:'check-5',state:'BOUND'};
  const result={kind:'sale_balance',calculation_id:'sale',target_check_id:'check-5',status:'CONTRADICTED',
    inputs:{number:'S1',buyer:'甲',first:'2025-01-01',cutoff:'2025-03-01',due:'100.00',paid:'40.00'},
    currency:'CNY',calculated:'60.00',asserted:'70.00',difference:'-10.00',rule_id:'sale',rule_version:'1'};
  const receipt={specialtyConfiguration:[config],caseReview:{calculations:[result]}};
  assert.match(saleReportLines(receipt)[0],/金额不一致.*复算余额 60.00 元.*-10.00 元/);
  for(const calculations of [[],[result,result],[{...result,target_check_id:'other'}]]){
    const row=saleResults({...receipt,caseReview:{calculations}})[0];
    assert.equal(row.calculation,null);
    assert.deepEqual(row.details,[]);
  }
  const pending=saleResults({...receipt,specialtyConfiguration:[{...config,state:'NEEDS_INPUT',reason:'缺少流水'}]})[0];
  assert.equal(pending.reason,'缺少流水');
  assert.equal(pending.calculation,null);
  const unresolved=saleResults({...receipt,caseReview:{calculations:[{calculation_id:'sale',status:'INDETERMINATE',reason:'CALCULATION_SOURCE_PREREQUISITES_REQUIRED'}]}})[0];
  assert.equal(unresolved.status,'待核');
  assert.match(unresolved.reason,/货款分配流水/);
  const items=['check-5','other'].map(check_id=>({fragment_id:check_id,text:'原文',result:{conclusion:{status:'REVIEW_REQUIRED'},review:{checks:[{check_id}]}}}));
  const record=importHarnessReceipt({items,case_review:receipt.caseReview,document:{sha256:'hash'}},{documents:[{id:'doc'}],materials:[],items:[]},'doc');
  assert.equal(record.items[0].coverage.find(row=>row[0]==='金额复算')[1],'存在矛盾');
  assert.equal(record.items[1].coverage.find(row=>row[0]==='金额复算')[1],'未执行专项');
});

test('片段复算与全案待核并存时，保留真实差额与缺失引文，不重复显示未请求的旧候选',()=>{
  const config={kind:'sale_balance',id:'sale',checkId:'target',state:'BOUND'};
  const receipt={
    specialtyConfiguration:[config,{...config,id:'legacy',checkId:'b4.1',state:'NOT_REQUESTED'}],
    caseReview:{calculations:[{calculation_id:'sale',status:'INDETERMINATE',reason:'CALCULATION_SOURCE_PREREQUISITES_REQUIRED'}]},
    claimReview:{checks:[{check_id:'target',fragment_id:'b4',statement:'货款余额：70元'}]},
  };
  const fragment={statement:'货款余额复算',quote:'货款余额：70元',start:0,end:8,assessment_complete:true,
    verdict:'CONTRADICTED',reason:'余额 60.00 元，差额 -10.00 元。',references:[]};
  const items=[
    {fragmentId:'b3',text:'核算截止日：2025-03-01',harnessResult:{review:{checks:[{
      check_id:'date',all_necessary_supported:false,sources:[{verdict:'INDETERMINATE',reason:'无可定位引文'}],
    }]}}},
    {fragmentId:'b4',text:fragment.quote,harnessResult:{evidence:{claims:[fragment]}}},
  ];
  const context={specialties:{sale:{requiredCheckIds:['date']}}};
  const result=saleResults(receipt,items,context);
  assert.equal(result.length,1);
  const other={...config,id:'other',checkId:'b7.1',state:'NOT_REQUESTED'};
  assert.deepEqual(saleResults({...receipt,specialtyConfiguration:[...receipt.specialtyConfiguration,other]},items,context)
    .map(row=>row.id),['sale','other']);
  assert.equal(result[0].status,'待核');
  assert.equal(result[0].calculation,null);
  assert.equal(result[0].fragment,fragment);
  assert.match(saleReportLines(receipt,[],items,context)[0],/核算截止日.*无可定位引文.*片段复算（全案仍待核）.*-10.00/);
  assert.equal(saleResults(receipt,[items[0]],context)[0].fragment,null);
  assert.equal(saleResults(receipt,[items[0],{...items[1],text:'其他余额'}],context)[0].fragment,null);
});
