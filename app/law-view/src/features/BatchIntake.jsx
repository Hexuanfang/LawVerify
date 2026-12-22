import { useRef, useState } from 'react';
import { Button, FileBadge, Icon, Modal } from '../components/ui.jsx';
import { MaterialTaskProgress } from '../components/TaskProgress.jsx';
import { acceptsIntakeFile, documentHint, intakeFileAccept, intakeRole } from '../lib/material-scope.js';
import { nativeAvailable, nativeImportPickerAvailable, pickImportFiles } from '../lib/native.js';

const fileRoles=[['document','待核文书'],['evidence','证据材料'],['reference','专项对照文书']];
const documentTypes=['待识别','民事起诉状','答辩状','质证意见','证据清单','代理词','上诉状','二审答辩状','反诉状','仲裁申请书','仲裁答辩书','仲裁反请求申请书','其他文书'];
const emptyCase={title:'',type:'',plaintiff:'',defendant:'',court:'',side:'待确认',stage:'民事一审',range:'全文核验'};
export const newCaseId=()=>`CASE-${new Date().getFullYear()}-${crypto.randomUUID().slice(0,6).toUpperCase()}`;

async function droppedFiles(transfer){
  const entries=[...transfer.items].map(item=>item.webkitGetAsEntry?.()).filter(Boolean);
  if(!entries.length)return [...transfer.files].map(file=>({file,path:file.name}));
  async function visit(entry){
    if(entry.isFile){const file=await new Promise((resolve,reject)=>entry.file(resolve,reject));return [{file,path:entry.fullPath.slice(1)}];}
    if(!entry.isDirectory)return [];
    const reader=entry.createReader(),all=[];
    while(true){const batch=await new Promise((resolve,reject)=>reader.readEntries(resolve,reject));if(!batch.length)break;all.push(...batch);}
    return (await Promise.all(all.map(visit))).flat();
  }
  return (await Promise.all(entries.map(visit))).flat();
}

const validDocument=file=>/\.docx$/i.test(file.name)&&file.size>0&&file.size<=64*1024*1024;

export function BatchIntakeDialog({open,create=false,record,onSubmit,onClose}){
  const [busy,setBusy]=useState(false);
  return <Modal open={open} onClose={()=>{if(!busy)onClose();}} title={create?'新建案件与批量入卷':'批量入卷'} className="wide-modal case-create-modal batch-intake-modal">{open&&<BatchIntakeForm create={create} record={record} onSubmit={onSubmit} onClose={onClose} onBusy={setBusy}/>}</Modal>;
}

