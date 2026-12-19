import { useState } from 'react';
import { Button, Icon } from './ui.jsx';
import { OriginalPreview } from './OriginalPreview.jsx';

export function WorkflowSourceDrawer({material,quote,page:initialPage=1,onClose,onManage}){
  const [page,setPage]=useState(initialPage),[count,setCount]=useState(Math.max(initialPage,material?.pages?.length||1)),[located,setLocated]=useState(null);
  return <aside className="workflow-source-drawer" aria-label="原件对照"><header><div><h2>{material?.title||material?.name||'原件对照'}</h2><p>原件 · {page} / {count} 页</p></div><button type="button" className="icon-btn" onClick={onClose} aria-label="关闭原件对照"><Icon name="close"/></button></header>{quote&&<blockquote>{quote}</blockquote>}<div className="workflow-source-tools"><Button disabled={page<=1} onClick={()=>{setLocated(null);setPage(value=>value-1);}}>上一页</Button><Button disabled={page>=count} onClick={()=>{setLocated(null);setPage(value=>value+1);}}>下一页</Button>{located===false&&<small className="warn">未能唯一定位摘录，请核对原件</small>}</div><div className="workflow-source-original"><OriginalPreview material={material} page={page} selection={quote?{text:quote,origin:'reference'}:null} onPageCount={setCount} onLocated={setLocated} onTextPick={()=>{}}/></div>{onManage&&<footer><Button onClick={onManage}>进入材料管理</Button></footer>}</aside>;
}
