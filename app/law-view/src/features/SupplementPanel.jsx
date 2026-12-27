import { useRef, useState } from 'react';
import { Button, Icon } from '../components/ui.jsx';
import { MaterialTaskProgress } from '../components/TaskProgress.jsx';
import { formatOf, initialParsed, registerFile, parseImportedMaterial } from '../lib/files.js';
import { withWord } from '../lib/word.js';
import { materialText } from '../lib/review.js';
import { nativeImportPickerAvailable, pickImportFiles } from '../lib/native.js';

const materialAccept='.pdf,.doc,.docx,.txt,.csv,.md,.png,.jpg,.jpeg,.webp,.tif,.tiff,.xlsx,.xls';

function suggestedPage(material,item){
  const pattern=item.id==='due'?/收票|签收.{0,50}发票|发票.{0,50}(签收|送达|收到)/:item.id==='loss'?/付款|结算|支付|计算|余额/:null;
  const index=pattern?material.pages?.findIndex(lines=>pattern.test(lines.join(' '))):-1;
  return index>=0?index+1:1;
}

export function SupplementPanel({record,item,onCancel,onCommit,editingPending=false,canUseCloud=()=>false}){
  const pending=editingPending&&record.materials.find(material=>material.id===item.supplement?.material);
  const [selected,setSelected]=useState(pending?{material:pending,title:pending.title,page:item.supplement.page||1,detail:item.supplement.detail||''}:null);
  const [adjust,setAdjust]=useState(Boolean(pending)),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [taskProgress,setTaskProgress]=useState(null);
  const input=useRef(null);
  const task=item.id==='due'?'实际收票凭证':item.id==='loss'?'付款记录及损失计算依据':item.title;
  async function chooseFile(file){
    if(!file?.size){setError('请选择有效材料。');return;}
    setBusy(true);setError('');
    let text='';
    try{
      text=file.size<=48000?await initialParsed(file):'';
      if(formatOf(file.name)==='docx')text=await withWord(file,editor=>editor.activeEditor.doc.getText());
      if(text.length>12000||text.includes('\u0000'))text='';
    }catch{/* 原件仍可登记，缺少解析内容时保留待办。 */}
    setSelected({file,title:file.name,page:1,detail:text||''});setAdjust(false);setBusy(false);
  }
  async function chooseLocalFile(event){
    if(!nativeImportPickerAvailable())return;
    event.preventDefault();
    if(busy)return;
    setBusy(true);setError('');
    try{
      const {files,rejected}=await pickImportFiles(materialAccept,{multiple:false,allowDirectory:false});
      if(rejected.length)setError('请选择非空且格式受支持的材料文件。');
      else if(files.length)await chooseFile(files[0]);
    }catch(issue){setError(issue.message||String(issue));}
    finally{setBusy(false);}
  }
  function pickExisting(id,page){
    const material=record.materials.find(value=>value.id===id);
    if(!material)return;
    const n=page||suggestedPage(material,item);
    setSelected({material,title:material.title,page:n,detail:materialText(material,n)});setError('');
  }
  function updateExcerpt(detail){setSelected(value=>({...value,title:value?.title||task+' · 摘录',page:value?.page||1,detail}));}
  async function commit(){
    if(!selected||busy)return;
    setBusy(true);setError('');
    try{
      let material=selected.material,newMaterial;
      if(selected.file){
        const task={done:0,total:1,name:selected.file.name,phase:'store'};
        setTaskProgress(task);
        newMaterial=await registerFile(selected.file,'material',record.demo?'':record.id);
        newMaterial=await parseImportedMaterial(selected.file,newMaterial,record.demo?'':record.id,false,page=>setTaskProgress({...task,phase:'parse',page}),canUseCloud());
        material=newMaterial;
        if(selected.detail&&!newMaterial.parsedText){
          newMaterial.parsedText=selected.detail;
          if(newMaterial.file){
            newMaterial.previousRegions=newMaterial.regions||[];
            newMaterial.regions=[{id:'manual-supplement',text:selected.detail,locator:{page:selected.page||1},label:'人工补录摘录'}];
          }
        }
      }
      const title=selected.title.trim()||task+' · 摘录';
      if(!material){const file=new File([selected.detail],title+'.txt',{type:'text/plain'});const task={done:0,total:1,name:file.name,phase:'store'};setTaskProgress(task);newMaterial=await registerFile(file,'material',record.demo?'':record.id);newMaterial=await parseImportedMaterial(file,newMaterial,record.demo?'':record.id,false,page=>setTaskProgress({...task,phase:'parse',page}));newMaterial.isExcerpt=true;newMaterial.title=title;newMaterial.parsedText=selected.detail;material=newMaterial;}
      if(!material)throw new Error('请选择材料。');
      if(newMaterial)setTaskProgress({done:1,total:1,name:newMaterial.name,phase:'save'});
      const supplement={material:material.id,title:title+((selected.material&&!material.isExcerpt)?' · 第 '+selected.page+' 页':''),page:selected.page,detail:selected.detail.trim(),pending:!selected.detail.trim()};
      await onCommit(supplement,newMaterial,selected.material&&selected.detail!==materialText(selected.material,selected.page)?{id:selected.material.id,page:selected.page,text:selected.detail}:null);
    }catch(issue){setError(issue.message||'材料保存失败，请重试。');}
    finally{setBusy(false);setTaskProgress(null);}
  }
  const caption=!selected||selected.detail?'登记并复核':'登记待解析，继续下一句';
  return <div className="workflow-body supplement-workflow">
    <div className="workflow-title"><h2>补充材料</h2><button className="link" onClick={onCancel} disabled={busy}>取消</button></div>
    <p className="lead">待补证 · {task}</p>
    {!selected&&<>
      <div className="file-drop" onDragOver={event=>event.preventDefault()} onDrop={event=>{event.preventDefault();if(!busy)chooseFile(event.dataTransfer.files[0]);}}>
        <Icon name="file" size={27}/><div><b>选择新文件</b><small>{busy?'正在提取原文…':'也可拖放一个材料文件至此'}</small></div><Icon name="right"/>
        <input ref={input} type="file" accept={materialAccept} aria-label="选择新材料文件" disabled={busy} onClick={chooseLocalFile} onChange={event=>chooseFile(event.target.files[0])}/>
      </div>
      <label className="field">或从案件材料选取<select value="" onChange={event=>pickExisting(event.target.value)}><option value="">选择已有材料</option>{record.materials.filter(row=>row.type==='evidence'&&row.id!==item.supplement?.material&&(row.pages?.length||row.parsedText||Object.values(row.parsedByPage||{}).some(Boolean))).map(row=><option key={row.id} value={row.id}>{row.title}</option>)}</select></label>
    </>}
    {selected&&<section className="selected-material"><div className="between"><div className="selected-name"><Icon name="file"/><div><b>{selected.title}</b><small>{selected.detail?(selected.material?`已带入第 ${selected.page} 页原文`:'已提取或登记文本'):'文件已选择 · 待解析'}</small></div></div><button className="link" onClick={()=>{setSelected(null);setAdjust(false);}} disabled={busy}>重新选择</button></div>{selected.detail?<blockquote>{selected.detail.slice(0,260)}{selected.detail.length>260?'…':''}</blockquote>:<p className="limit">原文件保存在本地，解析后再核验。可在下方补录核实后的摘录。</p>}</section>}
    <details open={adjust} onToggle={event=>setAdjust(event.currentTarget.open)} className="secondary"><summary>{selected?.material?'调整页码或摘录':selected?'补充原文摘录（可选）':'手动粘贴摘录'}</summary><div className="form-stack">
      {selected?.material?.pages?.length>1&&<label className="field">原文位置<select value={selected.page} onChange={event=>pickExisting(selected.material.id,Number(event.target.value))}>{selected.material.pages.map((_,index)=><option key={index} value={index+1}>第 {index+1} 页</option>)}</select></label>}
      <label className="field">材料名称（可选）<input maxLength={160} value={selected?.title||''} onChange={event=>setSelected(value=>({...value,title:event.target.value,page:value?.page||1,detail:value?.detail||''}))} placeholder="自动使用补证事项名称"/></label>
      <label className="field">原文摘录<textarea rows="4" maxLength={12000} value={selected?.detail||''} onChange={event=>updateExcerpt(event.target.value)} placeholder="粘贴核实后的原文"/></label>
    </div></details>
    <p className="reuse"><Icon name="check"/> {item.id==='due'?'确认一次收票事实，同步复核两项日期及关联正文。':'登记后复核受影响的事项。'}</p>
    <MaterialTaskProgress task={taskProgress}/>
    {error&&<p className="error" role="alert">{error}</p>}
    <div className="step-footer"><Button primary data-review-primary disabled={busy||!selected||(!selected.detail?.trim()&&!selected.file&&!selected.material)} onClick={commit}>{busy?'处理中…':caption}<Icon name="right"/></Button><small>{!selected?'选择材料后即可登记。':selected.detail?'登记后直接进入关联复核。':'登记原文件并列入待办，之后从补证清单继续。'}</small></div>
  </div>;
}
