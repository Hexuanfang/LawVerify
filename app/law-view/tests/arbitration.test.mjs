import test from 'node:test';
import assert from 'node:assert/strict';
import {arbitrationConfiguration,arbitrationTargets,arbitrationDetails} from '../src/lib/arbitration.js';
import {saleConfigurations} from '../src/lib/sale-balance.js';

const source=(id,kind,text)=>({id,kind,text});
const target=statement=>arbitrationTargets([{candidate_id:'a',statement,anchors:[{start:0,end:statement.length,quote:statement}]}],{})[0];
const notice=source('n','仲裁答辩通知书','仲裁案号：A\n仲裁机构：甲委员会\n送达对象：乙\n送达日期：2026-04-01');
const rule={...source('r','机构仲裁规则','仲裁机构：甲委员会\n规则版本：v1\n生效日期：2026-04-01\n答辩期限：自通知送达次日起15日（自然日，节假日不顺延）。'),isolated:true};
const period={noticeId:'n',noticeQuote:notice.text,ruleId:'r',ruleQuote:rule.text,recipient:'乙',institution:'甲委员会',
  period:'答辩期限',version:'v1',from:'2026-04-01',until:'2027-01-01',days:15,reviewed:true,assertedDeadline:'2026-04-16'};
test('仲裁期限仅使用独立机构规则和本案通知',()=>{
  const check=target('答辩期限：2026-04-16');
  const build=(form,original=rule)=>arbitrationConfiguration(check,form,[notice,original],'A');
  assert.equal(build(period).rule.days,15);
  for(const change of [{recipient:'甲'},{version:'v2'},{reviewed:false},{days:10},{until:'2026-04-01'},{assertedDeadline:'2026-04-17'}])
    assert.throws(()=>build({...period,...change}));
  assert.throws(()=>build(period,{...rule,isolated:false}));
});
test('协议的机构、当事人和事项须能回查原文',()=>{
  const original=source('a','仲裁协议','甲、乙、设备买卖、甲委员会');
  const form={parties:'甲、乙',matter:'设备买卖',institution:'甲委员会',
    agreements:[{id:'1',sourceId:'a',quote:original.text,parties:'甲、乙',matters:'设备买卖',institution:'甲委员会'}]};
  const check=target('甲、乙就设备买卖向甲委员会提出仲裁请求。');
  assert.equal(arbitrationConfiguration(check,form,[original],'A').parameters.agreements.length,1);
  assert.throws(()=>arbitrationConfiguration(check,{...form,matter:'仓储'},[original],'A'));
});
test('同日提交与开庭保留待复核',()=>{
  const result=arbitrationDetails({code:'OBJECTION_TIMING_REVIEW',timing:'SAME_DAY_UNCONFIRMED',submitted_on:'2026-04-01',first_hearing_on:'2026-04-01'});
  assert.match(result.status,/待律师复核/);
  assert.match(result.details[0],/先后待核/);
});
test('材料重核后仅停用已由相同配置替代的失效目标',()=>{
  const current={kind:'arbitration_objection',requested:true,approved:true,checkId:'new',
    parameters:{submission:{evidenceId:'s'},hearing:{evidenceId:'h'}}};
  const prior={...current,approved:false,checkId:'old'};
  const rows=[{candidate_id:'new',sources:[{id:'s'}]}];
  const choices={new:{approved:true,evidenceId:'s'}};
  const finalize=old=>saleConfigurations({old,current},undefined,choices,rows).old;
  assert.equal(finalize(prior).requested,false);
  assert.equal(finalize({...prior,parameters:undefined}).requested,true);
  assert.equal(finalize({...prior,parameters:{...prior.parameters,hearing:{evidenceId:'other'}}}).requested,true);
  assert.equal(finalize({...prior,checkId:'new'}).requested,true);
  assert.equal(saleConfigurations({old:prior,current},undefined,{},rows).old.requested,true);
});
