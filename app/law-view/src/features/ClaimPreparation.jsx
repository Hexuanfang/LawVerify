import {useEffect,useMemo,useState} from 'react';
import {Button,Icon,Modal} from '../components/ui.jsx';
import {SuperDocCanvas} from '../components/SuperDocCanvas.jsx';
import {WorkflowResizeHandle} from '../components/WorkflowShell.jsx';
import {WorkflowSourceDrawer} from '../components/WorkflowSourceDrawer.jsx';
import {useLocalFile} from '../lib/files.js';
import {ClaimEditDialog} from './ClaimEditDialog.jsx';
import {businessLabel,reviewDisplayMessage} from '../lib/harness.js';

const labels={'E-SUBJ':'主体','E-CLAIM':'诉请','E-FACT':'事实','E-CALC':'计算','E-EVID':'证据提及','E-PURP':'证明目的','E-LAW':'法律提及','E-CASE':'案例提及','E-FOCUS':'争点','E-PROC':'程序事项','E-CROSS':'专项文书对照','E-ERR':'原审判项及请求'};
const sections={unresolved:'待解析范围',missing:'缺项候选',relations:'主张关系',groups:'关系组',sources:'必要来源计划',edits:'编辑记录'};
const edits={MERGE:'合并主张',SPLIT:'拆分主张',ATTRIBUTION:'纠正归属'};
const sourceKinds={DOCUMENT:'文书原文',CASE_EVIDENCE:'案内证据',PROCEDURE_SOURCE:'程序文书',STATUTE:'法条',PRECEDENT:'类案'};
const PAGE_SIZE=50;

function pageClaim(row){
  const claim=row.candidate?.claim||{check_id:row.check_id,binding:row.binding,speaker:row.speaker,polarity:row.polarity,modality:row.modality,element_type:row.element_type};
  return {...(row.candidate||{}),candidate_id:row.check_id,statement:row.statement,kind:businessLabel(row.candidate?.kind||labels[row.element_type],'文书内容'),
    anchors:row.candidate?.anchors||row.anchors,sourceAnchors:row.anchors,claim:{...claim,binding:row.binding},sources:row.candidate?.sources||[],suggested_kinds:row.candidate?.suggested_kinds||[],
    state:row.state,fragmentId:row.fragmentId,manualOnly:!row.candidate,manualEditId:row.manual_edit_id,editAudit:row.editAudit};
}

function DetailsList({document,binding,onPage,onClose,initial,claimId,claims}){
  const [kind,setKind]=useState(initial),[offset,setOffset]=useState(0),[page,setPage]=useState(null),[error,setError]=useState('');
  useEffect(()=>{
    let active=true;setPage(null);setError('');
    onPage(document,{kind,offset,limit:PAGE_SIZE,planBinding:binding,...(claimId&&['relations','groups','sources'].includes(kind)?{checkId:claimId}:{})})
      .then(value=>{if(active)setPage(value);},issue=>{if(active)setError(issue.message);});
    return ()=>{active=false;};
  },[kind,offset,binding.planDigest,document.id,claimId]);
  return <Modal open onClose={onClose} title="拆解核验范围" className="claim-edit-modal">
    <div className="claim-edit-content"><div className="claim-detail-tabs" role="group" aria-label="拆解明细类型">{Object.entries(sections).map(([key,label])=><button type="button" key={key} aria-pressed={key===kind} onClick={()=>{setKind(key);setOffset(0);}}>{label}</button>)}</div>
      {error?<p role="alert" className="error">{error}</p>:!page?<p role="status" className="muted">正在读取当前拆解明细…</p>:<><p className="muted">{sections[kind]} · 共 {page.total} 项</p><div className="claim-diagnostic-list">{page.rows.map((row,index)=><article key={row.requirement_id||row.missing_id||row.relation_id||row.group_id||index}>
        <b>{edits[row.action]||sourceKinds[row.source_kind]||businessLabel(row.field||row.group_kind||row.relation_type,sections[kind])}</b>
        {row.purpose&&<p>{row.purpose}</p>}{row.reason&&<p>{reviewDisplayMessage(row.reason)}</p>}{row.target_reference&&<p>{row.target_reference}</p>}{row.expected_location&&<p>{row.expected_location}</p>}
        {row.start!=null&&<small>已记录原文位置</small>}{row.required!=null&&<small>{row.required?'必要来源':'补充来源'} · {businessLabel(row.review_state||row.state)}</small>}
        {row.member_check_ids&&<small>关联 {row.member_check_ids.length} 项主张</small>}{row.source_check_id&&<><small>两项主张存在关联</small>{[row.source_check_id,row.target_check_id].map(id=>claims.find(claim=>claim.candidate_id===id)).filter(Boolean).map(claim=><p key={claim.candidate_id}>{claim.statement}</p>)}</>}
        {row.reviewer&&<small>{row.reviewer} · {new Date(row.createdAt).toLocaleString('zh-CN')} · {row.state==='UNRESOLVED'?'编辑待重新确认':'已记录'} · 影响 {row.affectedCheckIds?.length||0} 项</small>}
      </article>)}</div>{page.total===0&&<p className="empty">当前范围没有明细。</p>}<PageControls offset={offset} total={page.total} onOffset={setOffset}/></>}
    </div><div className="dialog-actions"><Button onClick={onClose}>关闭</Button></div>
  </Modal>;
}

