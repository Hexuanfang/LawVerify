import { useEffect, useMemo, useRef, useState } from 'react';
import { Button, FileBadge, Icon } from '../components/ui.jsx';
import { OriginalPreview } from '../components/OriginalPreview.jsx';
import { PreviewControls } from '../components/PreviewControls.jsx';
import { ChatParsedPreview } from '../components/ChatParsedPreview.jsx';
import { loadFile, useLocalFile, downloadFile } from '../lib/files.js';
import { BatchIntakeDialog } from './BatchIntake.jsx';
import { MaterialTaskProgress } from '../components/TaskProgress.jsx';
import { materialText, originalMaterialText } from '../lib/review.js';
import { pageRegions, parsedRange, regionForSelection, selectionFromParsed } from '../lib/material-location.js';
import { chatPreviewRows } from '../lib/chat-preview.js';
import demo from '../data/demo.json';
import {reviewDisplayMessage} from '../lib/harness.js';
import {applyMaterialDraft,materialStatus} from '../lib/material-scope.js';
import './materials-workbench.css';

const locatorHint='点击原件或解析原文，定位对应内容。';
const categories=[['案件证据','evidence'],['合同','evidence'],['付款凭证','evidence'],['交付凭证','evidence'],['金额明细','evidence'],['沟通记录','evidence'],['其他证据','evidence'],['法律依据','law'],['参考案例','case'],['专项对照材料','evidence']];

