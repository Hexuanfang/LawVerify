import { useEffect, useMemo, useRef, useState } from 'react';
import { HoverCard } from 'radix-ui';
import { SuperDoc } from 'superdoc';
import 'superdoc/style.css';
import { anchorBlockId, locateAnchors, tableRowFor, editorOptions } from '../lib/word.js';
import { documentTaskLabel, referenceGroups } from '../lib/review.js';
import { Icon } from './ui.jsx';
import { matchingItems } from '../lib/material-location.js';
import { intersects, useBoxSelection } from './useBoxSelection.jsx';

const CITATION_HEIGHT=28;
const EMPTY_ITEMS=[];
const citationIcons={evidence:'file',law:'book',case:'court',note:'edit'};

function revealInPane(pane,origin,rect){
  const view=pane.getBoundingClientRect();
  const top=origin.top+rect.top;
  const left=origin.left+rect.left;
  pane.scrollTop+=top-view.top-(pane.clientHeight-Math.min(rect.height,pane.clientHeight))/2;
  if(left<view.left||left+rect.width>view.right)pane.scrollLeft+=left-view.left-(pane.clientWidth-Math.min(rect.width,pane.clientWidth))/2;
}

async function locateClaimText(api,quote,context){
  const direct=await locateAnchors(api,quote);
  if(direct.length||!context)return direct;
  const start=context.indexOf(quote);
  if(start<0||context.indexOf(quote,start+1)>=0)return [];
  const enclosing=await locateAnchors(api,context);
  if(enclosing.length!==1)return [];
  const target=enclosing[0];
  if(target.kind==='selection'&&target.start?.kind==='text'&&target.end?.kind==='text'&&target.start.blockId===target.end.blockId&&target.end.offset-target.start.offset===context.length){
    const offset=target.start.offset+start;
    return [{...target,start:{...target.start,offset},end:{...target.end,offset:offset+quote.length}}];
  }
  const segment=target.blockId?target:target.segments?.length===1?target.segments[0]:null;
  if(!segment?.range||segment.range.end-segment.range.start!==context.length)return [];
  const range={start:segment.range.start+start,end:segment.range.start+start+quote.length};
  return [target.blockId?{...target,range}:{...target,segments:[{...segment,range}]}];
}

function viewportTarget(target){
  if(target.kind!=='selection'||target.start?.kind!=='text')return target;
  const start=target.start,end=target.end;
  return {kind:'text',blockId:start.blockId,range:{start:start.offset,end:end?.kind==='text'&&end.blockId===start.blockId?end.offset:start.offset+1},story:target.story||start.story};
}

