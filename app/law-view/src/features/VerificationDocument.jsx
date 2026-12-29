import {createContext, useContext, useState} from 'react';
import {Icon} from '../components/ui.jsx';
import {SuperDocCanvas} from '../components/SuperDocCanvas.jsx';
import {useLocalFile} from '../lib/files.js';

const DocumentContext=createContext(null);

// 方案和主张准备共用当前工作稿，智能核验阶段不加载预览。
export function VerificationDocumentProvider({document,children}){
  const fileState=useLocalFile(document,true);
  const [zoom,setZoom]=useState(100);
  return <DocumentContext.Provider value={{document,...fileState,zoom,setZoom}}>{children}</DocumentContext.Provider>;
}

export function useVerificationDocument(){
  return useContext(DocumentContext);
}

export function VerificationDocument({quotes,location,onLocated,tone,onReady}){
  const {document,file,error,loading,zoom,setZoom}=useVerificationDocument();
  if(!document)return null;
  return <section className="claim-preparation-document doc-area">
    <header className="document-toolbar doc-toolbar">
      <h2 title={document.name||document.title}><Icon name="file" size={15}/>{document.name||document.title||'工作稿原文'}</h2>
      <div className="top-actions">
        <button type="button" className="icon-btn" aria-label="缩小字号" disabled={zoom<=80} onClick={()=>setZoom(v=>v-10)}><Icon name="minus"/></button>
        <button type="button" className="link" onClick={()=>setZoom(100)}>{zoom}%</button>
        <button type="button" className="icon-btn" aria-label="放大字号" disabled={zoom>=140} onClick={()=>setZoom(v=>v+10)}><Icon name="plus"/></button>
        {quotes&&<span className={location===false?'warn':'muted'}>{location===true?'已定位原文':location===false?'定位受限':'原文定位'}</span>}
      </div>
    </header>
    <div className="document-scroll doc-scroll">
      {loading&&<p className="empty">正在读取文书原件…</p>}
      {error&&<p className="error">{error}</p>}
      {file&&<SuperDocCanvas key={document.id} file={file} focusText={quotes} onFocusLocated={onLocated} onReady={onReady}
        showReferences={false} zoom={zoom===100?null:zoom} focusTone={tone}/>}
    </div>
  </section>;
}
