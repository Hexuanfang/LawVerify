import {useState} from 'react';
import {evidenceTaskAudit,reconcileEvidenceTaskCharge} from '../lib/native.js';
import {Button,Modal} from '../components/ui.jsx';
import {taskStatusLabels} from '../lib/task-ledger.js';

export function TaskCenter({tasks,cases,busy,onClose,onResume}){
  const [checking,setChecking]=useState(false);
  const [feedback,setFeedback]=useState({});
  async function checkCharges(task){
    const {caseId,runId}=task.identity;
    setChecking(true);
    let settled=0;
    let requestId;
    let refunded=0;
    let charged=0;
    try{
      const audit=await evidenceTaskAudit(caseId,runId);
      const pending=audit.charges?.unknownAttempts||[];
      const processing=audit.charges?.pendingRefunds||0;
      for(const attempt of pending){
        requestId=attempt.requestId;
        const result=await reconcileEvidenceTaskCharge(caseId,attempt.runId,requestId);
        if(result.state==='refunded')refunded++;
        if(result.state==='completed')charged++;
        settled++;
      }
      setFeedback(previous=>({...previous,[task.key]:settled
        ?'已核对 '+settled+' 笔，退款 '+refunded+' 笔，已扣费 '+charged+' 笔。'+
          (charged?'已扣费的请求如缺少核验结果，请联系平台核查。':'可继续核验已退款的批次。')
        :processing?processing+' 笔退款正在后台处理，可继续核验。':'当前案卷没有待对账请求。'}));
    }catch(error){
      const detail=error instanceof Error?error.message:'请稍后核对。';
      setFeedback(previous=>({...previous,[task.key]:'已核对 '+settled+' 笔。'+
        (requestId?'仍有请求待确认。':'暂时无法核对扣费。')+detail}));
    }finally{setChecking(false);}
  }
  const rows=Object.values(tasks).filter(task=>task.state!=='complete'&&cases.some(row=>row.id===task.identity.caseId)).sort((a,b)=>b.updatedAt.localeCompare(a.updatedAt));
  return <Modal open title="任务中心" className="prototype-task-modal" onClose={onClose}>
    <div className="body">
      {rows.map(task=>{
        const owner=cases.find(row=>row.id===task.identity.caseId);
        const document=owner.documents.find(row=>row.id===task.identity.documentId);
        const progress=task.progress;
        const canCheck=task.identity.allowOnline&&task.identity.runId&&['failed','partial','paused','restoring'].includes(task.state);
        return <div className="list-row" key={task.key}><div><b>{owner.title} · {document?.name||'材料索引'}</b><p>{taskStatusLabels[task.state]||task.state}{progress?.total>0?` · 已保存 ${Math.round(100*(progress.done||0)/progress.total)}%`:''}</p>{task.message&&<small>{task.message}</small>}{feedback[task.key]&&<p role="status">{feedback[task.key]}</p>}</div>
          {canCheck&&<Button disabled={busy||checking} onClick={()=>checkCharges(task)}>核对扣费</Button>}
          <Button icon="arrow" disabled={checking||busy&&task.state!=='running'} onClick={()=>onResume(task)}>打开</Button></div>;
      })}
      {!rows.length&&<p className="muted">当前没有进行中、暂停或待确认重核的任务。</p>}
    </div>
    <footer><Button onClick={onClose}>取消</Button></footer>
  </Modal>;
}