// 引用和疑点入口仅在视图层显示，预留对应段落的显示空间。
function reserveRows(host,pages,rows,showReferences) {
  const placed=new Map(), changed=[];
  let pageOffset=0;
  for(const [index,page] of pages.entries()){
    const pageIndex=Number(page.dataset.pageIndex??index), box=page.getBoundingClientRect();
    const height=page.offsetHeight, scale=box.width/page.offsetWidth;
    if(!Number.isFinite(scale)||scale<=0||!height) continue;
    const children=[...page.children], bands=new Map(),tableBands=new Map();
    for(const row of rows){
      const last=row.rects.at(-1);
      const referenceCount=showReferences?row.groups.length:0;
      const count=referenceCount+Number(Boolean(row.note));
      if(!last||last.pageIndex!==pageIndex||(!count&&!row.issue))continue;
      const width=count?count*84+(count-1)*4:0;
      if(!row.issue&&last.right+width+8<box.right-12)continue;
      let anchor=page.querySelector(`[data-block-id="${CSS.escape(anchorBlockId(row.target))}"]`);
      const cell=anchor?.closest('[data-row-index]'),table=cell?.closest('[data-table-id]');
      const lineStart=Math.min(...row.rects.filter(rect=>rect.pageIndex===pageIndex).map(rect=>rect.left));
      const left=Math.max(box.left+10,Math.min(lineStart,box.right-Math.max(width,80)-12));
      const position={id:row.id,left,maxWidth:box.right-left-12,height:(Number(Boolean(count))+Number(Boolean(row.issue)))*CITATION_HEIGHT};
      if(table&&cell&&children.includes(table)){
        const index=Number(cell.dataset.rowIndex);
        if(!tableBands.has(table))tableBands.set(table,new Map());
        const byRow=tableBands.get(table);
        if(!byRow.has(index))byRow.set(index,[]);
        byRow.get(index).push(position);
        continue;
      }
      while(anchor?.parentElement!==page&&anchor?.parentElement)anchor=anchor.parentElement;
      const childIndex=children.indexOf(anchor);
      if(childIndex<0)continue;
      if(!bands.has(childIndex))bands.set(childIndex,[]);
      bands.get(childIndex).push(position);
    }
    if(!pageOffset&&!bands.size&&!tableBands.size)continue;
    let offset=0;
    const pending=[];
    children.forEach((child,i)=>{
      if(offset){child.dataset.reviewCitationShift='';child.style.setProperty('--citation-offset',`${offset/scale}px`);changed.push(child);}
      if(tableBands.has(child)){
        const byRow=tableBands.get(child),cells=[...child.querySelectorAll('[data-row-index]')].filter(cell=>cell.closest('[data-table-id]')===child);
        const indices=[...new Set(cells.map(cell=>Number(cell.dataset.rowIndex)))].sort((a,b)=>a-b);
        let rowOffset=0;
        for(const rowIndex of indices){
          const rowCells=cells.filter(cell=>Number(cell.dataset.rowIndex)===rowIndex);
          if(rowOffset)for(const cell of rowCells){cell.dataset.reviewCitationShift='';cell.style.setProperty('--citation-offset',`${rowOffset/scale}px`);changed.push(cell);}
          if(byRow.has(rowIndex)){
            const group=byRow.get(rowIndex),lastCell=rowCells.reduce((a,b)=>a.getBoundingClientRect().bottom>=b.getBoundingClientRect().bottom?a:b);
            pending.push([lastCell,group]);rowOffset+=group.reduce((total,row)=>total+row.height,0);
          }
        }
        if(rowOffset){child.dataset.reviewCitationTable='';child.style.setProperty('--citation-table-height',`${child.offsetHeight+rowOffset/scale}px`);changed.push(child);offset+=rowOffset;}
      }
      if(bands.has(i)){const group=bands.get(i);pending.push([child,group]);offset+=group.reduce((total,row)=>total+row.height,0);}
    });
    page.dataset.reviewCitationPage='';page.style.setProperty('--citation-offset',`${pageOffset/scale}px`);page.style.setProperty('--citation-height',`${height+offset/scale}px`);changed.push(page);
    pageOffset+=offset;
    for(const [child,band] of pending){
      let top=child.getBoundingClientRect().bottom+2;
      for(const row of band){placed.set(row.id,{left:row.left,top,maxWidth:row.maxWidth});top+=row.height;}
    }
  }
  if(pageOffset)host.style.setProperty('--citation-extra',`${pageOffset}px`);
  return {placed,clear(){for(const node of changed){delete node.dataset.reviewCitationShift;delete node.dataset.reviewCitationPage;delete node.dataset.reviewCitationTable;node.style.removeProperty('--citation-offset');node.style.removeProperty('--citation-height');node.style.removeProperty('--citation-table-height');}host.style.removeProperty('--citation-extra');}};
}

