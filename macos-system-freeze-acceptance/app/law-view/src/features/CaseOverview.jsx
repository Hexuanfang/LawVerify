import { useState } from 'react';
import { Button, FileBadge, Icon } from '../components/ui.jsx';
import { BatchIntakeDialog } from './BatchIntake.jsx';
import { caseDocuments, documentWorkAction } from '../lib/case-documents.js';
import { downloadFile, loadFile } from '../lib/files.js';
import { countReviewFindings, reviewFindings } from '../lib/review-findings.js';
import './review-findings.css';

const filters=[['all','全部文书'],['machine','待核验'],['review','待律师复核'],['complete','复核完成'],['reference','专项对照']];

export function CaseOverview({record,native,busy,notice,preparation,run,requestCount=0,onDocument,onMaterials,onReport,onRequests,onImport}) {
  const [query,setQuery]=useState(''),[filter,setFilter]=useState('all'),[intake,setIntake]=useState(false),[message,setMessage]=useState('');
  const rows=caseDocuments(record,native),targets=rows.filter(row=>row.state!=='reference');
  const count=state=>rows.filter(row=>row.state===state).length;
  const riskCounts=countReviewFindings(reviewFindings(record,targets));
  const shown=rows.filter(row=>(filter==='all'||row.state===filter)&&`${row.document.title} ${row.document.name}`.toLowerCase().includes(query.trim().toLowerCase()));
  const next=targets.find(row=>row.state==='machine')||targets.find(row=>row.state==='review');
  const complete=count('complete');
  const parsedMaterials=record.materials.filter(row=>row.status==='ready'||(!row.status&&Boolean(row.parsedText||row.pages?.some(page=>page?.length)))).length;

  async function add(_data,batch,updateProgress){
    const result=await onImport(batch,updateProgress);
    setMessage(result.message);setFilter('all');setQuery('');
    return result;
  }
  async function download(document){
    try{downloadFile(await loadFile(document),document.name);}
    catch(issue){setMessage(issue.message||String(issue));}
  }
  return <div className="case-overview-screen">
    <main className="case-overview-content case-workbench-content">
      <header className="case-overview-heading"><div><h1>案件工作台</h1><p>按当前文书和材料状态继续办理。</p></div><div className="top-actions"><Button icon="clipboard" disabled={busy||!targets.length} onClick={onReport}>核验报告</Button><Button primary icon="upload" disabled={busy} onClick={()=>setIntake(true)}>批量入卷</Button></div></header>
      <div className="workbench-metrics" aria-label="案件办理进度"><span><b>{targets.length}</b> 份待核文书</span><span><b>{complete}</b> 份复核完成</span><span><b>{record.materials.length}</b> 份材料</span><span><b>{requestCount}</b> 项补证待办</span></div>
      <section className="case-document-directory" aria-label="文书管理"><div className="case-document-heading"><div><h2>案卷文书 <small>{rows.length} 份</small></h2>{!rows.length&&<p className="muted">可批量导入待核文书及材料。</p>}</div>{next&&<span className="workflow-tag">建议继续办理</span>}</div>
        {(message||notice)&&<p role="status" className="case-directory-notice">{message||notice.message}</p>}
        {!!rows.length&&<><div className="case-document-controls"><div className="case-filters" role="group" aria-label="文书状态筛选">{filters.map(([value,label])=><button key={value} aria-pressed={filter===value} onClick={()=>setFilter(value)}>{label}<strong>{value==='all'?rows.length:count(value)}</strong></button>)}</div><label className="search-box"><Icon name="search"/><input aria-label="搜索文书" value={query} onChange={event=>setQuery(event.target.value)} placeholder="搜索文书名称"/></label></div>
          <div className="case-document-table"><div className="case-document-columns"><span>文件及工作稿</span><span>核验状态</span><span>独立主张</span><span>律师复核</span><span>下一步</span></div>{shown.map(row=>{
            const {document,counts,claims,confirmed,stale,diagnostics,state}=row;
            const action=documentWorkAction(record,row,{native,preparation,run}),recommended=next?.document.id===document.id;
            return <article key={document.id} className={`case-document-row${recommended?' workbench-recommended':''}`}><div className="case-document-name"><FileBadge name={document.name} kind={document.kind}/><span><b title={document.title}>{document.title||document.name}</b><small>{document.name&&document.name!==document.title?document.name+' · ':''}{document.reviewContext?.documentType||document.documentType||'待识别'}{document.workingFileId||document.workingFile?' · 工作稿':''}</small></span></div><span className={'document-state '+state}><i/>{action.label}</span><span className="case-doc-claims">{stale?(claims?'待更新':'—'):claims?`${confirmed} / ${claims} 项`:'—'}{!stale&&diagnostics>0&&<small className="warn">{diagnostics} 处待核范围</small>}</span><span className="case-doc-metric">{stale||!counts.total?'—':<><small>{counts.done}/{counts.total} 项</small><progress max={counts.total} value={counts.done} aria-label="本份文书复核进度"/></>}</span><div className="case-doc-actions"><Button primary={recommended} disabled={busy} onClick={()=>onDocument(document.id)}>{action.button}</Button><button type="button" className="icon-btn" disabled={busy} title="下载原件" aria-label={`下载 ${document.name} 原件`} onClick={()=>download(document)}><Icon name="download"/></button></div></article>;
          })}</div></>}
        {!shown.length&&<div className="case-document-empty"><Icon name={rows.length?'search':'file'} size={32}/><h3>{rows.length?'未找到匹配文书':'还没有待核文书'}</h3><p>{rows.length?'调整搜索词或文书状态筛选。':'通过上方批量入卷添加材料或待核 DOCX 文书。'}</p></div>}
      </section>
      <div className="workbench-panels"><section className="workbench-panel"><div className="between"><div><h2>证据材料</h2><p className="muted">{record.materials.length} 份材料 · {record.materials.filter(row=>row.requiresManualInput||row.unparsedRegions?.length).length} 份待补录</p></div><Button icon="file" disabled={busy} onClick={onMaterials}>整理材料</Button></div><div className="material-progress-summary">{record.materials.length>0&&<progress aria-label="材料解析进度" value={parsedMaterials} max={record.materials.length}/>}<p className="muted">{record.materials.length?`${parsedMaterials} / ${record.materials.length} 份已有解析结果`:'尚未入卷证据材料。'}</p></div></section>
      <section className="workbench-panel"><div className="between"><div><h2>补证与待重核</h2><p className="muted">{requestCount} 项补证待办</p></div>{rows.length>0&&<Button icon="clipboard" disabled={busy} onClick={onRequests}>查看待办</Button>}</div>{targets.some(row=>row.items.length)?<div className="workbench-risks">{[['conflict','证据冲突'],['missing','缺少必要依据'],['legal','法源待核'],['incomplete','核验未完成']].map(([key,label])=><span key={key}>{label} <b>{riskCounts[key]}</b> 项</span>)}</div>:<p className="muted">当前暂无核验结果。</p>}</section></div>
    </main>
    <BatchIntakeDialog open={intake} record={record} onSubmit={add} onClose={()=>setIntake(false)}/>
  </div>;
}
