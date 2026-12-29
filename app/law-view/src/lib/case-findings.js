import {businessLabel,claimDecisionCurrent,reviewDisplayMessage} from './harness.js';
import {auditLabels} from './audit-tasks.js';

const events={PAYMENT:'付款',DELIVERY:'交付',CONTRACT:'合同',LOAN_DRAW:'放款',PRINCIPAL_REPAYMENT:'归还本金',REFUND:'退款',
  REVERSAL:'冲正',SERVICE:'送达',DECISION:'裁判',CLAIM:'请求',OTHER:'其他'};
const reasons={EVENT_FIELD_CONFLICT:'同一事件的事实值冲突',DUPLICATE_TRANSACTION_IDENTIFIER:'交易编号重复，须核对是否重复计入',
  PROFESSIONAL_VERDICT_CONFLICT:'专业核验结论冲突',CROSS_BATCH_RULE_CONFLICT:'不同批次的规则冲突',
  COMPLETE_PERIOD_REQUIRED:'缺少完整期间依据',TRANSACTION_IDENTIFIER_REQUIRED:'缺少交易编号',
  EVENT_CURRENCY_UNCONFIRMED:'币种待核',EVENT_FIELDS_REQUIRED:'事件字段待核'};
const message=code=>reasons[code]||reviewDisplayMessage(code);
const list=value=>Array.isArray(value)?value:[];
const unique=values=>[...new Set(values.filter(Boolean))];

export function caseFindings(receipt,items){
  if(!receipt)return [];
  const report=receipt.caseReview||{};
  const claims=list(receipt.claimReview?.checks);
  const checks=list(receipt.reviewPlan?.checks);
  const eventRows=list(report.events);
  const facts=new Map(list(report.facts).map(item=>[item.fact_id,item]));
  const locate=id=>{
    const matches=claims.filter(row=>row.check_id===id);
    const match=matches.length?matches:checks.filter(row=>row.check_id===id);
    if(match.length!==1)return null;
    const row=match[0];
    const candidates=items.filter(item=>item.fragmentId===row.fragment_id&&item.text&&
      (row.statement&&item.text.includes(row.statement)||list(row.anchors).some(anchor=>anchor.quote&&item.text.includes(anchor.quote))));
    if(candidates.length!==1)return null;
    const item=candidates[0];
    return {id:item.id,claimId:matches.length?id:'',text:row.statement||item.text};
  };
  const rows=[];
  const audit=receipt.recheck;
  const tasks=list(audit?.tasks);
  const taskCounts=new Map();
  for(const task of tasks)taskCounts.set(task.check_id,(taskCounts.get(task.check_id)||0)+1);
  for(const task of tasks){
    const claim=claims.find(row=>row.check_id===task.check_id);
    const target=taskCounts.get(task.check_id)===1&&claim?.fragment_id===task.fragment_id&&
      task.anchors?.length&&JSON.stringify(task.anchors)===JSON.stringify(claim.anchors)?locate(task.check_id):null;
    const label=auditLabels[task.action]||'待核对';
    const detail=unique([task.reason,...list(task.causes)]).map(message);
    if(!target)detail.push('原文位置待核');
    else if(claimDecisionCurrent(receipt,claim))detail.push('本轮已确认');
    rows.push({title:'本轮审计 · '+label,detail,related:target?[target]:[]});
  }
  for(const gap of list(audit?.uncovered)){
    const related=unique(list(gap.fragment_ids)).flatMap(id=>{
      const matches=items.filter(item=>item.fragmentId===id);
      return matches.length===1?[{id:matches[0].id,claimId:'',text:matches[0].text}]:[];
    });
    rows.push({title:'未覆盖原文',detail:[message(gap.reason),businessLabel(gap.status)].filter(Boolean),related});
  }
  const selection=receipt.reuse?.claimSelection;
  if(selection){
    const detail=['重核片段 '+list(selection.executed_fragment_ids).length+' 项',
      '复用 '+list(receipt.reuse.reused_fragment_ids).length+' 项',
      '未返回 '+list(selection.pending_fragment_ids).length+' 项'];
    const related=unique(list(selection.requested_check_ids)).map(locate).filter(Boolean);
    rows.push({title:'本轮定向重核',detail,related});
  }
  for(const event of eventRows){
    const fields=Object.entries(event.fields||{}).map(([name,field])=>{
      const values=unique(list(field.fact_ids).map(id=>facts.get(id)?.value));
      const value=field.value?.value??field.value?.amount??field.value?.date;
      return businessLabel(name,'字段')+' '+(values.join('、')||value||'待核');
    });
    const related=unique(list(event.check_ids)).map(locate).filter(Boolean);
    const detail=[...fields,...list(event.reasons).map(row=>message(row.reason))];
    rows.push({title:[events[event.kind]||'事件',event.matter,event.status==='VERIFIED'?'已核实':'待核'].filter(Boolean).join(' · '),detail,related});
  }
  for(const conflict of [...list(report.conflicts),...list(report.professional_conflicts)]){
    const ids=unique([conflict.event_id,...list(conflict.event_ids)]);
    const keys=unique([...list(conflict.check_ids),...eventRows.filter(item=>ids.includes(item.event_id)).flatMap(item=>list(item.check_ids))]);
    const related=keys.map(locate).filter(Boolean);
    const detail=[...list(conflict.fact_ids).map(id=>facts.get(id)?.value),...list(conflict.results).map(row=>businessLabel(row.status))].filter(Boolean);
    rows.push({title:message(conflict.reason)||'冲突待核',detail,related});
  }
  return rows;
}

export function caseReportLines(receipt,items){
  return caseFindings(receipt,items).map(row=>[row.title,...row.detail,...row.related.map(item=>item.text)].join('；'));
}
