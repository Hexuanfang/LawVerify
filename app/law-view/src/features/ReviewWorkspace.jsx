import {displayDateTime,displayMessageDates} from '../lib/date-input.js';
import {LegalSourceLink} from '../components/LegalSourceLink.jsx';
import { taskOverview } from '../lib/audit-tasks.js';
import { workingDocumentLabel } from '../lib/case-documents.js';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Button, FileBadge, Icon, Status } from '../components/ui.jsx';
import { SuperDocCanvas } from '../components/SuperDocCanvas.jsx';
import { useLocalFile } from '../lib/files.js';
import { closed, documentTaskLabel, statusLabels } from '../lib/review.js';
import { canResumeReview, claimDecisionCurrent, isReviewTarget, needsRevisionReview } from '../lib/harness.js';
import { reviewRunAction } from '../lib/review-run-action.js';
import { statuteRevision } from '../lib/review-findings.js';
import { supplementTaskState, supplementStates } from '../lib/supplement-tasks.js';
import { ReviewPanel } from './ReviewPanel.jsx';
import { isLegalKind } from '../lib/review-references.js';
import { pendingEditReview } from '../lib/claim-adjustment.js';
import { WorkflowShell } from '../components/WorkflowShell.jsx';
import { WorkflowSourceDrawer } from '../components/WorkflowSourceDrawer.jsx';
import { ClaimDirectory } from './ClaimDirectory.jsx';
import { FindingBadge } from './ReviewFindings.jsx';
import { activeDirectoryIndex, claimDirectory, rowClaimId, fragmentReviewId } from '../lib/claim-directory.js';

function statusText(item){
  if(item.id==='due'&&item.dateChecks&&!closed(item))return documentTaskLabel(item);
  if(item.id==='loss'&&item.linkedDate&&!closed(item))return '起算日已同步 · 计算依据待核';
  return statusLabels[item.status]||item.status;
}

function Editor({item,busy,error,onSave,onCancel,proposal}){
  const [text,setText]=useState(item.text),original=item.originalText||item.text;
  const input=useRef(null);
  useEffect(()=>{input.current?.focus({preventScroll:true});},[]);
  return <section className="inline-editor" aria-label="修订正文"><div className="workflow-title"><h2>修订正文 · {item.title}</h2><button className="link" disabled={busy} onClick={onCancel}>取消编辑</button></div>{proposal&&<div className="notice"><b>建议复核{proposal.label}</b><p>{proposal.text}</p><small>{proposal.authority} · {proposal.version}</small>{proposal.url&&<p><LegalSourceLink url={proposal.url}/></p>}<button type="button" className="link" disabled={busy||text!==item.text} onClick={()=>setText(proposal.revised)}>填入替代条文</button></div>}<textarea ref={input} aria-label="修订内容" rows={4} maxLength={Math.max(1500,item.text.length+1500)} disabled={busy} value={text} onChange={event=>setText(event.target.value)}/><div className="edit-diff"><b>修改预览</b><p><del>{item.text}</del></p><p><ins>{text}</ins></p></div>{error&&<p className="error" role="alert">{error}</p>}<div className="dialog-actions"><button className="link" onClick={()=>setText(original)} disabled={text===original||busy}>恢复初稿</button><Button primary data-review-primary disabled={busy||!text.trim()||text===item.text} onClick={()=>onSave(text)}>{busy?'正在保存…':'采纳修改'}</Button></div></section>;
}

function requestDescription(item){return item.reason|| (item.id==='due'?'实际收票凭证、签收主体及收票日期。':item.id==='loss'?'缺少付款记录、损失计算期间及计算依据。':'需补充对应事实的证明材料。');}

