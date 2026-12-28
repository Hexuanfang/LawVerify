import { useEffect, useMemo, useRef, useState } from 'react';
import { Button, FileBadge, Icon, Modal } from '../components/ui.jsx';
import { OriginalPreview } from '../components/OriginalPreview.jsx';
import { PreviewControls } from '../components/PreviewControls.jsx';
import { ChatParsedPreview } from '../components/ChatParsedPreview.jsx';
import { ParsedBlocks } from '../components/ParsedBlocks.jsx';
import { useLocalFile } from '../lib/files.js';
import { BatchIntakeDialog } from './BatchIntake.jsx';
import { MaterialTaskProgress } from '../components/TaskProgress.jsx';
import { materialText, originalMaterialText } from '../lib/review.js';
import { pageRegions, parsedRange, selectedRegions, selectionFromParsed } from '../lib/material-location.js';
import { chatPreviewRows } from '../lib/chat-preview.js';
import demo from '../data/demo.json';
import {materialIssues} from '../lib/material-issues.js';
import {applyMaterialDraft,materialStatus} from '../lib/material-scope.js';
import './materials-workbench.css';

const locatorHint='点击或拖动框选任一侧，定位对应内容。';
const categories=['合同','付款凭证','交付凭证','金额明细','沟通记录','催款记录','交易记录','对照文书','其他证据'];

