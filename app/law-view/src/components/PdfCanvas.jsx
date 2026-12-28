import { useEffect, useRef, useState } from 'react';
import { PDF, SuperDoc } from 'superdoc';
import { editorOptions } from '../lib/word.js';
import { localPdfLib } from '../lib/pdf.js';
import { matchingItems, pageRegions, regionAtPoint, previewBoxes, regionsInBox, regionSelection } from '../lib/material-location.js';
import { intersects, useBoxSelection } from './useBoxSelection.jsx';

function spanKey(span){
  return span?.style.left&&span.style.top?`${span.style.left}:${span.style.top}:${span.textContent}`:span;
}

function textSpans(page){
  const spans=[...page?.querySelectorAll('.textLayer span, [class*="text-layer"] span')||[]].filter(span=>span.textContent?.trim()&&!span.querySelector('span'));
  // 缩放重绘时文本层可能暂时保留同一位置的两个节点。
  return [...new Map(spans.map(span=>[spanKey(span),span])).values()];
}

// 2.34.0 的 SuperDoc 内置 PDF 模块使用打包的 PDF.js 与本地 Worker，原文件不经过转换。
export function PdfCanvas({file,material,page=1,selection,onPageCount,onTextPick,onLocated,onParsed}){
  const host=useRef(null),surface=useRef(null),firstFrame=useRef(null),scrolled=useRef(null),callbacks=useRef({});callbacks.current={onPageCount,onTextPick,onLocated,onParsed};
  const [ready,setReady]=useState(false),[error,setError]=useState(''),[measured,setMeasured]=useState(null);
  const frames=measured?.selection===selection?measured.frames:[];
  const drag=useBoxSelection(onParsed&&onTextPick&&((box,start)=>{
    const target=start.closest('[data-page-number]');
    const canvas=target?.querySelector('canvas');
    if(!canvas)return;
    const sourcePage=Number(target.dataset.pageNumber||page);
    const hit=regionSelection(regionsInBox(pageRegions(material,sourcePage),canvas.getBoundingClientRect(),box));
    if(hit){onTextPick(hit.text,sourcePage,hit);return;}
    const spans=textSpans(target);
    const lineIndices=spans.flatMap((span,index)=>intersects(span,box)?[index]:[]);
    onTextPick(lineIndices.map(index=>spans[index].textContent).join('\n'),sourcePage,{lineIndices});
  }));
  useEffect(()=>{
    let active=true,instance;
    setReady(false);setError('');
    const root=host.current;
    function loaded(){
      const pages=[...root.querySelectorAll('[data-pdf-page]')];
      if(pages.length){setReady(true);callbacks.current.onPageCount?.(pages.length);}
    }
    function fitWidth(){
      const first=root.querySelector('[data-pdf-page]');
      if(!first||!instance||root.clientWidth<80)return;
      const width=first.getBoundingClientRect().width,current=instance.getZoom();
      if(width<1||!current)return;
      const next=Math.min(150,Math.max(20,Math.floor(current*(root.clientWidth-6)/width)));
      if(Math.abs(next-current)>1)instance.setZoom(next);
    }
    const observer=new MutationObserver(()=>{loaded();fitWidth();});observer.observe(root,{childList:true,subtree:true});
    const resize=new ResizeObserver(fitWidth);resize.observe(root);
    function fail(reason){if(active)setError(reason?.message||'无法预览当前 PDF 原文件。');}
    try{
      instance=new SuperDoc({...editorOptions,selector:root,document:{data:file,type:PDF},documentMode:'viewing',role:'viewer',
        modules:{pdf:{pdfLib:localPdfLib,setWorker:false,textLayer:true,outputScale:1.5}},
        onReady:({superdoc})=>{if(active){try{superdoc.setZoomMode('fit-width');}catch{}loaded();}},
        onContentError:({error})=>fail(error),onException:({error})=>fail(error)});
    }catch(reason){fail(reason);}
    return()=>{active=false;observer.disconnect();resize.disconnect();instance?.destroy();};
  },[file]);
  useEffect(()=>{
    if(!ready)return;
    const target=host.current.querySelector(`[data-page-number="${page}"]`);
    if(target&&selection?.origin!=='preview')target.scrollIntoView({block:'start'});
  },[page,ready]);
  useEffect(()=>{
    setMeasured(null);
    if(!ready||!selection)return;
    const root=host.current;
    let task;
    function measure(){
      const target=root.querySelector(`[data-page-number="${page}"]`);
      const canvas=target?.querySelector('canvas');
      if(!canvas)return;
      const origin=surface.current.getBoundingClientRect(),area=canvas.getBoundingClientRect();
      const boxes=previewBoxes(material,page,selection);
      let next=boxes.map(([left,top,right,bottom])=>({left:area.left-origin.left+left*area.width,top:area.top-origin.top+top*area.height,width:(right-left)*area.width,height:(bottom-top)*area.height}));
      if(!next.length){
        const spans=textSpans(target),lines=spans.map(span=>span.textContent);
        const indices=selection.lineIndices||(Number.isInteger(selection.lineIndex)?[selection.lineIndex]:matchingItems(lines,selection.text));
        next=indices.flatMap(index=>{
          const rect=spans[index]?.getBoundingClientRect();
          return rect?.width&&rect.height?[{left:rect.left-origin.left,top:rect.top-origin.top,width:rect.width,height:rect.height}]:[];
        });
      }
      setMeasured({selection,frames:next});callbacks.current.onLocated?.(next.length>0);
    }
    function schedule(){cancelAnimationFrame(task);task=requestAnimationFrame(measure);}
    const observer=new MutationObserver(schedule);observer.observe(root,{childList:true,subtree:true,attributes:true,attributeFilter:['style']});
    const resize=new ResizeObserver(schedule);resize.observe(root);schedule();
    return()=>{observer.disconnect();resize.disconnect();cancelAnimationFrame(task);};
  },[page,selection,material,ready]);
  useEffect(()=>{
    if(frames.length&&selection&&scrolled.current!==selection){
      scrolled.current=selection;
      if(selection.origin!=='preview')firstFrame.current?.scrollIntoView({block:'nearest'});
    }
  },[frames,selection]);
  useEffect(()=>{
    if(!ready||!onParsed)return;
    const root=host.current;
    function parsed(){const target=root.querySelector(`[data-page-number="${page}"]`);const text=textSpans(target).map(span=>span.textContent).join('\n');if(text)callbacks.current.onParsed?.(text);}
    const observer=new MutationObserver(parsed);observer.observe(root,{childList:true,subtree:true});parsed();return()=>observer.disconnect();
  },[page,ready,Boolean(onParsed)]);
  function pick(event){
    const target=event.target.closest('[data-page-number]');
    const canvas=target?.querySelector('canvas');
    if(!canvas)return;
    const sourcePage=Number(target.dataset.pageNumber||page),area=canvas.getBoundingClientRect();
    const region=regionAtPoint(pageRegions(material,sourcePage),(event.clientX-area.left)/area.width,(event.clientY-area.top)/area.height);
    if(region){callbacks.current.onTextPick?.(region.text,sourcePage,{regionId:region.id});return;}
    const spans=textSpans(target),span=event.target.closest('.textLayer span, [class*="text-layer"] span');
    const lineIndex=spans.findIndex(node=>spanKey(node)===spanKey(span));
    if(lineIndex>=0)callbacks.current.onTextPick?.(span.textContent.trim(),sourcePage,{lineIndex});
  }
  return <div className="pdf-native-surface" ref={surface} {...drag.events}>{!ready&&!error&&<p className="empty" role="status">正在加载 PDF 原件…</p>}{error&&<p className="error">{error}</p>}<div ref={host} className="pdf-native-host" onClick={pick}/><div className="material-source-overlay" aria-hidden="true">{frames.map((frame,index)=><div key={index} ref={index===0?firstFrame:null} className="material-source-frame" style={frame}/>)}</div>{drag.overlay}</div>;
}
