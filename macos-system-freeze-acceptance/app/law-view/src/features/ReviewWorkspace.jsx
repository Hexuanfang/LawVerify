import { useEffect, useMemo, useRef, useState } from 'react';
import { Button, FileBadge, Icon, Modal, Status } from '../components/ui.jsx';
import { SuperDocCanvas } from '../components/SuperDocCanvas.jsx';
import { useLocalFile, loadFile, downloadFile } from '../lib/files.js';
import { closed, documentTaskLabel, statusLabels, needsSupply, referenceMark } from '../lib/review.js';
import { canResumeReview, claimDecisionCurrent, isReviewTarget, needsRevisionReview } from '../lib/harness.js';
import { reviewRunAction } from '../lib/review-run-action.js';
import { supplementTaskState, supplementStates } from '../lib/supplement-tasks.js';
import { ReviewPanel } from './ReviewPanel.jsx';
import { WorkflowShell, WorkflowResizeHandle } from '../components/WorkflowShell.jsx';
import { WorkflowSourceDrawer } from '../components/WorkflowSourceDrawer.jsx';
import { ClaimDirectory } from './ClaimDirectory.jsx';
import { activeDirectoryIndex, claimDirectory, nextRiskRow, rowClaimId, fragmentReviewId } from '../lib/claim-directory.js';

function statusText(item){
  if(item.id==='due'&&item.dateChecks&&!closed(item))return documentTaskLabel(item);
  if(item.id==='loss'&&item.linkedDate&&!closed(item))return '起算日已同步 · 计算依据待核';
  return statusLabels[item.status]||item.status;
}

function Editor({item,busy,error,onSave,onCancel}){
  const [text,setText]=useState(item.text),original=item.originalText||item.text;
  const input=useRef(null);
  useEffect(()=>{input.current?.focus({preventScroll:true});},[]);
  return <section className="inline-editor" aria-label="修订正文"><div className="workflow-title"><h2>修订正文 · {item.title}</h2><button className="link" disabled={busy} onClick={onCancel}>取消编辑</button></div><textarea ref={input} aria-label="修订内容" rows={4} maxLength={Math.max(1500,item.text.length+1500)} disabled={busy} value={text} onChange={event=>setText(event.target.value)}/><div className="edit-diff"><b>修改预览</b><p><del>{item.text}</del></p><p><ins>{text}</ins></p></div>{error&&<p className="error" role="alert">{error}</p>}<div className="dialog-actions"><button className="link" onClick={()=>setText(original)} disabled={text===original||busy}>恢复初稿</button><Button primary data-review-primary disabled={busy||!text.trim()||text===item.text} onClick={()=>onSave(text)}>{busy?'正在保存…':'采纳修改'}</Button></div></section>;
}

function ReviewRecords({record,onPick}){
  const [tab,setTab]=useState('current'),[filter,setFilter]=useState('all');
  const rows=record.items.filter(row=>filter==='all'||(filter==='done'?closed(row):filter==='pending'?row.status==='pending':!closed(row)&&row.status!=='pending'));
  return <><div className="record-tabs"><button className={tab==='current'?'active':''} onClick={()=>setTab('current')}>当前结论</button><button className={tab==='history'?'active':''} onClick={()=>setTab('history')}>操作历史 {record.history?.length||0}</button></div>
    {tab==='history'?<div className="history-list">{record.history?.map((row,index)=><div key={index}><div className="between"><button className="link" disabled={!row.itemId} onClick={()=>onPick(row.itemId)}>{record.items.find(item=>item.id===row.itemId)?.title||'案卷记录'}</button><small>{row.time}</small></div><p>{row.message}</p></div>)}{!record.history?.length&&<p className="empty">尚无核验记录。</p>}</div>:<><div className="record-tabs">{[['all','全部'],['done','已完成'],['issues','待处理'],['pending','待核验']].map(([value,label])=><button key={value} className={filter===value?'active':''} onClick={()=>setFilter(value)}>{label}</button>)}</div>{rows.map(row=><button className="record-row" key={row.id} onClick={()=>onPick(row.id)}><div><b>{row.title}</b><p>{row.refs.map(ref=>`${ref.position||ref.title||'引用'} · ${referenceMark(row,ref)||'待核对'}`).join('、')}</p>{row.reason&&<p>{row.reason}</p>}{row.note&&<p>备注 · {row.note}</p>}{row.supplement&&<p>补证 · {row.supplement.title}</p>}</div><Status status={row.status}/></button>)}{!rows.length&&<p className="empty">当前没有该状态的主张。</p>}</>}
  </>;
}