export function SuperDocCanvas({ file, items=EMPTY_ITEMS, activeId, activeCitation, focusText=EMPTY_ITEMS, focusTone='amber', locationRequest=0, materialSelection, page=1, zoom=null, showReferences=true, onPick, onTextPick, onLocated, onFocusLocated, onParsed, onReady, onPages }) {
  const host=useRef(null), surface=useRef(null), editor=useRef(null), callback=useRef({});
  callback.current={onTextPick,onLocated,onFocusLocated,onParsed,onReady,onPages,onPick};
  const drag=useBoxSelection(onParsed&&onTextPick&&((box,start)=>{
    const current=start.closest('.superdoc-page');
    if(!current)return;
    const blocks=[...current.querySelectorAll('[data-block-id].superdoc-fragment:not(.superdoc-table-fragment)')];
    const hits=blocks.filter(node=>intersects(node,box)&&node.textContent.trim());
    onTextPick(hits.map(node=>node.textContent.trim()).join('\n'),Number(current.dataset.pageIndex||0)+1,
      {blockIds:hits.map(node=>node.dataset.blockId)});
  }));
  const [ready,setReady]=useState(false),[error,setError]=useState(''),[layout,setLayout]=useState([]),[targets,setTargets]=useState([]),[hover,setHover]=useState(null);
  const [focusLookup,setFocusLookup]=useState({text:null,targets:EMPTY_ITEMS});
  const focusTargets=focusLookup.text===focusText?focusLookup.targets:EMPTY_ITEMS;
  const [focusGeometry,setFocusGeometry]=useState({targets:EMPTY_ITEMS,rects:EMPTY_ITEMS});
  const focusLayout=focusGeometry.targets===focusTargets?focusGeometry.rects:EMPTY_ITEMS;
  const navigation=useRef(null);
  const markers=useMemo(()=>items.map(item=>({id:item.id,title:item.title,text:item.text,locator:item.locator,groups:referenceGroups(item),
    issue:documentTaskLabel(item),incomplete:['INCOMPLETE','INVALID_INPUT'].includes(item.harnessResult?.conclusion?.status),note:item.note?.trim()})),[items]);
  const activeText=markers.find(row=>row.id===activeId)?.text;
  useEffect(()=>{
    if(!file)return;
    let alive=true;
    setReady(false);setError('');setTargets([]);setLayout([]);setFocusLookup({text:null,targets:EMPTY_ITEMS});navigation.current=null;
    const pane=surface.current?.closest('.document-scroll');if(pane){pane.scrollTop=0;pane.scrollLeft=0;}
    const fail=reason=>{if(alive)setError(reason?.message||'无法预览该 DOCX。');};
    try {
      const instance=new SuperDoc({...editorOptions,selector:host.current,document:file,documentMode:'viewing',role:'viewer',
        interaction:{comments:{level:'read'},trackedChanges:{allowDecisions:false}},
        onReady:async({superdoc})=>{
          if(!alive)return;
          editor.current=superdoc;
          try {superdoc.setZoomMode('fit-width');}catch{}
          if(host.current?.contains(document.activeElement))document.activeElement.blur();
          setReady(true);callback.current.onReady?.(superdoc);
        },onContentError:({error})=>fail(error),onException:({error})=>fail(error)});
      return ()=>{alive=false;instance.destroy();editor.current=null;};
    }catch(error){fail(error);}
  },[file]);

  useEffect(()=>{
    if(!ready||!editor.current)return;
    if(zoom!=null)editor.current.setZoom(zoom);else editor.current.setZoomMode('fit-width');
  },[zoom,ready]);

  useEffect(()=>{
    if(!ready||!editor.current)return;
    let alive=true;
    const api=editor.current.activeEditor.doc;
    Promise.all(markers.map(async marker=>{
      const ranges=await locateAnchors(api,marker.text);
      return ranges.length?{...marker,target:ranges.at(-1),ranges}:null;
    })).then(results=>{if(alive)setTargets(results.filter(Boolean));});
    return ()=>{alive=false;};
  },[ready,markers]);

  useEffect(()=>{
    if(!ready||!editor.current||!focusText.length)return;
    let active=true;
    Promise.all(focusText.map(text=>locateClaimText(editor.current.activeEditor.doc,text,activeText))).then(results=>{
      if(!active)return;
      const complete=results.every(ranges=>ranges.length>0),ranges=complete?results.flat():[];
      setFocusLookup({text:focusText,targets:ranges});
      if(!complete)callback.current.onFocusLocated?.(false);
    });
    return()=>{active=false;};
  },[ready,focusText,activeText]);

  useEffect(()=>{
    if(!ready||!editor.current)return;
    const instance=editor.current, root=host.current;
    let task,spacing,disposed=false;
    function measure(){
      if(disposed)return;
      observer.disconnect();
      try{
        spacing?.clear();spacing=null;
        const pages=[...root.querySelectorAll('.superdoc-page')];
        callback.current.onPages?.(pages.length);
        const pageNodes=new Map(pages.map((page,index)=>[Number(page.dataset.pageIndex??index),page]));
        const rectsFor=row=>row.ranges.flatMap(target=>{
          try{return (instance.ui.viewport.getRect({target}).rects||[]).map(rect=>{
            const page=pageNodes.get(rect.pageIndex);
            const anchor=page?.querySelector(`[data-block-id="${CSS.escape(anchorBlockId(target))}"]`)||page;
            return {left:rect.left,top:rect.top,right:rect.right,width:rect.width,height:rect.height,pageIndex:rect.pageIndex,anchor,origin:anchor?.getBoundingClientRect()};
          });}catch{return [];}
        }).sort((a,b)=>a.pageIndex-b.pageIndex||a.top-b.top||a.left-b.left);
        let rows=targets.filter(row=>row.ranges.length===1||tableRowFor(root,row.ranges,row.locator?.row)).map(row=>({...row,rects:rectsFor(row)})).filter(row=>row.rects.length);
        let focusRects=rectsFor({ranges:focusTargets});
        spacing=reserveRows(root,pages,rows,showReferences);
        // SuperDoc 的文本定位使用原文档坐标；视图层预留空间后，用实际 DOM 的位移同步覆盖层。
        const moveRect=rect=>{
          const moved=rect.anchor?.getBoundingClientRect();
          if(!moved||!rect.origin)return rect;
          const dx=moved.left-rect.origin.left,dy=moved.top-rect.origin.top;
          return {...rect,left:rect.left+dx,right:rect.right+dx,top:rect.top+dy};
        };
        if(spacing.placed.size){rows=rows.map(row=>({...row,rects:row.rects.map(moveRect)}));focusRects=focusRects.map(moveRect);}
        const origin=surface.current.getBoundingClientRect();
        const measured=rows.map(row=>{
          const band=spacing.placed.get(row.id);
          return {id:row.id,title:row.title,groups:row.groups,issue:row.issue,incomplete:row.incomplete,note:row.note,rects:row.rects.map(rect=>({left:rect.left-origin.left,top:rect.top-origin.top,width:rect.width,height:rect.height})),
            tag:band?{left:band.left-origin.left,top:band.top-origin.top,maxWidth:band.maxWidth,below:true}:null};
        });
        setLayout(measured);
        setFocusGeometry({targets:focusTargets,rects:focusRects.map(rect=>({left:rect.left-origin.left,top:rect.top-origin.top,width:rect.width,height:rect.height}))});
      }catch{/* 超出当前绘制窗口的锚点由文书页定位后重新测量。 */}
      finally{if(!disposed)observer.observe(root,{childList:true,subtree:true});}
    }
    function schedule(){cancelAnimationFrame(task);task=requestAnimationFrame(measure);}
    const observer=new MutationObserver(schedule);observer.observe(root,{childList:true,subtree:true});
    const resize=new ResizeObserver(schedule);resize.observe(surface.current);
    const unsubscribe=instance.ui?.viewport?.observe(schedule);
    schedule();
    return()=>{disposed=true;observer.disconnect();resize.disconnect();unsubscribe?.();spacing?.clear();cancelAnimationFrame(task);};
  },[ready,targets,focusTargets,showReferences,zoom]);

  useEffect(()=>{
    if(!ready||!editor.current)return;
    const pane=surface.current?.closest('.document-scroll');
    if(!pane||!pane.clientWidth||!pane.clientHeight)return;
    if(focusText.length&&focusLookup.text!==focusText||focusTargets.length&&focusGeometry.targets!==focusTargets)return;
    const key={activeId,focusText,locationRequest,zoom,showReferences,width:pane.clientWidth,height:pane.clientHeight};
    const previous=navigation.current;
    const same=previous&&Object.keys(key).every(name=>previous[name]===key[name]);
    if(same&&previous.done)return;
    const activeRow=layout.find(row=>row.id===activeId);
    const rect=focusTargets.length?focusLayout[0]:activeRow?.rects[0];
    if(rect){
      navigation.current={...key,done:true};
      revealInPane(pane,surface.current.getBoundingClientRect(),rect);
      if(focusTargets.length)callback.current.onFocusLocated?.(true);
      return;
    }
    const target=focusTargets[0]||targets.find(row=>row.id===activeId)?.target;
    if(!target||same)return;
    // 虚拟页尚未绘制时先请求引擎挂载，实际定位仍以重新测量后的原文为准。
    navigation.current={...key,done:false};
    void editor.current.ui.viewport.scrollIntoView({target:viewportTarget(target),block:'center',behavior:'instant'}).then(result=>{
      if(!result.success&&navigation.current?.focusText===focusText&&navigation.current?.locationRequest===locationRequest){
        if(activeRow?.rects[0])revealInPane(pane,surface.current.getBoundingClientRect(),activeRow.rects[0]);
        if(focusText.length)callback.current.onFocusLocated?.(false);
      }
    }).catch(()=>{if(focusText.length&&navigation.current?.focusText===focusText&&navigation.current?.locationRequest===locationRequest)callback.current.onFocusLocated?.(false);});
  },[ready,targets,layout,activeId,focusText,focusLookup,focusTargets,focusGeometry,focusLayout,locationRequest,zoom,showReferences]);

  useEffect(()=>{
    if(ready&&onTextPick&&materialSelection?.origin!=='preview')host.current?.querySelectorAll('.superdoc-page')[Math.max(0,page-1)]?.scrollIntoView({block:'start'});
  },[ready,page,Boolean(onTextPick)]);

  useEffect(()=>{
    if(!ready||!onTextPick)return;
    const root=host.current;
    let scrolled=false;
    function mark(){
      root.querySelectorAll('[data-material-source-hit]').forEach(node=>delete node.dataset.materialSourceHit);
      if(!materialSelection)return;
      const current=root.querySelectorAll('.superdoc-page')[page-1];
      if(!current)return;
      const blocks=[...current.querySelectorAll('[data-block-id].superdoc-fragment:not(.superdoc-table-fragment)')];
      const lines=blocks.map(node=>node.textContent||'');
      const quote=materialSelection.text;
      let hits=materialSelection.blockId?blocks.filter(node=>node.dataset.blockId===materialSelection.blockId):matchingItems(lines,quote).map(index=>blocks[index]);
      if(materialSelection.blockIds)hits=blocks.filter(node=>materialSelection.blockIds.includes(node.dataset.blockId));
      // 表格的标签和值分别在两格中，解析文本可能在其间添加冒号。
      if(!hits.length&&quote?.includes('：'))hits=matchingItems(lines,quote.replaceAll('：','')).map(index=>blocks[index]);
      for(const node of hits)node.dataset.materialSourceHit='true';
      if(hits.length&&!scrolled){scrolled=true;if(materialSelection.origin!=='preview')hits[0].scrollIntoView({block:'nearest'});}
      callback.current.onLocated?.(hits.length>0);
    }
    const observer=new MutationObserver(mark);observer.observe(root,{childList:true,subtree:true});mark();
    return()=>{observer.disconnect();root.querySelectorAll('[data-material-source-hit]').forEach(node=>delete node.dataset.materialSourceHit);};
  },[ready,page,materialSelection,Boolean(onTextPick)]);

  useEffect(()=>{
    if(!ready||!onParsed)return;
    const root=host.current;
    function parsePage(){const node=[...root.querySelectorAll('.superdoc-page')][Math.max(0,page-1)];if(node?.innerText?.trim())callback.current.onParsed?.(node.innerText.trim());}
    const observer=new MutationObserver(parsePage);observer.observe(root,{childList:true,subtree:true});parsePage();return()=>observer.disconnect();
  },[ready,page,Boolean(onParsed)]);

  function pick(event){
    if(event.target.closest('button'))return;
    const fragment=event.target.closest('[data-block-id], .superdoc-fragment');
    if(!fragment)return;
    const match=targets.find(row=>row.ranges.some(target=>anchorBlockId(target)===fragment.dataset.blockId||target.start?.blockId===fragment.dataset.blockId));
    if(match)callback.current.onPick?.(match.id);
    const paragraph=fragment.textContent?.trim();
    if(paragraph)callback.current.onTextPick?.(paragraph,Number(fragment.closest('.superdoc-page')?.dataset.pageIndex||0)+1,{blockId:fragment.dataset.blockId});
  }

  return <div className="word-surface" ref={surface} {...drag.events}>
    {drag.overlay}
    {!ready&&!error&&<div className="word-loading" role="status">正在加载文书原件…</div>}
    {error&&<p className="error" role="alert">{error}</p>}
    <div className="word-host" ref={host} onClick={pick} data-ready={ready}/>
    <div className="document-annotations" aria-label="文书核验位置">
      {layout.map(row=>{
        const active=row.id===activeId;
        const last=row.rects.at(-1);
        const groups=showReferences?row.groups:[];
        const tags=row.note?[...groups,{kind:'note',label:'备注',refs:[{id:'note',title:'核验备注',quote:row.note}]}]:groups;
        const hasTags=tags.length>0;
        return <div key={row.id}>{active&&!focusLayout.length&&row.rects.map((rect,index)=><div key={index} className="document-selection" style={rect}/>)}
          {hasTags&&last&&<div className="citation-tags" data-below={row.tag?.below||undefined} style={{left:row.tag?.left??last.left+last.width+4,top:row.tag?.top??last.top+last.height/2}}>
            {tags.map(group=><HoverCard.Root key={group.kind} open={hover?.id===row.id&&hover.kind===group.kind} openDelay={100} closeDelay={200}
              onOpenChange={open=>setHover(current=>open?{id:row.id,kind:group.kind}:current?.id===row.id&&current.kind===group.kind?null:current)}>
              <HoverCard.Trigger asChild><button type="button" className={'citation '+group.kind} aria-current={active&&activeCitation?.kind===group.kind?'true':undefined} aria-label={`${row.title||row.id} ${group.label} ${group.refs.length}`} onClick={()=>{setHover(null);callback.current.onPick?.(row.id,group.kind==='note'?{kind:'note'}:group.kind);}}><Icon name={citationIcons[group.kind]} size={12}/>{group.label} {group.refs.length}</button></HoverCard.Trigger>
              <HoverCard.Portal><HoverCard.Content className="citation-preview" side="top" align="start" sideOffset={4} collisionBoundary={surface.current?.closest('.document-scroll')||undefined} collisionPadding={8} hideWhenDetached>
                {group.refs.map(ref=><button type="button" key={ref.id} onClick={()=>{setHover(null);callback.current.onPick?.(row.id,group.kind==='note'?{kind:'note'}:{kind:group.kind,refId:ref.id});}}><span className="between"><b>{ref.title||ref.position||group.label}</b><small>{group.kind==='note'?'查看与编辑':'固定查看'}</small></span><span className={group.kind==='note'?'citation-note-content':undefined}>{ref.quote||'查看引用依据'}</span></button>)}
              </HoverCard.Content></HoverCard.Portal>
            </HoverCard.Root>)}
          </div>}
          {row.issue&&row.tag&&<button type="button" className="document-task-label" aria-label={`${row.title||row.id} ${row.issue}`} title={row.issue}
            style={{left:row.tag.left,top:row.tag.top+(hasTags?CITATION_HEIGHT:0),maxWidth:row.tag.maxWidth}} onClick={()=>{setHover(null);callback.current.onPick?.(row.id);}}><Icon name="issue" size={15}/><span>{row.incomplete?'核验未完成':row.issue}</span><Icon name="right" size={14}/></button>}
        </div>;
      })}
      {focusLayout.map((rect,index)=><div key={index} className={`claim-selection ${focusTone}`} style={rect}/>)}
    </div>
  </div>;
}
