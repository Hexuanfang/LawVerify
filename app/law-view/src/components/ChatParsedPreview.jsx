import { useEffect, useRef, useState } from 'react';
import { localPdfLib } from '../lib/pdf.js';
import { cropPixels } from '../lib/chat-preview.js';
import { regionSelection, selectedRegions } from '../lib/material-location.js';
import { useBoxSelection, intersects } from './useBoxSelection.jsx';
import './chat-parsed-preview.css';

function usePageRaster(file,kind,page) {
  const [result,setResult]=useState({source:null,error:''});
  useEffect(()=>{
    let active=true,url,loadingTask,renderTask;
    setResult({source:null,error:''});
    if(file){
      (async()=>{
        if(kind==='image'){
          url=URL.createObjectURL(file);
          const image=new Image();
          image.src=url;
          await image.decode();
          if(active)setResult({source:image,error:''});
        }else if(kind==='pdf'){
          const data=await file.arrayBuffer();
          if(!active)return;
          loadingTask=localPdfLib.getDocument({data});
          const pdfDocument=await loadingTask.promise;
          if(!active)return;
          const pdfPage=await pdfDocument.getPage(page);
          if(!active)return;
          const size=pdfPage.getViewport({scale:1});
          const viewport=pdfPage.getViewport({scale:Math.min(3,3072/Math.max(size.width,size.height))});
          const canvas=window.document.createElement('canvas');
          canvas.width=Math.ceil(viewport.width);
          canvas.height=Math.ceil(viewport.height);
          renderTask=pdfPage.render({canvasContext:canvas.getContext('2d'),viewport});
          await renderTask.promise;
          if(active)setResult({source:canvas,error:''});
        }else if(active)setResult({source:null,error:'当前原件无法裁剪头像。'});
      })().catch(()=>{if(active)setResult({source:null,error:'头像原图加载失败，可点击定位原件。'});});
    }
    return()=>{
      active=false;
      renderTask?.cancel();
      loadingTask?.destroy().catch(()=>{});
      if(url)URL.revokeObjectURL(url);
    };
  },[file,kind,page]);
  return result;
}

function AvatarCrop({source,box,error,label}) {
  const canvas=useRef(null);
  useEffect(()=>{
    if(!source||!canvas.current)return;
    const bounds=cropPixels(box,source.naturalWidth||source.width,source.naturalHeight||source.height);
    if(!bounds)return;
    const target=canvas.current;
    target.width=bounds.width;
    target.height=bounds.height;
    target.getContext('2d').drawImage(source,bounds.x,bounds.y,bounds.width,bounds.height,0,0,bounds.width,bounds.height);
  },[source,box]);
  return source?<canvas ref={canvas} role="img" aria-label={label}/>:<span className="chat-avatar-fallback">{error?'原图不可用':'读取中'}</span>;
}

export function ChatParsedPreview({material,page,rows,regions,selection,fileState,onPick}) {
  const hasAvatar=rows.some(row=>row.items.some(item=>item.avatar));
  const {source,error}=usePageRaster(hasAvatar?fileState.file:null,material.kind,page);
  const selected=new Set(selectedRegions(regions,selection).map(region=>region.id));
  const root=useRef(null);
  const drag=useBoxSelection(box=>{
    const ids=new Set([...root.current.querySelectorAll('[data-region-id]')].filter(node=>intersects(node,box)).map(node=>node.dataset.regionId));
    onPick(regionSelection(regions.filter(region=>ids.has(region.id))));
  });
  useEffect(()=>{
    if(selection?.origin!=='parsed')root.current.querySelector('[data-selected]')?.scrollIntoView({block:'nearest'});
  },[selection]);

  function regionButton(item,row){
    const {region,avatar,box}=item;
    const selectedRegion=selected.has(region.id);
    const label=avatar?`定位聊天${row.side}侧第 ${row.sequence} 条消息的头像原图`:undefined;
    return <button key={region.id} type="button"
      className={avatar?'chat-avatar-source':`chat-parsed-region chat-${item.style}`}
      data-region-id={region.id} data-selected={selectedRegion||undefined}
      aria-label={label} title={avatar?(fileState.error||error||label):undefined}
      aria-pressed={selectedRegion} onClick={()=>onPick(regionSelection([region]))}>
      {avatar?<AvatarCrop source={source} box={box} error={fileState.error||error} label={label}/>:region.text}
    </button>;
  }

  return <div className="chat-parsed-preview" aria-label="聊天解析原文" ref={root} {...drag.events}>
    {drag.overlay}
    {rows.map(row=>{
      const key=row.items[0].region.id;
      if(!row.group)return <div className="chat-parsed-context" key={key}>{row.items.map(item=>regionButton(item,row))}</div>;
      const avatars=row.items.filter(item=>item.avatar);
      const captions=row.items.filter(item=>item.style==='caption');
      const contents=row.items.filter(item=>!item.avatar&&item.style!=='caption');
      const linked=row.items.some(item=>selected.has(item.region.id));
      return <div key={key} role="group" aria-label={`聊天${row.side}侧第 ${row.sequence} 条消息`}
        className={`chat-parsed-message chat-parsed-${row.side==='左'?'left':'right'}`} data-linked={linked||undefined}>
        {avatars.length>0&&<div className="chat-parsed-avatars">{avatars.map(item=>regionButton(item,row))}</div>}
        <div className="chat-message-content">
          {captions.map(item=>regionButton(item,row))}
          {contents.length>0&&<div className="chat-parsed-message-text">{contents.map(item=>regionButton(item,row))}</div>}
        </div>
      </div>;
    })}
  </div>;
}