function Requests({record,onSupply,onTaskOpen,onTaskContinue,onReview,onRecheck,onAudit,canUseCloud}){
  const {audit,rows,legacy,missing,reviewCount,recheckCount}=taskOverview(record);
  const metrics=[
    ['待补证',missing.length+rows.filter(row=>row.state==='waiting').length+legacy.filter(row=>!row.supplement?.pending).length],
    ['待解析',rows.filter(row=>['parsing','scope'].includes(row.state)).length+legacy.filter(row=>row.supplement?.pending).length],
    ['待重核',recheckCount+rows.filter(row=>['recheck','restore'].includes(row.state)).length],
    ['待复核',reviewCount+rows.filter(row=>['location','review'].includes(row.state)).length],
    ['已处理',rows.filter(row=>row.state==='done').length]
  ];
  const changes=record.documents.filter(document=>pendingEditReview(record,document));
  return <div className="supplement-overview">
    <header className="heading"><div><h1>补证与待重核</h1><p>在当前案件中集中跟踪缺失凭证、材料到件及重核状态。</p></div></header>
    <div className="library-summary">{metrics.map(([label,count])=><span key={label}><b>{count}</b> {label}</span>)}</div>
    {audit.length>0&&<section className="panel" aria-label="独立审计任务">
      <header className="panel-head"><h2>独立审计任务</h2>
        <p>{audit.filter(row=>row.action==='REVIEW_CONFLICT').length} 项反证 · {audit.filter(row=>row.action==='SUPPLEMENT').length} 项待补证</p>
      </header>
      <div className="table-wrap"><table><thead><tr><th>主张</th><th>文书</th><th>核验结论</th><th>办理状态</th><th>下一步</th></tr></thead>
        <tbody>{audit.map(row=><tr key={row.id}>
          <td>{row.title}</td><td>{row.document.name||row.document.title}</td><td>{row.label}</td>
          <td>{row.stale?'证据或文书已更新':row.supplement?supplementStates[supplementTaskState(record,row.supplement)]:row.reviewed?'已登记复核意见':!row.claim?'待重新定位':row.action==='SUPPLEMENT'?'待补证':row.action==='REVERIFY'?'待重核':'待律师复核'}</td>
          <td><Button onClick={()=>onAudit(row)}>{row.stale||!row.claim?'查看文书':row.supplement?'查看补证':row.action==='SUPPLEMENT'?'补充凭证':row.action==='REVERIFY'?'定位重核':'定位复核'}</Button></td>
        </tr>)}</tbody></table></div>
    </section>}
    {(rows.length>0||legacy.length>0||!audit.length)&&<section className="panel"><header className="panel-head"><h2>补证清单</h2><p>每个待办关联当前文书及主张。</p></header>
      {rows.length||legacy.length?<div className="table-wrap"><table><thead><tr><th>缺证要求 / 主张</th><th>文书</th><th>到件材料</th><th>状态</th><th>下一步</th></tr></thead><tbody>
      {rows.map(({task,state})=><tr key={task.id}><td><b>{task.requirement}</b><p className="small-text">{task.title}</p></td><td>{record.documents.find(doc=>doc.id===task.documentId)?.name||'当前文书'}</td><td>{task.attachments.length?task.attachments.map(id=>{const material=record.materials.find(row=>row.id===id);return <div className="file" key={id}><FileBadge name={material?.name}/><span>{material?.name||'已登记凭证'}</span></div>;}):'尚未到件'}</td><td><span className={'status '+(state==='done'?'green':'amber')}>{supplementStates[state]}</span></td><td>
        {canUseCloud&&state==='recheck'&&<Button onClick={()=>onTaskContinue(task,true)}>本机重核</Button>}
        <Button onClick={()=>['waiting','done'].includes(state)?onTaskOpen(task):onTaskContinue(task)}>{state==='waiting'?'登记到件':state==='parsing'?'解析材料':state==='recheck'?'确认重核':state==='restore'?'查看核验准备':'定位主张'}</Button></td></tr>)}
      {legacy.map(row=><tr key={row.id}><td><b>{row.title}</b><p className="small-text">{requestDescription(row)}</p></td><td>{record.documents.find(doc=>doc.id===row.docId)?.name||'当前文书'}</td><td>{row.supplement?.title||'尚未到件'}</td><td><Status status={row.status}/></td><td><Button onClick={()=>onSupply(row)}>{row.supplement?.pending?'解析材料':'登记到件'}</Button></td></tr>)}
      </tbody></table></div>:<div className="empty supplement-empty"><Icon name="folder" size={30}/><h3>暂无补证待办</h3><p>在律师复核中点击补充凭证，可在此集中跟踪。</p><Button primary onClick={onReview}>进入复核</Button></div>}
    </section>}
    <section className="panel"><header className="panel-head"><h2>待确认的定向重核</h2><p>待处理范围已保存，可在此继续确认。</p></header>{changes.length?changes.map(document=><div className="report-row" key={document.id}><div><b>{document.name||document.title}</b><p>待确认当前工作稿的关联主张。</p></div><Button primary onClick={()=>onRecheck(document)}>继续确认</Button></div>):<p className="pad muted">其他待确认重核将在此显示。</p>}</section>
  </div>;
}

