import test from 'node:test';
import assert from 'node:assert/strict';
import {bindLegal,factOptions,legalTargets} from '../src/lib/legal-specialties.js';
import {removeSale,saleConfigurations} from '../src/lib/sale-balance.js';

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
