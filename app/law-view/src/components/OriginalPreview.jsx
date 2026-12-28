import { useEffect, useMemo, useRef, useState } from 'react';
import { SuperDocCanvas } from './SuperDocCanvas.jsx';
import { PdfCanvas } from './PdfCanvas.jsx';
import { useLocalFile, useObjectUrl, downloadFile } from '../lib/files.js';
import { matchingItems, pageRegions, regionAtPoint, previewBoxes, regionsInBox, regionSelection } from '../lib/material-location.js';
import { intersects, useBoxSelection } from './useBoxSelection.jsx';

export function OriginalPreview({ material, selection, page=1, onTextPick, onLocated, onParsed, onPageCount, sourceFileState }) {
  const localFileState=useLocalFile(sourceFileState?null:material,false);
  const {file,loading,error}=sourceFileState||localFileState;
  const url=useObjectUrl(file);
  const [text,setText]=useState('');
  const parsedCallback=useRef(onParsed);parsedCallback.current=onParsed;
  const locatedCallback=useRef(onLocated);locatedCallback.current=onLocated;
  const image=useRef(null),preview=useRef(null);
  const regions=useMemo(()=>pageRegions(material,page),[material,page]);
  const boxes=previewBoxes(material,page,selection);
  const lines=text.split('\n');
  const textHits=selection?(selection.lineIndices|| (Number.isInteger(selection.lineIndex)?[selection.lineIndex]:matchingItems(lines,selection.text))):[];
  const drag=useBoxSelection(onParsed&&onTextPick&&((box)=>{
    if(image.current){
      const hit=regionSelection(regionsInBox(regions,image.current.getBoundingClientRect(),box));
      onTextPick(hit?.text,page,hit);
      return;
    }
    const indices=[...preview.current.querySelectorAll('p')].flatMap((node,index)=>intersects(node,box)&&lines[index].trim()?[index]:[]);
    onTextPick(indices.map(index=>lines[index]).join('\n'),1,{lineIndices:indices});
  }));
  useEffect(()=>{
    let active=true;
    setText('');
    if(file&&material?.kind==='text')file.text().then(value=>{if(active){setText(value);parsedCallback.current?.(value);}});
    return ()=>{active=false;};
  },[file,material?.kind]);
  useEffect(()=>{
    if(!file||!selection||!['text','image','file'].includes(material?.kind))return;
    const hit=preview.current?.querySelector('[data-material-source-hit], .material-source-frame');
    if(hit&&selection.origin!=='preview')hit.scrollIntoView({block:'nearest'});
    locatedCallback.current?.(Boolean(hit));
  },[file,material,selection,text,url]);
  if(!material)return <div className="empty">请选择要查看的材料。</div>;
  if(loading)return <div className="empty" role="status">正在读取原文件…</div>;
  if(error)return <p className="error">{error}</p>;
  if(!file)return null;
  if(material.kind==='docx')return <SuperDocCanvas key={material.id} file={file} materialSelection={selection} page={page} showReferences={false} onTextPick={onTextPick} onLocated={onLocated} onParsed={onParsed} onPages={onPageCount}/>;
  if(material.kind==='pdf')return <PdfCanvas file={file} material={material} page={page} selection={selection} onPageCount={onPageCount} onTextPick={onTextPick} onLocated={onLocated} onParsed={onParsed}/>;
  if(material.kind==='image')return url?<div className="original-image-preview" ref={preview} {...drag.events} onClick={event=>{
    const area=image.current.getBoundingClientRect();
    const region=regionAtPoint(regions,(event.clientX-area.left)/area.width,(event.clientY-area.top)/area.height);
    if(region)onTextPick?.(region.text,page,{regionId:region.id});
  }}><img ref={image} className="original-image" alt={material.title} src={url} draggable={false}/><div className="material-source-overlay" aria-hidden="true">{boxes.map(([left,top,right,bottom],index)=><div key={index} className="material-source-frame" style={{left:`${left*100}%`,top:`${top*100}%`,width:`${(right-left)*100}%`,height:`${(bottom-top)*100}%`}}/>)}</div>{drag.overlay}</div>:<p className="empty">正在准备图片原件…</p>;
  if(material.kind==='text'){
    return <div className="text-original" ref={preview} {...drag.events}>{lines.map((line,index)=><p key={index} role="button" tabIndex={0} data-material-source-hit={textHits.includes(index)?'true':undefined} onClick={()=>onTextPick?.(line,1,{lineIndex:index})} onKeyDown={event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();onTextPick?.(line,1,{lineIndex:index});}}}>{line||' '}</p>)}{drag.overlay}</div>;
  }
  return <div className="empty"><b>{material.name}</b><p>{/\.xlsx?$/i.test(material.name)?'当前支持查看实际结构化解析内容，原始工作表请下载后查看。':/\.tiff?$/i.test(material.name)?'当前无法显示多页 TIFF 原件，原文件可直接下载。':'该格式当前无法在工作台内预览，原件可直接下载。'}</p><button className="btn" onClick={()=>downloadFile(file)}>下载原文件</button></div>;
}
