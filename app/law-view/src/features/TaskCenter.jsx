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
    try{
      const audit=await evidenceTaskAudit(caseId,runId);
      const pending=audit.budget?.unknownAttempts||[];
      for(const attempt of pending){
        await reconcileEvidenceTaskCharge(caseId,attempt.runId,attempt.requestId);
        settled++;
      }
      setFeedback(previous=>({...previous,[task.key]:settled
        ?'已核对 '+settled+' 笔请求。继续核验前请确认剩余预算。':'当前案卷没有待对账请求。'}));
    }catch{
      setFeedback(previous=>({...previous,[task.key]:'已核对 '+settled+' 笔。其余账务尚未确认，请稍后核对。'}));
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
