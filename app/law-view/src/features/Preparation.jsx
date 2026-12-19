import { useEffect, useState } from 'react';
import { Button, Icon } from '../components/ui.jsx';
import { PreparationPhaseProgress, preparationPhaseName, preparationPhaseAmount, preparationPhaseDetail, ProgressGroup, ProgressStep } from '../components/TaskProgress.jsx';
import { ReviewSetup } from './ReviewSetup.jsx';
import { businessLabel, pendingReviewDocuments, reviewDisplayMessage } from '../lib/harness.js';

const fileStates={queued:'等待处理',store:'保存原件',parse:'解析中',ready:'已入卷',warning:'需补录',error:'失败'};
const screenStates={SKIPPED_CONFIRMED:'结构跳过',NEEDS_REVIEW:'待人工复核',UNSUPPORTED:'解析受限',UNPROCESSED:'待核验'};
const phaseIcons=['file','archive','clipboard','search','shield'];
const stepOf={staging:1,index_materials:1,index_material_pages:1,index_vectors:1,index_projection:1,index_projection_vectors:1,index_reused:1,
  document_read:2,paragraph_screening:2,decomposition_extract:2,decomposition_normalize:2,decomposition_review:2,decomposition_repair_1:2,decomposition_repair_2:2,recall_candidates:3,rerank_pairs:3,rank_features:3,semantic_support:3,association:3,prepared:4};
const parseNames={local:'解析原始材料',regions:'检查及补充识别',cache:'复用解析缓存',finalize:'整理解析分段'};

function Counter({value,label}){
  return <div className="prep-counter"><strong>{value}</strong><span>{label}</span></div>;
}

function FileList({files,finished}){
  const attention=files.filter(file=>['warning','error'].includes(file.state)).length;
  return <section aria-label="原材料解析" className="prep-panel">
    <header className="prep-panel-heading"><div><h2>入卷文件</h2><p className="muted">{finished} / {files.length} 份已处理{attention?` · ${attention} 份需要补录或重试`:''}</p></div></header>
    <div className="prep-file-table"><div className="prep-file-columns"><span>文件名称</span><span>解析结果</span><span>状态</span></div>
      {files.map(file=><article className={'prep-file-row '+(file.state==='parse'||file.state==='store'?'active':'')} key={file.id}>
        <div className="prep-file-name"><Icon name={file.role==='document'?'clipboard':'file'} size={19}/><div><b title={file.name}>{file.name}</b><small>{file.role==='document'?'待核文书':'原材料'}</small></div></div>
        <span className="prep-file-detail" title={reviewDisplayMessage(file.detail)}>{reviewDisplayMessage(file.detail)||'—'}</span>
        <span className={'prep-file-state '+(file.state==='ready'?'ok':['warning','error'].includes(file.state)?'warn':file.state==='parse'?'processing':'muted')}><Icon name={file.state==='ready'?'check':['warning','error'].includes(file.state)?'issue':'pending'} size={15}/>{fileStates[file.state]||'待处理'}</span>
      </article>)}
      {!files.length&&<p className="prep-empty">尚未导入文件。</p>}
    </div>
  </section>;
}