function BatchIntakeForm({create,record,onSubmit,onClose,onBusy}){
  const [data,setData]=useState(()=>({...emptyCase,id:create?newCaseId():record?.id}));
  const [batch,setBatch]=useState([]),[busy,setBusy]=useState(false),[message,setMessage]=useState(''),[taskProgress,setTaskProgress]=useState(null);
  const [picking,setPicking]=useState(false);
  const files=useRef(null),folder=useRef(null);
  const systemPicker=nativeImportPickerAvailable(),locked=busy||picking;
  const count=role=>batch.filter(row=>row.role===role).length;
  const field=(key,label,max=100)=><label className="field">{label}<input value={data[key]} maxLength={max} onChange={event=>setData(value=>({...value,[key]:event.target.value}))}/></label>;
  const choice=(key,label,options)=><label className="field">{label}<select value={data[key]} onChange={event=>setData(value=>({...value,[key]:event.target.value}))}>{options.map(value=><option key={value}>{value}</option>)}</select></label>;
  function add(entries,rejectedNames=[]){
    const rejected=entries.filter(({file})=>!acceptsIntakeFile(file)),valid=entries.filter(({file})=>acceptsIntakeFile(file));
    setBatch(previous=>{
      const next=[...previous];
      for(const {file,path} of valid){
        if(next.some(row=>row.path===path&&row.file.size===file.size&&row.file.lastModified===file.lastModified))continue;
        const suggested=validDocument(file)?intakeRole(file,'evidence',path):'evidence';
        next.push({id:crypto.randomUUID(),file,path,role:suggested,type:documentTypes[0]});
      }
      return next;
    });
    const skipped=[...rejectedNames,...rejected.map(row=>row.file.name)];
    setMessage(skipped.length?'已跳过空文件或不支持的格式：'+skipped.join('、'):'');
  }
  function pick(event){add([...event.target.files].map(file=>({file,path:file.webkitRelativePath||file.name})));event.target.value='';}
  async function chooseFiles(){
    if(locked)return;
    if(!systemPicker){files.current.click();return;}
    setPicking(true);onBusy(true);
    try{
      const {files:selected,rejected}=await pickImportFiles(intakeFileAccept);
      if(selected.length||rejected.length)add(selected.map(file=>({file,path:file.webkitRelativePath||file.name})),rejected);
    }catch(error){setMessage(error.message||String(error));}
    finally{setPicking(false);onBusy(false);}
  }
  async function drop(event){event.preventDefault();if(locked)return;try{add(await droppedFiles(event.dataTransfer));}catch{setMessage('读取拖入的材料失败，请使用文件选择器。');}}
  function patch(id,changes){setBatch(value=>value.map(row=>row.id===id?{...row,...changes}:row));}
  async function submit(event){
    event.preventDefault();if(locked||!create&&!batch.length)return;
    setBusy(true);onBusy(true);setMessage('');setTaskProgress({done:0,total:batch.length,phase:'save'});
    try{
      const values=Object.fromEntries(Object.entries(data).filter(([,value])=>value!=null).map(([key,value])=>[key,value.trim()]));
      const result=await onSubmit({...values,type:values.type||'待识别'},batch,setTaskProgress);
      if(result?.failedIds?.length){setBatch(value=>value.filter(row=>result.failedIds.includes(row.id)));setMessage(result.message);return;}
      onClose();
    }catch(error){setMessage(error.message||String(error));}
    finally{setBusy(false);onBusy(false);setTaskProgress(null);}
  }
  return <form onSubmit={submit} className="case-form form-stack"><div className="case-form-scroll"><fieldset disabled={locked} className="case-form-fields">
    {create&&<><div className="field-grid"><label className="field">案件名称<input required autoFocus maxLength={48} value={data.title} placeholder="输入案件名称" onChange={event=>setData(value=>({...value,title:event.target.value}))}/></label><label className="field">内部案号<input readOnly value={data.id}/></label></div>
      <details className="intake-case-context"><summary>案件背景（选填，可稍后确认）<Icon name="down" size={15}/></summary><div className="field-grid"><label className="field">案由<input value={data.type} maxLength={100} list="case-cause-options" onChange={event=>setData(value=>({...value,type:event.target.value}))}/></label><datalist id="case-cause-options">{['买卖合同纠纷','服务合同纠纷','民间借贷纠纷','其他民商事案件'].map(value=><option key={value} value={value}/>)}</datalist>{field('plaintiff','原告或申请人')}{field('defendant','被告或被申请人')}{field('court','法院或仲裁机构')}{choice('side','我方归属',['待确认','原告','被告','第三人','上诉人','被上诉人','申请人','被申请人'])}{choice('stage','办理阶段',['民事一审','民事二审','商事仲裁'])}{field('range','核验说明',120)}</div></details></>}
    <div className="batch-drop" onDragOver={event=>event.preventDefault()} onDrop={drop}><button type="button" className="batch-drop-picker" disabled={locked} onClick={chooseFiles}><Icon name="file" size={25}/><b>{systemPicker?'拖入或选择文书、证据文件及文件夹':'拖入文件或点击选择文书、证据文件'}</b><small>待核文书支持不超过 64 MiB 的 DOCX，单独登记证据和对照文书</small></button>{!systemPicker&&<button className="link batch-folder-picker" type="button" onClick={()=>folder.current.click()} disabled={locked}>选择文件夹 <Icon name="right" size={13}/></button>}</div>
    <input className="sr-only" ref={files} type="file" hidden multiple accept={intakeFileAccept} aria-label="选择待入卷文件" onChange={pick}/><input className="sr-only" ref={folder} type="file" hidden webkitdirectory="" multiple aria-label="选择待入卷文件夹" onChange={pick}/>
    <div className="intake-summary" role="status">{count('document')} 份待核文书 · {count('evidence')} 份证据 · {count('reference')} 份对照文书</div>
    {batch.length?<div className="batch-intake-table"><div className="batch-intake-columns"><span>文件</span><span>用途及类型</span><span>操作</span></div><ul className="batch-intake-list">{batch.map(row=><li key={row.id}><div className="batch-file"><FileBadge name={row.file.name}/><div><b title={row.file.name}>{row.file.name}</b>{row.path!==row.file.name&&<small>{row.path}</small>}{documentHint(row.file.name)&&row.role==='evidence'&&<small className="warn">疑似诉讼文书，请核对用途</small>}</div></div><div className="batch-file-role"><select aria-label={row.file.name+' 分类'} value={row.role} onChange={event=>patch(row.id,{role:event.target.value,confirmedEvidence:event.target.value==='evidence'})}>{fileRoles.map(([value,label])=><option key={value} value={value} disabled={value==='document'&&!validDocument(row.file)}>{label}</option>)}</select>{row.role==='document'&&<select aria-label={row.file.name+' 文书类型'} value={row.type} onChange={event=>patch(row.id,{type:event.target.value})}>{documentTypes.map(type=><option key={type}>{type}</option>)}</select>}</div><button type="button" className="icon-btn" title="移除文件" aria-label={'移除 '+row.file.name} onClick={()=>setBatch(value=>value.filter(item=>item.id!==row.id))}><Icon name="close"/><span className="intake-remove-label">移除</span></button></li>)}</ul></div>:<p className="batch-intake-empty">尚未选择文件。{create?'可先创建案件，稍后继续入卷。':'可拖入或点击选择批量文件。'}</p>}
    <p className="muted batch-intake-note">专项对照文书保留原件并排除普通证据检索。{nativeAvailable()?'原件保存至本机，解析沿用当前账户及材料处理规则。':'当前为浏览器演示，可登记和预览本地文件。'}</p>
    </fieldset></div><MaterialTaskProgress task={taskProgress}/>{message&&<p role="status" className="muted">{message}</p>}
    <div className="dialog-actions"><Button onClick={onClose} disabled={locked}>取消</Button><Button type="submit" primary disabled={locked||(create?!data.title.trim():!batch.length)}>{busy?'正在入卷…':picking?'正在读取文件…':create?'创建并整理材料':'入卷并整理材料'}</Button></div>
  </form>;
}
