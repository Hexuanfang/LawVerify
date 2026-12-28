import test from 'node:test';
import assert from 'node:assert/strict';
import {bindLegal,factOptions,legalResults,legalTargets} from '../src/lib/legal-specialties.js';
import {removeSale,saleConfigurations} from '../src/lib/sale-balance.js';
import {sourceUrl,sourceUrls} from '../src/lib/source-url.js';

test('原文链接适用于不同法源，保留查询参数与定位符，排除非网页地址',()=>{
  const first='https://court.example.org/doc?id=23&view=full#part';
  const second='https://law.example.net/section/1';
  assert.deepEqual(sourceUrls('裁判 '+first+'，法条 '+second+'。'),[first,second]);
  assert.equal(sourceUrl(first),first);
  for(const value of ['javascript:alert(1)','file:///tmp/a','http://example.org','https://user@example.org','https://127.0.0.1/','https://example.org\\path']){
    assert.equal(sourceUrl(value),null);
  }
});

const rows=['根据合成规则第一条','争议焦点为货款','类案研究','签收日期：2025-03-01'].map((statement,index)=>({
  candidate_id:'c'+index,statement,anchors:[{start:0,end:statement.length,quote:statement}],
  sources:[{id:'m',materialId:'material'}],factCandidates:index===3?{date:['2025-03-01']}:{}
}));
const [rule,argument,comparison]=legalTargets(rows,{});
const fact=factOptions(rows)[0].id;
const policy={template:'generic',materials:{material:{kind:'合同'}},privateValues:['合成甲','（2025）京0101民初1号'],online:false};
const law={issue:'货款',version:'v1',sourceUrl:'https://example.invalid/law',from:'2025-01-01',until:'2026-01-01',start:fact,
  citation:{lawId:'rule',name:'合成规则',provision:'第一条',version:'v1',text:'合成规则条文'},sourceReviewed:true};
const compare={ruleSpecialtyId:rule.id,scope:'公开裁判',question:'合同履行',supporting:'货款支付',adverse:'拒付抗辩',facts:[fact],authorized:true};
test('一审诉请可从同一原文配置三类法律专项，未放行的原文不能配置',()=>{
  const row={...rows[0],statement:'请求被告返还货款',claim:{binding:'a',element_type:'E-CLAIM'}};
  const upstream={stage:'first_instance'};
  assert.deepEqual(legalTargets([row],upstream).map(x=>x.kind),['rule_applicability','structured_argument','case_comparison']);
  assert.deepEqual(legalTargets([{...row,originalScope:true}],upstream),[]);
  assert.deepEqual(legalTargets([row],{stage:'final_award'}),[]);
});
test('跨段正反检索只展示唯一执行回执，保留反向案例的复核要求',()=>{
  const receipt={specialtyConfiguration:[{kind:'case_comparison',state:'BOUND',checkId:'c'}],
    caseReview:{issues:[{issue_id:'i',check_ids:['c','date']}]}};
  const item=case_comparison=>({harnessResult:{review:{issues:[{issue_id:'i',case_comparison}]}}});
  const waiting=item({issue_id:'i',status:'REVIEW_REQUIRED',search_status:'FORMAL_PREREQUISITES_REQUIRED',directions:{}});
  const executed=item({issue_id:'i',status:'REVIEW_REQUIRED',search_status:'DETAIL_COMPARISON_REQUIRED',
    detail_checks:[{case_number:'合成案号',source:{url:'https://court.example.org/case'},excerpt:'原文摘录'}],
    reasons:['ADVERSE_RELATED_CASE'],directions:{supporting:{status:'NOT_FOUND'},adverse:{status:'CANDIDATES_FOUND',
      candidates:[{case_number:'合成案号',provider:'fixture'}]}}});
  const [result]=legalResults(receipt,[waiting,executed,waiting]);
  assert.equal(result.status,'待复核');
  assert.ok(result.details.some(x=>x.includes('反向 · 合成案号')));
  const index=result.details.indexOf('https://court.example.org/case · 原文摘录');
  assert.deepEqual(result.sourceLinks[index],{before:'',url:'https://court.example.org/case',after:' · 原文摘录'});
  assert.ok(result.details.some(x=>x.includes('支持 · 未检出')));
  assert.ok(result.gaps.some(x=>x.includes('反向类案')));
  assert.deepEqual(legalResults(receipt,[executed,executed])[0].details,[]);
  const history=item({history_scope:'SOURCE_CONTENT_OMITTED',status:'INCOMPLETE',search_status:'PARTIAL_COVERAGE'});
  const [old]=legalResults(receipt,[history,history]);
  assert.equal(old.status,'未完成');
  assert.ok(old.details.includes('检索状态 检索覆盖不完整'));
  assert.ok(old.details.includes('历史轮次仅保留检索状态'));
});
test('同争点法条、要件和类案关联，撤销规则后依赖项失效',()=>{
  const first=bindLegal({entries:{}},rule,law,rows,policy);
  const second=bindLegal(first,argument,{ruleSpecialtyId:rule.id,allowedEffects:'支付',elements:[{id:'a',name:'付款',burden:'原告',standard:'待确认',analysisCheckId:'c1',facts:[fact]}]},rows,policy);
  const third=bindLegal(second,comparison,compare,rows,policy);
  assert.equal(third.specialties[comparison.id].comparison.authorized,false);
  assert.equal(third.entries.c3.choice.facts.date,'2025-03-01');
  const checks=Object.fromEntries(Object.entries(third.entries).map(([id,entry])=>[id,entry.choice]));
  assert.deepEqual(saleConfigurations(third.specialties,third.saleBindings,checks,rows),third.specialties);
  const removed=removeSale(third,rule);
  assert.ok(Object.values(removed.specialties).every(item=>!item.approved));
  assert.throws(()=>bindLegal(removed,comparison,compare,rows,policy));
});
test('拒绝未经确认的法条来源与含有本案身份、案号、账户的公开检索词',()=>{
  assert.throws(()=>bindLegal({entries:{}},rule,{...law,sourceReviewed:false},rows,policy));
  const first=bindLegal({entries:{}},rule,law,rows,policy);
  for(const supporting of ['合成甲付款','(2025)京0101民初1号','12345678901'])assert.throws(()=>bindLegal(first,comparison,{...compare,supporting},rows,policy));
});