function ResultList({results}){
  return <section className="prep-panel" aria-label="解析与关联结果">
    <header className="prep-panel-heading"><div><h2>解析与关联结果</h2><p className="muted">{results.length?`${results.length} 份关联结果已保存`:'完成解析后显示检索与筛选结果'}</p></div></header>
    {results.map(({name,result})=>{
      const doc=result.document;
      return <article className="prep-result" key={result.documentId||name}>
        <header className="between"><h3>{name}</h3><span className="prep-saved"><Icon name="check" size={16}/>已保存</span></header>
        <div className="prep-result-counters"><Counter value={result.index?.files??0} label="入库材料"/><Counter value={result.index?.fragments??0} label="检索切片"/>
          {doc&&<><Counter value={doc.blocks} label="待核验片段"/><Counter value={doc.candidates} label="候选引用"/></>}</div>
        {doc?.selection&&<p className="muted">已筛选 {doc.selection.examined} 段 · 待核 {doc.selection.marked} 段</p>}
        {!!doc?.details?.length&&<details className="preparation-details"><summary>文书筛选结果 · {doc.skipped} 项结构跳过 · {doc.unselected} 项待复核</summary>
          {doc.details.map(unit=><div className="preparation-unit" key={unit.id}><div className="between"><b>{screenStates[unit.status]||businessLabel(unit.status)}</b><span className="muted">{unit.fragments?`${unit.fragments} 个片段 · ${unit.candidates} 处候选`:''}</span></div><p>{unit.text||'无法提取原文'}</p></div>)}
          {doc.details.length<doc.units&&<p className="muted">已展示前 {doc.details.length} 项，完整清单保存在案卷。</p>}
        </details>}
        {doc?.blockedReason&&<p className="warn">{reviewDisplayMessage(doc.blockedReason)}</p>}
        {!!result.omittedMaterials?.length&&<p className="warn">{result.omittedMaterials.length} 份材料未进入检索范围，请检查材料。</p>}
      </article>;
    })}
    {!results.length&&<p className="prep-empty">正在等待处理结果。</p>}
  </section>;
}

function PreparationActivity({record,task,running}){
  const files=task.files||[],results=task.results||[],progress=task.fileProgress;
  const intakeFinished=Boolean(task.current||results.length||task.state==='ready');
  const storeDone=intakeFinished||['parse','save'].includes(progress?.phase)||task.cancellable&&progress?.phase!=='store'?files.length:progress?.phase==='store'?progress.done:files.filter(file=>['ready','warning','error'].includes(file.state)).length;
  const materials=files.filter(file=>file.role!=='document');
  const parsed=materials.filter(file=>['ready','warning','error'].includes(file.state)).length;
  const activeState=running?'active':'stopped';
  const storeState=intakeFinished||storeDone===files.length?'done':progress?.phase==='store'?activeState:'waiting';
  const parseState=!materials.length?'skipped':parsed===materials.length?'done':progress?.phase==='parse'?activeState:'waiting';
  const page=progress?.phase==='parse'?progress.page:null;
  const pending=record.documents.filter(doc=>!results.some(({result})=>result.documentId===doc.id)&&doc.id!==task.currentDocumentId&&!(task.current&&!task.currentDocumentId&&(doc.title||doc.name)===task.current));
  return <section aria-label="准备阶段输出" className="prep-panel prep-execution"><header className="prep-panel-heading"><h2>执行进度</h2><span className="muted">{running?'实时更新':'本轮记录'}</span></header>
    <div className="prep-activity-doc"><ProgressGroup title="文件入卷与解析" state={intakeFinished?'done':activeState} count={`${[storeState,parseState,intakeFinished?'done':'waiting'].filter(state=>state==='done'||state==='skipped').length} / 3 步`}>
      <ProgressStep name="保存原件" state={storeState} amount={{done:storeDone,total:files.length,label:'份'}} detail="保存文书及材料原件"/>
      <ProgressStep name="解析材料" state={parseState} amount={{done:parsed,total:materials.length,label:'份'}} detail="提取材料文本及原文位置"/>
      {page&&<ProgressStep name={progress.name||'当前材料逐页解析'} state={activeState} amount={{done:page.done,total:page.total,label:'页'}} detail={parseNames[page.phase]||'逐页处理当前材料'}/>}
      <ProgressStep name="保存案卷" state={intakeFinished?'done':progress?.phase==='save'?activeState:'waiting'} detail="整理并保存本轮案卷资料"/>
    </ProgressGroup></div>
    {results.map(({name,result,progress:timeline})=><div className="prep-activity-doc" key={result.documentId||'index'}><ProgressGroup title={name} state={timeline?'done':'reused'}>
      <PreparationPhaseProgress snapshot={timeline} finished reused={!timeline} indexOnly={!result.documentId}/>
    </ProgressGroup></div>)}
    {task.current&&<div className="prep-activity-doc" key={task.currentDocumentId||'current'}><ProgressGroup title={task.current} state={activeState}>
      <PreparationPhaseProgress snapshot={task.progress} stopped={!running} indexOnly={!task.currentDocumentId&&!record.documents.length}/>
    </ProgressGroup></div>}
    {pending.map(doc=><div className="prep-activity-doc" key={doc.id}><ProgressGroup title={doc.title||doc.name} state="waiting"><PreparationPhaseProgress/></ProgressGroup></div>)}
    {!record.documents.length&&!task.current&&!results.length&&<div className="prep-activity-doc"><ProgressGroup title="材料索引" state="waiting"><PreparationPhaseProgress indexOnly/></ProgressGroup></div>}
  </section>;
}

