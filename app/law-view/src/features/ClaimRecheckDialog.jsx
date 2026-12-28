import {useState} from 'react';
import {Button,Icon,Modal} from '../components/ui.jsx';

export function ClaimRecheckDialog({prompt,onClose,onConfirm}){
  const [expand,setExpand]=useState(false);
  const {scope,documentTitle,planBinding}=prompt;
  const required=scope.required_fragment_ids.length,total=scope.max_fragment_ids.length;
  const canExpand=required<total;
  const confirmLabel=scope.full_scope_required||!canExpand?'确认全文重核':
    prompt.intent==='complete'?'确认补充核验':prompt.intent==='retry'?'确认重试核验':'确认定向重核';
  return <Modal open title={confirmLabel} onClose={onClose} className="claim-edit-modal claim-recheck-modal">
    <div className="claim-edit-content">
      <div className="recheck-document-summary"><Icon name="file" size={20}/><div><h3>{documentTitle}</h3><p className="muted">当前工作稿 · {planBinding.edit_revision?`主张编辑版本 ${planBinding.edit_revision}`:'当前拆解版本'}</p></div></div>
      <div className="recheck-metrics"><div><small>受影响主张</small><b>{scope.affected_check_ids.length} 项</b></div><div><small>必要核验片段</small><b>{required} / {total}</b></div><div><small>未映射主张</small><b>{scope.unmapped_check_ids.length} 项</b></div></div>
      {scope.supplement_task_ids?.length>0&&<p className="muted">关联 {scope.supplement_task_ids.length} 项补证待办，本轮按当前凭证版本核验。</p>}
      {prompt.localOnly&&<p className="muted">本机重核使用已有解析结果和本地规则，消耗 0 积分。需要联网核实的事项保留待复核状态。</p>}
      {scope.full_scope_required?<p className="workflow-risk-banner">当前变更及历史依据无法限定安全的局部范围，本次确认范围为当前文书全部片段。</p>:<p className="muted">影响范围内重新执行核验。范围外依据和原有决定是否复用，由实际依赖及历史回执校验确定。</p>}
      {scope.affected_claims?.length>0&&<details className="recheck-affected" open={scope.affected_claims.length<=5||undefined}><summary>查看受影响主张（{scope.affected_claims.length} 项）</summary><ul>{scope.affected_claims.map(row=><li key={row.checkId}><b>{row.statement}{row.truncated?'…':''}</b><small>{row.originalOnly?'原文核验事项 · ':''}{row.state==='VERIFIED'?'当前已独立放行':'待独立复核'} · {row.fragmentIds.length} 个关联片段</small></li>)}</ul></details>}
      {canExpand&&<p className="muted">范围外至多 {total-required} 个片段可复用。{Number.isInteger(scope.potential_reuse_decisions)?`已有 ${scope.potential_reuse_decisions} 项确认可接受复用校验。`:''}</p>}
      {canExpand&&<label className="recheck-expansion"><input type="checkbox" checked={expand} onChange={event=>setExpand(event.target.checked)}/><span><b>允许必要时扩大重核范围</b><small>最多扩大至本份文书全部 {total} 个片段。关闭时，无法安全复用的范围外片段将暂停执行，等待重新确认。</small></span></label>}
      {scope.unmapped_check_ids.length>0&&<p className="warn">未映射事项保留待复核要求，实际原文核验及报告覆盖继续按现有规则判定。</p>}
    </div>
    <div className="dialog-actions"><Button onClick={onClose}>暂缓重核</Button><Button primary onClick={()=>onConfirm(!canExpand||expand)}>{confirmLabel}</Button></div>
  </Modal>;
}
