import { useEffect, useRef, useState } from 'react';
import { Button, FileBadge, Icon, Modal } from '../components/ui.jsx';
import { MaterialTaskProgress } from '../components/TaskProgress.jsx';
import { acceptsIntakeFile, documentHint, intakeFileAccept, intakeRole } from '../lib/material-scope.js';
import { nativeAvailable, nativeImportPickerAvailable, pickImportFiles } from '../lib/native.js';
import { loadFile } from '../lib/files.js';
import demo from '../data/demo.json';

const fileRoles=[['document','待核文书'],['evidence','证据材料'],['reference','对照文书']];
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

export function BatchIntakeDialog({open,create=false,example=false,record,onSubmit,onClose}){
  const [busy,setBusy]=useState(false);
  return <Modal open={open} onClose={()=>{if(!busy)onClose();}} title={create?'新建案件与批量入卷':'批量入卷'} className="wide-modal case-create-modal batch-intake-modal">{open&&<BatchIntakeForm create={create} example={example} record={record} onSubmit={onSubmit} onClose={onClose} onBusy={setBusy}/>}</Modal>;
}

function BatchIntakeForm({create,example,record,onSubmit,onClose,onBusy}){
  const [data,setData]=useState(()=>({...emptyCase,id:create?newCaseId():record?.id}));
  const [batch,setBatch]=useState([]),[busy,setBusy]=useState(false),[message,setMessage]=useState(''),[taskProgress,setTaskProgress]=useState(null),[loadingExample,setLoadingExample]=useState(false);
  const [picking,setPicking]=useState(false);
  const files=useRef(null),folder=useRef(null);
  const systemPicker=nativeImportPickerAvailable(),locked=busy||picking||loadingExample;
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
        next.push({id:crypto.randomUUID(),file,path,role:suggested,type:'待识别'});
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
  async function loadExamples(){
    if(!import.meta.env.DEV||nativeAvailable())return;
    const exampleEntries=[{...demo.documents[0],role:'document',type:'民事起诉状'},{name:'代理意见.docx',asset:'agent-opinion.docx',kind:'docx',role:'document',type:'代理词'},...demo.materials.slice(0,8).map(material=>({...material,role:'evidence',type:'待识别'}))];
    setLoadingExample(true);setMessage('');
    try{
      const sampleFiles=await Promise.all(exampleEntries.map(async entry=>({id:crypto.randomUUID(),file:await loadFile(entry),path:entry.name,role:entry.role,type:entry.type,confirmedEvidence:entry.role==='evidence'})));
      setBatch(current=>[...current,...sampleFiles.filter(row=>!current.some(value=>value.path===row.path))]);
      if(create)setData(value=>value.title.trim()?value:{...value,title:`${demo.title}（新案）`,type:demo.type,stage:demo.stage,side:'原告'});
    }catch(issue){setMessage(issue.message||'示例原文件加载失败。');}finally{setLoadingExample(false);}
  }
  useEffect(()=>{if(example)void loadExamples();},[example]);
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
  return <form onSubmit={submit} className="case-form form-stack"><div className="case-form-scroll body"><fieldset disabled={locked} className="case-form-fields">
    {create&&<div className="field-grid form-grid"><label className="field">案件名称<input required autoFocus maxLength={48} value={data.title} placeholder="输入案件名称" onChange={event=>setData(value=>({...value,title:event.target.value}))}/></label><label className="field">内部案号<input readOnly value={data.id}/></label></div>}
    <div className="batch-drop upload-zone" onDragOver={event=>event.preventDefault()} onDrop={drop}><button type="button" className="batch-drop-picker" disabled={locked} onClick={chooseFiles}><Icon name="upload" size={17}/><span>{systemPicker?'拖入或选择文书、证据文件及文件夹':'拖入文件或点击选择文书、证据文件'}</span><small>支持 DOCX、PDF、图片、Excel 和文本 · 待核文书须为 DOCX</small></button>{!systemPicker&&<button type="button" className="link batch-folder-picker" disabled={locked} onClick={()=>folder.current.click()}>选择文件夹</button>}</div>
    <input className="sr-only" ref={files} type="file" hidden multiple accept={intakeFileAccept} aria-label="选择待入卷文件" onChange={pick}/><input className="sr-only" ref={folder} type="file" hidden webkitdirectory="" multiple aria-label="选择待入卷文件夹" onChange={pick}/>
    <div className="intake-summary between"><b role="status">{count('document')} 份待核文书 · {count('evidence')+count('reference')} 份证据 / 对照文书</b>{import.meta.env.DEV&&!nativeAvailable()&&<Button className="light" icon="plus" disabled={locked} onClick={loadExamples}>{loadingExample?'正在载入示例…':'载入双文书合成示例'}</Button>}</div>
    <div className="batch-intake-table intake-table"><div className="batch-intake-columns"><span>文件</span><span>用途</span><span/></div>{batch.length?<ul className="batch-intake-list">{batch.map(row=><li key={row.id}><div className="batch-file"><FileBadge name={row.file.name}/><div><b title={row.file.name}>{row.file.name}</b>{row.path!==row.file.name&&<small>{row.path}</small>}{documentHint(row.file.name)&&row.role==='evidence'&&<small className="warn">疑似诉讼文书，请核对用途</small>}</div></div><div className="batch-file-role"><select aria-label={row.file.name+' 分类'} value={row.role} onChange={event=>patch(row.id,{role:event.target.value,confirmedEvidence:event.target.value==='evidence'})}>{fileRoles.map(([value,label])=><option key={value} value={value} disabled={value==='document'&&!validDocument(row.file)}>{label}</option>)}</select></div><button type="button" className="icon-btn" title="移除文件" aria-label={'移除 '+row.file.name} onClick={()=>setBatch(value=>value.filter(item=>item.id!==row.id))}><Icon name="close"/><span className="intake-remove-label">移除</span></button></li>)}</ul>:<p className="batch-intake-empty">尚未选择文件。可拖入或点击选择批量文件。</p>}</div>
    <div className="intake-description"><p className="muted batch-intake-note">文件用途可在入卷前调整。{nativeAvailable()?'原件保存至本机，解析沿用当前账户及材料处理规则。':'当前为浏览器演示，可登记和预览本地文件。'}</p></div>
    </fieldset></div><MaterialTaskProgress task={taskProgress}/>{message&&<p role="status" className="muted">{message}</p>}
    <div className="dialog-actions"><Button onClick={onClose} disabled={locked}>取消</Button><Button type="submit" primary disabled={locked||(create?!data.title.trim():!batch.length)}>{busy?'正在入卷…':picking?'正在读取文件…':create?'创建并整理材料':'入卷并解析'}</Button></div>
  </form>;
}