function ContextList({contexts,record,online,onConfirm,onApplySettings,running,stage,onStage,onContinue,canContinue,selectedDocumentId,onDocumentPick,onDraftChange,onClaimPage,onClaimEdit,onClaimRecheck,onRetryDecomposition,reviewer,activity}){
  const documents=contexts.map(({result})=>record.documents.find(row=>row.id===result.documentId)).filter(Boolean);
  const selected=documents.some(doc=>doc.id===selectedDocumentId)?selectedDocumentId:documents[0]?.id;
  const settingsApplied=id=>{const ctx=documents.find(doc=>doc.id===id)?.reviewContext;return ctx?.confirmed===true&&ctx.sourceKey===contexts.find(({result})=>result.documentId===id)?.result.document.upstream.sourceKey;};
  const awaiting=contexts.filter(({result})=>!settingsApplied(result.documentId)||documents.find(doc=>doc.id===result.documentId)?.reviewContext?.claimConfirmationPending===true);
  const effectiveStage=stage===3&&!settingsApplied(selected)?2:stage;
  useEffect(()=>{if(effectiveStage!==stage)onStage(effectiveStage);},[effectiveStage,stage,onStage]);
  function pickDocument(id){onDocumentPick(id);if(stage===3&&!settingsApplied(id))onStage(2);}
  function continueConfirmed(){if(canContinue){onContinue();return;}const next=awaiting[0];if(next){onDocumentPick(next.result.documentId);onStage(settingsApplied(next.result.documentId)?3:2);}else onContinue();}
  return <div className={effectiveStage===3?'prep-contexts claims-context':'prep-contexts settings-context'}>
    {effectiveStage===2&&<header className="settings-heading"><div><h1>核验设置</h1><p className="muted">{documents.length>1?`已确认 ${documents.length-awaiting.length} / ${documents.length} 份文书 · 当前第 ${documents.findIndex(doc=>doc.id===selected)+1} 份`:'确认本份文书的核验范围及专项设置。'}</p></div><label className="field">待核文书<select value={selected||''} aria-label="选择准备文书" onChange={event=>pickDocument(event.target.value)}>{documents.map(doc=><option key={doc.id} value={doc.id}>{doc.title||doc.name} · {!settingsApplied(doc.id)?'待设置':doc.reviewContext.claimConfirmationPending?'待主张确认':'已确认'}</option>)}</select></label></header>}
    {contexts.map(({name,result})=>{const document=documents.find(row=>row.id===result.documentId);const decomposition=result.document.upstream.decomposition;const retryable=online&&document?.reviewContext?.modelTransfer!==false&&['PARTIAL','UNAVAILABLE'].includes(decomposition?.stages?.D5)&&decomposition.unresolvedCount>0;return document&&<section key={result.documentId} className="prep-context-document" hidden={document.id!==selected}>{effectiveStage===3&&retryable&&onRetryDecomposition&&<div className="workflow-risk-banner between"><span>仍有 {decomposition.unresolvedCount} 处待解析范围，可重新处理未闭合批次。</span><Button disabled={running} onClick={()=>onRetryDecomposition(document)}>重试未闭合批次</Button></div>}<ReviewSetup key={result.document.upstream.sourceKey+':'+(document.claimEdits?.digest||'')+':'+(decomposition?.planBinding?.planDigest||'')} record={record} document={document} upstream={result.document.upstream} reviewItems={record.items.filter(item=>item.docId===document.id)} online={online} busy={running} onSave={onConfirm} onApplySettings={onApplySettings} stage={document.id===selected?effectiveStage:2} onStage={onStage} onContinue={continueConfirmed} documents={documents} onDocumentPick={pickDocument} onDraftChange={onDraftChange} onClaimPage={onClaimPage} onClaimEdit={onClaimEdit} onClaimRecheck={onClaimRecheck} reviewer={reviewer} hasNextDocument={awaiting.some(({result:next})=>next.documentId!==document.id)} activity={activity} screening={<ResultList results={[{name,result}]}/>}/></section>;})}
  </div>;

}