export function MaterialsPage({record,initial,onBack,backLabel,onSave,onImportBatch,onReparse,scope=[],onApplyScope,onDraftChange,scopeBusy=false,autoParse=false,onAutoParseConsumed}){
  const [selected,setSelected]=useState(initial?.material||record.materials[0]?.id||''),[page,setPage]=useState(Number(initial?.page)||1),[selection,setSelection]=useState(initial?.quote?{text:initial.quote,regionId:initial.regionId,origin:'reference'}:null),[query,setQuery]=useState('');
  const [autoText,setAutoText]=useState(''),[draft,setDraft]=useState(''),[saved,setSaved]=useState(''),[message,setMessage]=useState(locatorHint);
  const [count,setCount]=useState(1),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [taskProgress,setTaskProgress]=useState(null);
  const [attemptErrors,setAttemptErrors]=useState({});
  const issues=useMemo(()=>new Map(record.materials.map(row=>[row.id,materialIssues(row,attemptErrors[row.id])])),[record.materials,attemptErrors]);
  const currentIssue=issues.get(selected);
  const [intake,setIntake]=useState(false);
  const [editing,setEditing]=useState(false);
  const [changes,setChanges]=useState({}),[bulkOpen,setBulkOpen]=useState(false),[category,setCategory]=useState('其他证据'),[statusFilter,setStatusFilter]=useState('all'),[zoom,setZoom]=useState(100),[focusOriginal,setFocusOriginal]=useState(false),[mobilePane,setMobilePane]=useState(initial?.material?'original':'directory');
  const textarea=useRef(null),formKey=useRef('');
  useEffect(()=>{if(editing)textarea.current?.focus({preventScroll:true});},[editing]);
  const entry=record.materials.find(value=>value.id===selected);
  useEffect(()=>{if(!entry&&record.materials.length)setSelected(record.materials[0].id);},[entry,record.materials]);
  const material=useMemo(()=>{
    // 早期浏览器示例的扫描原件缺少坐标，沿用同一随附文件的新示例出处。
    const fixture=import.meta.env.DEV&&record.demo&&entry?.asset&&!entry.fileId?demo.materials.find(row=>row.id===entry.id&&row.asset===entry.asset):null;
    return fixture?.regions&&!entry.regions?{...entry,regions:fixture.regions}:entry;
  },[entry,record.demo]);
  const draftResult=useMemo(()=>applyMaterialDraft(record,changes,scope),[record,changes,scope]);
  const draftMaterials=draftResult.record.materials;
  function rangeFor(row){
    const savedRow=record.materials.find(value=>value.id===row.id),rule=scope.find(value=>value.materialId===row.id);
    const mode=row.evidenceScope||'auto';
    const confirmed=mode==='include'&&(!rule?.matchKey||row.evidenceScopeMatch===rule.matchKey);
    const excluded=Boolean(rule?.locked||mode==='exclude'||(!confirmed&&rule?.mode!=='exclude'&&rule?.excluded));
    const automatic=(rule?.pages||[]).filter(value=>!(savedRow?.evidenceExcludedPages||[]).includes(value));
    const pages=[...new Set([...(row.evidenceExcludedPages||[]),...(rule?.lockedPages||[]),...(!confirmed?automatic:[])])].sort((a,b)=>a-b);
    return {excluded,pages};
  }
  const regions=useMemo(()=>pageRegions(material,page),[material,page]);
  const sourceFileState=useLocalFile(material,false);
  const chatRows=useMemo(()=>['pdf','image'].includes(material?.kind)?chatPreviewRows(regions):null,[material?.kind,regions]);
  const chatSourceText=chatRows?regions.map(region=>region.text).join('\n'):'';
  const showChat=Boolean(chatRows)&&!editing&&draft===chatSourceText;
  const originalParsed=material?materialText(material,page)||autoText:'';
  const numberFor=id=>`E${String(record.materials.findIndex(row=>row.id===id)+1).padStart(2,'0')}`;
  const available=draftMaterials.filter(value=>`${numberFor(value.id)} ${value.title} ${value.group||''} ${value.name}`.toLowerCase().includes(query.trim().toLowerCase())&&(statusFilter==='all'||statusFilter==='excluded'&&rangeFor(value).excluded||statusFilter==='idle'&&materialStatus(value).tone==='error'||materialStatus(value).tone===statusFilter));
  const dirty=draft!==saved;
  const scopeDirty=draftResult.record!==record;
  const classificationOnly=scopeDirty&&!draftResult.invalidates&&Object.values(changes).every(change=>
    change.evidenceScope===undefined&&change.evidenceExcludedPages===undefined);
  const needsParsing=draftMaterials.some(row=>!rangeFor(row).excluded&&['idle','error'].includes(materialStatus(row).tone));
  const changedCount=draftMaterials.filter((row,index)=>row!==record.materials[index]).length;
  const pageCount=Math.max(1,count,material?.coverage?.pageCount||0,material?.pages?.length||0);
  const counts=draftMaterials.reduce((result,row)=>{const tone=materialStatus(row).tone;result[tone]=(result[tone]||0)+1;return result;},{});
  useEffect(()=>{onDraftChange?.(dirty||scopeDirty);},[dirty,scopeDirty,onDraftChange]);
  useEffect(()=>()=>onDraftChange?.(false),[]);
  useEffect(()=>{
    const key=`${material?.id}:${page}`;
    if(formKey.current!==key){formKey.current=key;setDraft(originalParsed);setSaved(originalParsed);setEditing(false);setMessage(locatorHint);}
    else if(!dirty&&originalParsed!==saved){setDraft(originalParsed);setSaved(originalParsed);}
  },[material?.id,page,originalParsed,saved,dirty]);
  useEffect(()=>{setAutoText('');setCount(Math.max(material?.coverage?.pageCount||0,material?.pages?.length||1));setZoom(100);},[material?.id]);
  useEffect(()=>{setSelection(value=>value?{...value}:value);},[zoom,focusOriginal]);
  useEffect(()=>{
    if(!selection||['parsed','unparsed'].includes(selection.origin)||!draft)return;
    locate(selection,selection.origin==='preview');
  },[selection,material?.id,page,draft,editing]);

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
  function setClassification(label,ids){
    if(!categories.includes(label))return;
    updateScope({type:'evidence',group:label,...(label==='对照文书'?{evidenceScope:'exclude'}:{})},ids);
  }
  function classify(){setClassification(category,available.map(row=>row.id));setBulkOpen(false);}
  const unlockedVisible=available.filter(row=>!scope.some(rule=>rule.materialId===row.id&&rule.locked)).map(row=>row.id);
  async function apply(continueToScheme=false){
    if(busy||scopeBusy||dirty&&continueToScheme)return;
    setBusy(true);setError('');
    try{await onApplyScope(changes,{continueToScheme});setChanges({});setMessage('材料调整已保存。');}
    catch(issue){setError(issue.message||String(issue));}finally{setBusy(false);}
  }
  function pickUnparsed({page:target,regionId}){
    if(target!==page&&!allowLeave())return;
    if(target!==page){setPage(target);setAutoText('');}
    setFocusOriginal(false);setMobilePane('original');setSelection(regionId?{unparsedRegionId:regionId,origin:'unparsed'}:null);
    setMessage(`待补录 · 第 ${target} 页`);
  }
  function choose(id){
    if(id!==selected){
      if(!allowLeave())return false;
      setSelected(id);setPage(1);setSelection(null);setAutoText('');
    }
    setMobilePane('original');
    return true;
  }
  function moveFile(event,index){
    if(event.altKey||event.ctrlKey||event.metaKey||event.shiftKey||busy||scopeBusy)return;
    if(!['ArrowDown','ArrowUp'].includes(event.key))return;
    event.preventDefault();
    const next=index+(event.key==='ArrowDown'?1:-1);
    if(!available[next]||!choose(available[next].id))return;
    const file=event.currentTarget.closest('tbody').querySelectorAll('.material-file')[next];
    file?.focus({preventScroll:true});file?.scrollIntoView({block:'nearest'});
  }
  function goPage(value){if(value<1||value>pageCount||value===page||!allowLeave())return;setAutoText('');setPage(value);setSelection(null);}
  function locate(target,focus=true){
    if(showChat&&selectedRegions(regions,target).length){
      setMessage('已定位对应解析内容。');
      return;
    }
    const range=parsedRange(draft,target,regions)||
      (!target.regionId&&target.text?.includes('：')?parsedRange(draft,{text:target.text.split('：').at(-1).trim()},[]):null);
    if(!range){setMessage('未能唯一定位对应解析文本，请对照原件核实。');return;}
    if(!editing){setMessage('已定位对应解析文本。');return;}
    const editor=textarea.current;
    if(editor){if(focus)editor.focus({preventScroll:true});editor.setSelectionRange(range.start,range.end);const before=draft.slice(0,range.start).split('\n').length;editor.scrollTop=Math.max(0,(before-3)*24);setMessage('已定位对应解析文本。');}
  }
  function pickOriginal(text,sourcePage,anchor){
    if(!text?.trim()){setSelection(null);setMessage('框选范围内没有可定位的内容。');return;}
    if(sourcePage&&sourcePage!==page){
      if(!allowLeave())return;
      setPage(sourcePage);setAutoText('');
    }
    const target={text,...anchor,origin:'preview'};
    setFocusOriginal(false);
    if(window.matchMedia('(max-width:720px)').matches)setMobilePane('parsed');
    setSelection(target);
    if(!draft)setMessage('本页暂无解析文本。');
  }
  function pickParsed(event){
    const {value,selectionStart,selectionEnd}=event.currentTarget;
    const target=selectionFromParsed(value,selectionStart,selectionEnd,regions);
    if(target&&!target.regionId&&value===autoText&&['pdf','text'].includes(material?.kind)&&selectionStart===selectionEnd)target.lineIndex=value.slice(0,selectionStart).split('\n').length-1;
    pickParsedTarget(target);
  }
  function pickParsedTarget(target){
    if(!target){setSelection(null);setMessage(locatorHint);return;}
    if(target.lineIndices&&draft!==autoText){
      const parsedLines=target.lineIndices;
      target={text:target.text,parsedLines};
    }
    setSelection({...target,origin:'parsed'});
    if(window.matchMedia('(max-width:720px)').matches)setMobilePane('original');
    setMessage('正在定位原件内容…');
  }
  function sourceLocated(found){
    if(selection?.origin==='parsed')setMessage(found?'已定位原件对应内容。':'未能唯一定位原件内容，请对照原件核实。');
    if(selection?.origin==='unparsed')setMessage(found?'已定位待补录区域，请根据原件核实。':'已打开待补录页，请人工核对具体位置。');
  }
  async function save(){
    if(!material||!draft.trim()||busy||scopeBusy)return;
    setBusy(true);setError('');
    try{await onSave(material.id,page,draft,originalMaterialText(material,page)||autoText);setSaved(draft);setEditing(false);setSelection(null);setMessage('解析修正已保存，关联核验事项待复核。');}
    catch(issue){setError(issue.message);}finally{setBusy(false);}
  }
  async function importBatch(_data,batch,progress){const result=await onImportBatch(batch,progress);setMessage(result.message);return result;}
  function onUnavailable(id,reason){setAttemptErrors(previous=>({...previous,[id]:reason}));}
  async function reparse(){
    if(!material||busy||!allowLeave())return;
    setBusy(true);setError('');
    const task={done:0,total:1,name:material.name,phase:'parse'};
    setTaskProgress(task);
    onUnavailable(material.id,'');
    try{
      const next=await onReparse(material.id,page=>setTaskProgress({...task,page}),{onUnavailable});
      const parsed=next.materials.find(row=>row.id===material.id);
      setSelection(null);setMessage(materialStatus(parsed).tone==='warn'?'部分内容仍需补录，请核对上方原因。':'补充识别已完成，请核对解析内容。');
    }
    catch(issue){setError(issue.message);}finally{setBusy(false);setTaskProgress(null);}
  }
  async function parsePending(){
    if(busy||scopeBusy||scopeDirty||!allowLeave())return;
    const pending=draftMaterials.filter(row=>['idle','error'].includes(materialStatus(row).tone)&&!rangeFor(row).excluded);
    setBusy(true);setError('');
    setAttemptErrors(previous=>({...previous,...Object.fromEntries(pending.map(row=>[row.id,'']))}));
    try{
      await onReparse(pending.map(row=>row.id),(page,entry,done,total)=>setTaskProgress({done,total,name:entry.name,phase:'parse',page}),{advance:true,onUnavailable});
      setMessage(`已处理 ${pending.length} 份材料。`);
    }catch(issue){setError(issue.message||String(issue));}
    finally{setBusy(false);setTaskProgress(null);}
  }
  useEffect(()=>{
    if(!autoParse||!onReparse||busy||scopeBusy||scopeDirty||dirty)return;
    onAutoParseConsumed?.();
    void parsePending();
  },[autoParse,busy,scopeBusy,scopeDirty,dirty]);
  return <div className="materials-screen materials-workbench page material-page">
    <header className="surface-top materials-heading material-page-top">
      <div className="surface-title"><h1>材料与案卷</h1>
        <div className="material-totals">
          <span>{record.documents.length} 份文书</span><span>{draftMaterials.length} 份材料</span>
          {counts.ok>0&&<span>{counts.ok} 份完整</span>}
          {(counts.idle||counts.error)>0&&<span className="warn">{(counts.idle||0)+(counts.error||0)} 份待解析</span>}
        </div>
        <div className="material-scope-status" role="status">
          <b>{scopeDirty?`${changedCount} 份材料有待提交调整`:'材料范围已保存'}</b>
          <small>{dirty?'请先保存或撤销解析修正。':`${draftMaterials.filter(row=>!rangeFor(row).excluded).length} 份纳入范围`}{counts.warn?` · ${counts.warn} 份待补录`:''}</small>
        </div>
      </div>
      <div className="top-actions">
        <Button className={draftMaterials.length?'light':''} icon="upload" primary={!draftMaterials.length} disabled={busy||scopeBusy||dirty||scopeDirty} onClick={()=>setIntake(true)}>批量入卷</Button>
        {backLabel&&<Button icon="back" disabled={busy||scopeBusy||scopeDirty||dirty} onClick={onBack}>{backLabel}</Button>}
        <Button primary disabled={busy||scopeBusy||dirty||needsParsing} onClick={()=>apply(true)}>
          {scopeDirty&&!classificationOnly?(record.documents.length?'应用材料范围并继续':'应用材料范围并返回'):
            (classificationOnly?'保存分类并':'')+(record.documents.length?'确认核验方案':'返回案件工作台')}<Icon name="arrow" size={16}/>
        </Button>
      </div>
    </header>
    <MaterialTaskProgress task={taskProgress}/>
    {counts.warn>0&&<div className="material-incomplete-notice notice amber"><Icon name="issue" size={15}/><b>{counts.warn} 份材料存在待补录区域</b><span>已识别内容可继续核验，待补录区域保留至后续复核。</span></div>}
    <nav className="materials-narrow-tabs" aria-label="材料查看区域">{[['directory','材料目录'],['original','原件'],['parsed','解析文本']].map(([value,label])=><button key={value} aria-pressed={mobilePane===value} onClick={()=>{setMobilePane(value);setFocusOriginal(false);}}>{label}</button>)}</nav>
    <div className={'materials-grid material-workspace mobile-'+mobilePane+(focusOriginal?' focus-original':'')}>
      <aside className="material-sidebar panel material-directory prototype-material-directory"><div className="pane-heading panel-head between"><div><h2>证据目录</h2><p>{draftMaterials.filter(row=>!rangeFor(row).excluded).length} 份纳入范围 · {scopeDirty?'范围待保存':'范围已保存'}</p></div><Button className="light" disabled={!available.length||busy||scopeBusy} icon="clipboard" onClick={()=>{setCategory('其他证据');setBulkOpen(true);}}>批量分类</Button>{onReparse&&<Button className="light" disabled={busy||scopeBusy||scopeDirty||!available.some(row=>['idle','error'].includes(materialStatus(row).tone)&&!rangeFor(row).excluded)} onClick={parsePending}>解析待处理</Button>}</div>
        <div className="material-tools directory-controls"><label className="search-box"><Icon name="search"/><input aria-label="搜索材料" value={query} onChange={event=>setQuery(event.target.value)} onKeyDown={event=>{if(event.key==='Escape')setQuery('');}} placeholder="搜索文件或编号"/>{query&&<button className="icon-btn" aria-label="清空搜索" onClick={()=>setQuery('')}><Icon name="close" size={14}/></button>}</label><select aria-label="材料状态筛选" value={statusFilter} onChange={event=>setStatusFilter(event.target.value)}><option value="all">全部材料</option><option value="idle">待解析</option><option value="warn">待补录</option><option value="ok">完整</option><option value="excluded">未纳入</option></select>
          <div className="actions"><Button disabled={busy||scopeBusy||!unlockedVisible.length} onClick={()=>updateScope({evidenceScope:'include',evidenceExcludedPages:[]},unlockedVisible)}>全选本页</Button><Button disabled={busy||scopeBusy||!unlockedVisible.length} onClick={()=>updateScope({evidenceScope:'exclude'},unlockedVisible)}>取消本页</Button></div>

        </div>
        <div className="table-wrap" id="material-directory-scroll"><table><thead><tr><th>纳入</th><th>材料 / 状态</th><th>分类</th></tr></thead><tbody>
          {available.map((row,index)=>{
            const state=materialStatus(row),range=rangeFor(row),rowLocked=scope.some(rule=>rule.materialId===row.id&&rule.locked);
            const group=row.group||'其他证据',reason=issues.get(row.id)?.summary;
            return <tr className={'prototype-material-row '+(row.id===selected?'selected':'')} key={row.id}>
              <td><input type="checkbox" aria-label={'纳入 '+row.name} checked={!range.excluded} disabled={busy||scopeBusy||rowLocked||!onApplyScope} onChange={event=>updateScope(event.target.checked?{evidenceScope:'include',evidenceExcludedPages:[]}:{evidenceScope:'exclude'},[row.id])}/></td>
              <td><button type="button" className="link material-file" onKeyDown={event=>moveFile(event,index)} onClick={()=>choose(row.id)} aria-current={row.id===selected?'true':undefined}><span className="file"><FileBadge name={row.name} kind={row.kind}/><span>
                <b className="file-name" title={row.name}>{row.name||row.title}</b>
                <small className="file-meta">{numberFor(row.id)} <span className="material-state" data-tone={state.tone}>{state.label}</span></small>
                {reason&&<small className="material-reason" data-tone={state.tone} title={reason}>{reason}</small>}
                {range.pages.length>0&&<small>部分页排除</small>}
              </span></span></button></td>
              <td><select className="compact-select" aria-label={'分类 '+row.name} value={group} disabled={busy||scopeBusy||!onApplyScope} onChange={event=>setClassification(event.target.value,[row.id])}>{[...new Set([group,...categories])].map(label=><option key={label}>{label}</option>)}</select></td>
            </tr>;
          })}
          {!available.length&&<tr><td colSpan={3} className="empty">暂无符合条件的材料。</td></tr>}
        </tbody></table></div>
        {scopeDirty&&<div className="panel-foot">
          {!classificationOnly&&<small className="muted">范围变更将使受影响文书的核验绑定待更新。</small>}
          <div className="actions">
            <Button disabled={busy||scopeBusy} onClick={()=>{setChanges({});setMessage('已取消本次材料修改。');}}>取消修改</Button>
            <Button primary={needsParsing||dirty} icon="check" disabled={busy||scopeBusy} onClick={()=>apply(false)}>{classificationOnly?'保存分类':'应用材料范围'}</Button>
          </div>
        </div>}
      </aside>
      <nav className="material-preview-tabs material-detail panel" aria-label="材料预览方式">
        <div className="material-preview-title panel-head"><div><strong>{material?.name||'请选择材料'}</strong>{material&&<small>{numberFor(material.id)} · {materialStatus(material).label}</small>}</div>{material&&<div className="top-actions"><Button onClick={()=>{setFocusOriginal(value=>!value);}}>{focusOriginal?'显示目录':'专注预览'}</Button></div>}</div>
        <div className="material-preview-toolbar">{material&&<div className="material-toolbar-controls"><PreviewControls compact page={page} count={pageCount} onPage={goPage} zoom={zoom} setZoom={setZoom}/></div>}</div>
      </nav>
      <section className="material-original"><header className="pane-heading material-preview-heading"><div><h2>原件</h2><p title={material?.name}>{material?.name||'请选择材料'}</p></div>{material&&<div className="top-actions"><Button onClick={()=>setFocusOriginal(value=>!value)}>{focusOriginal?'显示目录':'专注预览'}</Button></div>}</header>
        {material&&<PreviewControls page={page} count={pageCount} onPage={goPage} zoom={zoom} setZoom={setZoom}/>}
        <div className="original-scroll" id="material-original-scroll"><div className="original-zoom-surface" style={{width:`${zoom}%`}}><OriginalPreview key={material?.id||''} material={material} page={page} selection={selection} sourceFileState={sourceFileState} onTextPick={pickOriginal} onLocated={sourceLocated} onParsed={setAutoText} onPageCount={setCount}/></div></div>
        {material&&<div className="material-detail-foot"><div className="actions"><Button icon="edit" onClick={()=>{setFocusOriginal(false);setMobilePane('parsed');setEditing(true);}}>人工修正</Button>{onReparse&&<Button icon="refresh" disabled={busy||scopeBusy||scopeDirty} onClick={reparse}>重新解析</Button>}</div></div>}
      </section>
      <section className={showChat?'material-parsed material-parsed-chat':'material-parsed'}><div className="parsed-tabs"><header className="pane-heading"><div><h2>解析文本</h2><p>{material?materialStatus(material).label:'请选择材料'}</p></div></header>
        {currentIssue?.summary&&<div key={selected} className="material-pending-regions">
          <b>{attemptErrors[selected]?'本次未能解析':materialStatus(material).tone==='warn'?'待补录原因':'解析说明'}</b>
          {currentIssue.notes.map(note=><p key={note}>{note}</p>)}
          {currentIssue.locations.map(location=><div className="material-gap" key={location.regionId||location.label}>
            {location.page?<button type="button" className="link" onClick={()=>pickUnparsed(location)}>{location.label}<Icon name="right" size={13}/></button>:location.label}
            <span>{location.reason}</span>
          </div>)}
        </div>}
        {material&&<PreviewControls page={page} count={pageCount} onPage={goPage} zoom={zoom} setZoom={setZoom}/>}
        <div className="parsed-body"><p className="locator-status" role="status">{message}</p>{showChat?<ChatParsedPreview key={`${material.id}:${material.file?.hash||material.fileId||material.asset||''}:${page}`} material={material} page={page} rows={chatRows} regions={regions} selection={selection} fileState={sourceFileState} onPick={pickParsedTarget}/>:!editing&&draft?<ParsedBlocks value={draft} regions={regions} selection={selection} onPick={pickParsedTarget}/>:<textarea ref={textarea} className="parsed-text" aria-label="解析文本" value={draft} disabled={!material} placeholder="尚无解析文本，可手动补录已核实的原文。" onClick={pickParsed} onMouseUp={event=>{if(event.currentTarget.selectionStart!==event.currentTarget.selectionEnd)pickParsed(event);}} onKeyUp={event=>{if(event.key.startsWith('Arrow')||['Home','End','PageUp','PageDown'].includes(event.key))pickParsed(event);}} onChange={event=>{setDraft(event.target.value);setSelection(null);setMessage(locatorHint);}}/>}</div>
        <footer className="parsed-footer">{material&&draft&&<Button icon="edit" onClick={()=>setEditing(value=>!value)}>{editing?'返回对照':'人工修正'}</Button>}{onReparse&&material&&<Button icon="refresh" disabled={busy||scopeBusy||scopeDirty} onClick={reparse}>重新解析</Button>}<span>{dirty?'有未保存的修改':material?.regions?.some(region=>region.id===`manual-${page}`)?'已人工修正':'解析文本可单独保存'}</span>{(editing||dirty)&&<Button primary disabled={!dirty||!draft.trim()||busy||scopeBusy} onClick={save}>保存解析修正</Button>}</footer>
      </div></section>
    </div>
    {error&&<p className="material-error error" role="alert">{error}</p>}
    {bulkOpen&&<Modal open title="批量分类当前材料" onClose={()=>setBulkOpen(false)}><div className="body"><p>当前筛选 {available.length} 份材料</p><label className="field">修改为<select value={category} onChange={event=>setCategory(event.target.value)}>{categories.filter(label=>!['催款记录','交易记录'].includes(label)).map(label=><option key={label}>{label}</option>)}</select></label></div><footer><Button onClick={()=>setBulkOpen(false)}>取消</Button><Button primary onClick={classify}>应用分类</Button></footer></Modal>}
    <BatchIntakeDialog open={intake} record={record} onSubmit={importBatch} onClose={()=>setIntake(false)}/>
  </div>;
}
