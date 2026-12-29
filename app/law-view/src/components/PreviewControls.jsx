import {useEffect,useState} from 'react';
import {Button,Icon} from './ui.jsx';

export function PreviewControls({page,count,onPage,zoom,setZoom,children,compact=false}){
  const [pageText,setPageText]=useState(String(page));
  useEffect(()=>setPageText(String(page)),[page]);
  function commitPage(){
    const target=Number(pageText);
    if(Number.isInteger(target)&&target>=1&&target<=count&&target!==page)onPage(target);
    setPageText(String(page));
  }
  return <div className="preview-controls">
    <div className="preview-pagination"><Button icon="left" aria-label="上一页" disabled={page<=1} onClick={()=>onPage(page-1)}/>
      <label><span className="sr-only">跳转页码</span><input type="number" min="1" max={count} value={pageText} onChange={event=>setPageText(event.target.value)} onBlur={commitPage} onKeyDown={event=>{if(event.key==='Enter'){event.preventDefault();event.currentTarget.blur();}}}/></label><span>/ {count} 页</span>
      <Button icon="right" aria-label="下一页" disabled={page>=count} onClick={()=>onPage(page+1)}/></div>
    <div className="preview-zoom"><button type="button" className="icon-btn" aria-label="缩小原件" disabled={zoom<=70} onClick={()=>setZoom(value=>Math.max(70,value-10))}><Icon name="minus"/></button>{compact?<Button className="zoom-reset" aria-label="重置缩放" onClick={()=>setZoom(100)}>{zoom}%</Button>:<span>{zoom}%</span>}<button type="button" className="icon-btn" aria-label="放大原件" disabled={zoom>=160} onClick={()=>setZoom(value=>Math.min(160,value+10))}><Icon name="plus"/></button>{!compact&&<Button disabled={zoom===100} onClick={()=>setZoom(100)}>适宽</Button>}</div>
    {children}
  </div>;
}