export function PreparationPage({record,task,online,busy,canContinue,onConfirm,onApplySettings,onContinue,onRetry,onCancel,onBack,onReview,onMaterialScope,onMaterials,stage=2,onStage,workflowMode,selectedDocumentId,onDocumentPick,onDraftChange,onClaimPage,onClaimEdit,onClaimRecheck,onRetryDecomposition,reviewer}){
  const [chosenTab,setChosenTab]=useState(null);
  const files=task.files||[],results=task.results||[],running=['running','pausing'].includes(task.state),ready=task.state==='ready',blocked=task.state==='blocked';
  const pending=pendingReviewDocuments(record).length;
  const contexts=results.filter(({result})=>result.document?.upstream);
  const confirmed=contexts.filter(({result})=>{
    const context=record.documents.find(doc=>doc.id===result.documentId)?.reviewContext;
    return context?.confirmed===true&&context.claimConfirmationPending!==true&&context.sourceKey===result.document.upstream.sourceKey;
  }).length;
  const finished=files.filter(file=>['ready','warning','error'].includes(file.state)).length;
  const fileProgress=task.fileProgress,page=fileProgress?.page,phase=task.progress?.phase;
  const buildingPages=phase?.stage==='index_material_pages';
  const materialProgress=task.progress?.phases?.find(row=>row.stage==='index_materials');
  const materialDetail=materialProgress?.total>0
    ?`材料 ${materialProgress.done} / ${materialProgress.total} 份已处理 · 第 ${materialProgress.done+1} 份`
    :'正在解析当前材料';
  const pageDetail=phase?.total>0&&phase.done===phase.total?`${materialDetail} · 整理解析结果`:materialDetail;
  const active=ready?4:phase?(stepOf[phase.stage]??1):task.current||finished===files.length?1:0;
  const waiting=task.state==='waiting',checking=task.state==='checking';
  const activeTitle=waiting?'核验信息待更新':checking?'正在读取已保存的核验信息':ready?(!record.documents.length?'材料已入卷':canContinue?'核验信息已确认':`${contexts.length-confirmed} 份文书待确认`):blocked?'等待在线授权':task.state==='paused'?'核验已暂停':task.state==='pausing'?'正在暂停':task.state==='error'?'核验流程中断':
    task.approvalBinding&&(!phase||phase.stage==='staging')?'核对当前主张及批准绑定':phase?preparationPhaseName(phase.stage):fileProgress?.phase==='parse'?(parseNames[page?.phase]||'解析原始材料'):fileProgress?.phase==='save'?'保存案卷':fileProgress?.phase==='store'?'保存原件':'检查准备产物';
  const phaseAmount=preparationPhaseAmount(phase);
  const detail=waiting?'文书、材料或核验条件有变化。点击继续核验后更新需要处理的部分。':checking?'正在查找当前文书的已保存结果。':ready?(!record.documents.length?'可随时导入待核文书开始核验。':canContinue?(pending?'解析与关联结果已保存，接下来进行智能深度核验。':'已保存解析与关联结果。'):'确认后将自动进入下一份文书或开始智能核验。'):task.state==='pausing'&&fileProgress?.phase==='parse'?'当前材料处理并保存后暂停。':reviewDisplayMessage(task.error)||(buildingPages?pageDetail:phase&&!phaseAmount?preparationPhaseDetail(phase.stage):task.current||fileProgress?.name||record.title);
  const amount=ready?null:phase?phaseAmount:page?.total>0?{done:page.done,total:page.total,label:'页'}:
    active===0&&fileProgress?.phase!=='parse'&&files.length?{done:finished,total:files.length,label:'份'}:null;
  const phaseComplete=phase?.total>0&&phase.done===phase.total;
  const restrictions=(results[0]?.result?.materialScope||[]).filter(row=>row.excluded||row.pages?.length);
  const defaultTab=(ready||blocked)&&!canContinue&&contexts.length?'context':'activity';
  const tab=chosenTab&&!(chosenTab==='context'&&(!contexts.length||waiting||checking))?chosenTab:defaultTab;
  const tabs=[['files','入卷文件',files.length],['activity','执行记录',null],['results','关联结果',results.length]];
  if(contexts.length&&!waiting&&!checking)tabs.push(['context','核验信息',null]);

  if(ready&&contexts.length)return <><ContextList contexts={contexts} record={record} online={online} onConfirm={onConfirm} onApplySettings={onApplySettings} running={busy} stage={stage} onStage={onStage} onContinue={onContinue} canContinue={canContinue} selectedDocumentId={selectedDocumentId} onDocumentPick={onDocumentPick} onDraftChange={onDraftChange} onClaimPage={onClaimPage} onClaimEdit={onClaimEdit} onClaimRecheck={onClaimRecheck} onRetryDecomposition={onRetryDecomposition} reviewer={reviewer} activity={<details className="settings-progress-archive"><summary>查看准备执行进度</summary><PreparationActivity record={record} task={task} running={false}/></details>}/> </>;
  return <div className={'prep-work-main '+(task.resumeStage?'context-refresh':'')}>
        <header className="prep-page-heading"><div><h1>{waiting||checking?(stage===3?'主张确认':'核验设置'):task.approvalBinding?'确认主张':task.resumeStage>=2?'更新核验依据':ready&&record.documents.length?'核验信息确认':running&&!task.cancellable&&task.state!=='pausing'?'材料入卷':'材料解析与关联'}</h1><p className="muted">{task.resumeStage>=2?`${results.length} / ${record.documents.length} 份文书已更新准备结果`:`${files.length} 份文件 · ${record.documents.length} 份待核文书`}</p></div>
          <div className="verification-actions">
            {running?<Button disabled={!task.cancellable||task.state==='pausing'} onClick={onCancel}>{task.state==='pausing'?'正在暂停…':task.cancellable?'暂停核验':'保存原件中…'}</Button>:ready?<>
              {!canContinue&&<Button disabled={busy} onClick={onBack}>暂停核验</Button>}
              {(canContinue||tab!=='context')&&<Button primary disabled={busy} icon="right" onClick={canContinue?onContinue:()=>setChosenTab(contexts.length?'context':'results')}>{canContinue?(pending?'继续核验':record.documents.length?'进入核验工作台':'查看案件'):'继续确认核验信息'}</Button>}
            </>:<Button primary disabled={busy} onClick={onRetry}>{checking?'正在读取…':waiting?'更新并继续核验':'继续核验'}</Button>}
          </div>
        </header>
        <section className={'prep-status '+(ready&&canContinue?'ready':task.state==='error'?'failed':'')} aria-label="当前处理状态">
          <div className="prep-status-main"><span className="prep-status-icon"><Icon name={ready&&canContinue?'check':task.state==='error'?'issue':ready?'clipboard':phaseIcons[active]} size={28}/></span>
            <div><h2 aria-live="polite">{activeTitle}</h2><p className="prep-status-detail" title={detail}>{detail}</p></div>
            {amount&&<span className="prep-status-count"><strong>{amount.done}</strong><span>/ {amount.total} {amount.label}</span></span>}</div>
          {running&&(amount&&(amount.total>1||amount.done===amount.total)?<progress aria-label={buildingPages||active===0&&fileProgress?.phase==='parse'?'当前材料页进度':'当前阶段进度'} value={amount.done} max={amount.total}/>:phaseComplete?<progress aria-label="当前阶段已完成" value={1} max={1}/>:<progress aria-label={buildingPages||active===0&&fileProgress?.phase==='parse'?'当前材料页进度':'当前阶段进行中'}/>)}
          {ready&&canContinue&&<progress aria-label="核验信息确认完成" value={1} max={1}/>}
          {task.error&&task.state==='error'&&<p className="prep-status-error" role="alert">{reviewDisplayMessage(task.error)}</p>}
          <div className="prep-status-foot"><span>入卷处理 <b>{finished}/{files.length}</b> 份文件</span><span><b>{results.length}</b> 份关联结果已保存</span>{running&&task.current&&<span className="prep-running"><span className="prep-live-dot"/>正在执行</span>}</div>
        </section>
        {!!restrictions.length&&<section className="prep-panel" aria-label="证据检索范围">
          <header className="prep-panel-heading"><div><h2>证据检索范围</h2><p className="muted">{restrictions.length} 份材料全部或部分排除。原件和解析内容已保留，请核对疑似文书。</p></div></header>
          {restrictions.map(row=><article className="prep-result" key={row.materialId}>
            <div className="between prep-scope-row"><div><h3>{row.name}</h3><p className="warn">{row.excluded?'整份排除':`排除第 ${row.pages.join('、')} 页`} · {reviewDisplayMessage(row.reason)}</p>{row.matchedDocument&&<p className="muted">匹配文书 {row.matchedDocument}</p>}</div>
              <div className="top-actions"><Button disabled={busy} onClick={()=>onMaterials({material:row.materialId})}>查看材料</Button>{!row.locked&&row.excluded&&!row.lockedPages?.length&&<Button disabled={busy} onClick={()=>onMaterialScope(row.materialId,{evidenceScope:'include',evidenceExcludedPages:[]})}>确认为证据</Button>}</div></div>
          </article>)}
        </section>}
        <nav className="prep-tabs" aria-label="准备详情">{tabs.map(([id,label,count])=><button key={id} type="button" className={tab===id?'selected':''} aria-pressed={tab===id} onClick={()=>setChosenTab(id)}>{label}{count!==null&&<span>{count}</span>}</button>)}</nav>
        <div className="prep-tab-content" hidden={tab!=='files'}><FileList files={files} finished={finished}/></div>
        <div className="prep-tab-content" hidden={tab!=='activity'}><PreparationActivity record={record} task={task} running={running}/></div>
        <div className="prep-tab-content" hidden={tab!=='results'}><ResultList results={results}/></div>
        {!!contexts.length&&!waiting&&!checking&&<div className="prep-tab-content" hidden={tab!=='context'}><ContextList contexts={contexts} record={record} online={online} onConfirm={onConfirm} onApplySettings={onApplySettings} running={busy} stage={stage} onStage={onStage} onContinue={onContinue} canContinue={canContinue} selectedDocumentId={selectedDocumentId} onDocumentPick={onDocumentPick} onDraftChange={onDraftChange} onClaimPage={onClaimPage} onClaimEdit={onClaimEdit} onClaimRecheck={onClaimRecheck} onRetryDecomposition={onRetryDecomposition} reviewer={reviewer}/></div>}
        {!busy&&pending>0&&record.items.length>0&&<div className="preparation-bottom"><Button onClick={onReview}>查看已保存复核事项</Button></div>}
        {!running&&!ready&&<div className="preparation-bottom"><Button onClick={()=>onMaterials()}>查看已入卷材料</Button></div>}
    </div>;
}