function requestDescription(item){return item.reason|| (item.id==='due'?'实际收票凭证、签收主体及收票日期。':item.id==='loss'?'缺少付款记录、损失计算期间及计算依据。':'需补充对应事实的证明材料。');}

function Requests({record,onPick,onSupply,onTaskOpen,onTaskContinue}){
  const tasks=record.supplementTasks||[];
  const [taskFilter,setTaskFilter]=useState('pending');
  const list=record.items.filter(row=>needsSupply(row)&&!tasks.some(task=>task.documentId===row.docId&&task.fragmentId===row.fragmentId));
  const taskRows=tasks.map(task=>({task,state:supplementTaskState(record,task)}));
  const activeTasks=taskRows.filter(row=>row.state!=='done').map(row=>row.task);
  const metrics=[['待补证',taskRows.filter(row=>row.state==='waiting').length+list.filter(row=>!row.supplement?.pending).length],['待解析或纳入',taskRows.filter(row=>['parsing','scope'].includes(row.state)).length+list.filter(row=>row.supplement?.pending).length],['待重核',taskRows.filter(row=>row.state==='recheck').length],['待定位或复核',taskRows.filter(row=>['location','review'].includes(row.state)).length],['已处理',taskRows.filter(row=>row.state==='done').length]];
  const shownTasks=taskRows.filter(({state})=>taskFilter==='all'||(taskFilter==='done')===(state==='done'));
  const shownLegacy=taskFilter==='done'?[]:list;
  const clientList=[...activeTasks.filter(task=>supplementTaskState(record,task)==='waiting').map(task=>({title:task.title,reason:task.requirement})),...list.filter(row=>!row.supplement?.pending)];
  const exportList=[...activeTasks.map(task=>({title:task.title,reason:`${task.requirement} · ${supplementStates[supplementTaskState(record,task)]}`})),...list];
  const [client,setClient]=useState(false),[text,setText]=useState(''),[feedback,setFeedback]=useState('');
  const valueFor=rows=>`${record.title} · 补证清单\n\n${rows.map((row,index)=>`${index+1}. ${row.title}\n${requestDescription(row)}`).join('\n\n')}`;
  function download(value,name){downloadFile(new File([value],name,{type:'text/plain;charset=utf-8'}),name);}
  async function copy(){try{await navigator.clipboard.writeText(text);setFeedback('已复制到剪贴板。');}catch{const box=document.querySelector('#client-note');box?.focus();box?.select();setFeedback(document.execCommand('copy')?'已复制。':'请手动复制已选中的文本。');}}
  if(client)return <><p className="muted">向当事人说明所需材料，可在下方调整表述。</p><textarea className="client-note" id="client-note" aria-label="当事人版清单" rows={9} value={text} onChange={event=>setText(event.target.value)}/><div className="dialog-actions"><button className="link" onClick={()=>setClient(false)}>返回律师版</button><Button onClick={()=>download(text,'当事人补证清单.txt')}>下载文本</Button><Button primary onClick={copy}>复制内容</Button></div><p role="status" className="muted">{feedback}</p></>;
  return <div className="supplement-overview"><div className="between supplement-overview-heading"><div><h2>补证与待重核</h2><p className="muted">在当前案件中跟踪缺失凭证、材料到件及重核状态。</p></div><div className="top-actions"><Button disabled={!clientList.length} onClick={()=>{setText(valueFor(clientList));setClient(true);}}>当事人版</Button><Button disabled={!exportList.length} icon="download" onClick={()=>download(valueFor(exportList),'补证清单.txt')}>导出清单</Button></div></div>
    <div className="supplement-metrics" aria-label="补证办理状态">{metrics.map(([label,count])=><div key={label}><b>{count}</b><span>{label}</span></div>)}</div>
    <section className="supplement-table" aria-label="补证待办清单"><div className="supplement-table-title"><div><h3>补证清单</h3><p className="muted">共 {activeTasks.length+list.length} 项待办理</p></div><div className="claim-directory-filters" role="group" aria-label="补证状态筛选">{[['pending','待办理'],['done','已完成'],['all','全部']].map(([value,label])=><button key={value} aria-pressed={taskFilter===value} onClick={()=>setTaskFilter(value)}>{label}</button>)}</div></div>
      <div className="supplement-table-columns"><span>缺证要求 / 主张</span><span>文书</span><span>到件材料</span><span>状态</span><span>下一步</span></div>
      {shownTasks.map(({task,state})=><article className="supplement-table-row" key={task.id}><div><b>{task.requirement}</b><p className="muted">{task.title}</p></div><div>{record.documents.find(doc=>doc.id===task.documentId)?.title||'当前文书'}</div><div className="supplement-attachments">{task.attachments.length?task.attachments.map(id=>{const material=record.materials.find(row=>row.id===id);return <div key={id}><FileBadge name={material?.name||material?.title}/><span>{material?.title||material?.name||'已登记凭证'}</span></div>;}):<span className="muted">尚未到件</span>}<small className="muted">{task.attachments.length} 份凭证 · {task.history.length} 条处理记录</small></div><span className={'workflow-tag '+(state==='done'?'success':'warning')}>{supplementStates[state]}</span><div className="supplement-actions"><Button onClick={()=>onTaskOpen(task)}>{state==='done'?'查看或追加凭证':'补充凭证'}</Button>{!['waiting','done'].includes(state)&&<Button primary onClick={()=>onTaskContinue(task)}>继续处理</Button>}</div></article>)}
      {shownLegacy.map(row=><article className="supplement-table-row" key={row.id}><div><b>{row.id==='due'?'实际收票凭证':row.title}</b><p>{requestDescription(row)}</p>{row.id==='due'&&<div className="request-related"><button className="link" onClick={()=>onPick(row.id,{kind:'all',point:1})}>付款到期日</button><button className="link" onClick={()=>onPick(row.id,{kind:'all',point:2})}>损失起算日</button></div>}</div><div>{record.documents.find(doc=>doc.id===row.docId)?.title||'当前文书'}</div><div>{row.supplement?.title||'尚未到件'}</div><Status status={row.status}/><div className="supplement-actions"><Button onClick={()=>onSupply(row)}>{row.supplement?.pending?'补录原文':row.id==='due'?'登记新回执':'登记补充材料'}</Button></div></article>)}
      {!shownLegacy.length&&!shownTasks.length&&<p className="empty">当前筛选范围没有补证事项。</p>}
    </section></div>;
}