export function ReviewWorkspace({workflow,report,reportBusy,onCloseReport,record,selection,onCitation,onClaimPick,onDocumentPick,onPick,onLibrary,onCase,onMaterials,onReport,onStartReview,onClaimRecheck,preparationReady,onPreparation,notice,onDismissNotice,onUndo,supply,setSupply,editing,setEditing,busy,error,callbacks,roundEnd,reviewReset,onRecommended,roundAction,requestsOpen=false,onRequestsShown,initialSource,onSourceRestored,onFlowChange,onTaskOpen}){
  const doc=record.documents.find(row=>row.id===selection.documentId)||record.documents[0],scopeStale=doc?.evidenceScopeStale===true;
  const referenceOnly=doc&&!isReviewTarget(doc);
  const item=scopeStale||referenceOnly?null:record.items.find(row=>row.id===selection.itemId);
  const [filter,setFilter]=useState('pending'),[zoom,setZoom]=useState(100),[modal,setModal]=useState(''),[drawer,setDrawer]=useState(false),[mobile,setMobile]=useState('review'),[pages,setPages]=useState(0),[layout,setLayout]=useState('standard');
  const [showItemHistory,setShowItemHistory]=useState(false);
  useEffect(()=>{setShowItemHistory(false);},[selection.itemId,selection.citation,supply,editing]);
  const [directoryQuery,setDirectoryQuery]=useState(''),[type,setType]=useState('all'),[sort,setSort]=useState('risk');
  useEffect(()=>{if(reviewReset){setFilter('pending');setDirectoryQuery('');setType('all');setDrawer(false);setMobile('review');}},[reviewReset]);
  const [claimFocus,setClaimFocus]=useState(null),[claimDrafts,setClaimDrafts]=useState({}),[sourceRef,setSourceRef]=useState(initialSource||null),[locationRequest,setLocationRequest]=useState(0);
  useEffect(()=>{if(initialSource)onSourceRestored?.();},[initialSource,onSourceRestored]);
  const focus=claimFocus?.itemId===item?.id?claimFocus:null;
  const inspector=useRef(null);
  const {file,loading,error:loadError}=useLocalFile(doc,true);
  const items=useMemo(()=>scopeStale?[]:record.items.filter(row=>row.docId===doc?.id),[record.items,doc?.id,scopeStale]);
  const receipt=record.harnessReceipts?.[doc?.id],claims=(receipt?.claimReview?.checks||[]).filter(claim=>claim.fragment_id===item?.fragmentId);
  const fragmentOnly=selection.claimId===fragmentReviewId||selection.claimId==null&&claims.length>0&&claims.every(claim=>claimDecisionCurrent(receipt,claim));
  const activeClaim=fragmentOnly?null:claims.find(claim=>claim.check_id===selection.claimId)||claims.find(claim=>!claimDecisionCurrent(receipt,claim))||claims[0];
  const directory=useMemo(()=>claimDirectory(record,doc?.id,'doc',filter,directoryQuery,Boolean(onStartReview),{type,sort}),
    [record,doc?.id,'doc',filter,directoryQuery,Boolean(onStartReview),type,sort]);
  useEffect(()=>onFlowChange?.({mode:'doc',filter,query:directoryQuery,type,sort,native:Boolean(onStartReview)}),[filter,directoryQuery,type,sort,onStartReview,onFlowChange]);
  const scoped=directory.navigation;
  const selectedClaimId=fragmentOnly?fragmentReviewId:activeClaim?.check_id;
  const scopePosition=activeDirectoryIndex(scoped,item?.id,selectedClaimId);
  const selectedRow=directory.all.find(row=>row.item.id===item?.id&&rowClaimId(row)===(selectedClaimId??null));
  const decisionDone=selectedRow?.done??(item?closed(item):false);
  const inspectorStatus=selectedRow?({ok:'pass',error:'flagged',pending:'pending',warn:'review'})[selectedRow.state]:item?.status;
  useEffect(()=>{if(item&&scopePosition<0&&selection.claimId!=null){const row=directory.all.find(row=>row.item.id===item.id&&rowClaimId(row)===selectedClaimId);setFilter(row?.done?'all':'pending');setDirectoryQuery('');setType('all');}},[selection.itemId,selection.claimId,selection.documentId]);
  useEffect(()=>{if(requestsOpen){setModal('requests');onRequestsShown?.();}},[requestsOpen,onRequestsShown]);
  const revisionPending=Boolean(onStartReview&&!referenceOnly&&needsRevisionReview(record,doc));
  const resume=revisionPending||!scopeStale&&canResumeReview(record,doc);
  const canStartSelected=preparationReady||doc?.reviewContext?.confirmed===true&&doc.reviewContext.claimConfirmationPending!==true;
  const runAction=reviewRunAction({ready:canStartSelected,hasHistory:Boolean(receipt?.historyRunId),resume});
  const startCurrent=onStartReview&&doc&&!referenceOnly?()=>allowed()&&(canStartSelected?onStartReview(doc.id,runAction.forceFull):onPreparation(doc.reviewContext?.confirmed?3:2)):null;
  function allowed(){return !busy&&!reportBusy&&(!editing||window.confirm('当前正文修改尚未采纳，是否放弃这次修改？'));}
  function pickDocument(id){if(!allowed())return;setSourceRef(null);setClaimFocus(null);setFilter('pending');setDirectoryQuery('');setType('all');setPages(0);onDocumentPick(id);setDrawer(false);setMobile('review');}
  function pick(id,citation=null,claimId=null,showDoc=false){if(!allowed())return;setSourceRef(null);setClaimFocus(null);setLocationRequest(value=>value+1);if(!scoped.some(row=>row.item.id===id&&(claimId==null||rowClaimId(row)===claimId))){setFilter('all');setDirectoryQuery('');setType('all');}onPick(id,typeof citation==='string'?{kind:citation}:citation,claimId);setDrawer(false);setMobile(showDoc?'doc':'review');}
  function locateClaim(claim,showDoc=true){
    if(!claim){setClaimFocus(null);return;}
    const quotes=[...new Set((claim.anchors||[]).filter(anchor=>(!anchor.origin||anchor.origin==='WORKING_DOCUMENT')&&anchor.quote?.trim()).map(anchor=>anchor.quote))];
    if(!item||!quotes.length)return;
    setClaimFocus({itemId:item.id,quotes,status:'locating'});if(showDoc)setMobile('doc');
  }
  function openSource(ref){if(record.materials.some(material=>material.id===ref?.material))setSourceRef(ref);else onMaterials(ref);}
  function focusLocated(found){setClaimFocus(value=>value?{...value,status:found?'located':'unavailable'}:value);}
  function openAudit(row){
    if(!allowed())return;
    setModal('');
    if(row.stale||!row.claim){pickDocument(row.document.id);return;}
    if(row.supplement){onTaskOpen?.(row.supplement);return;}
    pick(row.item.id,null,row.claim.check_id);
    if(row.action==='SUPPLEMENT'&&!row.supplement)setSupply('new');
  }
  function supplyFor(row){setModal('');pick(row.id);setSupply(row.supplement?.pending?'pending':'new');}
  function go(offset){const row=scoped[scopePosition+offset];if(row)pick(row.item.id,row.ref?{kind:row.ref.kind,refId:row.ref.id}:null,rowClaimId(row));}
  function openSupply(value='new'){onCitation(null);setSupply(value==='pending'?'pending':'new');}
  function openEdit(){if(!item||busy)return;setSourceRef(null);onCitation(null);setEditing(true);setMobile('doc');}
  useEffect(()=>{
    if(report){setDrawer(false);setSourceRef(null);setMobile('review');setModal('');}
  },[Boolean(report)]);
  useEffect(()=>{if(inspector.current)inspector.current.scrollTop=0;},[item?.id,item?.step,activeClaim?.check_id,selection.citation,supply,roundEnd]);
  useEffect(()=>{if(activeClaim&&item&&!revisionPending){onClaimPick(activeClaim.check_id);locateClaim(activeClaim,false);}else setClaimFocus(null);},[item?.id,activeClaim?.check_id,revisionPending,locationRequest]);
  useEffect(()=>{
    const keydown=event=>{
      if(report||event.ctrlKey||event.metaKey||event.altKey||event.repeat||modal||busy||workflow.accountOpen||event.target.closest('input,textarea,select,[contenteditable=true]'))return;
      const inList=event.target.closest('.claim-directory-row,.review-directory-navigation button,.review-mobile-pagination button');
      if(event.target.closest('button')&&!(inList&&['ArrowDown','ArrowUp'].includes(event.key)))return;
      const key=event.key.toLowerCase();
      if(key==='arrowdown'||key==='arrowup'){event.preventDefault();go(key==='arrowdown'?1:-1);}
      else if(key==='r'){event.preventDefault();setSourceRef(null);onCitation(null);}
      else if(key==='escape'&&editing)setEditing(false);
      else if(!item||editing||supply||revisionPending)return;
      else if(key==='enter'){event.preventDefault();document.querySelector('.review-inspector [data-review-primary]')?.click();}
      else if(key===' '){event.preventDefault();const row=document.querySelector('.matrix-row-title[aria-expanded=true]')||document.querySelector('.matrix-row-title');row?.click();}
    };
    document.addEventListener('keydown',keydown);return()=>document.removeEventListener('keydown',keydown);
  });
  if(modal==='requests')return <WorkflowShell {...workflow} stage={0} onStage={stage=>stage===5?setModal(''):workflow.onStage(stage)} onLibrary={()=>allowed()&&onLibrary()} onCase={()=>allowed()&&onCase()} onMaterials={()=>allowed()&&onMaterials()} onReport={()=>allowed()&&onReport()} onDocumentPick={pickDocument} onRequests={null}>
    <main className="page supplements-page"><Requests record={record} canUseCloud={workflow.online} onAudit={openAudit} onSupply={supplyFor} onTaskOpen={task=>{setModal('');onTaskOpen?.(task);}} onTaskContinue={(task,localOnly)=>{setModal('');callbacks.onTaskContinue?.(task,localOnly);}} onReview={()=>setModal('')} onRecheck={document=>{setModal('');onDocumentPick(document.id);onPreparation?.(3);}}/></main>
  </WorkflowShell>;
  return <WorkflowShell {...workflow} stage={report?6:workflow.stage} busy={busy||reportBusy}
    onStage={stage=>report&&stage===5?onCloseReport():workflow.onStage(stage)} onLibrary={()=>allowed()&&onLibrary()} onCase={()=>allowed()&&onCase()} onMaterials={()=>allowed()&&onMaterials()} onReport={()=>allowed()&&onReport()} onDocumentPick={pickDocument} onRequests={()=>{if(allowed()){onCloseReport();setModal('requests');}}}>
    <div className={'review-frame doc-workspace review-workspace mobile-'+mobile+(report?' with-report':'')+(sourceRef?' source-open':'')} style={{'--detail-width':`${layout==='evidence'?435:365}px`}}>
    {drawer&&<button className="drawer-backdrop" aria-label="关闭目录" onClick={()=>setDrawer(false)}/>}
    <div className={'sidebar-holder review-side '+(drawer?'mobile-open':'')}><ClaimDirectory record={record} doc={doc} itemId={item?.id} claimId={selectedClaimId} onPick={(id,citation,claimId)=>pick(id,citation,claimId)} busy={busy} native={Boolean(onStartReview)} filter={filter} setFilter={setFilter} query={directoryQuery} setQuery={setDirectoryQuery} directory={directory} type={type} setType={setType} sort={sort} setSort={setSort} onPrevious={()=>go(-1)} onNext={()=>go(1)} previousDisabled={busy||scopePosition<=0} nextDisabled={busy||scopePosition>=scoped.length-1}/></div>
    <header className="review-top"><div className="workflow-review-title"><button className="icon-btn mobile-only" onClick={()=>setDrawer(value=>!value)} aria-label="打开目录"><Icon name="menu"/></button><div><h1>律师复核</h1><p>{receipt?.historyRunId?'本轮核验结果 · ':''}{receipt?.claimReview?.checks?.length?`${receipt.claimReview.checks.filter(claim=>claimDecisionCurrent(receipt,claim)).length} / ${receipt.claimReview.checks.length} 项核验已确认`:'按正文核验事项复核'} {notice&&!notice.returnId&&!notice.undoable&&<span className="workflow-inline-notice" role="status" title={notice.message}>{notice.message}</span>}</p></div></div><nav className="review-mobile-tabs" aria-label="复核工作区"><button type="button" aria-label="打开目录" aria-pressed={drawer} onClick={()=>setDrawer(value=>!value)}>复核清单</button><button type="button" aria-label="返回正文" aria-pressed={!drawer&&mobile==='doc'} onClick={()=>{setDrawer(false);setMobile('doc');}}>文书原文</button><button type="button" aria-label="查看核验详情" aria-pressed={!drawer&&mobile==='review'} onClick={()=>{setDrawer(false);setMobile('review');}}>{report?'核验报告':'证据与处理'}</button></nav></header>
    <main className="document-pane doc-area"><header className="document-toolbar doc-toolbar"><div className="document-toolbar-title"><h2 title={doc&&workingDocumentLabel(doc)}><Icon name="file" size={15}/>{doc?workingDocumentLabel(doc):'工作稿原文'}</h2></div><div className="top-actions"><button className="icon-btn" aria-label="缩小字号" disabled={zoom<=80} onClick={()=>setZoom(value=>Math.max(80,value-10))}><Icon name="minus"/></button><button className="link zoom-value" onClick={()=>setZoom(100)}>{zoom}%</button><button className="icon-btn" aria-label="放大字号" disabled={zoom>=140} onClick={()=>setZoom(value=>Math.min(140,value+10))}><Icon name="plus"/></button>{focus?.status==='located'&&<button type="button" className="link workflow-located" aria-label="清除主张原文定位" title="已定位主张原文，点击清除" onClick={()=>setClaimFocus(null)}><Icon name="check" size={13}/><span>已定位原文</span></button>}</div></header>
      {focus&&focus.status!=='located'&&<div className="claim-focus-notice between" role="status"><span><Icon name={focus.status==='located'?'check':'file'} size={15}/>{focus.status==='located'?'已定位主张原文':focus.status==='unavailable'?'主张原文无法唯一定位，请核对当前段落。':'正在定位主张原文…'}</span><button className="icon-btn" aria-label="清除主张原文定位" onClick={()=>setClaimFocus(null)}><Icon name="close" size={15}/></button></div>}
      {scopeStale&&<div className="notice" role="status">证据检索范围已变化，请重新核验后查看和确认引用。</div>}
      {onStartReview&&workflow.canUseCloud&&!scopeStale&&!revisionPending&&!resume&&receipt?.historyRunId&&
        receipt.coverage?.status==='COMPLETE'&&receipt.claimReview?.checks?.some(row=>row.status==='NEEDS_REVIEW')&&
        <div className="notice between"><span>按已保存的引文和当前规则重新审计，使用 0 积分。</span>
          <Button disabled={busy||editing} onClick={()=>onStartReview(doc.id,false,{auditOnly:true})}>本地重审</Button></div>}
      {revisionPending&&<div className="notice" role="status">{doc?.claimEdits&&doc.reviewContext?.claimConfirmationPending?'主张调整待批准，此前结果暂供查阅。':doc?.claimEdits&&receipt?.claimReview?.binding?.edit_digest!==doc.claimEdits.digest?'主张调整待定向重核，此前结果暂供查阅。':'工作稿已修订，等待当前版本核验。此前结果暂供查阅。'}</div>}
      {notice&&(notice.returnId||notice.undoable)&&<div className="notice between" role="status"><span>{notice.message}</span><span className="top-actions">{notice.returnId&&<button className="link" onClick={()=>pick(notice.returnId)}>返回待办</button>}{notice.undoable&&<button className="link" onClick={onUndo}>撤销</button>}<button className="icon-btn" aria-label="关闭提示" onClick={onDismissNotice}><Icon name="close" size={15}/></button></span></div>}
      {notice&&!notice.returnId&&!notice.undoable&&<div className="review-desktop-notice" role="status">{notice.message}</div>}
      <div className="document-scroll doc-scroll">{doc?<>{loading&&<p className="empty">正在读取原件…</p>}{loadError&&<p className="error">{loadError}</p>}{file&&<SuperDocCanvas key={doc.id+':'+(doc.workingFileId||'original')} file={file} items={items} activeId={item?.id} activeCitation={selection.citation} locationRequest={locationRequest} focusText={focus?.quotes} focusTone={activeClaim&&claimDecisionCurrent(receipt,activeClaim)?'green':activeClaim?.status==='CONTRADICTED'?'red':'amber'} onFocusLocated={focusLocated} showReferences zoom={zoom===100?null:zoom} onPick={pick} onPages={setPages}/>}</>:<div className="empty centered"><Icon name="file" size={42}/><h2>导入待核文书</h2><p>{onStartReview?'选择 DOCX 原件后自动完成核验准备。':'请先入卷待核文书。'}</p><Button primary onClick={()=>allowed()&&onCase()}>返回案件工作台</Button></div>}
      </div>{editing&&item&&<Editor key={item.id} item={item} busy={busy} error={error} proposal={revisionPending?null:statuteRevision(item)} onSave={callbacks.onEditSave} onCancel={()=>setEditing(false)}/>}
      <footer className="document-footer docfoot"><span>{referenceOnly?'专项对照文书':pages?`${pages} 页 · 原格式预览`:'原文件保留'}</span><div className="layout-controls" role="group" aria-label="复核布局"><button className={layout==='standard'?'small active':'small'} aria-pressed={layout==='standard'} onClick={()=>setLayout('standard')}>标准布局</button><button className={layout==='evidence'?'small active':'small'} aria-pressed={layout==='evidence'} onClick={()=>setLayout('evidence')}>宽证据栏</button></div></footer>
      <button className="mobile-review-link" onClick={()=>setMobile('review')}>{report?'查看报告':'查看核验详情'} <Icon name="right"/></button>
    </main>
    {report&&<aside className="review-inspector report-inspector">{report}</aside>}
    <aside className="review-inspector evidence-side" hidden={Boolean(report)}>
      <header className="inspector-heading side-head claim-finding-heading">
        <div className="between">
          <small>{item?.section||'当前复核事项'}</small>
          <div className="scene-verdict">
            {item&&(selectedRow?.systemCategory?<FindingBadge label={selectedRow.statusLabel} category={selectedRow.systemCategory}/>:<Status status={inspectorStatus} label={selectedRow?.label||statusText(item)}/>)}
            {decisionDone&&<span className="status green">律师已处理</span>}
          </div>
        </div>
        {item&&<h2>{selectedRow?.title||item.title}</h2>}
        <div className="top-actions review-mobile-pagination">
          <button className="link mobile-only" onClick={()=>setMobile('doc')}>返回正文</button>
          <button className="icon-btn" aria-label="上一条主张" disabled={busy||scopePosition<=0} onClick={()=>go(-1)}><Icon name="left"/></button>
          <span>{scopePosition<0?'—':scopePosition+1} / {scoped.length}</span>
          <button className="icon-btn" aria-label="下一条主张" disabled={busy||scopePosition>=scoped.length-1} onClick={()=>go(1)}><Icon name="right"/></button>
        </div>
      </header>
      {item&&!supply&&!editing&&<div className="tabs finding-tabs" role="group" aria-label="当前主张详情">
        <button className={!showItemHistory&&!isLegalKind(selection.citation?.kind)?'active':''} onClick={()=>{setShowItemHistory(false);onCitation(null);}}>证据与反证</button>
        <button className={!showItemHistory&&isLegalKind(selection.citation?.kind)?'active':''} onClick={()=>{setShowItemHistory(false);onCitation({kind:item.refs.some(ref=>ref.kind==='law')?'law':'case'});}}>法源</button>
        <button className={showItemHistory?'active':''} onClick={()=>setShowItemHistory(true)}>处理记录</button>
      </div>}
      <div ref={inspector} className="inspector-scroll">{showItemHistory&&item&&!supply&&!editing?<section className="pad finding-history"><h3>当前处理记录</h3>{item.reason&&<p>{displayMessageDates(item.reason)}</p>}{item.note&&<p>备注 · {item.note}</p>}{(record.history||[]).filter(entry=>entry.itemId===item.id).map((entry,index)=><div className="list-row" key={index}><div><small>{displayDateTime(entry.time)}</small><p>{displayMessageDates(entry.message)}</p></div></div>)}{!(record.history||[]).some(entry=>entry.itemId===item.id)&&<p className="muted">当前主张尚无操作记录。</p>}<Button onClick={()=>setShowItemHistory(false)}>返回当前核验</Button></section>:referenceOnly?<section className="inspector-empty"><Icon name="file" size={30}/><h2>专项对照文书</h2><p>当前文书已确认为历史或对方文书，可供本案专项原文对照。</p>{onPreparation&&<Button primary onClick={()=>onPreparation(2)}>调整文书用途</Button>}</section>:
        <ReviewPanel canUseCloud={workflow.canUseCloud} key={`${item?.id||'empty'}:${item?.step||''}:${item?.status||''}`} record={record} item={item} citation={selection.citation} supply={supply} editing={editing} busy={busy} error={error} onSource={openSource} activeClaimId={activeClaim?.check_id} fragmentOnly={fragmentOnly} onClaimDraft={(key,value)=>setClaimDrafts(previous=>({...previous,[key]:value}))} claimDrafts={claimDrafts} onRelatedClaim={claim=>{const target=record.items.find(row=>row.docId===doc?.id&&row.fragmentId===claim.fragment_id);if(target)pick(target.id,null,claim.check_id);}} onLocateClaim={locateClaim} onPrepareClaims={onPreparation?()=>allowed()&&onPreparation(3,doc.id):null} onClaimRecheck={onClaimRecheck?(claim,intent)=>onClaimRecheck(doc,[{checkId:claim.check_id,binding:claim.binding}],{intent}):null} onCitation={onCitation} onSupply={openSupply} onSupplyCancel={()=>setSupply('')} onEdit={openEdit} onNext={scopePosition>=0&&scopePosition<scoped.length-1?()=>go(1):null} onReport={onReport} onRecommended={onRecommended} roundEnd={roundEnd} roundAction={roundAction} needsClaimReview={selectedRow?.needsClaimReview} claimReviewReason={selectedRow?.claimReviewReason} onContinue={resume&&canStartSelected?startCurrent:null} onStartReview={startCurrent} preparationReady={canStartSelected} revisionPending={revisionPending} {...callbacks}/>}</div></aside>
    {sourceRef&&<WorkflowSourceDrawer key={sourceRef.material+':'+(sourceRef.page||'unknown')} material={record.materials.find(material=>material.id===sourceRef.material)} quote={sourceRef.quote} page={sourceRef.page??null} onClose={()=>setSourceRef(null)} onManage={ref=>onMaterials(ref)}/> }
  </div></WorkflowShell>;
}
