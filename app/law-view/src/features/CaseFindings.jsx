import {caseFindings} from '../lib/case-findings.js';
import {supplementStates,supplementTaskState} from '../lib/supplement-tasks.js';
import {workingDocumentLabel} from '../lib/case-documents.js';

export function CaseFindings({record,document,items,onGo,onTask,stale}){
  const receipt=stale?null:record.harnessReceipts?.[document.id];
  const rows=caseFindings(receipt,items);
  const tasks=(record.supplementTasks||[]).filter(task=>task.documentId===document.id);
  const recheck=receipt?.recheck;
  if(!rows.length&&!tasks.length&&!recheck)return null;
  return <section className="panel">
    <header className="panel-head"><h2>全案核验与续办</h2><small>{workingDocumentLabel(document)}</small></header>
    <div className="pad">
      {rows.map((row,index)=><details className="secondary" key={index}>
        <summary>{row.title}</summary>
        {row.detail.map((line,i)=><p key={i}>{line}</p>)}
        {row.related.map(item=><button type="button" className="link" key={item.id+item.claimId} onClick={()=>onGo(item.id,null,item.claimId)}>{item.text} · 查看复核</button>)}
      </details>)}
      {recheck&&<p>本轮重核记录 {recheck.tasks?.length||0} 项 · 未覆盖 {recheck.uncovered?.length||0} 项</p>}
      {tasks.map(task=>{
        const state=supplementTaskState(record,task);
        return <div className="list-row" key={task.id}>
          <div><b>{task.title}</b><p>{task.requirement}</p><small>{supplementStates[state]}</small></div>
          {onTask&&<button className="link" type="button" onClick={()=>onTask(task)}>{state==='done'?'查看复核':'继续办理'}</button>}
        </div>;
      })}
    </div>
  </section>;
}