function PageControls({offset,total,onOffset,disabled=false}){
  return <div className="claim-page-controls"><button type="button" className="icon-btn" aria-label="上一页" disabled={disabled||offset===0} onClick={()=>onOffset(Math.max(0,offset-PAGE_SIZE))}><Icon name="left" size={14}/></button>
    <small>{total?`${offset+1}–${Math.min(offset+PAGE_SIZE,total)} / ${total}`:'0 项'}</small><button type="button" className="icon-btn" aria-label="下一页" disabled={disabled||offset+PAGE_SIZE>=total} onClick={()=>onOffset(offset+PAGE_SIZE)}><Icon name="right" size={14}/></button></div>;
}

export function ClaimPreparation({record,document,upstream,checks,selected,setSelected,checkValue,renderCheck,documents,onDocumentPick,busy,saving,error,invalid,onContinue,onSettings,editing,screening,onClaimPage,onClaimEdit,onClaimRecheck,reviewer,hasNextDocument=false}){
  const [query,setQuery]=useState(''),[filter,setFilter]=useState('all'),[zoom,setZoom]=useState(100),[located,setLocated]=useState(null),[source,setSource]=useState(null),[mobile,setMobile]=useState('claims'),[detailWidth,setDetailWidth]=useState(435);
  const [page,setPage]=useState(null),[offset,setOffset]=useState(0),[pageError,setPageError]=useState(''),[loadingPage,setLoadingPage]=useState(false),[picked,setPicked]=useState({}),[action,setAction]=useState(null),[details,setDetails]=useState(null),[retry,setRetry]=useState(0);
  const {file,loading,error:loadError}=useLocalFile(document,true);
  const decomposition=upstream.decomposition||null,binding=decomposition?.planBinding;
  const full=Boolean(binding&&onClaimPage);
  useEffect(()=>{
    setPicked({});setOffset(0);setPage(null);
  },[binding?.planDigest,document.id]);
  useEffect(()=>{
    if(!full||filter==='legacy')return;
    let active=true;setLoadingPage(true);setPageError('');
    const timer=setTimeout(()=>onClaimPage(document,{kind:'claims',planBinding:binding,offset,limit:PAGE_SIZE,query:query.trim(),state:filter==='unresolved'?'UNRESOLVED':filter==='released'?'VERIFIED':'all'}).then(value=>{
      if(active){setPage(value);setLoadingPage(false);}
    },issue=>{if(active){setPageError(issue.message||String(issue));setLoadingPage(false);setPage(null);}}),query?160:0);
    return ()=>{active=false;clearTimeout(timer);};
  },[full,binding?.planDigest,document.id,offset,filter,query,retry]);
  const rows=full&&filter!=='legacy'?(page?.rows||[]).map(pageClaim):checks;
  const list=rows.filter(row=>(filter==='legacy'?!row.claim:filter==='approved'?checkValue(row).approved:filter==='pending'?!checkValue(row).approved:true)&&
    (full&&filter!=='legacy'||`${row.statement} ${row.kind||''} ${row.claim?.speaker||''}`.toLowerCase().includes(query.trim().toLowerCase())));
  const active=list.find(row=>row.candidate_id===selected)||list.find(row=>!checkValue(row).approved)||list[0];
  const quotes=useMemo(()=>(active?.anchors||[]).map(anchor=>anchor.quote).filter(Boolean),[active?.candidate_id,binding?.planDigest]);
  const approved=checks.filter(row=>checkValue(row).approved).length;
  const counters=decomposition?[[decomposition.releasedCount,'已完成独立复核'],[decomposition.mappedCount,'可核验'],[decomposition.unmappedCount,'待补充核验'],[decomposition.unresolvedCount,'待解析'],[decomposition.missingFieldCount,'缺项候选']]:[[checks.length,'检查项候选'],[approved,'选择批准']];
  const grouped=[...new Set(list.map(row=>row.kind||'文书内容'))];
  const sourceName=id=>record.materials.find(row=>row.id===id)?.title||upstream.materials.find(row=>row.id===id)?.name||'入卷材料';
  const targets=Object.values(picked);
  const editTargets=action==='MERGE'?targets:[active].filter(Boolean);
  const locked=busy||loadingPage;
  function pick(row){setSelected(row.candidate_id);setLocated(null);setSource(null);setMobile('detail');}
  function toggle(row){setPicked(previous=>{const next={...previous};if(next[row.candidate_id])delete next[row.candidate_id];else next[row.candidate_id]=row;return next;});}
  function changeFilter(value){setFilter(value);setOffset(0);setSelected(null);}
  const sourceCard=row=><div className="claim-source-card" key={row.id}><div className="between"><b>{sourceName(row.materialId)}</b><button type="button" className="link" disabled={!record.materials.some(material=>material.id===row.materialId)} onClick={()=>setSource(row)}>查看原件 <Icon name="right" size={13}/></button></div><small>{row.locator?.location?.position||'候选出处'}</small><p>{row.text}</p></div>;
  return <div className={`claim-preparation-layout prep-mobile-${mobile}`} style={{'--detail-width':`${detailWidth}px`}}>
    <aside className="claim-directory prep-claim-directory">
      <header className="claim-directory-heading"><h2>主张工作清单</h2><p>{full?`当前范围 ${page?.total??'—'} 项`:`当前预览 ${checks.length} 项`}</p><label className="claim-directory-document"><Icon name="file" size={15}/><select aria-label="选择准备文书" disabled={busy} value={document.id} onChange={event=>onDocumentPick(event.target.value)}>{documents.map(doc=><option key={doc.id} value={doc.id}>{doc.title||doc.name}</option>)}</select></label></header>
      <label className="claim-directory-search"><Icon name="search" size={15}/><input aria-label="搜索主张候选" value={query} onChange={event=>{setQuery(event.target.value);setOffset(0);setSelected(null);}} placeholder="搜索主张、争点或原文"/></label>
      <div className="claim-directory-filters" role="group" aria-label="候选筛选">{(full?[['all','全部'],['released','已完成独立复核'],['unresolved','待解析'],['legacy','其他项']]:[['all','全部'],['pending','待处理'],['approved','已选择']]).map(([value,label])=><button type="button" key={value} aria-pressed={filter===value} onClick={()=>changeFilter(value)}>{label}</button>)}</div>
      {full&&targets.length>0&&<div className="claim-batch-bar"><small>已选择 {targets.length} 项</small><button type="button" className="link" disabled={locked||targets.length<2} onClick={()=>setAction('MERGE')}>合并</button><button type="button" className="link" disabled={locked||editing||targets.some(row=>!row.fragmentId)} onClick={()=>onClaimRecheck?.(document,targets.map(row=>({checkId:row.candidate_id,binding:row.claim.binding})))}>重核</button><button type="button" className="link" onClick={()=>setPicked({})}>清空</button></div>}
      <nav className="claim-directory-list" aria-label="拆解主张目录" aria-busy={loadingPage}>
        {pageError&&<div className="claim-directory-empty"><p role="alert" className="error">{pageError}</p><button type="button" className="link" onClick={()=>setRetry(value=>value+1)}>重新读取</button></div>}
        {loadingPage&&<p className="claim-directory-empty" role="status">正在读取主张…</p>}
        {!loadingPage&&grouped.map(kind=><section key={kind}><h3>{businessLabel(kind,'文书内容')}</h3>{list.filter(row=>(row.kind||'文书内容')===kind).map(row=><div key={row.candidate_id} className="claim-select-row">{full&&row.sourceAnchors&&<input type="checkbox" aria-label={'选择主张 '+row.statement} checked={Boolean(picked[row.candidate_id])} disabled={locked||!picked[row.candidate_id]&&targets.length>=20} onChange={()=>toggle(row)}/>}<button type="button" className={`claim-directory-row ${active?.candidate_id===row.candidate_id?'selected':''}`} disabled={locked} onClick={()=>pick(row)}><i className={checkValue(row).approved?'ok':'pending'}/><div><b title={row.statement}>{row.statement}</b><small>{row.state==='UNRESOLVED'?'独立复核待核':checkValue(row).approved?'已选择批准':row.manualOnly?'待补充核验':'可评审'} · {row.claim?'独立主张':businessLabel(row.kind,'文书内容')}</small></div></button></div>)}</section>)}
        {!loadingPage&&!list.length&&!pageError&&<p className="claim-directory-empty">当前范围没有候选主张。</p>}
        {decomposition&&<section className="claim-directory-scope"><h3>文书范围</h3>{counters.slice(2).map(([value,label])=><div key={label}><span>{label}</span><b className={value?'warn':''}>{value??'—'}</b></div>)}</section>}
      </nav>
      {full&&filter!=='legacy'&&<PageControls offset={offset} total={page?.total||0} disabled={locked} onOffset={value=>{setOffset(value);setSelected(null);}}/>}
      <footer><small>当前准备结果 · 本地案卷</small><button type="button" className="link" onClick={onSettings}>返回核验设置</button></footer>
    </aside>
    <section className="claim-preparation-summary"><div className="between"><div><h1>拆解结果与主张确认</h1><p>查看原文主张、候选来源及待解释范围，选择需批准的检查项。</p></div><span className="workflow-tag success">准备结果已保存</span></div>
      <div className="prototype-metrics">{counters.map(([value,label],index)=><div key={label}><span>{label}</span><strong className={index>=2&&value?'warn':index<2?'brand-ink':''}>{value??'—'} <small>{label==='待解析'?'处':'项'}</small></strong></div>)}</div>
      {decomposition&&(decomposition.unresolvedCount||decomposition.unmappedCount||decomposition.previewOmittedCount||decomposition.missingFieldCount||binding?.pending_edit_ids?.length)>0&&<div className="workflow-risk-banner">{[decomposition.unresolvedCount?`${decomposition.unresolvedCount} 处待解析范围`:null,decomposition.unmappedCount?`${decomposition.unmappedCount} 项待补充核验`:null,decomposition.missingFieldCount?`${decomposition.missingFieldCount} 项缺项候选`:null,!full&&decomposition.previewOmittedCount?`${decomposition.previewOmittedCount} 项超出当前预览`:null,binding?.pending_edit_ids?.length?`${binding.pending_edit_ids.length} 条历史编辑待重新确认`:null].filter(Boolean).join(' · ')}。核验及报告保留相应待核状态。{full&&<button type="button" className="link" onClick={()=>setDetails({kind:'unresolved'})}> 查看明细</button>}</div>}
      {full&&<div className="claim-detail-links">{Object.entries(sections).map(([key,label])=><button type="button" key={key} className="link" onClick={()=>setDetails({kind:key})}>{label}</button>)}</div>}
    </section>
    <section className="claim-preparation-document"><header className="document-toolbar"><h2>工作稿原文</h2><div className="top-actions"><button type="button" className="icon-btn" aria-label="缩小字号" disabled={zoom<=80} onClick={()=>setZoom(v=>v-10)}><Icon name="minus"/></button><button className="link" type="button" onClick={()=>setZoom(100)}>{zoom}%</button><button type="button" className="icon-btn" aria-label="放大字号" disabled={zoom>=140} onClick={()=>setZoom(v=>v+10)}><Icon name="plus"/></button><span className="muted">{located===false?'定位受限':'原文定位'}</span></div></header><div className="document-scroll">{loading&&<p className="empty">正在读取文书原件…</p>}{loadError&&<p className="error">{loadError}</p>}{file&&<SuperDocCanvas key={document.id} file={file} focusText={quotes} onFocusLocated={setLocated} showReferences={false} zoom={zoom===100?null:zoom} focusTone="blue"/>}</div></section>
    <aside className="claim-preparation-inspector"><WorkflowResizeHandle width={detailWidth} onChange={setDetailWidth}/><header className="between"><span>当前主张</span><div className="top-actions"><button type="button" className="icon-btn" aria-label="上一主张候选" disabled={!active||list.indexOf(active)<=0} onClick={()=>pick(list[list.indexOf(active)-1])}><Icon name="left" size={14}/></button><small>{active?`${list.indexOf(active)+1} / ${list.length}`:'0 / 0'}</small><button type="button" className="icon-btn" aria-label="下一主张候选" disabled={!active||list.indexOf(active)>=list.length-1} onClick={()=>pick(list[list.indexOf(active)+1])}><Icon name="right" size={14}/></button></div></header>
      <div className="claim-preparation-detail">{active?<><h2>{active.statement}</h2><div className="claim-attributes">{[businessLabel(active.kind,'文书内容'),active.claim?.speaker&&businessLabel(active.claim.speaker,'归属待核'),active.claim?.polarity==='NEGATE'?'否定陈述':active.claim?.polarity==='AFFIRM'?'肯定陈述':'',active.claim?.modality==='CONDITIONAL'?'附条件陈述':active.claim?.modality==='ASSERTED'?'直接陈述':'',active.manualEditId?'已人工编辑':''].filter(Boolean).map((label,index)=><span key={index}>{label}</span>)}</div>
        {full&&active.sourceAnchors&&<div className="claim-edit-tools"><Button disabled={locked||!onClaimEdit} onClick={()=>setAction('SPLIT')}>拆分主张</Button><Button disabled={locked||!onClaimEdit} onClick={()=>setAction('ATTRIBUTION')}>纠正归属</Button><Button disabled={locked||!active.fragmentId||!onClaimRecheck||editing} onClick={()=>onClaimRecheck(document,[{checkId:active.candidate_id,binding:active.claim.binding}])}>局部重核</Button></div>}
        {active.editAudit&&<details className="secondary"><summary>最近编辑记录 · {edits[active.editAudit.action]}</summary><p>{active.editAudit.reason}</p><small>{active.editAudit.reviewer} · {new Date(active.editAudit.createdAt).toLocaleString('zh-CN')}</small></details>}
        <div className="between"><h3>必要来源候选</h3>{full&&active.sourceAnchors?<button type="button" className="link" onClick={()=>setDetails({kind:'sources',claimId:active.candidate_id})}>查看来源计划</button>:<span className="workflow-tag">待核验</span>}</div>
        {!active.sources?.length&&<p className="muted">暂无已关联候选，{active.manualOnly?'当前主张仍待核。':'普通核验仍按现有范围执行。'}</p>}{(active.sources||[]).slice(0,1).map(sourceCard)}{active.sources?.length>1&&<details className="secondary"><summary>其他候选来源（{active.sources.length-1} 处）</summary>{active.sources.slice(1).map(sourceCard)}</details>}
        <h3>执行方式</h3>{active.manualOnly?<p className="warn">{active.state==='UNRESOLVED'?'独立复核尚未完成，暂不能批准核验。':'尚未找到对应的核验原文。'}</p>:renderCheck(active)}
        {screening&&<details className="secondary"><summary>查看文书筛选结果</summary>{screening}</details>}</>:<p className="empty">当前文书暂无可核验的主张。</p>}{invalid&&<p className="warn" role="status">请补齐核验设置或批准项必要信息后保存。</p>}{error&&<p role="alert" className="error">{error}</p>}</div>
      <footer>{!editing?<Button primary disabled={busy} onClick={onContinue}>{hasNextDocument?'确认下一份文书':'进入核验'} <Icon name="right"/></Button>:<Button type="submit" primary disabled={busy||saving||invalid}>{saving?'正在保存…':hasNextDocument?'保存并确认下一份':'保存配置，进入核验'}<Icon name="right"/></Button>}</footer>
    </aside>
    <div className="prep-mobile-navigation">{[['claims','主张目录'],['doc','工作稿'],['detail','当前主张'],['scope','拆解范围']].map(([id,title])=><button type="button" className={id==='scope'?'claim-mobile-scope':''} key={id} aria-pressed={mobile===id} onClick={()=>setMobile(id)}>{title}</button>)}</div>
    {source&&<WorkflowSourceDrawer key={source.id} material={record.materials.find(row=>row.id===source.materialId)} quote={source.text} page={source.locator?.location?.pages?.[0]||source.locator?.page||1} onClose={()=>setSource(null)}/>}
    {action&&editTargets.length>0&&<ClaimEditDialog action={action} targets={editTargets} planBinding={binding} reviewer={reviewer} onSubmit={(value,commit)=>onClaimEdit(document,value,commit)} onClose={()=>setAction(null)}/>}
    {details&&<DetailsList document={document} binding={binding} onPage={onClaimPage} onClose={()=>setDetails(null)} initial={details.kind} claimId={details.claimId} claims={rows}/>}
  </div>;
}