export function ReviewWorkspace({workflow,record,selection,onCitation,onClaimPick,onDocumentPick,onPick,onLibrary,onCase,onMaterials,onReport,onImportResult,onStartReview,onClaimRecheck,preparationReady,onPreparation,notice,onDismissNotice,onUndo,saved,supply,setSupply,editing,setEditing,busy,error,callbacks,roundEnd,reviewReset,onRecommended,roundAction,requestsOpen=false,onRequestsShown,initialSource,onSourceRestored,onFlowChange,onTaskOpen}){
  const doc=record.documents.find(row=>row.id===selection.documentId)||record.documents[0],scopeStale=doc?.evidenceScopeStale===true;
  const referenceOnly=doc&&!isReviewTarget(doc);
  const item=scopeStale||referenceOnly?null:record.items.find(row=>row.id===selection.itemId);
  const [mode,setMode]=useState('doc'),[filter,setFilter]=useState('pending'),[zoom,setZoom]=useState(100),[showRefs,setShowRefs]=useState(true),[modal,setModal]=useState(''),[drawer,setDrawer]=useState(false),[mobile,setMobile]=useState('review'),[pages,setPages]=useState(0);
  const [directoryQuery,setDirectoryQuery]=useState(''),[type,setType]=useState('all'),[sort,setSort]=useState('risk');
  useEffect(()=>{if(reviewReset){setMode('doc');setFilter('pending');setDirectoryQuery('');setType('all');setDrawer(false);setMobile('review');}},[reviewReset]);
  const [claimFocus,setClaimFocus]=useState(null),[claimDrafts,setClaimDrafts]=useState({}),[sourceRef,setSourceRef]=useState(initialSource||null),[detailWidth,setDetailWidth]=useState(365),[locationRequest,setLocationRequest]=useState(0);
  useEffect(()=>{if(initialSource)onSourceRestored?.();},[initialSource,onSourceRestored]);
  const focus=claimFocus?.itemId===item?.id?claimFocus:null;
  const resultInput=useRef(null),inspector=useRef(null);
  const {file,loading,error:loadError}=useLocalFile(doc,true);
  const items=useMemo(()=>scopeStale?[]:record.items.filter(row=>row.docId===doc?.id),[record.items,doc?.id,scopeStale]);
  const receipt=record.harnessReceipts?.[doc?.id],claims=(receipt?.claimReview?.checks||[]).filter(claim=>claim.fragment_id===item?.fragmentId);
  const fragmentOnly=selection.claimId===fragmentReviewId||selection.claimId==null&&claims.length>0&&claims.every(claim=>claimDecisionCurrent(receipt,claim));
  const activeClaim=fragmentOnly?null:claims.find(claim=>claim.check_id===selection.claimId)||claims.find(claim=>!claimDecisionCurrent(receipt,claim))||claims[0];
  const directory=useMemo(()=>claimDirectory(record,doc?.id,mode,filter,directoryQuery,Boolean(onStartReview),{type,sort}),
    [record,doc?.id,mode,filter,directoryQuery,Boolean(onStartReview),type,sort]);
  useEffect(()=>onFlowChange?.({mode,filter,query:directoryQuery,type,sort,native:Boolean(onStartReview)}),[mode,filter,directoryQuery,type,sort,onStartReview,onFlowChange]);
  const scoped=directory.navigation;
  const selectedClaimId=fragmentOnly?fragmentReviewId:activeClaim?.check_id;
  const scopePosition=activeDirectoryIndex(scoped,item?.id,selectedClaimId);
  const selectedRow=directory.all.find(row=>row.item.id===item?.id&&rowClaimId(row)===selectedClaimId);
  const inspectorStatus=selectedRow?({ok:'pass',error:'flagged',pending:'pending',warn:'review'})[selectedRow.state]:item?.status;
  useEffect(()=>{if(item&&scopePosition<0&&selection.claimId!=null){const row=directory.all.find(row=>row.item.id===item.id&&rowClaimId(row)===selectedClaimId);setFilter(row?.done?'all':'pending');setDirectoryQuery('');setType('all');if(mode==='material')setMode('doc');}},[selection.itemId,selection.claimId,selection.documentId]);
  useEffect(()=>{if(requestsOpen){setModal('requests');onRequestsShown?.();}},[requestsOpen,onRequestsShown]);
  const revisionPending=Boolean(onStartReview&&!referenceOnly&&needsRevisionReview(record,doc));
  const resume=revisionPending||!scopeStale&&canResumeReview(record,doc);
  const canStartSelected=preparationReady||doc?.reviewContext?.confirmed===true&&doc.reviewContext.claimConfirmationPending!==true;
  const runAction=reviewRunAction({ready:canStartSelected,hasHistory:Boolean(receipt?.historyRunId),resume});
  const startCurrent=onStartReview&&doc&&!referenceOnly?()=>allowed()&&(canStartSelected?onStartReview(doc.id,runAction.forceFull):onPreparation(doc.reviewContext?.confirmed?3:2)):null;
  function allowed(){return !busy&&(!editing||window.confirm('当前正文修改尚未采纳，是否放弃这次修改？'));}
  function pickDocument(id){if(!allowed())return;setSourceRef(null);setClaimFocus(null);setFilter('pending');setDirectoryQuery('');setType('all');setMode('doc');setPages(0);onDocumentPick(id);setDrawer(false);setMobile('review');}
  function pick(id,citation=null,claimId=null,showDoc=false){if(!allowed())return;setSourceRef(null);setClaimFocus(null);setLocationRequest(value=>value+1);if(!scoped.some(row=>row.item.id===id&&(claimId==null||rowClaimId(row)===claimId))){setFilter('all');setDirectoryQuery('');setType('all');if(mode==='material')setMode('doc');}onPick(id,typeof citation==='string'?{kind:citation}:citation,claimId);setDrawer(false);setMobile(showDoc?'doc':'review');}
  function locateClaim(claim,showDoc=true){
    if(!claim){setClaimFocus(null);return;}
    const quotes=[...new Set((claim.anchors||[]).filter(anchor=>(!anchor.origin||anchor.origin==='WORKING_DOCUMENT')&&anchor.quote?.trim()).map(anchor=>anchor.quote))];
    if(!item||!quotes.length)return;
    setClaimFocus({itemId:item.id,quotes,status:'locating'});if(showDoc)setMobile('doc');
  }
  function openSource(ref){if(record.materials.some(material=>material.id===ref?.material))setSourceRef(ref);else onMaterials(ref);}
  function focusLocated(found){setClaimFocus(value=>value?{...value,status:found?'located':'unavailable'}:value);}
  function modalPick(id,citation){setModal('');pick(id,citation);}
  function supplyFor(row){setModal('');pick(row.id);setSupply(row.supplement?.pending?'pending':'new');}
  function go(offset){const row=scoped[scopePosition+offset];if(row)pick(row.item.id,row.ref?{kind:row.ref.kind,refId:row.ref.id}:null,rowClaimId(row));}
  function nextGap(){const row=nextRiskRow(directory.risks,item?.id,activeClaim?.check_id);if(row)pick(row.item.id,null,rowClaimId(row));}
  function openSupply(value='new'){onCitation(null);setSupply(value==='pending'?'pending':'new');}
  function openEdit(){if(!item||busy)return;setSourceRef(null);onCitation(null);setEditing(true);setMobile('doc');}
  useEffect(()=>{if(inspector.current)inspector.current.scrollTop=0;},[item?.id,item?.step,activeClaim?.check_id,selection.citation,supply,roundEnd]);
  useEffect(()=>{if(activeClaim&&item&&!revisionPending){onClaimPick(activeClaim.check_id);locateClaim(activeClaim,false);}else setClaimFocus(null);},[item?.id,activeClaim?.check_id,revisionPending,locationRequest]);
  useEffect(()=>{
    const keydown=event=>{
      if(event.ctrlKey||event.metaKey||event.altKey||event.repeat||modal||busy||workflow.accountOpen||event.target.closest('input,textarea,select,[contenteditable=true],button'))return;
      const key=event.key.toLowerCase();
      if(key==='j'||key==='k'){event.preventDefault();go(key==='j'?1:-1);}
      else if(key==='escape'&&editing)setEditing(false);
      else if(!item||editing||supply||revisionPending||item.id==='due'&&!closed(item))return;
      else if(key==='s'){event.preventDefault();callbacks.onSkip();}
      else if(key==='d'){event.preventDefault();callbacks.onFlag();}
      else if(key==='e'){event.preventDefault();openEdit();}
      else if(key==='b'&&needsSupply(item)){event.preventDefault();callbacks.onPause(item.reason||'需补充相应材料。');}
      else if(key==='enter'&&item.status==='pending'&&!['loss','analogy'].includes(item.id)){event.preventDefault();document.querySelector('.review-inspector [data-review-primary]')?.click();}
      else if(key===' '){event.preventDefault();const row=document.querySelector('.matrix-row-title[aria-expanded=true]')||document.querySelector('.matrix-row-title');row?.click();}
    };
    document.addEventListener('keydown',keydown);return()=>document.removeEventListener('keydown',keydown);
  });
  async function originalFile(){if(doc)try{downloadFile(await loadFile(doc),doc.name);}catch(issue){window.alert(issue.message);}}
  const help=<><h3>连续核验</h3><p>点击正文或三类引用标签，即可查看当前句的出处。上一条、下一条及 J / K 按当前目录的搜索和筛选结果定位。</p><h3>快捷键</h3><p>J / K　下一条 / 上一条<br/>Enter　当前普通核验主操作<br/>B　待补证并下一条<br/>D　标记存疑并下一条<br/>S　暂时跳过<br/>E　修改正文<br/>空格　展开或收起引用<br/>Esc　取消编辑或关闭弹窗</p><p className="muted">指定引导步骤需完成当前事实或日期核验后才能继续。</p></>;
  return <WorkflowShell {...workflow} onLibrary={()=>allowed()&&onLibrary()} onCase={()=>allowed()&&onCase()} onMaterials={()=>allowed()&&onMaterials()} onReport={()=>allowed()&&onReport()} onDocumentPick={pickDocument} onRequests={()=>allowed()&&setModal('requests')} actions={<Button className="workflow-records" onClick={()=>setModal('history')}>核验记录</Button>}>
    <div className={'review-frame mobile-'+mobile+(sourceRef?' source-open':'')} style={{'--detail-width':`${detailWidth}px`}}>
    {drawer&&<button className="drawer-backdrop" aria-label="关闭目录" onClick={()=>setDrawer(false)}/>}
    <div className={'sidebar-holder '+(drawer?'mobile-open':'')}><ClaimDirectory record={record} doc={doc} itemId={item?.id} claimId={selectedClaimId} onPick={(id,citation,claimId)=>pick(id,citation,claimId)} onNextRisk={directory.risks.length?nextGap:undefined} busy={busy} native={Boolean(onStartReview)} mode={mode} setMode={setMode} filter={filter} setFilter={setFilter} query={directoryQuery} setQuery={setDirectoryQuery} directory={directory} type={type} setType={setType} sort={sort} setSort={setSort} onPrevious={()=>go(-1)} onNext={()=>go(1)} previousDisabled={busy||scopePosition<=0} nextDisabled={busy||scopePosition>=scoped.length-1} onHelp={()=>setModal('help')}/></div>
    <header className="review-top"><div className="workflow-review-title"><button className="icon-btn mobile-only" onClick={()=>setDrawer(value=>!value)} aria-label="打开目录"><Icon name="menu"/></button><div><h1>{workflow.mode==='guided'?'引导复核':'律师逐主张复核'}</h1><p>{receipt?.historyRunId?'本轮核验结果 · ':''}{receipt?.claimReview?.checks?.length?`${receipt.claimReview.checks.filter(claim=>claimDecisionCurrent(receipt,claim)).length} / ${receipt.claimReview.checks.length} 项已确认`:'按正文核验事项复核'} {notice&&!notice.returnId&&!notice.undoable&&<span className="workflow-inline-notice" role="status" title={notice.message}>{notice.message}</span>}</p></div></div><div className="top-actions"><Button icon="issue" className="next-gap" disabled={busy||!directory.risks.length} onClick={nextGap}>下一疑点</Button></div><nav className="review-mobile-tabs" aria-label="复核工作区"><button type="button" aria-label="打开目录" aria-pressed={drawer} onClick={()=>setDrawer(value=>!value)}>复核清单</button><button type="button" aria-label="返回正文" aria-pressed={!drawer&&mobile==='doc'} onClick={()=>{setDrawer(false);setMobile('doc');}}>文书原文</button><button type="button" aria-label="查看核验详情" aria-pressed={!drawer&&mobile==='review'} onClick={()=>{setDrawer(false);setMobile('review');}}>证据与处理</button></nav></header>
    <main className="document-pane"><header className="document-toolbar"><div className="document-toolbar-title"><h2 title={doc?.name||doc?.title}><Icon name="file" size={15}/>{doc?.name||doc?.title||'工作稿原文'}</h2>{item&&!activeClaim&&<button type="button" className="link document-edit-link" aria-label="修订正文" title="修订正文" disabled={busy||editing} onClick={openEdit}><Icon name="edit" size={15}/><span>修订正文</span></button>}</div><div className="top-actions"><button className="switch" role="switch" aria-checked={showRefs} onClick={()=>setShowRefs(value=>!value)}>显示引用 <i/></button><button className="icon-btn" aria-label="缩小字号" disabled={zoom<=80} onClick={()=>setZoom(value=>Math.max(80,value-10))}><Icon name="minus"/></button><button className="link zoom-value" onClick={()=>setZoom(100)}>{zoom}%</button><button className="icon-btn" aria-label="放大字号" disabled={zoom>=140} onClick={()=>setZoom(value=>Math.min(140,value+10))}><Icon name="plus"/></button>{focus?.status==='located'&&<button type="button" className="link workflow-located" aria-label="清除主张原文定位" title="已定位主张原文，点击清除" onClick={()=>setClaimFocus(null)}><Icon name="check" size={13}/><span>已定位原文</span></button>}</div></header>
      {focus&&focus.status!=='located'&&<div className="claim-focus-notice between" role="status"><span><Icon name={focus.status==='located'?'check':'file'} size={15}/>{focus.status==='located'?'已定位主张原文':focus.status==='unavailable'?'主张原文无法唯一定位，请核对当前段落。':'正在定位主张原文…'}</span><button className="icon-btn" aria-label="清除主张原文定位" onClick={()=>setClaimFocus(null)}><Icon name="close" size={15}/></button></div>}
      {scopeStale&&<div className="notice" role="status">证据检索范围已变化，请重新核验后查看和确认引用。</div>}
      {revisionPending&&<div className="notice" role="status">{doc?.claimEdits&&doc.reviewContext?.claimConfirmationPending?'主张调整待批准，此前结果暂供查阅。':doc?.claimEdits&&receipt?.claimReview?.binding?.edit_digest!==doc.claimEdits.digest?'主张调整待定向重核，此前结果暂供查阅。':'工作稿已修订，等待当前版本核验。此前结果暂供查阅。'}</div>}
      {notice&&(notice.returnId||notice.undoable)&&<div className="notice between" role="status"><span>{notice.message}</span><span className="top-actions">{notice.returnId&&<button className="link" onClick={()=>pick(notice.returnId)}>返回待办</button>}{notice.undoable&&<button className="link" onClick={onUndo}>撤销</button>}<button className="icon-btn" aria-label="关闭提示" onClick={onDismissNotice}><Icon name="close" size={15}/></button></span></div>}
      {notice&&!notice.returnId&&!notice.undoable&&<div className="review-desktop-notice" role="status">{notice.message}</div>}
      <div className="document-scroll">{doc?<>{loading&&<p className="empty">正在读取原件…</p>}{loadError&&<p className="error">{loadError}</p>}{file&&<SuperDocCanvas key={doc.id+':'+(doc.workingFileId||'original')} file={file} items={items} activeId={item?.id} activeCitation={selection.citation} locationRequest={locationRequest} focusText={focus?.quotes} focusTone={activeClaim&&claimDecisionCurrent(receipt,activeClaim)?'green':activeClaim?.status==='CONTRADICTED'?'red':'amber'} onFocusLocated={focusLocated} showReferences={showRefs} zoom={zoom===100?null:zoom} onPick={pick} onPages={setPages}/>}</>:<div className="empty centered"><Icon name="file" size={42}/><h2>导入待核文书</h2><p>{onStartReview?'选择 DOCX 原件后自动完成核验准备。':'选择 DOCX 原件后，再导入本轮核验回执。'}</p><Button primary onClick={()=>allowed()&&onCase()}>返回案件工作台</Button></div>}
      </div>{editing&&item&&<Editor key={item.id} item={item} busy={busy} error={error} onSave={callbacks.onEditSave} onCancel={()=>setEditing(false)}/>}
      <footer className="document-footer"><span>{referenceOnly?'专项对照文书':pages?`${pages} 页 · 原格式预览`:'原文件保留'}</span><div>{doc&&<button className="link" onClick={originalFile}>下载原件</button>}{startCurrent&&item&&!revisionPending&&<button className="link" disabled={busy} title={runAction.allowFull?'复用当前仍有效的核验结果，重新检查其他事项':undefined} onClick={startCurrent}>{runAction.label}</button>}{startCurrent&&runAction.allowFull&&<button className="link" disabled={busy} title="重新执行全部核验并刷新法源" onClick={()=>allowed()&&onStartReview(doc.id,true)}>全量重核</button>}{doc&&item&&!startCurrent&&!referenceOnly&&<button className="link" onClick={()=>allowed()&&resultInput.current.click()}>导入智能深度核验回执</button>}</div></footer>
      <button className="mobile-review-link" onClick={()=>setMobile('review')}>查看核验详情 <Icon name="right"/></button>
      <input ref={resultInput} type="file" accept=".json" className="sr-only" aria-label="导入智能深度核验回执" onChange={event=>{const f=event.target.files[0];if(f&&doc)onImportResult(f,doc.id);event.target.value='';}}/>
    </main>
    <aside className="review-inspector"><WorkflowResizeHandle width={detailWidth} onChange={setDetailWidth}/><header className="inspector-heading"><div><h2>当前主张</h2>{item&&<Status status={inspectorStatus} label={selectedRow?.label||statusText(item)}/>}</div><div className="top-actions"><button className="link mobile-only" onClick={()=>setMobile('doc')}>返回正文</button><span title="当前目录筛选范围">{item||scoped.length?`${scopePosition>=0?scopePosition+1:'—'} / ${scoped.length} 项`:''}</span><button className="icon-btn review-mobile-pagination" aria-label="上一条主张" disabled={busy||scopePosition<=0} onClick={()=>go(-1)}><Icon name="left"/></button><button className="icon-btn review-mobile-pagination" aria-label="下一条主张" disabled={busy||scopePosition>=scoped.length-1} onClick={()=>go(1)}><Icon name="right"/></button></div></header>
      <div ref={inspector} className="inspector-scroll">{referenceOnly?<section className="inspector-empty"><Icon name="file" size={30}/><h2>专项对照文书</h2><p>当前文书已确认为历史或对方文书，可供本案专项原文对照。</p>{onPreparation&&<Button primary onClick={()=>onPreparation(2)}>调整文书用途</Button>}</section>:
        <ReviewPanel canUseCloud={workflow.canUseCloud} key={`${item?.id||'empty'}:${item?.step||''}:${item?.status||''}`} record={record} item={item} citation={selection.citation} supply={supply} editing={editing} busy={busy} error={error} onSource={openSource} activeClaimId={activeClaim?.check_id} fragmentOnly={fragmentOnly} onClaimSelect={onClaimPick} onClaimDraft={(key,value)=>setClaimDrafts(previous=>({...previous,[key]:value}))} claimDrafts={claimDrafts} onRelatedClaim={claim=>{const target=record.items.find(row=>row.docId===doc?.id&&row.fragmentId===claim.fragment_id);if(target)pick(target.id,null,claim.check_id);}} onLocateClaim={locateClaim} onClaimRecheck={onClaimRecheck?claim=>onClaimRecheck(doc,[{checkId:claim.check_id,binding:claim.binding}]):null} onClaimStructure={onPreparation?()=>workflow?.onStage?.(3):null} onCitation={onCitation} onSupply={openSupply} onSupplyCancel={()=>setSupply('')} onEdit={openEdit} onNext={scopePosition>=0&&scopePosition<scoped.length-1?()=>go(1):null} onReport={onReport} onRecommended={onRecommended} roundEnd={roundEnd} roundAction={roundAction} onImportResult={()=>resultInput.current.click()} onStartReview={startCurrent} preparationReady={canStartSelected} revisionPending={revisionPending} {...callbacks}/>}</div></aside>
    {sourceRef&&<WorkflowSourceDrawer key={sourceRef.material+':'+(sourceRef.page||1)} material={record.materials.find(material=>material.id===sourceRef.material)} quote={sourceRef.quote} page={sourceRef.page||1} onClose={()=>setSourceRef(null)} onManage={ref=>onMaterials(ref)}/> }
    <Modal title={modal==='requests'?'补证清单':modal==='history'?'核验记录':'快捷键与说明'} closeText={modal==='requests'?'返回办理':undefined} className={modal==='requests'?'supplement-overview-modal':''} open={Boolean(modal)} onClose={()=>setModal('')}>{modal==='requests'?<Requests record={record} onPick={modalPick} onSupply={supplyFor} onTaskOpen={task=>{setModal('');onTaskOpen?.(task);}} onTaskContinue={task=>{setModal('');callbacks.onTaskContinue?.(task);}}/>:modal==='history'?<ReviewRecords record={record} onPick={modalPick}/>:help}</Modal>
  </div></WorkflowShell>;
}
