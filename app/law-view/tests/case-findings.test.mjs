import test from 'node:test';
import assert from 'node:assert/strict';
import {caseFindings,caseReportLines} from '../src/lib/case-findings.js';
import {claimSourcesReady} from '../src/lib/harness.js';
import {reportGateTarget} from '../src/lib/report-navigation.js';

const item={fragmentId:'f1',id:'item',text:'已支付100元'};
const claim={check_id:'c1',fragment_id:'f1',statement:item.text,status:'SUPPORTED'};
const receipt={claimReview:{status:'COMPLETE',checks:[claim]},caseReview:{
  events:[{event_id:'e1',kind:'PAYMENT',matter:'货款',status:'VERIFIED',check_ids:['c1'],fields:{amount:{value:{amount:'100'}}}}],
  professional_conflicts:[{reason:'PROFESSIONAL_VERDICT_CONFLICT',check_ids:['c1'],results:[{status:'SUPPORTED'},{status:'CONTRADICTED'}]}]
}};
test('专业冲突保留两种结论，阻止导出并定位到唯一原文',()=>{
  assert.equal(claimSourcesReady(receipt),false);
  assert.match(caseReportLines(receipt,[item])[0],/付款.*金额 100/);
  assert.match(caseReportLines(receipt,[item])[1],/专业核验结论冲突.*支持.*存在矛盾/);
  assert.equal(caseFindings(receipt,[item,{...item,id:'duplicate'}])[1].related.length,0);
  const row={document:{id:'d'},items:[item],stale:false};
  assert.deepEqual(reportGateTarget({harnessReceipts:{d:receipt}},[row],[],2,false),{documentId:'d',stage:5,itemId:'item',claimId:'c1'});
  assert.equal(claimSourcesReady({...receipt,caseReview:{},specialtyConfiguration:[{state:'NEEDS_INPUT'}]}),false);
  assert.equal(claimSourcesReady({...receipt,caseReview:{}}),true);
});

test('审计待办与定向重核按当轮回执列出，重复锚点不提供跳转',()=>{
  const anchored={...claim,anchors:[{quote:item.text}]};
  const task={...anchored,action:'SUPPLEMENT'};
  const audit={claimReview:{checks:[anchored]},recheck:{tasks:[task],uncovered:[{fragment_ids:['f1'],status:'PARTIAL'}]},
    reuse:{reused_fragment_ids:['f2'],claimSelection:{executed_fragment_ids:['f1'],pending_fragment_ids:[],requested_check_ids:['c1']}}};
  const rows=caseFindings(audit,[item]);
  assert.equal(rows[0].related[0].claimId,'c1');
  assert.equal(rows[1].related[0].id,'item');
  assert.match(caseReportLines(audit,[item])[2],/定向重核.*重核片段 1 项.*复用 1 项.*未返回 0 项.*已支付100元/);
  audit.recheck.tasks.push(task);
  assert.equal(caseFindings(audit,[item])[0].related.length,0);
  assert.equal(caseFindings(audit,[item,item])[2].related.length,0);
});
