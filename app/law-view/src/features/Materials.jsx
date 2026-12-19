import { useEffect, useMemo, useRef, useState } from 'react';
import { Button, Icon, Tabs } from '../components/ui.jsx';
import { OriginalPreview } from '../components/OriginalPreview.jsx';
import { loadFile, downloadFile, registerFile, parseImportedMaterial } from '../lib/files.js';
import { MaterialTaskProgress } from '../components/TaskProgress.jsx';
import { materialText, originalMaterialText } from '../lib/review.js';
import { pageRegions, parsedRange, selectionFromParsed } from '../lib/material-location.js';
import demo from '../data/demo.json';
import {reviewDisplayMessage} from '../lib/harness.js';

const redactDemo=text=>text.replaceAll('青屿设备有限公司','甲方公司').replaceAll('澄川工程有限公司','乙方公司').replaceAll('青屿设备','甲方').replaceAll('澄川工程','乙方').replaceAll('林某','经办人甲');
const locatorHint='点击原件或解析原文，定位对应内容。';

export function MaterialsPage({record,initial,onBack,onSave,onImport,onReparse,scope=[],onMaterialScope,scopeBusy=false}){
  const [selected,setSelected]=useState(initial?.material||record.materials[0]?.id||''),[page,setPage]=useState(Number(initial?.page)||1),[selection,setSelection]=useState(initial?.quote?{text:initial.quote,regionId:initial.regionId,origin:'reference'}:null),[query,setQuery]=useState('');
  const [tab,setTab]=useState('parsed'),[autoText,setAutoText]=useState(''),[draft,setDraft]=useState(''),[saved,setSaved]=useState(''),[message,setMessage]=useState(locatorHint);
  const [count,setCount]=useState(1),[busy,setBusy]=useState(false),[error,setError]=useState(''),[folded,setFolded]=useState([]);
  const [taskProgress,setTaskProgress]=useState(null);
  const input=useRef(null),textarea=useRef(null),formKey=useRef(''),located=useRef(null);
  const entry=record.materials.find(value=>value.id===selected);
  const material=useMemo(()=>{
    // 早期浏览器示例的扫描原件缺少坐标，沿用同一随附文件的新示例出处。
    const fixture=record.demo&&entry?.asset&&!entry.fileId?demo.materials.find(row=>row.id===entry.id&&row.asset===entry.asset):null;
    return fixture?.regions&&!entry.regions?{...entry,regions:fixture.regions}:entry;
  },[entry,record.demo]);
  const restriction=scope.find(row=>row.materialId===selected);
  const excluded=restriction?.excluded??material?.evidenceScope==='exclude';
  const excludedPages=restriction?.pages||material?.evidenceExcludedPages||[];
  const locked=restriction?.locked===true,lockedPage=locked||restriction?.lockedPages?.includes(page);
  const regions=useMemo(()=>pageRegions(material,page),[material,page]);
  const originalParsed=material?materialText(material,page)||autoText:'';
  const available=useMemo(()=>record.materials.filter(value=>(value.title+value.group+value.name).includes(query.trim())),[record.materials,query]);
  const groups=[['evidence','证据材料'],['law','法条'],['case','案例']];
  const dirty=draft!==saved;
  useEffect(()=>{
    const key=`${material?.id}:${page}`;
    if(formKey.current!==key){formKey.current=key;setDraft(originalParsed);setSaved(originalParsed);setMessage(locatorHint);}
    else if(!dirty&&originalParsed!==saved){setDraft(originalParsed);setSaved(originalParsed);}
  },[material?.id,page,originalParsed,saved,dirty]);
  useEffect(()=>{setAutoText('');setCount(material?.pages?.length||1);},[material?.id]);
  useEffect(()=>{
    if(!selection||selection.origin==='parsed'||tab!=='parsed'||!draft||draft!==originalParsed||located.current===selection)return;
    located.current=selection;locate(selection,selection.origin==='preview');
  },[selection,material?.id,page,draft,originalParsed,tab]);

  function allowLeave(){return !dirty||window.confirm('当前解析文本尚未保存，是否放弃本次修改？');}
  async function updateScope(patch){
    if(!material||!onMaterialScope||busy||scopeBusy||!allowLeave())return;
    setError('');
    try{await onMaterialScope(material.id,patch);}catch(issue){setError(issue.message);}
  }
  function togglePage(){
    const pages=excluded&&material.evidenceScope==='exclude'?[]:excludedPages;
    const next=pages.includes(page)?pages.filter(value=>value!==page):[...pages,page].sort((a,b)=>a-b);
    updateScope({evidenceScope:'include',evidenceExcludedPages:next});
  }
  function choose(id){if(id===selected||!allowLeave())return;setSelected(id);setPage(1);setSelection(null);setTab('parsed');setAutoText('');}
  function goPage(value){if(value<1||value>Math.max(count,material?.pages?.length||1)||!allowLeave())return;setAutoText('');setPage(value);setSelection(null);}
  function locate(target,focus=true){
    const value=tab==='redacted'?(record.demo?redactDemo(draft):material?.redactedByPage?.[page]||''):draft;
    const candidate=tab==='redacted'&&record.demo?{text:redactDemo(target.text)}:target;
    const range=parsedRange(value,candidate,tab==='parsed'?regions:[])||
      (!candidate.regionId&&candidate.text?.includes('：')?parsedRange(value,{text:candidate.text.split('：').at(-1).trim()},[]):null);
    if(!range){setMessage('未能唯一定位对应解析文本，请对照原件核实。');return;}
    const editor=textarea.current;
    if(editor){if(focus)editor.focus({preventScroll:true});editor.setSelectionRange(range.start,range.end);const before=value.slice(0,range.start).split('\n').length;editor.scrollTop=Math.max(0,(before-3)*24);setMessage('已定位对应解析文本。');}
  }
  function pickOriginal(text,sourcePage,anchor){
    if(sourcePage&&sourcePage!==page){
      if(!allowLeave())return;
      setPage(sourcePage);setAutoText('');setTab('parsed');
    }
    const target={text,...anchor,origin:'preview'};
    setSelection(target);
    if((!sourcePage||sourcePage===page)&&draft){located.current=target;locate(target);}
  }
  function pickParsed(event){
    if(tab!=='parsed')return;
    const {value,selectionStart,selectionEnd}=event.currentTarget;
    const target=selectionFromParsed(value,selectionStart,selectionEnd,regions);
    if(target&&!target.regionId&&value===autoText&&['pdf','text'].includes(material?.kind)&&selectionStart===selectionEnd)target.lineIndex=value.slice(0,selectionStart).split('\n').length-1;
    setSelection(target?{...target,origin:'parsed'}:null);
    setMessage(target?'正在定位原件内容…':locatorHint);
  }
  function sourceLocated(found){
    if(tab==='parsed'&&selection?.origin==='parsed')setMessage(found?'已定位原件对应内容。':'未能唯一定位原件内容，请对照原件核实。');
  }
  async function save(){
    if(!material||!draft.trim())return;
    try{await onSave(material.id,page,draft,originalMaterialText(material,page)||autoText);setSaved(draft);setMessage('解析修正已保存，关联核验事项待复核。');}
    catch(issue){setError(issue.message);}
  }
  async function importFiles(files){
    if(!files.length||busy||!allowLeave())return;
    setBusy(true);setError('');
    try{
      const imports=[];
      for(const [index,file] of files.entries()){
        const task={done:index,total:files.length,name:file.name,phase:'store'};
        setTaskProgress(task);
        const item=await registerFile(file,'material',record.demo?'':record.id);item.group='新导入材料';
        imports.push(await parseImportedMaterial(file,item,record.demo?'':record.id,false,page=>setTaskProgress({...task,phase:'parse',page})));
      }
      setTaskProgress({done:files.length,total:files.length,phase:'save'});
      await onImport(imports);setSelected(imports[0].id);setPage(1);setTab('parsed');setSelection(null);
    }catch(issue){setError(issue.message);}finally{setBusy(false);setTaskProgress(null);if(input.current)input.current.value='';}
  }
  async function download(){try{const file=await loadFile(material);downloadFile(file,material.name);}catch(issue){setError(issue.message);}}
  async function reparse(){
    if(!material||busy||!allowLeave())return;
    setBusy(true);setError('');
    const task={done:0,total:1,name:material.name,phase:'parse'};
    setTaskProgress(task);
    try{await onReparse(material.id,page=>setTaskProgress({...task,page}));setSelection(null);setMessage('补充识别已完成，请核对解析内容。');}
    catch(issue){setError(issue.message);}finally{setBusy(false);setTaskProgress(null);}
  }
  return <div className="materials-screen">
    <header className="surface-top"><div className="surface-title"><h1>原材料</h1><span>{record.title}</span></div><div className="top-actions">{onReparse&&material&&<Button disabled={busy} onClick={reparse}>补充识别</Button>}<Button icon="left" onClick={()=>{if(allowLeave()&&!busy)onBack();}}>返回核验</Button></div></header>
    <MaterialTaskProgress task={taskProgress}/>
    {onMaterialScope&&material&&<div className="notice between material-scope-notice" role="status"><span>{excluded?'本材料不参与证据检索':excludedPages.length?`第 ${excludedPages.join('、')} 页不参与证据检索`:'本材料参与证据检索'}{restriction?.reason&&` · ${reviewDisplayMessage(restriction.reason)}`}{restriction?.matchedDocument&&` · ${restriction.matchedDocument}`}</span><span className="top-actions">{!locked&&<Button disabled={busy||scopeBusy} onClick={()=>updateScope({evidenceScope:excluded?'include':'exclude'})}>{excluded?'恢复证据检索':'排除证据检索'}</Button>}{material.kind==='pdf'&&!lockedPage&&<Button disabled={busy||scopeBusy} onClick={togglePage}>{excludedPages.includes(page)?'恢复本页检索':'仅排除本页'}</Button>}{material.evidenceScope&&material.evidenceScope!=='auto'&&!locked&&<button className="link" disabled={busy||scopeBusy} onClick={()=>updateScope({evidenceScope:'auto',evidenceExcludedPages:[]})}>恢复自动识别</button>}</span></div>}
    {(material?.error||material?.requiresManualInput)&&<p className="notice" role="status">{reviewDisplayMessage(material.error)||'部分区域需要人工补录。'} {material.unparsedRegions?.length? `${material.unparsedRegions.length} 个待补录区域`:''}</p>}
    <div className="materials-grid">
      <div className="material-mobile-select"><label className="field">当前材料<select value={selected} onChange={event=>choose(event.target.value)}>{record.materials.map(row=><option key={row.id} value={row.id}>{row.title}</option>)}</select></label><button className="link" onClick={()=>textarea.current?.scrollIntoView({block:'start'})}>查看解析 ↓</button></div>
      <aside className="material-sidebar"><div className="pane-heading"><h2>材料目录</h2><span>{record.materials.length} 份 · {record.materials.reduce((sum,row)=>sum+(row.pages?.length||1),0)} 页</span></div><div className="material-tools"><label className="search-box"><Icon name="search"/><input aria-label="搜索材料" value={query} onChange={event=>setQuery(event.target.value)} onKeyDown={event=>{if(event.key==='Escape')setQuery('');}} placeholder="搜索材料名称或来源"/>{query&&<button className="icon-btn" aria-label="清空搜索" onClick={()=>setQuery('')}><Icon name="close" size={14}/></button>}</label><Button icon="plus" onClick={()=>input.current.click()} disabled={busy}>{busy?'导入中…':'导入材料'}</Button><input ref={input} className="sr-only" type="file" multiple aria-label="导入材料" onChange={event=>importFiles([...event.target.files])}/></div>
        <div className="material-directory">{groups.map(([kind,title])=>{const rows=available.filter(row=>(row.type||'evidence')===kind);return <section key={kind}><button className="material-group" aria-expanded={!folded.includes(kind)} onClick={()=>setFolded(value=>value.includes(kind)?value.filter(v=>v!==kind):[...value,kind])}><b>{title}</b><small>{rows.length}</small><Icon name="down" size={13}/></button>{!folded.includes(kind)&&rows.map(row=>{const restricted=scope.find(value=>value.materialId===row.id);return <button key={row.id} className={'material-row '+(row.id===selected?'active':'')} onClick={()=>choose(row.id)}><Icon name={row.type==='law'?'book':row.type==='case'?'court':'file'}/><span><b>{row.title}</b><small>{row.pages?.length?row.pages.length+' 页':row.bytes?Math.ceil(row.bytes/1024)+' KB':'原文件'}{row.parsedByPage&&' · 已修正'}{(restricted?.excluded??row.evidenceScope==='exclude')?' · 已排除':(restricted?.pages||row.evidenceExcludedPages)?.length?' · 部分页排除':''}</small></span></button>;})}</section>;})}{!available.length&&<p className="empty">暂无符合条件的材料。</p>}</div>
      </aside>
      <section className="material-original"><header className="pane-heading"><div><h2>原件预览</h2><p>{material?.name||'请选择材料'}</p></div>{material&&<Button icon="download" onClick={download}>下载原文件</Button>}</header><div className="original-scroll"><OriginalPreview key={material?.id||''} material={material} page={page} selection={selection} onTextPick={pickOriginal} onLocated={sourceLocated} onParsed={setAutoText} onPageCount={setCount}/></div>
        {material&&<div className="page-controls"><Button icon="left" disabled={page<=1} onClick={()=>goPage(page-1)} aria-label="上一页"/><span>第 {page} / {Math.max(count,material.pages?.length||1)} 页</span><Button icon="right" disabled={page>=Math.max(count,material.pages?.length||1)} onClick={()=>goPage(page+1)} aria-label="下一页"/>{material.kind==='pdf'&&<button className="link" onClick={()=>locate(selection||{text:draft})}>定位本页解析</button>}</div>}
      </section>
      <section className="material-parsed"><Tabs.Root value={tab} onValueChange={value=>{setTab(value);setMessage(value==='redacted'?'已有脱敏结果可对照查看。':locatorHint);}} className="parsed-tabs"><header className="pane-heading"><Tabs.List aria-label="解析内容" className="tab-list"><Tabs.Trigger value="parsed">解析原文</Tabs.Trigger><Tabs.Trigger value="redacted">脱敏原文</Tabs.Trigger></Tabs.List><span className="muted">{tab==='parsed'?'可编辑':'只读预览'}</span></header>
        <div className="parsed-body"><p className="locator-status" role="status">{message}</p><textarea ref={textarea} className="parsed-text" aria-label={tab==='parsed'?'解析原文':'脱敏原文'} value={tab==='parsed'?draft:record.demo?redactDemo(draft):material?.redactedByPage?.[page]||''} readOnly={tab==='redacted'} placeholder={tab==='redacted'?'本材料尚未生成脱敏结果。':'尚无解析文本，可手动补录已核实的原文。'} onClick={pickParsed} onKeyUp={event=>{if(event.key.startsWith('Arrow')||['Home','End','PageUp','PageDown'].includes(event.key))pickParsed(event);}} onChange={event=>{setDraft(event.target.value);setSelection(null);setMessage(locatorHint);}}/>{error&&<p className="error">{error}</p>}</div>
        <footer className="parsed-footer"><span>{tab==='redacted'?(record.demo?'虚构示例脱敏':'脱敏结果只读'):dirty?'有未保存的修改':material?.parsedByPage?.[page]?'已人工修正':'解析文本可单独保存'}</span>{tab==='parsed'&&<><button className="link" onClick={()=>{setDraft(originalMaterialText(material,page)||autoText);setSelection(null);setMessage(locatorHint);}} disabled={!material}>恢复初稿</button><Button primary disabled={!dirty||!draft.trim()} onClick={save}>保存解析修正</Button></>}</footer></Tabs.Root>
      </section>
    </div>
  </div>;
}
