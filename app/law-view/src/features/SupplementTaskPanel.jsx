import {displayDateTime} from '../lib/date-input.js';
import { reviewDisplayMessage } from '../lib/harness.js';
import { useState } from 'react';
import { Button, Icon } from '../components/ui.jsx';
import { supplementTaskState, supplementStates } from '../lib/supplement-tasks.js';
import { materialStatus } from '../lib/material-scope.js';
import { nativeImportPickerAvailable, pickImportFiles } from '../lib/native.js';

const materialAccept='.pdf,.doc,.docx,.txt,.csv,.md,.png,.jpg,.jpeg,.webp,.tif,.tiff,.xlsx,.xls';

export function SupplementTaskPanel({record,item,claim,task,onCancel,onCommit,onContinue,busy}){
  const calculation=record.harnessReceipts?.[item.docId]?.caseReview?.calculations?.find(row=>
    row.target_check_id&&row.target_check_id===claim?.check_id&&row.status==='INDETERMINATE');
  const [requirement,setRequirement]=useState(task?.requirement||calculation?.reason||(claim?.status==='MISSING_EVIDENCE'?'补充能证明该主张的原始凭证':reviewDisplayMessage(claim?.reason||item.reason||'')));
  const [selected,setSelected]=useState([]),[files,setFiles]=useState([]),[saving,setSaving]=useState(false),[error,setError]=useState(''),[relinkClaimId,setRelinkClaimId]=useState('');
  const [picking,setPicking]=useState(false);
  const attached=task?.attachments||[];
  const locked=busy||saving||picking;
  function addFiles(list){
    // 选择器在 change 事件结束前重置，先保存文件引用，再交给 React 更新状态。
    const selectedFiles=Array.from(list);
    setFiles(current=>[...current,...selectedFiles.filter(file=>file.size&&!current.some(row=>row.name===file.name&&row.size===file.size&&row.lastModified===file.lastModified))]);
  }
  async function chooseLocalFiles(event){
    if(!nativeImportPickerAvailable())return;
    event.preventDefault();
    if(locked)return;
    setPicking(true);setError('');
    try{
      const {files:selectedFiles,rejected}=await pickImportFiles(materialAccept,{allowDirectory:false});
      addFiles(selectedFiles);
      if(rejected.length)setError('已跳过空文件或不支持的格式：'+rejected.join('、'));
    }catch(issue){setError(issue.message||String(issue));}
    finally{setPicking(false);}
  }
  async function save(){
    setSaving(true);setError('');
    try{
      await onCommit({requirement,materialIds:selected,files,taskId:task?.id,relinkClaimId});
    }catch(issue){setError(issue.message||'补证登记失败，请重试。');}finally{setSaving(false);}
  }
  return <section className="workflow-body supplement-workflow supplement-task-panel">
    <div className="workflow-title"><h2>{task?'补证待办':'登记补证待办'}</h2><button className="link" disabled={locked} onClick={onCancel}>取消</button></div>
    <p className="lead">{claim?.statement||item.title}</p>
    {task&&<p className="notice" role="status">{supplementStates[supplementTaskState(record,task)]}</p>}
    {task&&supplementTaskState(record,task)==='location'&&<label className="field">重新关联当前主张<select value={relinkClaimId} disabled={locked} onChange={event=>setRelinkClaimId(event.target.value)}><option value="">选择当前文书中的主张</option>{(record.harnessReceipts?.[task.documentId]?.claimReview?.checks||[]).filter(row=>record.items.some(item=>item.docId===task.documentId&&item.fragmentId===row.fragment_id)).map(row=><option key={row.check_id} value={row.check_id}>{row.statement}</option>)}</select></label>}
    <label className="field">需补充的凭证或原文<textarea rows={3} maxLength={2000} value={requirement} disabled={locked} onChange={event=>setRequirement(event.target.value)} placeholder="说明缺少的凭证、事实及原文位置"/></label>
    {attached.length>0&&<section><h3>已登记附件</h3>{attached.map(id=>{const material=record.materials.find(row=>row.id===id);return <div className="supplement-attachment" key={id}><Icon name="file" size={16}/><span>{material?.title||id}</span><small>{material?materialStatus(material).label:'材料待恢复'}</small></div>;})}</section>}
    {task?.history?.length>0&&<details className="secondary"><summary>处理历史（{task.history.length} 条）</summary><div className="history-list">{[...task.history].reverse().map((entry,index)=><div key={index}><div className="between"><b>{({REGISTER:'登记要求',ATTACH:'追加凭证',RECHECK:'完成本轮核验',MATERIAL_CHANGED:'材料版本变化',RELINK:'重新关联主张',CONFIRMED:'律师确认',NEEDS_REVIEW:'待复核',FRAGMENT_CONFIRMED:'整段确认',FRAGMENT_RETAINED:'确认保留'})[entry.event]||entry.event}</b><small>{displayDateTime(entry.at)}</small></div>{typeof entry.detail==='string'&&entry.event!=='RECHECK'&&<p>{entry.detail}</p>}</div>)}</div></details>}
    <label className="field">选择案卷内已有材料<select value="" disabled={locked} onChange={event=>setSelected(current=>[...current,event.target.value])}><option value="">选择已有材料</option>{record.materials.filter(row=>!attached.includes(row.id)&&!selected.includes(row.id)).map(row=><option key={row.id} value={row.id}>{row.title}</option>)}</select></label>
    {selected.map(id=><div className="supplement-attachment" key={id}><span>{record.materials.find(row=>row.id===id)?.title}</span><button className="link" disabled={locked} onClick={()=>setSelected(current=>current.filter(value=>value!==id))}>移除</button></div>)}
    <label className="file-drop" onDragOver={event=>event.preventDefault()} onDrop={event=>{event.preventDefault();if(!locked)addFiles(event.dataTransfer.files);}}><Icon name="file"/><div><b>拖入或选择补充凭证</b><small>可一次选择多份文件</small></div><input type="file" multiple aria-label="选择新材料文件" disabled={locked} accept={materialAccept} onClick={chooseLocalFiles} onChange={event=>{addFiles(event.target.files);event.target.value='';}}/></label>
    {files.map((file,index)=><div className="supplement-attachment" key={index}><span>{file.name}</span><button className="link" disabled={locked} onClick={()=>setFiles(current=>current.filter((_,i)=>i!==index))}>移除</button></div>)}
    <p className="muted">登记凭证后仍需核对解析结果、确认重核范围及律师结论。</p>
    {error&&<p role="alert" className="error">{error}</p>}
    <div className="step-footer"><Button primary disabled={locked||!requirement.trim()} onClick={save}>{saving?'正在保存…':'保存补证待办'}</Button>{task&&attached.length>0&&<Button disabled={locked} onClick={()=>onContinue(task)}>继续处理已登记凭证</Button>}</div>
  </section>;
}
