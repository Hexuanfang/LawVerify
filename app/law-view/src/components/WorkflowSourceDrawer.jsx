import { useState } from 'react';
import { Button } from './ui.jsx';
import { OriginalPreview } from './OriginalPreview.jsx';
import { PreviewControls } from './PreviewControls.jsx';

export function WorkflowSourceDrawer({material,quote,page:initialPage=1,onClose,onManage}){
  const [page,setPage]=useState(initialPage||1),[count,setCount]=useState(Math.max(initialPage,material?.coverage?.pageCount||material?.pages?.length||1)),[located,setLocated]=useState(null),[zoom,setZoom]=useState(100),[expanded,setExpanded]=useState(false);
  function goPage(value){setLocated(null);setPage(value);}
  return <aside className={'workflow-source-drawer'+(expanded?' expanded':'')} aria-label="原件对照"><header><div><h2>{material?.title||material?.name||'原件对照'}</h2><p>原件 · {page} / {count} 页</p></div><div className="top-actions"><Button onClick={()=>setExpanded(value=>!value)}>{expanded?'恢复并排':'扩大预览'}</Button><Button icon="left" onClick={onClose} aria-label="关闭原件对照" title="返回当前核对事项">返回核对</Button></div></header>{!initialPage&&<small className="warn">回执未提供页码，请核对原件位置。</small>}{quote&&<blockquote>{quote}</blockquote>}<PreviewControls page={page} count={count} onPage={goPage} zoom={zoom} setZoom={setZoom}/>{located===false&&<small className="warn">未能唯一定位摘录，请核对原件</small>}<div className="workflow-source-original"><div className="original-zoom-surface" style={{width:`${zoom}%`}}><OriginalPreview material={material} page={page} selection={quote?{text:quote,origin:'reference'}:null} onPageCount={value=>setCount(Math.max(1,value))} onLocated={setLocated} onTextPick={()=>{}}/></div></div>{onManage&&<footer><Button onClick={()=>onManage({material:material.id,page,quote})}>进入材料整理</Button></footer>}</aside>;
}