export function MaterialsPage({record,initial,onBack,backLabel,onSave,onImportBatch,onReparse,scope=[],onApplyScope,onDraftChange,scopeBusy=false}){
  const [selected,setSelected]=useState(initial?.material||record.materials[0]?.id||''),[page,setPage]=useState(Number(initial?.page)||1),[selection,setSelection]=useState(initial?.quote?{text:initial.quote,regionId:initial.regionId,origin:'reference'}:null),[query,setQuery]=useState('');
  const [autoText,setAutoText]=useState(''),[draft,setDraft]=useState(''),[saved,setSaved]=useState(''),[message,setMessage]=useState(locatorHint);
  const [count,setCount]=useState(1),[busy,setBusy]=useState(false),[error,setError]=useState(''),[folded,setFolded]=useState([]);
  const [taskProgress,setTaskProgress]=useState(null);
  const [intake,setIntake]=useState(false);
  const [chatMode,setChatMode]=useState('auto');
  const [changes,setChanges]=useState({}),[checked,setChecked]=useState([]),[category,setCategory]=useState(''),[statusFilter,setStatusFilter]=useState('all'),[zoom,setZoom]=useState(100),[focusOriginal,setFocusOriginal]=useState(false),[mobilePane,setMobilePane]=useState(initial?.material?'original':'directory'),[previewMode,setPreviewMode]=useState('original');
  const textarea=useRef(null),parsedPane=useRef(null),formKey=useRef(''),located=useRef(null);
  const entry=record.materials.find(value=>value.id===selected);
  useEffect(()=>{if(!entry&&record.materials.length)setSelected(record.materials[0].id);},[entry,record.materials]);
  const material=useMemo(()=>{
    // 早期浏览器示例的扫描原件缺少坐标，沿用同一随附文件的新示例出处。
    const fixture=record.demo&&entry?.asset&&!entry.fileId?demo.materials.find(row=>row.id===entry.id&&row.asset===entry.asset):null;
    return fixture?.regions&&!entry.regions?{...entry,regions:fixture.regions}:entry;
  },[entry,record.demo]);
  const draftResult=useMemo(()=>applyMaterialDraft(record,changes,scope),[record,changes,scope]);
  const draftMaterials=draftResult.record.materials;
  const draftEntry=draftMaterials.find(row=>row.id===selected);
  const restriction=scope.find(row=>row.materialId===selected);
  function rangeFor(row){
    const savedRow=record.materials.find(value=>value.id===row.id),rule=scope.find(value=>value.materialId===row.id);
    const mode=row.evidenceScope||'auto';
    const confirmed=mode==='include'&&(!rule?.matchKey||row.evidenceScopeMatch===rule.matchKey);
    const excluded=Boolean(rule?.locked||mode==='exclude'||(!confirmed&&rule?.mode!=='exclude'&&rule?.excluded));
    const automatic=(rule?.pages||[]).filter(value=>!(savedRow?.evidenceExcludedPages||[]).includes(value));
    const pages=[...new Set([...(row.evidenceExcludedPages||[]),...(rule?.lockedPages||[]),...(!confirmed?automatic:[])])].sort((a,b)=>a-b);
    return {excluded,pages};
  }
  const {excluded,pages:excludedPages}=draftEntry?rangeFor(draftEntry):{excluded:false,pages:[]};
  const locked=restriction?.locked===true,lockedPage=locked||restriction?.lockedPages?.includes(page);
  const regions=useMemo(()=>pageRegions(material,page),[material,page]);
  const sourceFileState=useLocalFile(material,false);
  const chatRows=useMemo(()=>['pdf','image'].includes(material?.kind)?chatPreviewRows(regions):null,[material?.kind,regions]);
  const chatSourceText=chatRows?regions.map(region=>region.text).join('\n'):'';
  const showChat=Boolean(chatRows)&&(chatMode==='preview'||(chatMode==='auto'&&draft===chatSourceText));
  const originalParsed=material?materialText(material,page)||autoText:'';
  const numberFor=id=>`E${String(record.materials.findIndex(row=>row.id===id)+1).padStart(2,'0')}`;
  const available=draftMaterials.filter(value=>`${numberFor(value.id)} ${value.title} ${value.group||''} ${value.name}`.toLowerCase().includes(query.trim().toLowerCase())&&(statusFilter==='all'||materialStatus(value).tone===statusFilter));
  const groups=[['evidence','证据材料'],['law','法条'],['case','案例']];
  const dirty=draft!==saved;
  const scopeDirty=draftResult.record!==record;
  const changedCount=draftMaterials.filter((row,index)=>row!==record.materials[index]).length;
  const pageCount=Math.max(1,count,material?.coverage?.pageCount||0,material?.pages?.length||0);
  const selectedIds=checked.filter(id=>record.materials.some(row=>row.id===id));
  const selectedLocked=selectedIds.filter(id=>scope.some(row=>row.materialId===id&&row.locked)).length;
  const counts=draftMaterials.reduce((result,row)=>{const tone=materialStatus(row).tone;result[tone]=(result[tone]||0)+1;return result;},{});
  useEffect(()=>{onDraftChange?.(dirty||scopeDirty);},[dirty,scopeDirty,onDraftChange]);
  useEffect(()=>()=>onDraftChange?.(false),[]);
  useEffect(()=>{
    const key=`${material?.id}:${page}`;
    if(formKey.current!==key){formKey.current=key;setDraft(originalParsed);setSaved(originalParsed);setChatMode('auto');setMessage(locatorHint);}
    else if(!dirty&&originalParsed!==saved){setDraft(originalParsed);setSaved(originalParsed);}
  },[material?.id,page,originalParsed,saved,dirty]);
  useEffect(()=>{setAutoText('');setCount(Math.max(material?.coverage?.pageCount||0,material?.pages?.length||1));setZoom(100);},[material?.id]);
  useEffect(()=>{setSelection(value=>value?{...value}:value);},[zoom,focusOriginal]);
  useEffect(()=>{
    if(!selection||['parsed','unparsed'].includes(selection.origin)||!draft||draft!==originalParsed||located.current===selection)return;
    located.current=selection;locate(selection,selection.origin==='preview');
  },[selection,material?.id,page,draft,originalParsed,showChat]);

  function allowLeave(){return !dirty||window.confirm('当前解析文本尚未保存，是否放弃本次修改？');}
  function updateScope(patch,ids=[selected]){
    if(!onApplyScope||busy||scopeBusy)return;
    setChanges(previous=>{
      const next={...previous};
      for(const id of ids)if(id)next[id]={...next[id],...patch};
      return next;
    });
    setError('');
  }
  function togglePage(){
    const pages=excluded&&draftEntry.evidenceScope==='exclude'?[]:draftEntry.evidenceExcludedPages||[];
    const next=pages.includes(page)?pages.filter(value=>value!==page):[...pages,page].sort((a,b)=>a-b);
    updateScope({evidenceScope:'include',evidenceExcludedPages:next});
  }
  function check(id){setChecked(value=>value.includes(id)?value.filter(row=>row!==id):[...value,id]);}
  function checkVisible(){const ids=available.map(row=>row.id),all=ids.every(id=>checked.includes(id));setChecked(value=>all?value.filter(id=>!ids.includes(id)):[...new Set([...value,...ids])]);}
  function classify(){const row=categories.find(([label])=>label===category);if(!row)return;updateScope({type:row[1],group:row[0],...(row[0]==='专项对照材料'?{evidenceScope:'exclude'}:{})},selectedIds);setCategory('');}
  async function apply(continueToScheme=false){
    if(busy||scopeBusy||dirty&&continueToScheme)return;
    setBusy(true);setError('');
    try{await onApplyScope(changes,{continueToScheme});setChanges({});setChecked([]);setMessage('材料调整已保存。');}
    catch(issue){setError(issue.message||String(issue));}finally{setBusy(false);}
  }
  function pickUnparsed(region){
    const target=region.locator?.page||1;
    if(target!==page&&!allowLeave())return;
    if(target!==page){setPage(target);setAutoText('');}
    setFocusOriginal(false);setMobilePane('original');setPreviewMode('original');setSelection({unparsedRegionId:region.id,origin:'unparsed'});
    setMessage(`待补录区域 · 第 ${target} 页`);
  }
  function choose(id){if(id===selected){setMobilePane('original');return;}if(!allowLeave())return;setSelected(id);setPage(1);setSelection(null);setAutoText('');setMobilePane('original');}
  function goPage(value){if(value<1||value>pageCount||value===page||!allowLeave())return;setAutoText('');setPage(value);setSelection(null);}
  function locate(target,focus=true){
    if(showChat&&regionForSelection(regions,target)){
      setMessage('已定位对应解析内容。');
      return;
    }
    const range=parsedRange(draft,target,regions)||
      (!target.regionId&&target.text?.includes('：')?parsedRange(draft,{text:target.text.split('：').at(-1).trim()},[]):null);
    if(!range){setMessage('未能唯一定位对应解析文本，请对照原件核实。');return;}
    if(showChat){located.current=null;setChatMode('edit');return;}
    const editor=textarea.current;
    if(editor){if(focus)editor.focus({preventScroll:true});editor.setSelectionRange(range.start,range.end);const before=draft.slice(0,range.start).split('\n').length;editor.scrollTop=Math.max(0,(before-3)*24);setMessage('已定位对应解析文本。');}
  }
  function pickOriginal(text,sourcePage,anchor){
    if(sourcePage&&sourcePage!==page){
      if(!allowLeave())return;
      setPage(sourcePage);setAutoText('');
    }
    const target={text,...anchor,origin:'preview'};
    if(!focusOriginal)setPreviewMode('split');
    setSelection(target);
    if((!sourcePage||sourcePage===page)&&draft){located.current=target;locate(target);}
  }
  function pickParsed(event){
    const {value,selectionStart,selectionEnd}=event.currentTarget;
    const target=selectionFromParsed(value,selectionStart,selectionEnd,regions);
    if(target&&!target.regionId&&value===autoText&&['pdf','text'].includes(material?.kind)&&selectionStart===selectionEnd)target.lineIndex=value.slice(0,selectionStart).split('\n').length-1;
    setSelection(target?{...target,origin:'parsed'}:null);
    if(target)setPreviewMode('split');
    setMessage(target?'正在定位原件内容…':locatorHint);
  }
  function pickChatRegion(region){
    setPreviewMode('split');
    setSelection({text:region.text,regionId:region.id,origin:'parsed'});
    setMessage('正在定位原件内容…');
  }
  function toggleChatView(){
    located.current=null;
    setChatMode(showChat?'edit':'preview');
    setMessage(locatorHint);
  }
  function sourceLocated(found){
    if(selection?.origin==='parsed')setMessage(found?'已定位原件对应内容。':'未能唯一定位原件内容，请对照原件核实。');
    if(selection?.origin==='unparsed')setMessage(found?'已定位待补录区域，请根据原件核实。':'已打开待补录页，请人工核对具体位置。');
  }
  async function save(){
    if(!material||!draft.trim()||busy||scopeBusy)return;
    setBusy(true);setError('');
    try{await onSave(material.id,page,draft,originalMaterialText(material,page)||autoText);setSaved(draft);setMessage('解析修正已保存，关联核验事项待复核。');}
    catch(issue){setError(issue.message);}finally{setBusy(false);}
  }
  async function importBatch(_data,batch,progress){const result=await onImportBatch(batch,progress);setMessage(result.message);return result;}
  async function download(){try{const file=await loadFile(material);downloadFile(file,material.name);}catch(issue){setError(issue.message);}}
  async function reparse(){
    if(!material||busy||!allowLeave())return;
    setBusy(true);setError('');
    const task={done:0,total:1,name:material.name,phase:'parse'};
    setTaskProgress(task);
    try{await onReparse(material.id,page=>setTaskProgress({...task,page}));setSelection(null);setMessage('补充识别已完成，请核对解析内容。');}
    catch(issue){setError(issue.message);}finally{setBusy(false);setTaskProgress(null);}
  }
  return <div className="materials-screen materials-workbench">
    <header className="surface-top materials-heading"><div className="surface-title"><h1>材料与案卷</h1><div className="material-overview-metrics"><span><b>{record.documents.length}</b> 份文书</span><span><b>{draftMaterials.length}</b> 份材料</span><span><b>{counts.ok||0}</b> 份完整</span><span><b>{counts.warn||0}</b> 份可用待补录</span><span><b>{(counts.idle||0)+(counts.error||0)}</b> 份待处理</span></div></div><div className="top-actions">{backLabel&&<Button icon="left" disabled={busy||scopeBusy} onClick={onBack}>{backLabel}</Button>}<Button icon="upload" primary disabled={busy||scopeBusy||dirty||scopeDirty} onClick={()=>setIntake(true)}>批量入卷</Button></div></header>
    <MaterialTaskProgress task={taskProgress}/>
    {counts.warn>0&&<div className="material-incomplete-notice"><Icon name="issue" size={15}/><b>{counts.warn} 份材料存在待补录区域</b><span>已识别内容可继续核验，待补录区域保留至后续复核。</span></div>}
    <nav className="materials-narrow-tabs" aria-label="材料查看区域">{[['directory','材料目录'],['original','原件预览'],['parsed','解析原文']].map(([value,label])=><button key={value} aria-pressed={mobilePane===value} onClick={()=>{setMobilePane(value);setFocusOriginal(false);}}>{label}</button>)}</nav>
    <div className={'materials-grid mobile-'+mobilePane+' preview-'+previewMode+(focusOriginal?' focus-original':'')}>
      <aside className="material-sidebar"><div className="pane-heading"><div><h2>证据目录</h2><p>{draftMaterials.filter(row=>!rangeFor(row).excluded).length} 份纳入范围 · {scopeDirty?'范围待保存':'范围已保存'}</p></div><button className="link" disabled={!available.length||busy||scopeBusy} onClick={checkVisible}>{available.length&&available.every(row=>checked.includes(row.id))?'取消本页':'全选本页'}</button></div>
        <div className="material-tools"><label className="search-box"><Icon name="search"/><input aria-label="搜索材料" value={query} onChange={event=>setQuery(event.target.value)} onKeyDown={event=>{if(event.key==='Escape')setQuery('');}} placeholder="搜索文件或编号"/>{query&&<button className="icon-btn" aria-label="清空搜索" onClick={()=>setQuery('')}><Icon name="close" size={14}/></button>}</label><select aria-label="材料状态筛选" value={statusFilter} onChange={event=>setStatusFilter(event.target.value)}><option value="all">全部材料</option><option value="ok">完整</option><option value="warn">可用 · 待补录</option><option value="idle">待解析</option><option value="error">解析失败</option></select>
          {selectedIds.length>0&&<div className="material-batch"><div className="between"><b>已选 {selectedIds.length} 份</b><button className="link" onClick={()=>setChecked([])}>取消选择</button></div>{selectedLocked>0&&<small>{selectedLocked} 份材料的检索范围由系统锁定</small>}<div className="material-batch-buttons"><Button disabled={busy||scopeBusy||selectedLocked===selectedIds.length} onClick={()=>updateScope({evidenceScope:'include',evidenceExcludedPages:[]},selectedIds)}>纳入整份</Button><Button disabled={busy||scopeBusy||selectedLocked===selectedIds.length} onClick={()=>updateScope({evidenceScope:'exclude'},selectedIds)}>排除整份</Button></div><div className="material-batch-buttons"><select aria-label="批量分类" value={category} onChange={event=>setCategory(event.target.value)}><option value="">选择分类</option>{categories.map(([label])=><option key={label}>{label}</option>)}</select><Button disabled={!category||busy||scopeBusy} onClick={classify}>应用</Button></div></div>}
        </div>
        <div className="material-directory">{groups.map(([kind,title])=>{const rows=available.filter(row=>(row.type||'evidence')===kind);if(!rows.length)return null;return <section key={kind}><button className="material-group" aria-expanded={!folded.includes(kind)} onClick={()=>setFolded(value=>value.includes(kind)?value.filter(v=>v!==kind):[...value,kind])}><b>{title}</b><small>{rows.length}</small><Icon name="down" size={13}/></button>{!folded.includes(kind)&&rows.map(row=>{const state=materialStatus(row),range=rangeFor(row);return <div className={'material-list-row '+(row.id===selected?'active':'')} key={row.id}><input type="checkbox" aria-label={`选择 ${numberFor(row.id)} ${row.title}`} checked={checked.includes(row.id)} disabled={busy||scopeBusy} onChange={()=>check(row.id)}/><button className="material-row" onClick={()=>choose(row.id)} aria-current={row.id===selected?'true':undefined}><FileBadge name={row.name} kind={row.kind}/><span><b title={row.name}>{row.title}</b><small className="material-id-line"><span>{numberFor(row.id)}</span><span className={'material-state '+state.tone}>{state.label}</span></small><small>{row.group||title} · {row.coverage?.pageCount||row.pages?.length?`${row.coverage?.pageCount||row.pages.length} 页`:row.bytes?`${Math.ceil(row.bytes/1024)} KB`:'原文件'}{range.excluded?' · 已排除':range.pages.length?' · 部分页排除':''}</small></span></button></div>;})}</section>;})}{!available.length&&<p className="empty">暂无符合条件的材料。</p>}</div>
      </aside>
      <nav className="material-preview-tabs" aria-label="材料预览方式">
        <div className="material-preview-title"><div><strong>{material?.name||'请选择材料'}</strong>{material&&<small>{numberFor(material.id)} · {materialStatus(material).label}</small>}</div>{material&&previewMode==='original'&&<div className="top-actions">{onReparse&&<Button disabled={busy||scopeBusy||scopeDirty} onClick={reparse}>{materialStatus(material).tone==='idle'||materialStatus(material).tone==='error'?'解析材料':'补充识别'}</Button>}<Button onClick={()=>setFocusOriginal(true)}>专注原件</Button><Button icon="download" onClick={download} aria-label="下载原文件" title="下载原文件"/></div>}</div>
        <div className="material-preview-tab-actions">{[['parsed','结构化原文'],['original','原件定位'],['split','并排核对']].map(([mode,label])=><button key={mode} type="button" aria-pressed={previewMode===mode} onClick={()=>{setPreviewMode(mode);setFocusOriginal(false);}}>{label}</button>)}</div>
      </nav>
      <section className="material-original"><header className="pane-heading material-preview-heading"><div><h2>原件预览</h2><p title={material?.name}>{material?.name||'请选择材料'}</p></div>{material&&<div className="top-actions"><Button onClick={()=>setFocusOriginal(value=>!value)}>{focusOriginal?'恢复预览':'专注原件'}</Button><Button icon="download" onClick={download} aria-label="下载原文件" title="下载原文件"/></div>}</header>
        {material&&onApplyScope&&<div className="material-range-bar"><span>{locked?'原件已由系统排除':excluded?'整份排除':excludedPages.length?`排除第 ${excludedPages.join('、')} 页`:'纳入证据范围'}{restriction?.matchedDocument&&` · ${restriction.matchedDocument}`}</span><div className="top-actions">{!locked&&<button className="link" disabled={busy||scopeBusy} onClick={()=>updateScope({evidenceScope:excluded?'include':'exclude'})}>{excluded?'恢复纳入':'排除整份'}</button>}{material.kind==='pdf'&&!lockedPage&&<button className="link" disabled={busy||scopeBusy} onClick={togglePage}>{draftEntry?.evidenceExcludedPages?.includes(page)?'恢复本页':'排除本页'}</button>}{draftEntry?.evidenceScope&&draftEntry.evidenceScope!=='auto'&&!locked&&<button className="link" disabled={busy||scopeBusy} onClick={()=>updateScope({evidenceScope:'auto',evidenceExcludedPages:[]})}>恢复自动识别</button>}</div></div>}
        {material&&<PreviewControls page={page} count={pageCount} onPage={goPage} zoom={zoom} setZoom={setZoom}/>}
        <div className="original-scroll" id="material-original-scroll"><div className="original-zoom-surface" style={{width:`${zoom}%`}}><OriginalPreview key={material?.id||''} material={material} page={page} selection={selection} sourceFileState={sourceFileState} onTextPick={pickOriginal} onLocated={sourceLocated} onParsed={setAutoText} onPageCount={setCount}/></div></div>
      </section>
      <section className={showChat?'material-parsed material-parsed-chat':'material-parsed'}><div className="parsed-tabs"><header className="pane-heading"><div><h2>解析原文</h2><p>{material?materialStatus(material).label:'请选择材料'}</p></div><div className="top-actions">{chatRows&&<button type="button" className="link chat-preview-mode" onClick={toggleChatView}>{showChat?'编辑原文':draft===chatSourceText?'图文预览':'查看原始图文'}</button>}{onReparse&&material&&<Button disabled={busy||scopeBusy||scopeDirty} onClick={reparse}>{materialStatus(material).tone==='idle'||materialStatus(material).tone==='error'?'解析材料':'补充识别'}</Button>}</div></header>
        {(material?.error||material?.requiresManualInput||material?.unparsedRegions?.length>0)&&<div className="material-pending-regions"><p>{reviewDisplayMessage(material.error)||'部分区域需要人工补录。'}</p>{material.unparsedRegions?.length>0&&<details><summary>{material.unparsedRegions.length} 处待补录位置</summary>{material.unparsedRegions.map((region,index)=><button type="button" className="link" key={region.id} onClick={()=>pickUnparsed(region)}>第 {region.locator?.page||1} 页 · 区域 {index+1} <Icon name="right" size={13}/></button>)}</details>}</div>}
        {material&&previewMode==='parsed'&&<PreviewControls page={page} count={pageCount} onPage={goPage} zoom={zoom} setZoom={setZoom}/>}
        <div className="parsed-body" ref={parsedPane}><p className="locator-status" role="status">{showChat&&draft!==chatSourceText?'当前显示原始解析图文。'+message:message}</p>{showChat?<ChatParsedPreview key={`${material.id}:${material.file?.hash||material.fileId||material.asset||''}:${page}`} material={material} page={page} rows={chatRows} regions={regions} selection={selection} fileState={sourceFileState} onPick={pickChatRegion}/>:<textarea ref={textarea} className="parsed-text" aria-label="解析原文" value={draft} disabled={!material} placeholder="尚无解析文本，可手动补录已核实的原文。" onClick={pickParsed} onKeyUp={event=>{if(event.key.startsWith('Arrow')||['Home','End','PageUp','PageDown'].includes(event.key))pickParsed(event);}} onChange={event=>{setDraft(event.target.value);setSelection(null);setMessage(locatorHint);}}/>}</div>
        <footer className="parsed-footer"><span>{dirty?'有未保存的修改':material?.regions?.some(region=>region.id===`manual-${page}`)?'已人工修正':'解析文本可单独保存'}</span><button className="link" onClick={()=>{setDraft(originalMaterialText(material,page)||autoText);setSelection(null);setMessage(locatorHint);}} disabled={!material||busy}>恢复初稿</button><Button primary disabled={!dirty||!draft.trim()||busy||scopeBusy} onClick={save}>保存解析修正</Button></footer>
      </div></section>
    </div>
    {error&&<p className="material-error error" role="alert">{error}</p>}
    <footer className="materials-workbench-footer"><div><b>{scopeDirty?`${changedCount} 份材料有待提交调整`:'材料范围已保存'}</b><small>{dirty?'请先保存或撤销解析修正。':`${draftMaterials.filter(row=>!rangeFor(row).excluded).length} 份纳入范围`}{counts.warn?` · ${counts.warn} 份待补录`:''}</small></div><div className="top-actions">{scopeDirty&&<><Button disabled={busy||scopeBusy} onClick={()=>{setChanges({});setChecked([]);setMessage('已取消本次材料调整。');}}>取消调整</Button><Button disabled={busy||scopeBusy} onClick={()=>apply(false)}>保存调整</Button></>}<Button primary icon="right" disabled={busy||scopeBusy||dirty} onClick={()=>apply(true)}>{record.documents.length?'确认材料，进入方案':'确认材料，返回工作台'}</Button></div></footer>
    <BatchIntakeDialog open={intake} record={record} onSubmit={importBatch} onClose={()=>setIntake(false)}/>
  </div>;
}
