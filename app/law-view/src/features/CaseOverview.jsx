import { useRef, useState } from 'react';
import { BrandWordmark, Button, Icon } from '../components/ui.jsx';
import { caseDocuments, caseReferenceNumbers, documentStateLabels } from '../lib/case-documents.js';
import { downloadFile, loadFile } from '../lib/files.js';

const filters = [['all','全部文书'],['machine','待核验'],['review','待律师复核'],['complete','复核完成'],['reference','专项对照']];

export function CaseOverview({record,native,busy,notice,onLibrary,onDocument,onMaterials,onReport,onContinue,onImport}) {
  const [query,setQuery]=useState(''),[filter,setFilter]=useState('all'),[importing,setImporting]=useState(false),[message,setMessage]=useState('');
  const [importProgress,setImportProgress]=useState(null);
  const input=useRef(null);
  const rows=caseDocuments(record,native);
  const count=state=>rows.filter(row=>row.state===state).length;
  const targets=rows.filter(row=>row.state!=='reference');
  const machine=count('machine'),review=count('review'),complete=count('complete');
  const shown=rows.filter(row=>(filter==='all'||row.state===filter)&&`${row.document.title} ${row.document.name}`.toLowerCase().includes(query.trim().toLowerCase()));
  const disabled=busy||importing;
  const next=rows.find(row=>row.state==='machine')||rows.find(row=>row.state==='review');
  const firstRun=machine>0&&targets.every(row=>!row.items.length&&!row.document.reviewContext?.confirmed);

  async function add(files){
    if(disabled||!files.length)return;
    setImporting(true);setMessage('');
    try{
      const result=await onImport(files,setImportProgress);
      setMessage(result);setFilter('all');setQuery('');
    }catch(issue){setMessage(issue.message||String(issue));}
    finally{setImporting(false);setImportProgress(null);}
  }
  async function download(document){
    try{downloadFile(await loadFile(document),document.name);}
    catch(issue){setMessage(issue.message||String(issue));}
  }
  return <div className="case-overview-screen">
    <header className="surface-top library-top"><div className="surface-title"><BrandWordmark width={119}/><Button icon="left" disabled={disabled} onClick={onLibrary}>案件库</Button><span className="library-current">案件详情</span></div><span className="local-label"><Icon name="shield" size={15}/>本地案卷</span></header>
    <main className="case-overview-content">
      <header className="case-overview-heading"><div>{caseReferenceNumbers(record)&&<p className="muted case-overview-number">{caseReferenceNumbers(record)}</p>}<h1>{record.title}</h1><p>{record.type} · {record.stage}{record.side&&` · ${record.side}`}</p></div><div className="top-actions"><Button icon="file" disabled={disabled} onClick={onMaterials}>证据材料 {record.materials.length}</Button><Button icon="clipboard" disabled={disabled||!targets.some(row=>row.items.length)} onClick={onReport}>核验报告</Button></div></header>
      <section className="case-overview-summary" aria-label="案件办理进度"><div><h2>{complete===targets.length&&targets.length?'待核文书均已复核':machine?firstRun?'开始文书核验':'继续文书核验':review?'继续律师复核':'添加待核文书'}</h2><p>{machine?`${machine} 份文书待核验，完成入卷准备后逐份执行。`:review?`${review} 份文书仍有人工复核事项。`:targets.length?'可查看汇总报告及当前导出条件。':'案件已创建，可先整理证据材料，添加 DOCX 文书后开始核验。'}</p>{!!targets.length&&<div className="case-overview-progress"><progress aria-label="文书完成进度" max={targets.length} value={complete}/><span>{complete} / {targets.length} 份文书</span></div>}</div><Button primary icon={next?'right':targets.length?'clipboard':'plus'} disabled={disabled} onClick={()=>next?onContinue(next.document.id):targets.length?onReport():input.current.click()}>{machine?firstRun?'开始核验':'继续核验':review?'继续复核':targets.length?'查看报告':'添加文书'}</Button></section>
      <section className="case-document-directory" aria-label="文书管理"><div className="case-document-heading"><div><h2>案卷文书 <span>{rows.length}</span></h2><p className="muted">逐份管理文书、拆解结果与律师复核进度。</p></div>{!!rows.length&&<Button primary icon="plus" disabled={disabled} onClick={()=>input.current.click()}>添加文书</Button>}</div>
        <input ref={input} type="file" multiple accept=".docx" className="sr-only" aria-label="批量添加 DOCX 文书" onChange={event=>{const files=[...event.target.files];event.target.value='';add(files);}}/>
        {importProgress&&<div className="case-import-progress" role="status"><span>正在入卷 · {importProgress.name}</span><progress value={importProgress.done} max={importProgress.total}/><small>{importProgress.done}/{importProgress.total}</small></div>}
        {(message||notice)&&<p role="status" className="case-directory-notice">{message||notice.message}</p>}
        {!!rows.length&&<><div className="case-document-controls"><div className="case-filters" role="group" aria-label="文书状态筛选">{filters.map(([value,label])=><button key={value} aria-pressed={filter===value} onClick={()=>setFilter(value)}>{label}<strong>{value==='all'?rows.length:count(value)}</strong></button>)}</div><label className="search-box"><Icon name="search"/><input aria-label="搜索文书" value={query} onChange={event=>setQuery(event.target.value)} placeholder="搜索文书名称"/></label></div>
        <div className="case-document-table"><div className="case-document-columns"><span>文书</span><span>核验状态</span><span>律师复核</span><span>独立主张</span><span>操作</span></div>{shown.map(({document,counts,claims,confirmed,stale,partial,diagnostics,state})=><article key={document.id} className="case-document-row"><button className="case-document-name" disabled={disabled} onClick={()=>onDocument(document.id)}><span className="case-document-icon"><Icon name="file" size={21}/></span><span><b title={document.title}>{document.title||document.name}</b><small>{document.reviewContext?.documentType||document.documentType||'待识别'}{document.workingFileId||document.workingFile?' · 工作稿':''}</small></span></button><span className={'document-state '+state}><i/>{partial?'部分完成':documentStateLabels[state]}</span><span className="case-doc-metric">{stale||!counts.total?'—':<><progress max={counts.total} value={counts.done} aria-label="本份文书复核进度"/><small>{counts.done}/{counts.total} 项</small></>}</span><span className="case-doc-claims">{stale?(claims?'待更新':'—'):claims?`${confirmed} / ${claims} 项`:'—'}{!stale&&diagnostics>0&&<small className="warn">{diagnostics} 处待核范围</small>}</span><div className="case-doc-actions"><Button disabled={disabled} onClick={()=>onDocument(document.id)}>{state==='review'?'复核':state==='machine'?'打开':'查看'}</Button><button type="button" className="icon-btn" disabled={disabled} title="下载原件" aria-label={`下载 ${document.name} 原件`} onClick={()=>download(document)}><Icon name="download"/></button></div></article>)}</div>
        </>}{!shown.length&&<div className="case-document-empty"><Icon name={rows.length?'search':'file'} size={32}/><h3>{rows.length?'未找到匹配文书':'还没有待核文书'}</h3><p>{rows.length?'调整搜索词或文书状态筛选。':'支持批量添加 DOCX，原件会保存在本机案卷。'}</p></div>}
      </section>
    </main>
  </div>;
}
