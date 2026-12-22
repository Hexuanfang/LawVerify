import { useEffect, useRef, useState } from 'react';
import { Auth, AccountPage, CaseLibrary } from './features/Library.jsx';
import { newCaseId } from './features/BatchIntake.jsx';
import { CaseOverview } from './features/CaseOverview.jsx';
import { ReviewWorkspace } from './features/ReviewWorkspace.jsx';
import { MaterialsPage } from './features/Materials.jsx';
import { ReportPage } from './features/Report.jsx';
import { PreparationPage } from './features/Preparation.jsx';
import { TaskCenter } from './features/TaskCenter.jsx';
import { persistTasks, restoreTasks, reusableJob, taskKey, updateTask } from './lib/task-ledger.js';
import { ClaimRecheckDialog } from './features/ClaimRecheckDialog.jsx';
import { HarnessRunContent, VerificationRunPage } from './features/HarnessRun.jsx';
import { WorkflowShell, WorkflowEmpty } from './components/WorkflowShell.jsx';
import { caseDocuments, documentWorkAction } from './lib/case-documents.js';
import { firstAffectedReview, pendingEditReview } from './lib/claim-adjustment.js';
import { registerFile, downloadFile, parseImportedMaterial, loadFile, sha256, isVisualOcr, removeCaseFiles } from './lib/files.js';
import { approvalStorageKey } from './lib/claim-approval.js';
import { cloudAccessDenied, defaultServicePermissions, migrateServicePermissions, sessionAllowsOnline } from './lib/service-permissions.js';
import { reviseWord, exportReviewedWord } from './lib/word.js';
import { applyDatePlan, canPass, changeMaterial, closed, confirmMaterialChange, dateLabel, markReferences, needsSupply, priorityItem, registerSupplement, updateItem } from './lib/review.js';
import { canResumeReview, claimReviewFragmentReady, claimReviewReady, claimReviewNote, importHarnessReceipt, isReviewTarget, needsRevisionReview, pendingReviewDocuments, rebindRevisionContext, recordClaimDecision, reviewCaseCause, reviewDisplayMessage, reviewReceiptMessage, revisedReviewItem, revisionReviewRequestMatches } from './lib/harness.js';
import { finishHarnessProgress, mergeHarnessProgress } from './lib/harness-run.js';
import { accountRequest, claimDecompositionPage, currentReview, editClaim, fromSnapshot, loadCases, nativeAvailable, preparationStatus, runPreparation, runReview, saveWord, toSnapshot, workspace } from './lib/native.js';
import { applyMaterialDraft, needsMaterialParsing, invalidateExcludedEvidence } from './lib/material-scope.js';
import { pendingSupplementTasks, recordSupplementDecision, recordSupplementRun, registerSupplementTask, supplementTaskState, taskLocation, trackSupplementMaterialChanges } from './lib/supplement-tasks.js';
import { claimDirectory, nextContinuousReview, rowClaimId } from './lib/claim-directory.js';
import demo from './data/demo.json';

const keys={cases:'hengye.react.cases.v1',active:'hengye.react.active',profile:'hengye.react.profile.v1',session:'hengye.react.session.v1',accountReturn:'lawverify.account.return.v1'};
function read(storage,key,fallback){try{return JSON.parse(storage.getItem(key))??fallback;}catch{return fallback;}}
function readCases(){if(nativeAvailable())return [];const value=read(localStorage,keys.cases,[demo]);return Array.isArray(value)?value:[demo];}
const emptyRecord={id:'',title:'',type:'',stage:'',documents:[],materials:[],items:[],history:[]};
const workingVersion=value=>typeof value==='string'?{workingFileId:value}:{workingFileId:value.hash,workingFile:value};
const profileOf=data=>({name:data.user.name,organization:data.organization.name,email:data.user.email,phone:data.user.phone,pointsBalance:data.pointsBalance});
const awaiting=record=>nativeAvailable()&&!record.demo?{...record,documents:record.documents.map(doc=>({...doc,phase:'awaiting'}))}:record;
const reviewStage=(record,document)=>['first_instance','second_instance','final_award'].includes(document?.reviewContext?.stage)?document.reviewContext.stage:
  record.stage?.includes('二审')?'second_instance':record.stage?.includes('仲裁')?'final_award':'first_instance';
const preparationKey=(record,online,rebindDocumentId=null)=>JSON.stringify([record.id,record.stage,record.type,record.plaintiff,record.defendant,record.side,record.court,record.range,online,
  record.materials.map(row=>[row.id,row.file?.hash,row.file?.name,row.parseRevision,row.status,row.type,row.evidenceScope,row.evidenceScopeMatch,row.evidenceExcludedPages]),
  record.documents.map(row=>[row.id,row.file?.hash,row.workingFile?.hash||row.workingFileId,row.documentType,row.id===rebindDocumentId?null:row.reviewContext,row.claimEdits?.digest])]);
const contextReady=(record,results)=>results.every(({result})=>{
  const upstream=result.document?.upstream;
  const context=record.documents.find(row=>row.id===result.documentId)?.reviewContext;
  return !upstream||context?.confirmed===true&&context.claimConfirmationPending!==true&&context.sourceKey===upstream.sourceKey;
});
const settingsCurrent=(document,results)=>{
  const upstream=results?.find(row=>row.result.documentId===document?.id)?.result.document?.upstream;
  return document?.reviewContext?.confirmed===true&&(!upstream||document.reviewContext.sourceKey===upstream.sourceKey);
};
const unconfirmedDocument=(record,results)=>record.documents.find(doc=>{
  const upstream=results.find(row=>row.result.documentId===doc.id)?.result.document?.upstream;
  return upstream&&(!settingsCurrent(doc,results)||doc.reviewContext.claimConfirmationPending===true);
});
const resumePreparationStage=record=>{
  const next=pendingReviewDocuments(record)[0]||record.documents[0];
  return !next?1:next.reviewContext?.confirmed?3:2;
};
const preparedFiles=record=>[...record.documents.map(row=>({id:row.id,name:row.name||row.title,role:'document',state:'ready'})),
  ...record.materials.map(row=>({id:row.id,name:row.name||row.title,role:'material',state:unparsedIntake(row)?'queued':row.status==='error'||row.requiresManualInput||row.unparsedRegions?.length?'warning':'ready',
    detail:row.error||`${row.regions?.length||0} 个解析分段`}))];
const unparsedIntake=needsMaterialParsing;
function projectMaterialPage(row,page,text){
  const prior=row.regions||[];
  return {...row,previousRegions:row.previousRegions||prior,parseRevision:(row.parseRevision||0)+1,
    regions:[...prior.filter(region=>(region.locator?.page||1)!==page),{id:`manual-${page}`,text,locator:{page},label:`第 ${page} 页（人工补录）`} ]};
}


export function App(){
  const [cases,setCases]=useState(readCases);
  const [caseId,setCaseId]=useState(()=>read(localStorage,keys.active,demo.id));
  const [profile,setProfile]=useState(()=>read(localStorage,keys.profile,{name:'沈律师',organization:''}));
  const [session,setSession]=useState(()=>read(sessionStorage,keys.session,sessionStorage.getItem(keys.session)?{mode:'offline'}:null));
  const [pointsWarning,setPointsWarning]=useState(null);
  const [view,setView]=useState(()=>sessionStorage.getItem(keys.session)?'library':'auth');
  const [accountOpen,setAccountOpen]=useState(false),[requestsOpen,setRequestsOpen]=useState(false);
  const accountRestore=useRef(read(sessionStorage,keys.accountReturn,null)),restorePlan=useRef(false);
  const [tasks,setTasks]=useState(()=>restoreTasks(localStorage)),[taskCenterOpen,setTaskCenterOpen]=useState(false);
  const taskRows=useRef(tasks),queuedTask=useRef(null);
  const [taskResumeNonce,setTaskResumeNonce]=useState(0);
  const [selection,setSelection]=useState({itemId:'due',documentId:'claim',citation:null});
  const [materialLocation,setMaterialLocation]=useState(null),[reviewReturnSource,setReviewReturnSource]=useState(null);
  const [supply,setSupply]=useState(''),[editing,setEditing]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [notice,setNotice]=useState(null),[undo,setUndo]=useState(null),[skipped,setSkipped]=useState([]),[roundEnd,setRoundEnd]=useState(false),[saved,setSaved]=useState(true);
  const [reviewReset,setReviewReset]=useState(0);
  const [failedSaveId,setFailedSaveId]=useState(null);
  const [loadingCases,setLoadingCases]=useState(nativeAvailable),[reviewRun,setReviewRun]=useState(null);
  const [recheckPrompt,setRecheckPrompt]=useState(null);
  const [preparation,setPreparation]=useState(null);
  const workflowMode='three';
  const [prepareStage,setPrepareStage]=useState(2);
  const native=nativeAvailable(),revisions=useRef(new Map()),pending=useRef(new Map()),reviewActive=useRef(false);
  const prepActive=useRef(false);
  const prepDrafts=useRef(new Set());
  const materialDraftDirty=useRef(false),materialScopeCache=useRef(new Map());
  const autoReview=useRef(null);
  const reviewFlow=useRef({mode:'doc',filter:'pending',sort:'risk'});
  const approvedDocumentRun=useRef(null);
  const caseFlow=useRef(null);
  const returnToPreparation=useRef(false);
  const materialsReturnView=useRef('review');
  const record=cases.find(row=>row.id===caseId)||cases[0]||emptyRecord;
  const item=record.items.find(row=>row.id===selection.itemId);
  const canUseCloud=()=>sessionAllowsOnline(session);
  const online=canUseCloud(),prepKey=preparationKey(record,online);
  const preparationReady=preparation?.key===prepKey&&preparation.state==='ready'&&!preparation.needsContextRefresh&&contextReady(record,preparation.results||[]);

  useEffect(()=>{const rows=preparation?.results?.[0]?.result?.materialScope;if(preparation?.caseId&&Array.isArray(rows))materialScopeCache.current.set(preparation.caseId,rows);},[preparation]);
  useEffect(()=>{if(native)return;try{localStorage.setItem(keys.cases,JSON.stringify(cases));setSaved(true);}catch{setSaved(false);}},[cases,native]);
  useEffect(()=>{try{localStorage.setItem(keys.profile,JSON.stringify(profile));}catch{}},[profile]);
  useEffect(()=>{try{localStorage.setItem(keys.active,JSON.stringify(caseId));}catch{}},[caseId]);

  useEffect(()=>{
    if(loadingCases||!session||!accountRestore.current)return;
    const savedReturn=accountRestore.current;
    accountRestore.current=null;
    const target=cases.find(row=>row.id===savedReturn.caseId);
    const savedDoc=target?.documents.find(doc=>doc.id===savedReturn.selection?.documentId);
    const savedItem=target?.items.find(row=>row.id===savedReturn.selection?.itemId&&row.docId===savedDoc?.id);
    const savedView=['library','case','materials','preparation','harness','review','report'].includes(savedReturn.view)?savedReturn.view:'library';
    if(target){
      setCaseId(target.id);
      setSelection({documentId:savedDoc?.id||target.documents[0]?.id||'',itemId:savedItem?.id||'',claimId:savedItem?savedReturn.selection.claimId:null,citation:savedItem?savedReturn.selection.citation:null});
      setPrepareStage(savedReturn.prepareStage===3?3:2);
      setMaterialLocation(target.materials.some(row=>row.id===savedReturn.materialLocation?.material)?savedReturn.materialLocation:null);
    }
    const nextView=!target&&savedView!=='library'?'library':!savedDoc&&['review','report','harness','preparation'].includes(savedView)?'case':savedView;
    restorePlan.current=nextView==='preparation';
    setView(nextView);setAccountOpen(true);
  },[loadingCases,session,cases]);

  useEffect(()=>{
    if(!restorePlan.current||view!=='preparation'||busy||loadingCases)return;
    restorePlan.current=false;showPreparation(prepareStage);
  },[view,busy,loadingCases,record.id,prepareStage]);

  function openAccountSettings(){
    sessionStorage.setItem(keys.accountReturn,JSON.stringify({view,caseId:record.id,selection,prepareStage,materialLocation}));
    setAccountOpen(true);
  }
  function closeAccountSettings(){sessionStorage.removeItem(keys.accountReturn);setAccountOpen(false);}

  useEffect(()=>{
    if(!native)return;
    let live=true;
    async function restore(){
      try{
        const rows=await loadCases();
        if(!live)return;
        rows.forEach(row=>revisions.current.set(row.record.id,row.revision));
        setCases(rows.map(row=>row.record));
        const savedSession=read(sessionStorage,keys.session,null);
        if(savedSession?.token){
          const data=await accountRequest('profile',undefined,savedSession.token);
          await enter({...savedSession,mode:'online',profile:profileOf(data)},()=>live);
        }
      }catch(issue){if(live){setError(issue.message);setNotice({message:issue.message});if(read(sessionStorage,keys.session,null)?.token){setSession(null);sessionStorage.removeItem(keys.session);setView('auth');}}}
      finally{if(live)setLoadingCases(false);}
    }
    restore();return ()=>{live=false;};
  },[native]);

  function putTask(identity,patch){
    const next=updateTask(taskRows.current,identity,patch);taskRows.current=next;setTasks(next);persistTasks(localStorage,next);
  }
  function taskFor(caseId,documentId,kind){return taskRows.current[taskKey(caseId,documentId,kind)];}
  function saveCase(next){
    if(!native||next.demo)return Promise.resolve(0);
    setSaved(false);
    const id=next.id;
    setFailedSaveId(value=>value===id?null:value);
    const task=(pending.current.get(id)||Promise.resolve()).catch(()=>{}).then(async()=>{
      const revision=await workspace('saveDocumentProjection',{caseId:id,revision:revisions.current.get(id)||0,snapshot:toSnapshot(next)});
      revisions.current.set(id,revision);
      return revision;
    });
    pending.current.set(id,task);
    task.then(()=>{if(pending.current.get(id)===task){pending.current.delete(id);setSaved(true);setFailedSaveId(value=>value===id?null:value);}},issue=>{if(pending.current.get(id)===task){setSaved(false);setFailedSaveId(id);setNotice({message:issue.message||String(issue)});}});
    return task;
  }
  function writeCase(next){setCases(previous=>previous.map(row=>row.id===next.id?next:row));return saveCase(next);}
  function selectItem(id,target=record,citation=null,claimId=null){
    const found=target.items.find(row=>row.id===id);
    setSelection({itemId:found?.id||'',documentId:found?.docId||target.documents[0]?.id||'',citation,claimId});
    setSupply('');setEditing(false);setError('');setRoundEnd(false);
  }
  function selectDocument(id){
    const items=record.items.filter(row=>row.docId===id);
    const row=claimDirectory(record,id,'doc','pending','',native,{sort:'risk'}).navigation.find(row=>!row.stale&&!row.referenceOnly);
    const first=row?.item||priorityItem(items)||items.find(row=>!claimReviewFragmentReady(record,row))||items[0];
    setSelection({itemId:first?.id||'',documentId:id,citation:null,claimId:row?rowClaimId(row):null});setSupply('');setEditing(false);setError('');setRoundEnd(false);
  }
  function openDocument(id){selectDocument(id);setView('review');}
  function resumeDocument(id){
    if(busy)return;
    const row=caseDocuments(record,native).find(value=>value.document.id===id);
    if(!row)return;
    const action=documentWorkAction(record,row,{native,preparation,run:reviewRun});
    selectDocument(id);
    caseFlow.current=null;autoReview.current=null;approvedDocumentRun.current=null;
    if(action.view==='review'){setView('review');return;}
    if(action.view==='harness'){setView('harness');return;}
    if(action.view==='materials'){setPrepareStage(2);prepareCase(record,{show:true,resumeStage:1});return;}
    if(action.view==='preparation'){setView('preparation');return;}
    if(action.view==='settings'||action.view==='claims'){showPreparation(action.view==='claims'?3:2);return;}
    startReview(id,false,{fromApproval:true});
  }
  function openCase(id,preferred,resumeFlow=false){
    const target=cases.find(row=>row.id===id);if(!target)return;
    autoReview.current=null;
    caseFlow.current=null;
    approvedDocumentRun.current=null;
    setRecheckPrompt(null);
    setReviewRun(null);setPrepareStage(2);
    setCaseId(id);setNotice(null);setUndo(null);setSkipped([]);
    const rows=caseDocuments(target,native),next=rows.find(row=>row.state==='machine')||rows.find(row=>row.state==='review');
    const activeItems=target.items.filter(item=>isReviewTarget(target.documents.find(doc=>doc.id===item.docId))&&(!resumeFlow||!next||item.docId===next.document.id));
    const chosen=activeItems.find(item=>item.id===preferred)||priorityItem(activeItems)||activeItems.find(item=>!claimReviewFragmentReady(target,item))||activeItems[0];
    selectItem(chosen?.id,target);
    if(resumeFlow&&next&&!chosen)setSelection({itemId:'',documentId:next.document.id,citation:null,claimId:null});
    const ready=preparation?.key===preparationKey(target,online)&&preparation.state==='ready'&&!preparation.needsContextRefresh&&contextReady(target,preparation.results||[]);
    if(resumeFlow&&native&&!target.demo&&pendingReviewDocuments(target).length){
      caseFlow.current=id;
      setReviewRun(null);
      const stage=resumePreparationStage(target);
      setPrepareStage(stage===1?2:stage);
      if(!ready)prepareCase(target,{show:true,resumeStage:stage});else setView('preparation');
      return;
    }
    setView((resumeFlow&&next?.state==='review')||(preferred&&target.documents.length)?'review':resumeFlow&&!next&&rows.some(row=>row.state==='complete')?'report':'case');
  }

  async function deleteCase(id){
    const target=cases.find(row=>row.id===id);
    if(!target||target.demo||target.sample)throw new Error('当前案件无法删除。');
    if(busy||prepActive.current||reviewActive.current)throw new Error('当前有任务正在运行，请暂停或完成后删除案件。');
    setBusy(true);
    const remaining=cases.filter(row=>row.id!==id);
    let cleanupWarning='';
    try {
      if(native){
        // 已发出的保存请求必须先结算，删除仍由工作区校验预期版本。
        let saveFailed=false;
        try{await pending.current.get(id);}catch{saveFailed=true;}
        for(const task of Object.values(taskRows.current).filter(row=>row.identity?.caseId===id&&row.jobId&&['running','restoring'].includes(row.state))){
          let status;
          try{status=await workspace('readEvidenceReview',{review:{jobId:task.jobId,after:0}});}
          catch(issue){if(String(issue.message).includes('已失效'))continue;throw issue;}
          if(!status.done&&(!status.identity||status.identity.caseId===id))throw new Error('该案件的后台任务仍在运行，请在任务中心暂停或完成后删除。');
        }
        const revision=revisions.current.get(id);
        if(!Number.isInteger(revision)||revision<=0)throw new Error('无法确认案件保存版本，请重新打开案件库。');
        try{
          if(await workspace('deleteWorkspaceCase',{caseId:id,revision})!==true)throw new Error('未收到案件删除成功的回执，请重试。');
        }catch(issue){
          if(String(issue.message).includes('案卷版本已变化')){
            if(saveFailed)throw new Error('案件还有未保存的修改，并且保存版本已变化，请先处理保存冲突。');
            const latest=await workspace('loadWorkspaceCase',{caseId:id});
            if(latest?.snapshot?.schemaVersion===1&&latest.snapshot.id===id){
              revisions.current.set(id,latest.revision);
              pending.current.delete(id);
              setFailedSaveId(value=>value===id?null:value);
              setCases(previous=>previous.map(row=>row.id===id?fromSnapshot(latest.snapshot):row));
              throw new Error('案件已更新，请核对最新案件信息后再次确认删除。');
            }
          }
          throw issue;
        }
      }else{
        localStorage.setItem(keys.cases,JSON.stringify(remaining));
        try{await removeCaseFiles(target,remaining);}catch{cleanupWarning='浏览器案卷记录已移除，部分本地文件清理失败。';}
      }
      revisions.current.delete(id);
      pending.current.delete(id);
      materialScopeCache.current.delete(id);
      setFailedSaveId(value=>value===id?null:value);
      const nextTasks=Object.fromEntries(Object.entries(taskRows.current).filter(([,task])=>task.identity?.caseId!==id));
      taskRows.current=nextTasks;setTasks(nextTasks);persistTasks(localStorage,nextTasks);
      if(queuedTask.current?.identity?.caseId===id)queuedTask.current=null;
      try{
        for(const doc of target.documents)localStorage.removeItem(approvalStorageKey(id,doc.id));
        if(read(sessionStorage,keys.accountReturn,null)?.caseId===id)sessionStorage.removeItem(keys.accountReturn);
      }catch{cleanupWarning||='案件已删除，部分本机界面草稿清理失败。';}
      if(accountRestore.current?.caseId===id)accountRestore.current=null;
      if(preparation?.caseId===id)setPreparation(null);
      if(record.id===id){
        setCaseId(remaining[0]?.id||'');
        selectItem(null,remaining[0]||emptyRecord);
        setUndo(null);setSkipped([]);setReviewRun(null);setRecheckPrompt(null);
        setMaterialLocation(null);setReviewReturnSource(null);setPrepareStage(2);
        prepDrafts.current.clear();materialDraftDirty.current=false;
        autoReview.current=null;caseFlow.current=null;approvedDocumentRun.current=null;
      }
      setCases(remaining);
      if(!pending.current.size)setSaved(true);
      setNotice({message:cleanupWarning||'案件已删除。'});
    }finally{setBusy(false);}
  }

  async function prepareCase(target,{show=false,files=preparedFiles(target),retryDocumentId=null,resumeStage=resumePreparationStage(target),approvalBinding=false,permissionDocumentId=null}={}){
    if(!native||target.demo||prepActive.current)return;
    const online=canUseCloud();
    const base={key:preparationKey(target,online),caseId:target.id,state:'running',files,results:[],fileProgress:null,cancellable:true,retryDocumentId,resumeStage,approvalBinding};
    let activeJob=null;
    prepActive.current=true;setBusy(true);setPreparation(base);
    if(show)setView('preparation');
    try{
      if(online){
        const migrated=migrateServicePermissions(target,[...pendingReviewDocuments(target).map(doc=>doc.id),retryDocumentId,permissionDocumentId]);
        if(migrated!==target){await saveCase(migrated);target=migrated;setCases(previous=>previous.map(row=>row.id===migrated.id?migrated:row));base.key=preparationKey(target,online);setPreparation(value=>({...value,key:base.key}));}
      }
      const visualName=row=>row.file?.name||row.name||row.title;
      const queued=target.materials.filter(row=>unparsedIntake(row)||(online&&row.evidenceScope!=='exclude'&&
        isVisualOcr(visualName(row))&&row.status==='ready'&&row.regions?.length&&
        row.parserVersion!=='glm-document-v1'&&row.previousRegions==null));
      const queuedVisual=queued.map(visualName).filter(isVisualOcr);
      const intakeIdentity={caseId:target.id,documentId:null,kind:'preparation',revision:revisions.current.get(target.id),hash:null,allowOnline:online};
      if(queued.length){activeJob={identity:intakeIdentity};putTask(intakeIdentity,{state:'running',jobId:null,message:'正在整理案卷材料',progress:{done:0,total:queued.length}});}
      if(queuedVisual.length&&!online)throw new Error('请登录后继续解析待处理的 PDF／图片。原件已保留。');
      for(const [index,entry] of queued.entries()){
        if(!prepActive.current)throw new Error('核验已暂停。');
        if(isVisualOcr(visualName(entry))&&!canUseCloud())throw new Error('登录已失效，请重新登录后继续解析。');
        const task={done:index,total:queued.length,name:entry.name,phase:'parse'};
        setPreparation(value=>({...value,files:value.files.map(file=>file.id===entry.id?{...file,state:'parse'}:file),fileProgress:task}));
        const parsed=await parseImportedMaterial(await loadFile(entry),entry,target.id,false,
          page=>setPreparation(value=>({...value,fileProgress:{...task,page}})),canUseCloud());
        target=trackSupplementMaterialChanges({...target,materials:target.materials.map(row=>row.id===entry.id?parsed:row)},[entry.id]);
        await writeCase(target);
        base.key=preparationKey(target,online);base.files=preparedFiles(target);
        setPreparation(value=>({...value,key:base.key,files:base.files,fileProgress:null}));
        if(cloudAccessDenied(parsed.error))throw new Error(parsed.error);
        putTask(intakeIdentity,{progress:{done:index+1,total:queued.length}});
      }
      if(queued.length){putTask(intakeIdentity,{state:!prepActive.current?'paused':target.materials.some(row=>queued.some(entry=>entry.id===row.id)&&row.status!=='ready')?'partial':'complete',message:'已保存材料解析结果。'});activeJob=null;}
      if(!prepActive.current)throw new Error('核验已暂停。');
      const request=autoReview.current;
      const automatic=revisionReviewRequestMatches(request,target,online,preparationKey(target,online,request?.documentId))?request:null;
      if(!automatic)autoReview.current=null;
      await pending.current.get(target.id);
      const revision=revisions.current.get(target.id);
      if(!revision)throw new Error('案卷尚未保存，请重新打开案卷。');
      const documents=target.documents.length?target.documents:[null];
      const statuses=[];
      for(const doc of documents){
        if(!prepActive.current)throw new Error('核验已暂停。');
        statuses.push(await preparationStatus(target.id,revision,doc,reviewStage(target,doc),online));
      }
      if(!prepActive.current)throw new Error('准备已取消。');
      const missing=statuses.some(row=>!row.ready);
      if(missing)setView('preparation');
      if(retryDocumentId&&!online)throw new Error('当前为离线模式，请登录后重试未闭合批次。');
      const results=[];
      for(const [index,doc] of documents.entries()){
        if(!prepActive.current)throw new Error('准备已取消。');
        const name=doc?.title||doc?.name||'材料索引';
        let result=statuses[index],progress=preparation?.caseId===target.id?preparation.results?.find(row=>row.result.documentId===(doc?.id||null))?.progress:null;
        if(!result.ready||doc?.id===retryDocumentId){
          if(online&&!canUseCloud())throw new Error('登录已失效，请重新登录后继续核验。');
          progress=null;
          setPreparation(value=>({...value,current:name,currentDocumentId:doc?.id||null,progress:null}));
          const savedTask=taskFor(target.id,doc?.id,'preparation');
          const resumeJob=reusableJob(savedTask,revision,doc,online);
          result=await runPreparation(target.id,revision,doc,reviewStage(target,doc),{allowOnline:online,retryDecomposition:resumeJob?.identity.retryDecomposition??doc?.id===retryDocumentId,active:()=>prepActive.current,resumeJob,
            onJob:job=>{activeJob=job;putTask(job.identity,{jobId:job.jobId,state:'running',message:'',progress:null});},
            update:value=>{progress=value;setPreparation(task=>({...task,progress:value}));if(activeJob){const phase=value.phase||value;putTask(activeJob.identity,{progress:{done:phase.done,total:phase.total}});}}});
          if(activeJob){putTask(activeJob.identity,{state:'complete',message:'准备产物已保存。'});activeJob=null;}
          if(doc?.id===retryDocumentId){base.retryDocumentId=null;setPreparation(value=>({...value,retryDocumentId:null}));}
        }
        const existingTask=taskFor(target.id,doc?.id,'preparation');if(result.ready&&existingTask?.state==='restoring'&&existingTask.identity.revision===revision)putTask(existingTask.identity,{state:'complete',message:'已恢复当前准备产物。'});
        results.push({name,result,progress});
        setPreparation(value=>({...value,results:[...results],current:null,currentDocumentId:null,progress:null}));
      }
      if(!prepActive.current)throw new Error('准备已取消。');
      const checked=invalidateExcludedEvidence(target,results);
      if(checked!==target){await writeCase(checked);setView('preparation');}
      if(automatic&&checked===target){
        const document=target.documents.find(row=>row.id===automatic.documentId);
        const result=results.find(row=>row.result.documentId===document.id)?.result;
        const rebound=rebindRevisionContext(document,automatic.previous,result,automatic.changes);
        if(rebound){
          const next={...target,documents:target.documents.map(row=>row.id===document.id?{...row,reviewContext:rebound}:row)};
          await writeCase(next);
        }
      }
      setPreparation({...base,results,state:'ready',resumeStage:null,error:'',cancellable:false});
      if(!target.documents.length){caseFlow.current=null;setView('case');return;}
      if(!contextReady(target,results)){
        const next=pendingReviewDocuments(target)[0]||unconfirmedDocument(target,results);
        if(next&&caseFlow.current===target.id){setSelection({itemId:'',documentId:next.id,citation:null,claimId:null});setPrepareStage(settingsCurrent(next,results)?3:2);}
        setView('preparation');
      }
    }catch(issue){
      if(activeJob)putTask(activeJob.identity,{state:prepActive.current?'failed':'paused',message:issue.message});
      autoReview.current=null;
      caseFlow.current=null;
      setPreparation(value=>({...value,key:preparationKey(target,online),state:prepActive.current?'error':'paused',
        error:prepActive.current?issue.message||String(issue):'已保存的材料和准备产物会在继续时复用。',cancellable:false}));
      setView('preparation');
    }finally{prepActive.current=false;setBusy(false);}
  }

  useEffect(()=>{
    if(!native||record.demo||!record.id||busy||!saved||loadingCases||prepActive.current)return;
    if(!record.documents.length&&!record.materials.length)return;
    if(!autoReview.current&&!(view==='preparation'&&caseFlow.current===record.id&&preparation?.key!==prepKey))return;
    if(preparation?.key===prepKey&&['ready','blocked','error','paused','waiting'].includes(preparation.state))return;
    prepareCase(record,{show:true,resumeStage:resumePreparationStage(record)});
  },[native,prepKey,selection.documentId,view,busy,saved,loadingCases]);

  useEffect(()=>{
    const request=autoReview.current;
    if(!request||busy||!saved||!preparationReady||!['review','preparation'].includes(view))return;
    autoReview.current=null;
    if(revisionReviewRequestMatches(request,record,online,preparationKey(record,online,request.documentId)))
      startReview(request.documentId,false,{automatic:true,itemId:request.itemId});
  },[prepKey,preparationReady,busy,saved,view]);

  useEffect(()=>{
    if(caseFlow.current!==record.id||busy||!saved||preparation?.key!==prepKey||preparation.state!=='ready'||preparation.needsContextRefresh)return;
    if(view!=='preparation'&&!(view==='harness'&&reviewRun?.state==='complete'))return;
    const next=pendingReviewDocuments(record)[0];
    if(next){
      const result=preparation.results?.find(row=>row.result.documentId===next.id);
      if(!result||!contextReady(record,[result]))return;
    }
    caseFlow.current=null;
    if(next)startReview(next.id,false,{fromApproval:true});
  },[record,preparation,prepKey,busy,saved,view,reviewRun?.state]);

  useEffect(()=>{
    const request=approvedDocumentRun.current;
    if(!request||busy||!saved||view!=='preparation'||preparation?.state!=='ready'||preparation.key!==prepKey)return;
    approvedDocumentRun.current=null;
    const document=record.documents.find(row=>row.id===request.documentId);
    const result=preparation.results?.find(row=>row.result.documentId===request.documentId);
    if(request.caseId!==record.id||!document||document.reviewContext?.confirmedAt!==request.confirmedAt||!result?.result.document?.upstream||!contextReady(record,[result])){
      setNotice({message:'当前文书的准备绑定有变化，请核对最新方案与主张后继续。'});return;
    }
    if(result.result.document.upstream.unmappedApprovals?.length){
      setPrepareStage(2);setNotice({message:'部分已批准专项未能绑定最新准备结果，请在核验方案中重新确认。'});return;
    }
    if(pendingEditReview(record,document)){requestClaimRecheck(document,[],{editRevision:document.claimEdits.revision});return;}
    startReview(document.id,false,{fromApproval:true});
  },[record,preparation,busy,saved,view,prepKey]);

  async function showPreparation(stage=prepareStage){
    if(![2,3].includes(stage))stage=prepareStage;
    caseFlow.current=null;autoReview.current=null;approvedDocumentRun.current=null;
    setPrepareStage(stage);
    setView('preparation');
    if(prepActive.current||!native||record.demo)return;
    if(preparation?.key===prepKey){
      if(preparation.state!=='ready')setPreparation(value=>({...value,resumeStage:stage}));
      return;
    }
    // 浏览流程只读取当前保存的准备结果，真正的更新由继续核验或确认设置触发。
    const base={key:prepKey,caseId:record.id,files:preparedFiles(record),results:[],resumeStage:stage,cancellable:false};
    setPreparation({...base,state:'checking'});
    setBusy(true);
    try{
      await pending.current.get(record.id);
      const revision=revisions.current.get(record.id);
      const results=[];
      for(const doc of record.documents.length?record.documents:[null]){
        const result=await preparationStatus(record.id,revision,doc,reviewStage(record,doc),online);
        if(result.ready)results.push({name:doc?.title||doc?.name||'材料索引',result,progress:null});
      }
      const ready=results.length===(record.documents.length||1)&&!record.materials.some(unparsedIntake);
      setPreparation({...base,results,state:ready?'ready':'waiting'});
    }catch(issue){setPreparation({...base,state:'waiting',error:issue.message||String(issue)});}
    finally{setBusy(false);}
  }
  function continueCaseFlow(documentId=null){
    if(typeof documentId==='string'){
      const document=record.documents.find(row=>row.id===documentId);
      if(document&&isReviewTarget(document)&&document.reviewContext?.confirmed===true&&document.reviewContext.claimConfirmationPending!==true){
        caseFlow.current=null;
        if(!pendingReviewDocuments(record).some(row=>row.id===documentId)){openDocument(documentId);return;}
        startReview(documentId,false,{fromApproval:true});return;
      }
    }
    const next=pendingReviewDocuments(record)[0];
    if(!next){setView(record.documents.length?'review':'case');return;}
    caseFlow.current=record.id;
    if(!preparationReady){prepareCase(record,{show:true,resumeStage:resumePreparationStage(record)});return;}
    startReview(next.id,false,{continuous:true});
  }
  function retryPreparation(){
    if(preparation?.retryDocumentId){
      caseFlow.current=null;autoReview.current=null;
      prepareCase(record,{show:true,retryDocumentId:preparation.retryDocumentId,resumeStage:preparation.resumeStage||3});return;
    }
    caseFlow.current=approvedDocumentRun.current?.caseId===record.id?null:pendingReviewDocuments(record).length?record.id:null;
    prepareCase(record,{show:true,resumeStage:preparation?.resumeStage||resumePreparationStage(record),approvalBinding:preparation?.approvalBinding===true});
  }
  async function retryClaimDecomposition(document){
    if(busy||!online)return;
    if(prepDrafts.current.size&&!window.confirm('未保存的核验设置将在重试后重新载入，是否继续？'))return;
    caseFlow.current=null;autoReview.current=null;prepDrafts.current.clear();
    let target=record;
    if(record.harnessReceipts?.[document.id]){
      target={...record,documents:record.documents.map(row=>row.id===document.id?{...row,phase:'awaiting',evidenceScopeStale:true}:row)};
      setBusy(true);
      try{await writeCase(target);}catch(issue){setError(issue.message||String(issue));return;}finally{setBusy(false);}
    }
    await prepareCase(target,{show:true,retryDocumentId:document.id,resumeStage:3});
  }
  async function confirmReviewContext(id,reviewContext){
    if(busy)throw new Error('当前任务正在执行，请稍后提交。');
    if([...prepDrafts.current].some(docId=>docId!==id)&&!window.confirm('其他文书还有未保存的核验设置。本次保存后将重新载入这些设置，是否继续？'))throw new Error('已保留当前设置，请先保存其他文书的修改。');
    if(autoReview.current?.documentId!==id)autoReview.current=null;
    const confirmed={...defaultServicePermissions(reviewContext),claimConfirmationPending:false,confirmedAt:new Date().toISOString(),confirmedBy:session?.mode==='online'?profile.name||'当前登录账户':'本机操作人'};
    const phase=isReviewTarget({reviewContext:confirmed})?'awaiting':'reference';
    const next={...record,documents:record.documents.map(row=>row.id===id?{...row,reviewContext:confirmed,phase}:row)};
    caseFlow.current=null;
    setBusy(true);
    try{
      await saveCase(next);
      prepDrafts.current.delete(id);
      setCases(previous=>previous.map(row=>row.id===next.id?next:row));
      if(phase==='reference'){
        const nextDocument=unconfirmedDocument(next,preparation?.results||[]);
        if(nextDocument){
          setPreparation(value=>({...value,key:preparationKey(next,online),needsContextRefresh:true}));
          setSelection({itemId:'',documentId:nextDocument.id,citation:null,claimId:null});
          setPrepareStage(settingsCurrent(nextDocument,preparation.results)?3:2);
        }else setView('case');
        return;
      }
      approvedDocumentRun.current={caseId:next.id,documentId:id,confirmedAt:confirmed.confirmedAt};
      setPrepareStage(3);
      await prepareCase(next,{show:true,resumeStage:3,approvalBinding:true});
    }finally{setBusy(false);}
  }
  async function applyReviewSettings(id,reviewContext){
    if(busy)throw new Error('当前任务正在执行，请稍后提交。');
    if([...prepDrafts.current].some(docId=>docId!==id)&&!window.confirm('其他文书还有未保存的核验设置。本次保存后将重新载入这些设置，是否继续？'))throw new Error('已保留当前设置，请先保存其他文书的修改。');
    caseFlow.current=null;autoReview.current=null;approvedDocumentRun.current=null;
    const confirmed={...defaultServicePermissions(reviewContext),confirmed:true,claimConfirmationPending:true,claimApproval:{},claimEditApprovalRevision:record.documents.find(doc=>doc.id===id)?.claimEdits?.revision||0,confirmedAt:new Date().toISOString(),confirmedBy:online?profile.name||'当前登录账户':'本机操作人'};
    const next={...record,documents:record.documents.map(row=>row.id===id?{...row,reviewContext:confirmed,phase:'awaiting'}:row)};
    setBusy(true);
    try{
      await saveCase(next);prepDrafts.current.delete(id);
      setCases(previous=>previous.map(row=>row.id===next.id?next:row));
      setPrepareStage(3);
      await prepareCase(next,{show:true,resumeStage:3});
    }finally{setBusy(false);}
  }
  async function enter(identity,isCurrent=()=>true){
    if(!isCurrent())return;
    let nextProfile=identity.profile,balance=null,balanceNotice=null;
    if(identity.mode==='online'&&identity.token){
      if(Number.isSafeInteger(nextProfile?.pointsBalance))balance=nextProfile.pointsBalance;
      try{
        const entitlements=await accountRequest('entitlements',undefined,identity.token);
        if(!Number.isSafeInteger(entitlements?.pointsBalance))throw new Error('积分余额回执无效。');
        balance=entitlements.pointsBalance;
      }catch{
        if(balance===null)balanceNotice={message:'暂时无法获取剩余积分，请在账户中心查看。'};
      }
      nextProfile={...nextProfile,pointsBalance:balance};
    }
    if(!isCurrent())return;
    if(nextProfile)setProfile(nextProfile);
    setPointsWarning(balance!==null&&balance<=0?balance:null);
    setNotice(balanceNotice);
    const next={mode:identity.mode,identity:identity.identity||'',...(identity.token?{token:identity.token}:{})};
    setSession(next);sessionStorage.setItem(keys.session,JSON.stringify(next));setView('library');
  }
  function updatePrepDraft(id,dirty){if(dirty)prepDrafts.current.add(id);else prepDrafts.current.delete(id);}
  function mayLeavePreparation(){return view!=='preparation'||!prepDrafts.current.size||window.confirm('核验设置或主张批准尚未保存，是否离开当前准备页面？');}
  function mayLeaveMaterials(){return view!=='materials'||!materialDraftDirty.current||window.confirm('材料范围或解析修正尚未保存，是否放弃并离开？');}
  function showLibrary(){if(!busy&&mayLeavePreparation()&&mayLeaveMaterials()){autoReview.current=null;caseFlow.current=null;approvedDocumentRun.current=null;setSupply('');setEditing(false);setNotice(null);setView('library');}}
  function showMaterials(ref=null){if(!busy&&mayLeavePreparation()){
    caseFlow.current=null;autoReview.current=null;approvedDocumentRun.current=null;
    if(view!=='materials'){
      returnToPreparation.current=view==='preparation';materialsReturnView.current=view;
    }
    if(view!=='materials'){setMaterialLocation(ref?.material?ref:null);setView('materials');}
  }}
  function returnFromMaterials(){
    if(!mayLeaveMaterials())return;
    if(returnToPreparation.current){returnToPreparation.current=false;showPreparation(prepareStage);return;}
    if(materialsReturnView.current==='review'&&record.materials.some(row=>row.id===materialLocation?.material))setReviewReturnSource(materialLocation);
    setView(materialsReturnView.current);
  }
  function showReport(){if(record.documents.length&&!busy&&mayLeavePreparation()&&mayLeaveMaterials()){setSupply('');setEditing(false);setView('report');}}
  function showRequests(){
    if(busy||!record.documents.length)return;
    if(view!=='review'){
      if(!mayLeavePreparation()||!mayLeaveMaterials())return;
      caseFlow.current=null;autoReview.current=null;setEditing(false);setSupply('');setView('review');
    }
    setRequestsOpen(true);
  }
  function pickWorkflowDocument(id){
    if(busy||!record.documents.some(doc=>doc.id===id))return;
    const selected=record.documents.find(doc=>doc.id===id);
    if(view==='preparation'&&!isReviewTarget(selected)){
      if(!mayLeavePreparation())return;
      caseFlow.current=null;autoReview.current=null;selectDocument(id);setView('review');return;
    }
    if(view==='preparation'&&prepareStage===3&&!settingsCurrent(selected,preparation?.results))setPrepareStage(2);
    selectDocument(id);
  }
  function goWorkflowStage(stage){
    if(busy)return;
    if(stage>1&&!record.documents.length){setView('case');return;}
    if(editing&&!window.confirm('当前正文修改尚未采纳，是否离开？'))return;
    if(stage!==2&&stage!==3&&stage!==6&&!mayLeavePreparation())return;
    if(stage!==6&&!mayLeaveMaterials())return;
    setEditing(false);setSupply('');caseFlow.current=null;autoReview.current=null;approvedDocumentRun.current=null;
    if(stage===1){setView('case');return;}
    if(stage===2||stage===3){
      const selected=record.documents.find(doc=>doc.id===selection.documentId)||record.documents[0];
      const requested=stage===3&&!settingsCurrent(selected,preparation?.results)?2:stage;
      setPrepareStage(requested);
      if(native&&!record.demo&&record.documents.length){showPreparation(requested);return;}
      setView('preparation');return;
    }
    if(stage===4){setView('harness');return;}
    if(stage===5){setView('review');return;}
    showReport();
  }
  function advance(next,fromId,skip=skipped,claimId=selection.claimId){
    const row=nextContinuousReview(record,next,selection.documentId,fromId,claimId,{...reviewFlow.current,native,stopAtBoundary:true},skip);
    if(row){selectItem(row.item.id,next,null,rowClaimId(row));return;}
    const targets=caseDocuments(next,native).filter(row=>row.state!=='reference');
    if(targets.length&&targets.every(row=>row.state==='complete')){
      setRoundEnd(false);setView('report');
    }else setRoundEnd(true);
  }
  function commit(next,message,{move=false,undoable=false,returnId=null}={}){
    setUndo(undoable?{record,selection,skipped}:null);const saving=writeCase(next);
    setNotice({message,returnId,undoable});setError('');setSupply('');setEditing(false);
    setSelection(value=>({...value,citation:null}));if(move)saving.then(()=>advance(next,item?.id)).catch(issue=>setError(issue.message||'核验结论保存失败。'));
    return saving;
  }
  function update(patch,history,message,move=false){
    if(!item||busy)return;
    commit(updateItem(record,item.id,patch,history),message,{move,undoable:move,returnId:move&&!closed({...item,...patch})?item.id:null});
  }
  function undoLast(){
    if(!undo||busy)return;
    writeCase(undo.record);setSelection(undo.selection);setSkipped(undo.skipped);setRoundEnd(false);setUndo(null);setNotice({message:'已撤销最近一次操作。'});
  }

  async function storeIntakeBatch(target,batch,updateProgress=()=>{},updateFile=()=>{}){
    let next=target,documentsAdded=0,duplicates=0;
    const materialsAdded=[],failures=[],failedIds=[];
    for(const [index,row] of batch.entries()){
      const {file}=row,document=row.role==='document',collection=document?'documents':'materials';
      const task={done:index,total:batch.length,name:file.name,phase:'store'};
      updateProgress(task);updateFile(index,'store');
      let candidate,entry;
      try{
        if(!file.size||document&&(!/\.docx$/i.test(file.name)||file.size>64*1024*1024))throw new Error('待核文书须为非空且不超过 64 MiB 的 DOCX。');
        const hash=await sha256(file);
        if(next[collection].some(value=>(value.file?.hash||value.sha256)===hash)){duplicates++;updateFile(index,'ready','已跳过相同原件');continue;}
        entry=await registerFile(file,document?'document':'material',next.demo?'':next.id);
        entry.path=row.path||file.name;
        if(document)entry={...entry,documentType:row.type||'待识别',...(native&&!next.demo?{phase:'awaiting'}:{})};
        else{
          entry={...entry,type:'evidence',group:row.role==='reference'?'专项对照材料':'案件证据',...(row.role==='reference'?{evidenceScope:'exclude'}:row.confirmedEvidence?{evidenceScope:'include'}:{})};
          if(native&&!next.demo)entry={...entry,status:'queued',parseRevision:0};
          else entry=await parseImportedMaterial(file,entry,next.demo?'':next.id,false,page=>updateProgress({...task,phase:'parse',page}));
        }
        candidate={...next,[collection]:[...next[collection],entry]};
        if(!document)candidate=awaiting(candidate);
      }catch(issue){failures.push(`${file.name}：${issue.message||String(issue)}`);failedIds.push(row.id);updateFile(index,'warning',issue.message);continue;}
      try{await saveCase(candidate);}catch(issue){
        failures.push(`${file.name}：${issue.message||String(issue)}，剩余文件尚未入卷。`);failedIds.push(...batch.slice(index).map(value=>value.id));updateFile(index,'warning',issue.message);break;
      }
      next=candidate;
      setCases(previous=>previous.map(value=>value.id===candidate.id?candidate:value));
      if(document)documentsAdded++;else materialsAdded.push({entry,file});
      updateFile(index,document||!native||next.demo?'ready':'queued');
    }
    updateProgress({done:batch.length-failedIds.length,total:batch.length,phase:'save'});
    return {record:next,documentsAdded,materialsAdded,duplicates,failures,failedIds};
  }
  function intakeMessage(result){
    return [`已添加 ${result.documentsAdded} 份文书、${result.materialsAdded.length} 份材料`,result.duplicates?`跳过 ${result.duplicates} 份相同原件`:'',...result.failures].filter(Boolean).join('。');
  }
  async function createCase(data,batch,updateProgress=()=>{}){
    const id=data.id||newCaseId(),initial={...data,id,demo:false,documents:[],materials:[],items:[],history:[]};
    await saveCase(initial);
    setCases(previous=>[initial,...previous]);setCaseId(id);setSelection({itemId:'',documentId:'',citation:null});setReviewRun(null);setPrepareStage(2);autoReview.current=null;caseFlow.current=null;setPreparation(null);
    if(!batch.length){setView('case');return;}
    setBusy(true);
    const rows=batch.map(row=>({id:row.id,name:row.file.name,role:row.role==='document'?'document':'material',state:'queued'}));
    if(native){setPreparation({caseId:id,state:'running',files:rows,results:[],fileProgress:null,cancellable:false,resumeStage:1});setView('preparation');}
    const progress=value=>{if(native)setPreparation(task=>({...task,fileProgress:value}));else updateProgress(value);};
    const updateFile=(index,state,detail)=>{rows[index]={...rows[index],state,detail};if(native)setPreparation(value=>({...value,files:[...rows]}));};
    try{
      const result=await storeIntakeBatch(initial,batch,progress,updateFile),next=result.record;
      selectItem(null,next);setNotice({message:intakeMessage(result)});
      if(native&&next.documents.length+next.materials.length&&!result.failedIds.length){
        caseFlow.current=next.documents.length?id:null;
        await prepareCase(next,{show:true,resumeStage:1});
      }else{setPreparation(null);setView('case');}
    }finally{setBusy(false);}
  }
  async function importBatch(batch,updateProgress=()=>{}){
    if(busy)return {message:'当前有核验任务，请稍后入卷。',failedIds:batch.map(row=>row.id)};
    setBusy(true);caseFlow.current=null;autoReview.current=null;
    try{
      const result=await storeIntakeBatch(record,batch,updateProgress);let next=result.record;
      if(result.documentsAdded||result.materialsAdded.length)setPreparation(null);
      if(native&&!next.demo&&result.materialsAdded.length&&!result.failedIds.length){
        let cloudDenied=false;
        for(const [index,{entry,file}] of result.materialsAdded.entries()){
          if(isVisualOcr(file.name)&&(cloudDenied||!canUseCloud()))continue;
          const task={done:index,total:result.materialsAdded.length,name:file.name,phase:'parse'};
          try{
            const parsed=await parseImportedMaterial(file,entry,next.id,false,page=>updateProgress({...task,page}),canUseCloud());
            const candidate=awaiting({...next,materials:next.materials.map(value=>value.id===entry.id?parsed:value)});
            await saveCase(candidate);next=candidate;setCases(previous=>previous.map(value=>value.id===candidate.id?candidate:value));
            if(cloudAccessDenied(parsed.error)){cloudDenied=true;result.failures.push(`${file.name}：${parsed.error}`);}
          }catch(issue){result.failures.push(`${file.name}：${issue.message||String(issue)}，已保留入卷原件。`);break;}
        }
        const pendingMaterials=next.materials.filter(value=>result.materialsAdded.some(({entry})=>entry.id===value.id)&&value.status!=='ready').length;
        if(pendingMaterials)result.failures.push(`${pendingMaterials} 份新材料待解析或补录`);
      }
      const message=intakeMessage(result);setNotice({message});
      return {message,failedIds:result.failedIds};
    }finally{setBusy(false);}
  }
  async function startReview(id,forceFull=true,{automatic=false,itemId=null,continuous=false,claimSelection=null,fromApproval=false}={}){
    if(!native||busy||!id)return;
    const document=record.documents.find(row=>row.id===id);
    if(!document||!isReviewTarget(document))return;
    if(document.reviewContext?.claimConfirmationPending===true){if(selection.documentId!==id)selectDocument(id);setNotice({message:'请先完成本份文书的主张批准。'});showPreparation(3);return;}
    const online=canUseCloud();
    const savedTask=taskFor(record.id,id,'review'),resumeJob=reusableJob(savedTask,revisions.current.get(record.id),document,online);
    if(resumeJob){claimSelection=resumeJob.identity.claimSelection||null;forceFull=resumeJob.identity.forceFull;}
    if(online&&defaultServicePermissions(document.reviewContext)!==document.reviewContext){
      if(selection.documentId!==id)selectDocument(id);
      const next={...record,documents:record.documents.map(row=>row.id===id?{...row,phase:'awaiting'}:row)};
      await prepareCase(next,{show:true,resumeStage:3,permissionDocumentId:id});
      return;
    }
    const supplements=pendingSupplementTasks(record,document);
    if((pendingEditReview(record,document)&&claimSelection?.editRevision!==document.claimEdits.revision)||supplements.length&&JSON.stringify(claimSelection?.supplementTaskIds)!==JSON.stringify(supplements.map(task=>task.id).sort())){
      await requestClaimRecheck(document,[],{editRevision:pendingEditReview(record,document)?document.claimEdits.revision:null});return;
    }
    const selectedConfirmed=document.reviewContext?.confirmed===true&&document.reviewContext.claimConfirmationPending!==true;
    // 单份已确认文书可以直接检查自己的准备回执，其他文书暂待更新不会阻止本份核验。
    if(!preparationReady&&!claimSelection&&!selectedConfirmed){await prepareCase(record,{show:true,resumeStage:resumePreparationStage(record)});return;}
    autoReview.current=null;
    if(selection.documentId!==id)selectDocument(id);
    setBusy(true);setError('');setNotice(null);reviewActive.current=true;
    let activeJob=null;
    setReviewRun({state:'running',documentId:id,documentTitle:document.title||document.name,claimSelection,fromApproval,
      progress:{total:0,fragments:[],phase:{stage:'harness_start',done:0,total:0}}});setView('harness');
    const finishRun=(state,message)=>setReviewRun(value=>({...value,state,message}));
    try{
      await pending.current.get(record.id);
      const revision=revisions.current.get(record.id);
      if(!revision)throw new Error('请先保存案卷再启动核验。');
      const stage=reviewStage(record,document);
      const ready=await preparationStatus(record.id,revision,document,stage,online);
      if(!reviewActive.current)throw new Error('当前任务已取消。');
      if(!ready.ready||!contextReady(record,[{result:ready}])){
        setPreparation(null);setNotice({message:continuous?'核验依据有变化，正在更新当前文书。':'核验依据有变化，请更新后继续。'});setReviewRun(null);
        if(continuous){caseFlow.current=record.id;setView('preparation');}
        else{
          const nextStage=settingsCurrent(document,[{result:ready}])?3:2;
          setPrepareStage(nextStage);
          setPreparation({key:prepKey,caseId:record.id,state:'waiting',files:preparedFiles(record),results:[],resumeStage:nextStage,cancellable:false});
          setView('preparation');
        }
        return;
      }
      if(online&&!canUseCloud())throw new Error('登录已失效，请重新登录后继续核验。');
      const receipt=await runReview(record.id,revision,document,stage,{resumeJob,onJob:job=>{activeJob=job;putTask(job.identity,{jobId:job.jobId,state:'running',message:'',progress:null});},update:progress=>{setReviewRun(value=>({...value,progress:mergeHarnessProgress(value.progress,progress)}));if(activeJob){const phase=progress.phase||progress;putTask(activeJob.identity,{progress:{done:phase.done,total:phase.total}});}},
        active:()=>reviewActive.current,allowOnline:online,forceFull,claimSelection});
      if(!reviewActive.current)throw new Error('当前任务已取消。');
      if(!receipt.items?.length){
        caseFlow.current=null;
        const message='本轮未生成可核验片段，请核对文书正文或解析限制。';
        finishRun('partial',message);if(activeJob)putTask(activeJob.identity,{state:'partial',message});setNotice({message});return;
      }
      finishRun('saving');
      let next=importHarnessReceipt(receipt,record,id,document.workingFile?.hash||document.workingFileId||document.sha256,{inheritAudits:true});
      next=recordSupplementRun(next,id,receipt,!record.harnessReceipts?.[id]?.historyRunId,ready.materialScope||[]);
      next.history=[{message:`智能深度核验 ${receipt.summary?.complete?'完成':'未完成'} · ${document.title} · ${receipt.items.length} 项`,
        time:new Date().toLocaleString('zh-CN',{hour12:false}),runId:receipt.history_run_id},...next.history];
      await writeCase(next);
      if(activeJob)putTask(activeJob.identity,{state:receipt.summary?.complete?'complete':'partial',message:reviewReceiptMessage(receipt,{resuming:!forceFull}),receiptRunId:receipt.history_run_id});
      const affected=firstAffectedReview(next,id,receipt);
      const first=claimDirectory(next,id,'doc','pending','',native,{sort:'risk'}).navigation.find(row=>!row.stale);
      selectItem(affected?.itemId||next.items.find(row=>row.id===itemId&&row.docId===id)?.id||first?.item.id||next.items.find(row=>row.docId===id)?.id,next,null,affected?.claimId??(first?rowClaimId(first):null));
      const message=reviewReceiptMessage(receipt,{resuming:!forceFull});
      if(!receipt.summary?.complete)caseFlow.current=null;
      setReviewRun(value=>({...value,state:receipt.summary?.complete?'complete':'partial',message,
        progress:finishHarnessProgress(value.progress,receipt)}));setNotice({message});
      if((fromApproval||claimSelection)&&receipt.summary?.complete){caseFlow.current=null;setView('review');}
    }catch(issue){
      caseFlow.current=null;
      const message=reviewActive.current?issue.message||String(issue):'核验已暂停。继续时复用已保存回执，尚未保存的片段可能重核。';
      finishRun(reviewActive.current?'failed':'cancelled',message);setNotice({message});
      const task=activeJob||resumeJob;if(task)putTask(task.identity,{state:message.includes('重新确认重核范围')?'confirmation':reviewActive.current?'failed':'paused',message});
    }finally{reviewActive.current=false;setBusy(false);}
  }
  async function loadClaimPage(document,query){
    await pending.current.get(record.id);
    return claimDecompositionPage(record.id,revisions.current.get(record.id),document,reviewStage(record,document),online,query);
  }
  async function updateClaimEdit(document,edit,commit=false){
    await pending.current.get(record.id);
    if(!commit)return editClaim(record.id,revisions.current.get(record.id),document,reviewStage(record,document),online,edit);
    if(edit.action!=='RENAME'&&prepDrafts.current.size&&!window.confirm('存在尚未保存的核验设置。提交主张结构后将重新读取当前保存配置，是否继续？'))throw new Error('已保留当前设置。');
    setBusy(true);
    try{
      const saved=await editClaim(record.id,revisions.current.get(record.id),document,reviewStage(record,document),online,edit,true);
      const next=fromSnapshot(saved.snapshot);
      revisions.current.set(record.id,saved.revision);
      if(edit.action==='RENAME'){
        setCases(previous=>previous.map(row=>row.id===next.id?next:row));setSaved(true);setNotice({message:'显示标题已保存。'});return saved;
      }
      prepDrafts.current.clear();caseFlow.current=null;autoReview.current=null;setUndo(null);setSaved(true);
      setCases(previous=>previous.map(row=>row.id===next.id?next:row));
      setPreparation(null);setPrepareStage(3);setNotice({message:'主张编辑已保存，正在重新准备并独立复核。'});
      await prepareCase(next,{show:true,resumeStage:3});
      return saved;
    }finally{setBusy(false);}
  }
  async function requestClaimRecheck(document,targets=[],{editRevision=null}={}){
    if(!document||busy||!native)return;
    if(document.reviewContext?.claimConfirmationPending){setNotice({message:'请先完成当前文书主张确认，再发起指定主张重核。'});return;}
    const revision=editRevision||(pendingEditReview(record,document)?document.claimEdits.revision:null);
    const supplementTaskIds=pendingSupplementTasks(record,document).map(task=>task.id).sort();
    if(!revision&&!targets?.length&&!supplementTaskIds.length)return;
    setBusy(true);
    try{
      const page=await loadClaimPage(document,{kind:'claims',limit:1,...(revision?{editRevision:revision}:targets?.length?{targets}:{}),...(supplementTaskIds.length?{supplementTaskIds}:{})});
      const scope=page.selectionScope;
      if(!scope?.required_fragment_ids?.length)throw new Error('当前没有可确认的重核范围。');
      putTask({caseId:record.id,documentId:document.id,revision:page.revision,hash:document.workingFile?.hash||document.workingFileId||document.file?.hash,kind:'review',stage:reviewStage(record,document),allowOnline:online},{jobId:null,state:'confirmation',message:'待确认定向重核范围',targets,editRevision:revision});
      setRecheckPrompt({caseId:record.id,documentId:document.id,documentTitle:document.title||document.name,workspaceRevision:page.revision,
        planBinding:page.planBinding,scope,targets,editRevision:revision,supplementTaskIds});
    }catch(issue){setNotice({message:issue.message||String(issue)});if(!preparationReady){setPrepareStage(3);await showPreparation(3);}}
    finally{setBusy(false);}
  }
  function closeClaimRecheck(){
    setRecheckPrompt(null);setNotice({message:'定向重核待确认，可稍后继续。'});
  }
  async function confirmClaimRecheck(allowExpansion){
    const prompt=recheckPrompt;if(!prompt||busy)return;
    setRecheckPrompt(null);
    if(prompt.caseId!==record.id||prompt.workspaceRevision!==revisions.current.get(record.id)){
      setNotice({message:'案卷已更新，请重新确认定向重核范围。'});return;
    }
    await startReview(prompt.documentId,false,{fromApproval:true,claimSelection:{...(prompt.editRevision?{editRevision:prompt.editRevision}:prompt.targets?.length?{targets:prompt.targets}:{}),...(prompt.supplementTaskIds?.length?{supplementTaskIds:prompt.supplementTaskIds}:{}),
      planBinding:prompt.planBinding,requiredFragmentIds:prompt.scope.required_fragment_ids,allowExpansion}});
  }
  async function importResult(file,id){
    if(busy)return;setBusy(true);setError('');
    try{
      const receipt=JSON.parse(await file.text()),document=record.documents.find(row=>row.id===id);
      const expectedHash=document?.workingFileId?await sha256(await loadFile(document,true)):undefined;
      const next=importHarnessReceipt(receipt,record,id,expectedHash);
      if(record.items.some(row=>row.docId===id)&&!window.confirm('本次核验结果将替换该文书当前核验列表，原件及工作稿仍会保留。是否继续？'))return;
      writeCase(next);selectItem(priorityItem(next.items.filter(row=>row.docId===id))?.id,next);setNotice({message:'已导入智能深度核验回执，按实际结果逐项复核。'});
    }catch(issue){setError(issue.message);setNotice({message:issue.message});}finally{setBusy(false);}
  }
  async function saveMaterial(id,page,text,original){
    let next=changeMaterial(record,id,page,text,original);
    if(next===record)return;
    if(native)next={...next,materials:next.materials.map(row=>row.id===id?projectMaterialPage(row,page,text):row)};
    await writeCase(awaiting(trackSupplementMaterialChanges(next,[id])));setNotice({message:'解析修正已保存，关联事项已更新。'});
  }
  async function applyMaterialChanges(changes,{continueToScheme=false}={}){
    if(busy||prepActive.current)throw new Error('当前任务正在执行，请稍后保存材料。');
    const result=applyMaterialDraft(record,changes,materialScope);
    const next=result.invalidates?trackSupplementMaterialChanges(result.record,Object.keys(changes).filter(id=>changes[id].evidenceScope!==undefined||changes[id].evidenceExcludedPages!==undefined)):result.record;
    if(next!==record){
      autoReview.current=null;caseFlow.current=null;setBusy(true);
      try{
        await saveCase(next);
        setCases(previous=>previous.map(row=>row.id===next.id?next:row));
        if(result.invalidates){setPreparation(null);setSelection(value=>({...value,citation:null}));}
        setNotice({message:result.invalidates?'证据范围已保存，继续核验时将更新关联结果。':'材料分类已保存。'});
      }finally{setBusy(false);}
    }
    if(continueToScheme){
      materialDraftDirty.current=false;returnToPreparation.current=false;caseFlow.current=null;autoReview.current=null;
      if(!next.documents.some(isReviewTarget)){setView('case');return;}
      setPrepareStage(2);
      if(native&&!next.demo)await prepareCase(next,{show:true,resumeStage:2});
      else setView('preparation');
    }
    return {changed:next!==record,invalidates:result.invalidates};
  }
  async function reparseMaterial(id,updateProgress=()=>{}){
    if(busy||prepActive.current)throw new Error('当前存在正在处理的材料或核验任务。');
    const entry=record.materials.find(row=>row.id===id);
    if(!entry)throw new Error('材料已不存在。');
    if(isVisualOcr(entry.name)&&!canUseCloud())throw new Error('请登录后继续解析此材料。');
    setBusy(true);
    try{
      const parsed=await parseImportedMaterial(await loadFile(entry),entry,record.id,(entry.parseRevision||0)>0,updateProgress,canUseCloud());
      await writeCase(awaiting(trackSupplementMaterialChanges({...record,materials:record.materials.map(row=>row.id===id?parsed:row)},[id])));
      if(parsed.error)throw new Error(parsed.error);
    }finally{setBusy(false);}
  }
  function confirmMaterial(){
    const change=item.materialChanges?.[0]||item.materialChange;if(!change)return;
    commit(confirmMaterialChange(record,change.material,change.page),'已一次复核该材料页的关联事项。');
  }
  async function adoptDates(plan,due,loss){
    if(busy)return;setBusy(true);setError('');
    try{
      const versions=new Map();
      for(const doc of record.documents){const changes=plan.filter(row=>row.docId===doc.id&&row.before!==row.after);if(changes.length)versions.set(doc.id,await reviseWord(doc,changes,record.demo?'':record.id));}
      let next=applyDatePlan(record,plan,due,loss);
      next={...next,documents:next.documents.map(doc=>versions.has(doc.id)?{...doc,...workingVersion(versions.get(doc.id)),...(native?{phase:'awaiting'}:{})}:doc)};
      next=updateItem(next,item.id,{},`集中复核两项日期 · 到期日 ${dateLabel(due)} · 起算日 ${dateLabel(loss)}；同步 ${plan.length} 处正文。`);
      commit(next,'已确认两项日期并同步正文，接下来核对引用用途。');
    }catch(issue){setError(issue.message||'工作稿修改失败。');}finally{setBusy(false);}
  }
  async function editSave(text){
    if(busy||!item||!text.trim()||text===item.text)return;setBusy(true);setError('');
    try{
      const doc=record.documents.find(row=>row.id===item.docId),changes=[{before:item.text,after:text}];
      const recheck=native&&!record.demo;
      const authorized=!recheck||!online||window.confirm('保存修订后自动准备并局部重核。无法安全复用的片段也将重核。是否确认本轮定向重核？取消将仅保存修订。');
      const workingFileId=await reviseWord(doc,changes,record.demo?'':record.id);
      const dates=value=>value.match(/\d{4} 年 \d{1,2} 月 \d{1,2} 日/g)?.slice(1).join('|');
      const dateChanged=record.demo&&item.id==='due'&&dates(item.text)!==dates(text),hasAnchors=/付款期限于 .*届满.*故应自 .*起承担/.test(text);
      const needsDates=hasAnchors&&(dateChanged||!item.dateChecks);
      const step=item.id==='due'?(needsDates?item.receiptDate?'impact':'receipt':'references'):'review';
      const recheckHistory=recheck?(online?(authorized?'（已确认本轮在线局部重核）':'（本轮局部重核待确认）'):'（离线局部重核）'):'';
      let next=updateItem({...record,documents:record.documents.map(row=>row.id===doc.id?{...row,...workingVersion(workingFileId),...(native?{phase:'awaiting'}:{})}:row)},item.id,
        {text,originalText:item.originalText||item.text,status:'review',step,confirmedRefs:[],marks:{},level:null,reason:'',...(dateChanged?{dateChecks:null}:{})},`采纳正文修订${recheckHistory}\n修改前：${item.text}\n修改后：${text}`);
      if(dateChanged)next={...next,items:next.items.map(row=>row.id==='loss'?{...row,status:'missing',linkedDate:null,reason:'关联日期正文发生变化，需要重新复核。'}:row)};
      if(recheck)next={...next,items:next.items.map(row=>row.id===item.id?revisedReviewItem(row):row)};
      await commit(next,recheck?(authorized?'修订已保存，正在准备局部重核。':'修订已保存，等待确认定向重核。'):'修改已写入工作稿，请核对修订后的引用并确认整句。');
      if(recheck&&authorized){
        const previous=preparation?.key===prepKey&&preparationReady?preparation.results.find(row=>row.result.documentId===doc.id)?.result:null;
        autoReview.current={caseId:next.id,documentId:doc.id,hash:workingVersion(workingFileId).workingFileId,itemId:item.id,
          online,previous,changes,inputKey:preparationKey(next,online,doc.id)};
      }else if(recheck){
        autoReview.current=null;
        setPreparation({key:preparationKey(next,online),caseId:next.id,files:preparedFiles(next),results:[],state:'blocked',error:'修订已保存，等待确认定向重核。',cancellable:false});
      }
    }catch(issue){setError(issue.message);}finally{setBusy(false);}
  }
  function pass(reason){
    if(!canPass(item)||!claimReviewFragmentReady(record,item)||native&&needsRevisionReview(record,record.documents.find(row=>row.id===item.docId)))return;
    const next=updateItem(record,item.id,{...markReferences(item,item.refs.map(ref=>ref.id)),status:'pass',level:'充分支持',reason},'整句已通过。');
    commit(recordSupplementDecision(next,item,null,'FRAGMENT_CONFIRMED',reason),'核验结论已保存，继续下一句。',{move:true,undoable:true});
  }
  async function confirmClaim(claim,decision,reason){
    if(busy||!native||!item)return false;
    const docId=item.docId,runId=record.harnessReceipts?.[docId]?.historyRunId;
    const document=record.documents.find(doc=>doc.id===docId);
    if(document?.evidenceScopeStale||needsRevisionReview(record,document)){setError('当前文书或证据范围已更新，请先重核。');return false;}
    if(!runId||!reason.trim()){setError('请填写本轮主张复核理由。');return false;}
    setBusy(true);setError('');
    try{
      await pending.current.get(record.id);
      const result=await workspace('appendEvidenceReviewDecision',{caseId:record.id,review:{runId,decision:{checkId:claim.check_id,targetType:'CLAIM',claimBinding:claim.binding,
        decision,reason:reason.trim(),reviewer:session?.mode==='online'?profile.name||'当前登录账户':'本机操作人'}}});
      let next=recordClaimDecision(record,docId,claim,result);
      if(decision==='NEEDS_REVIEW')next=updateItem(next,item.id,{status:'review',step:'review',marks:{},confirmedRefs:[],reason:reason.trim()},'撤销或登记独立主张待复核 · '+reason.trim());
      else next=updateItem(next,item.id,{},'确认独立主张 · '+claim.statement+' · '+reason.trim());
      next=recordSupplementDecision(next,item,claim,decision,reason.trim());
      await writeCase(next);
      setNotice({message:decision==='CONFIRMED'?'独立主张复核已保存。':'待复核决定已保存，整段和引用已重新打开。'});
      if(decision==='CONFIRMED'||record.harnessReceipts?.[docId]?.claimDecisions?.[claim.check_id]?.decision!=='CONFIRMED')advance(next,item.id,skipped,claim.check_id);
      return true;
    }catch(issue){setError(issue.message||'主张复核保存失败。');return false;}finally{setBusy(false);}
  }
  function skip(){
    if(!item||busy)return;
    const list=[...new Set([...skipped,item.id])];
    setUndo({record,selection,skipped});setSkipped(list);setNotice({message:'本轮先跳过此项，可从目录返回。',returnId:item.id,undoable:true});advance(record,item.id,list);
  }
  function resume(){if(item?.id==='due'&&item.step==='parse')return setSupply('pending');update({status:'review'},'继续复核已保存的待办。','已恢复本项核验，沿用已保存的独立判断。');}
  function restartReceipt(){
    const next=updateItem(record,item.id,{receiptDate:'',dateChecks:null,step:'receipt',status:'review',confirmedRefs:['delivery','shipping'],marks:{delivery:'一致',shipping:'一致'}},'重新核对收票事实，受影响日期重开。');
    commit({...next,items:next.items.map(row=>row.id==='loss'?{...row,status:'missing',linkedDate:null,reason:'收票事实重开，关联日期待复核。'}:row)},'已重新打开关联日期复核。',{undoable:true});
  }
  async function saveSupplementTask(target,data){
    if(busy)return;setBusy(true);setError('');
    let parsingTask=null;
    try{
      await pending.current.get(record.id);
      const newMaterials=[];
      for(const file of data.files||[])newMaterials.push({...await registerFile(file,'material',record.id),parseRevision:0,status:'queued'});
      data={...data,newMaterials:[...(data.newMaterials||[]),...newMaterials]};
      const receipt=record.harnessReceipts?.[target.docId],claim=receipt?.claimReview?.checks?.find(row=>row.check_id===(data.relinkClaimId||selection.claimId));
      if(data.relinkClaimId){const linked=claim&&record.items.find(row=>row.docId===target.docId&&row.fragmentId===claim.fragment_id);if(!linked)throw new Error('当前主张已变化，请重新选择关联位置。');target=linked;}
      let base=record;
      if(claim&&receipt.claimDecisions?.[claim.check_id]?.decision==='CONFIRMED'){
        const result=await workspace('appendEvidenceReviewDecision',{caseId:record.id,review:{runId:receipt.historyRunId,decision:{checkId:claim.check_id,targetType:'CLAIM',claimBinding:claim.binding,decision:'NEEDS_REVIEW',reason:data.requirement.trim(),reviewer:profile.name||'本机操作人'}}});
        base=recordClaimDecision(base,target.docId,claim,result);
      }
      let next=registerSupplementTask(base,target,claim,data);await writeCase(next);
      setNotice({message:'补证待办已保存。凭证需解析并完成重核及律师复核。'});setSupply('');
      if(data.newMaterials.length||data.materialIds.length||data.relinkClaimId){setPreparation(null);materialsReturnView.current='review';setView('materials');}
      else advance(next,target.id,[...skipped,target.id]);
      if(newMaterials.length){
        parsingTask={caseId:record.id,documentId:null,kind:'preparation',revision:revisions.current.get(record.id),hash:null,allowOnline:canUseCloud()};
        prepActive.current=true;putTask(parsingTask,{jobId:null,state:'running',message:'正在解析补充凭证',progress:{done:0,total:newMaterials.length}});
        for(const [index,material] of newMaterials.entries()){
          if(!prepActive.current)break;
          const parsed=await parseImportedMaterial(data.files[index],material,record.id,false,()=>{},canUseCloud());
          next=trackSupplementMaterialChanges({...next,materials:next.materials.map(row=>row.id===material.id?parsed:row)},[material.id]);
          await writeCase(next);putTask(parsingTask,{progress:{done:index+1,total:newMaterials.length}});
        }
        const incomplete=next.materials.some(row=>newMaterials.some(material=>material.id===row.id)&&row.status!=='ready');
        putTask(parsingTask,{state:!prepActive.current?'paused':incomplete?'partial':'complete',message:incomplete?'凭证原件已保存，待补充解析。':'凭证解析已保存，待核对并重核。'});
        prepActive.current=false;
      }
    }catch(issue){if(parsingTask)putTask(parsingTask,{state:'failed',message:issue.message});setError(issue.message||'补证保存失败。');throw issue;}
    finally{if(parsingTask)prepActive.current=false;setBusy(false);}
  }
  function openSupplementTask(task){
    const location=taskLocation(record,task);setSelection({documentId:task.documentId,itemId:location?.item.id||'',claimId:location?.claim?.check_id??null,citation:null});
    setRoundEnd(false);setEditing(false);setSupply('task:'+task.id);setView('review');
  }
  function continueSupplementTask(task){
    const state=supplementTaskState(record,task);
    if(state==='parsing'||state==='scope'){showMaterials();return;}
    if(state==='recheck'){const id=task.affectedDocuments.find(id=>pendingSupplementTasks(record,record.documents.find(doc=>doc.id===id)).some(row=>row.id===task.id)||record.documents.find(doc=>doc.id===id)?.phase==='awaiting');if(id)resumeDocument(id);else openSupplementTask(task);return;}
    const location=taskLocation(record,task);if(location){selectItem(location.item.id,record,null,location.claim?.check_id??'');setView('review');}else openSupplementTask(task);
  }
  const callbacks={
    onTaskCommit:saveSupplementTask,onTaskContinue:continueSupplementTask,
    onSupplement:async(supplement,material,parsedPatch)=>{
      let next=registerSupplement(record,item.id,supplement,material);
      if(parsedPatch)next={...next,materials:next.materials.map(row=>{
        if(row.id!==parsedPatch.id)return row;
        const updated={...row,parsedByPage:{...row.parsedByPage,[parsedPatch.page]:parsedPatch.text}};
        return native?projectMaterialPage(updated,parsedPatch.page,parsedPatch.text):updated;
      })};
      commit(awaiting(next),supplement.pending?'原文件已登记，待解析事项已保存。':'材料已登记，继续复核受影响事项。',{move:supplement.pending,returnId:supplement.pending?item.id:null});
    },
    onReceipt:date=>update({receiptDate:date,step:'impact',status:'review',reason:''},'确认实际收票日 '+dateLabel(date),'收票事实已确认，可集中复核两项日期。'),
    onAdopt:adoptDates,
    onPause:(reason,step='review')=>native&&!record.demo&&needsSupply(item)&&step==='review'?saveSupplementTask(item,{requirement:reason,materialIds:[],newMaterials:[]}).catch(()=>{}):update({status:'waiting',step,reason},'暂存待办 · '+reason,'已保存待核事项，后续可从待办或报告返回。',true),
    onRefsConfirmed:()=>update({...markReferences(item,item.refs.map(ref=>ref.id)),step:'whole'},'集中确认卷内引用用途。','引用用途已确认，请单独确认整句。'),
    onPass:pass,onClaimDecision:confirmClaim,onRetain:reason=>commit(recordSupplementDecision(updateItem(record,item.id,{status:'retained',reason},'确认保留 · '+reason),item,null,'FRAGMENT_RETAINED',reason),'保留结论已记录。',{move:true,undoable:true}),onReopen:resume,
    onCalculation:calculation=>update({calculation},'登记已付金额及本金余额候选。','余额复算候选已记录，损失金额仍待核。'),
    onEditSave:editSave,onMaterialConfirm:confirmMaterial,
    onMark:(ids,value)=>writeCase(updateItem(record,item.id,markReferences(item,ids,value),'引用判断 · '+(value||'集中确认')+' · '+ids.length+' 份')),
    onLevel:level=>writeCase(updateItem(record,item.id,{level},'整句支持程度 · '+level)),
    onNote:note=>{if(note!==item.note)writeCase(updateItem(record,item.id,{note},'更新核验备注'));},
    onFlag:()=>update({status:'flagged',reason:item.reason||'本轮标记存疑，待进一步复核。'},'标记存疑。','已保存疑点，继续下一句。',true),onSkip:skip,
    onRestartReceipt:restartReceipt,
    onRestartDates:()=>update({step:'impact',status:'review'},'重新核对关联日期。','已确认收票事实保留。'),
    onLinkSource:(refId,source)=>writeCase(updateItem(record,item.id,{refs:item.refs.map(ref=>ref.id===refId?{...ref,material:source}:ref)},'人工关联入卷原件。')),
  };
  async function exportWord(id,format,coverage){
    const entry=record.documents.find(row=>row.id===id),items=record.items.filter(row=>row.docId===id);
    const reviewDocuments=record.documents.filter(isReviewTarget),reviewItems=record.items.filter(row=>reviewDocuments.some(doc=>doc.id===row.docId));
    if(native)await pending.current.get(record.id);
    const revision=revisions.current.get(record.id);
    if(!entry||!isReviewTarget(entry)||!items.length||reviewDocuments.some(doc=>!reviewItems.some(row=>row.docId===doc.id))||reviewItems.some(row=>!closed(row)))throw new Error('请先完成本案所有待核文书和主张。');
    if(native&&!currentReview(record))throw new Error('文书或材料已经变化，请重新核验保存的当前版本后导出。');
    if(reviewDocuments.some(doc=>!claimReviewReady(record,doc.id)))throw new Error('当前文书的独立主张、必要依据或复核审计尚未完成。');
    if(native)for(const doc of reviewDocuments){
      const receipt=record.harnessReceipts?.[doc.id];if(!receipt?.claimReview)continue;
      const history=await workspace('getEvidenceReview',{caseId:record.id,review:{runId:receipt.historyRunId}});
      const decisions=new Map((history.decisions||[]).filter(row=>row.targetType==='CLAIM').map(row=>[row.checkId,row]));
      if(JSON.stringify(history.receipt?.claim_review)!==JSON.stringify(receipt.claimReview)||receipt.claimReview.checks.some(claim=>{
        const decision=decisions.get(claim.check_id);return !decision||decision.decision!=='CONFIRMED'||decision.claimBinding!==claim.binding||decision.decision_id!==receipt.claimDecisions?.[claim.check_id]?.decisionId;
      }))throw new Error('本轮独立主张复核审计未完成或版本已变化，请重新确认。');
    }
    const withNames=items.map(item=>({...item,reason:[reviewDisplayMessage(item.reason),claimReviewNote(record,item)].filter(Boolean).join('；'),refs:item.refs.map(ref=>({...ref,title:record.materials.find(source=>source.id===ref.material)?.title||ref.title||'未匹配原件'}))}));
    const result=await exportReviewedWord(entry,withNames,format,coverage);
    const name=entry.name.replace(/\.docx$/i,'')+(format==='annotated'?'-带批注':'-清洁版')+'.docx';
    if(native){
      const latest=await workspace('loadWorkspaceCase',{caseId:record.id});
      if(latest?.revision!==revision||pending.current.has(record.id))throw new Error('案卷在导出期间已更新，请重新确认后导出。');
      return saveWord(result,name);
    }
    downloadFile(result,name);
  }
  function recommended(){
    setSkipped([]);setReviewReset(value=>value+1);const rows=caseDocuments(record,native);
    const candidates=rows.filter(row=>row.state==='review').flatMap(row=>claimDirectory(record,row.document.id,'doc','pending','',native,{sort:'risk'}).navigation).filter(row=>!row.stale);
    const target=candidates.find(row=>row.item.status!=='waiting');
    if(target){selectItem(target.item.id,record,null,rowClaimId(target));return;}
    const next=rows.find(row=>row.state==='machine');if(next){resumeDocument(next.document.id);return;}
    if(candidates.length)selectItem(candidates[0].item.id,record,null,rowClaimId(candidates[0]));else showReport();
  }

  function maySwitchCase(){return mayLeavePreparation()&&mayLeaveMaterials()&&(!editing||window.confirm('当前正文修改尚未采纳，是否离开？'));}
  function resumeTask(task){
    if(task.state==='running'&&busy){setTaskCenterOpen(false);return;}
    if(busy||!maySwitchCase())return;
    setTaskCenterOpen(false);
    queuedTask.current=task;openCase(task.identity.caseId);setTaskResumeNonce(value=>value+1);
  }
  useEffect(()=>{
    const task=queuedTask.current;if(!task||busy||task.identity.caseId!==record.id||view!=='case')return;
    queuedTask.current=null;const doc=record.documents.find(row=>row.id===task.identity.documentId);
    if(task.state==='complete'){if(doc)openDocument(doc.id);return;}
    if(task.state==='restoring'&&task.jobId&&!reusableJob(task,revisions.current.get(record.id),doc,online)){putTask(task.identity,{state:'stale',message:'案卷或工作稿版本已更新，请按当前案卷状态继续。'});return;}
    if(task.identity.kind==='preparation'){if(doc)selectDocument(doc.id);prepareCase(record,{show:true,resumeStage:resumePreparationStage(record),retryDocumentId:task.identity.retryDecomposition?doc?.id:null});return;}
    if(!doc)return;selectDocument(doc.id);
    if(task.state==='confirmation'){requestClaimRecheck(doc,task.targets||task.identity.claimSelection?.targets||[],{editRevision:task.editRevision||task.identity.claimSelection?.editRevision});return;}
    startReview(doc.id,false,{fromApproval:true});
  },[record.id,view,busy,taskResumeNonce]);
  function pauseTask(task){
    if(task.identity.kind==='preparation'){prepActive.current=false;setPreparation(value=>value?{...value,state:'pausing',cancellable:false}:value);}
    else{reviewActive.current=false;setReviewRun(value=>value?{...value,state:'cancelling'}:value);}
    caseFlow.current=null;
  }

  if(loadingCases)return <p className="empty" role="status">正在恢复本地案卷…</p>;
  if(view==='auth')return <Auth onEnter={enter}/>;
  const accountBackLabels={library:'返回案件库',case:'返回案件工作台',materials:'返回材料整理',preparation:'返回方案与主张',harness:'返回智能核验',review:'返回律师复核',report:'返回核验报告'};
  const workSurface=child=><div className="app-workspace-host"><div className="app-workspace-content" inert={accountOpen||taskCenterOpen||undefined} aria-hidden={accountOpen||taskCenterOpen||undefined}>{child}</div>{accountOpen&&<div className="account-workspace-overlay"><AccountPage profile={profile} session={session} onSave={setProfile} backLabel={accountBackLabels[view]} onBack={closeAccountSettings} onLogout={async()=>{if(native&&session?.token)await accountRequest('logout',{},session.token).catch(()=>{});sessionStorage.removeItem(keys.session);setSession(null);setPointsWarning(null);closeAccountSettings();setView('auth');}}/></div>}{taskCenterOpen&&<div className="account-workspace-overlay"><TaskCenter tasks={tasks} cases={cases} activeCase={record.id} busy={busy} onClose={()=>setTaskCenterOpen(false)} onResume={resumeTask} onPause={pauseTask} onOpenCase={id=>{if(maySwitchCase()){setTaskCenterOpen(false);openCase(id);}}}/></div>}{recheckPrompt&&<ClaimRecheckDialog key={recheckPrompt.planBinding.planDigest} prompt={recheckPrompt} onClose={closeClaimRecheck} onConfirm={confirmClaimRecheck}/>}</div>;
  const displayItems=record.items.filter(item=>isReviewTarget(record.documents.find(doc=>doc.id===item.docId))).map(item=>{
    const reason=reviewDisplayMessage(item.reason);
    return reason===item.reason?item:{...item,reason};
  });
  const displayType=reviewCaseCause(record);
  const displayRecord=displayType!==record.type||displayItems.length!==record.items.length||displayItems.some((item,index)=>item!==record.items[index])?{...record,type:displayType,items:displayItems}:record;
  if(view==='library')return workSurface(<CaseLibrary cases={cases} active={displayRecord} onOpen={openCase} onCreate={createCase} onDelete={deleteCase} busy={busy} onAccount={openAccountSettings} onTasks={()=>setTaskCenterOpen(true)} notice={notice} pointsWarning={pointsWarning} onDismissPointsWarning={()=>setPointsWarning(null)}/>);
  const workflowDocument=displayRecord.documents.find(doc=>doc.id===selection.documentId)||displayRecord.documents[0];
  const preparedCurrent=preparation?.caseId===record.id&&preparation?.key===prepKey&&preparation.state==='ready';
  const contexts=preparedCurrent?preparation.results?.filter(row=>row.result.document?.upstream)||[]:[];
  const docRows=caseDocuments(displayRecord,native);
  const targets=docRows.filter(row=>row.state!=='reference');
  const hasDocuments=record.documents.length>0;
  const prepared=hasDocuments&&(preparedCurrent||targets.length>0&&targets.every(row=>row.state!=='machine'||row.partial));
  const configured=hasDocuments&&(preparationReady||targets.length>0&&targets.every(row=>row.document.reviewContext?.confirmed||row.items.length));
  const claimsConfigured=configured&&!record.documents.some(doc=>doc.reviewContext?.claimConfirmationPending===true);
  const hasResults=docRows.some(row=>row.items.length);
  const allRechecked=targets.length>0&&targets.every(row=>row.state==='complete');
  const flowStage=!hasDocuments||view==='materials'||view==='case'?1:view==='preparation'?(preparedCurrent||!preparation?prepareStage:preparation.resumeStage||prepareStage):view==='harness'?4:view==='report'?6:5;
  const requestCount=(record.supplementTasks||[]).filter(task=>supplementTaskState(record,task)!=='done').length+displayItems.filter(row=>needsSupply(row)&&!(record.supplementTasks||[]).some(task=>task.documentId===row.docId&&task.fragmentId===row.fragmentId)).length;
  const caseStatus=allRechecked?{label:'复核完成',tone:'ok'}:reviewRun?.state==='running'?{label:'核验中',tone:'active'}:targets.some(row=>row.state==='machine')?{label:'待办理',tone:'warn'}:targets.some(row=>row.state==='review')?{label:'待律师复核',tone:'active'}:{label:hasDocuments?'专项对照':'待入卷',tone:'warn'};
  const currentDocumentRow=docRows.find(row=>row.document.id===workflowDocument?.id);
  const reviewProgress=currentDocumentRow&&!currentDocumentRow.stale&&currentDocumentRow.claims>0?
    {done:currentDocumentRow.confirmed,total:currentDocumentRow.claims}:null;
  const workflow={record:displayRecord,document:workflowDocument,reviewProgress,stage:flowStage,schemeTarget:flowStage===2||flowStage===3?flowStage:settingsCurrent(workflowDocument,preparation?.results)?3:2,overview:view==='case',states:[record.documents.length||record.materials.length?(!record.materials.some(unparsedIntake)?'done':'warning'):'pending',configured?'done':prepared?'warning':'pending',claimsConfigured?'done':contexts.length?'warning':'pending',hasResults?(targets.some(row=>row.state==='machine')?'warning':'done'):'pending',allRechecked?'done':hasResults?'warning':'pending',allRechecked?'done':'pending'],mode:workflowMode,onStage:goWorkflowStage,onLibrary:showLibrary,onCase:()=>goWorkflowStage(1),onMaterials:showMaterials,onReview:()=>goWorkflowStage(5),onReport:showReport,onDocumentPick:pickWorkflowDocument,onRequests:showRequests,requestCount,caseStatus,onAccount:openAccountSettings,onTasks:()=>setTaskCenterOpen(true),onRetrySave:failedSaveId===record.id?()=>saveCase(record).catch(()=>{}):null,accountOpen,online,canUseCloud,busy,saved};
  const wrap=child=>workSurface(<WorkflowShell {...workflow}>{child}</WorkflowShell>);
  if(view==='case')return wrap(<CaseOverview key={record.id} record={displayRecord} native={native} busy={busy} notice={notice} preparation={preparation} run={reviewRun} requestCount={requestCount} onDocument={resumeDocument} onMaterials={showMaterials} onReport={showReport} onRequests={showRequests} onImport={importBatch}/>);
  const materialScope=(preparation?.caseId===record.id?preparation.results?.[0]?.result?.materialScope:null)||materialScopeCache.current.get(record.id)||[];
  if(view==='preparation'||view==='harness'){
    const verifying=view==='harness'&&reviewRun?.documentId===workflowDocument?.id&&reviewRun;
    if(view==='harness'&&!verifying){
      const current=docRows.find(row=>row.document.id===workflowDocument?.id),action=current&&documentWorkAction(record,current,{native,preparation});
      return wrap(<section className="workflow-execution-summary"><h1>智能核验</h1><p>根据当前文书和已保存的核验回执继续处理。</p>{docRows.map(row=><div className="between" key={row.document.id}><b>{row.document.title}</b><span>{documentWorkAction(record,row,{native,preparation}).label}</span></div>)}{action&&<button className="btn primary" disabled={busy} onClick={()=>resumeDocument(current.document.id)}>{action.button}</button>}</section>);
    }
    if(view==='preparation'&&(!native||record.demo||!record.documents.length)&&!preparation)return wrap(<WorkflowEmpty title="尚无当前文书的准备回执" description="请导入待核文书，并在桌面工作台完成入卷准备后确认核验信息。" action="返回案件工作台" onAction={()=>goWorkflowStage(1)}/>);
    return wrap(<VerificationRunPage record={record} verifying={Boolean(verifying)} busy={busy} onBack={()=>{if(!busy){caseFlow.current=null;autoReview.current=null;approvedDocumentRun.current=null;setView('case');}}}>
      {verifying?<HarnessRunContent key={reviewRun.documentId} record={record} task={reviewRun}
        onCancel={()=>{caseFlow.current=null;reviewActive.current=false;setReviewRun(value=>({...value,state:'cancelling'}));}}
        onResume={()=>{if(reviewRun.state==='complete')continueCaseFlow();else if(reviewRun.claimSelection){requestClaimRecheck(record.documents.find(doc=>doc.id===reviewRun.documentId),reviewRun.claimSelection.targets,{editRevision:reviewRun.claimSelection.editRevision});}else{caseFlow.current=reviewRun.fromApproval?null:record.id;startReview(reviewRun.documentId,false,{continuous:!reviewRun.fromApproval,fromApproval:reviewRun.fromApproval});}}}
        onContinue={()=>{caseFlow.current=null;setReviewRun(null);setView('review');}}/>:
        preparation?<PreparationPage record={record} task={preparation} online={online} busy={busy} canContinue={preparationReady} onConfirm={confirmReviewContext} onApplySettings={applyReviewSettings} onMaterials={showMaterials} stage={prepareStage} onStage={setPrepareStage} workflowMode={workflowMode} selectedDocumentId={workflowDocument?.id} selectedClaimId={selection.claimId} onDocumentPick={selectDocument} onDraftChange={updatePrepDraft} onClaimPage={loadClaimPage} onClaimEdit={updateClaimEdit} onClaimRecheck={requestClaimRecheck} reviewer={profile.name||'本机操作人'}
          onContinue={continueCaseFlow} onRetry={retryPreparation} onRetryDecomposition={retryClaimDecomposition} onBack={showLibrary} onReview={()=>{caseFlow.current=null;setView('review');}} onCancel={()=>{caseFlow.current=null;prepActive.current=false;setPreparation(value=>({...value,state:'pausing',cancellable:false}));}}/>:
          <p className="empty" role="status">正在检查已保存的核验进度…</p>}
    </VerificationRunPage>);
  }
  if(view==='materials')return wrap(<MaterialsPage key={record.id} record={record} initial={materialLocation} scope={materialScope} onApplyScope={applyMaterialChanges} scopeBusy={busy} onDraftChange={dirty=>{materialDraftDirty.current=dirty;}} onBack={returnFromMaterials} backLabel={materialsReturnView.current==='case'?null:'返回原位置'} onSave={saveMaterial} onReparse={native?reparseMaterial:null} onImportBatch={importBatch}/>);
  if(view==='report')return workSurface(<ReportPage workflow={workflow} record={displayRecord} selection={selection} onDocument={resumeDocument} onGo={(id,citation,claimId)=>{selectItem(id,record,citation,claimId);setView('review');}} onExport={exportWord} onGate={target=>{if(target.itemId){selectItem(target.itemId,record,null,target.claimId);setView('review');}else if(target.stage===4){resumeDocument(target.documentId);}else{selectDocument(target.documentId);if(target.stage===3)showPreparation(3);else setView('review');}}}/>);
  return workSurface(<ReviewWorkspace key={record.id} workflow={workflow} record={displayRecord} selection={selection} initialSource={reviewReturnSource} onSourceRestored={()=>setReviewReturnSource(null)} onCitation={citation=>setSelection(value=>({...value,citation}))} onClaimPick={claimId=>setSelection(value=>({...value,claimId}))} onDocumentPick={selectDocument} onPick={(id,citation,claimId)=>selectItem(id,record,citation,claimId)} onLibrary={showLibrary} onCase={()=>{setSupply('');setEditing(false);setView('case');}} onMaterials={showMaterials} onReport={showReport} onImportResult={importResult} onStartReview={native&&!record.demo?startReview:null} onClaimRecheck={native&&!record.demo?requestClaimRecheck:null} preparationReady={preparationReady} onPreparation={native&&!record.demo?showPreparation:null} notice={notice} onDismissNotice={()=>setNotice(null)} onUndo={undoLast} saved={saved} supply={supply} setSupply={setSupply} editing={editing} setEditing={setEditing} busy={busy} error={error} callbacks={callbacks} roundEnd={roundEnd} reviewReset={reviewReset} roundAction={targets.some(row=>row.state==='review'&&row.items.some(item=>item.status!=='waiting'&&!closed(item)))?'继续待核事项':targets.some(row=>row.state==='machine')?'继续下一待核文书':targets.some(row=>row.state==='review')?'继续待办':'查看核验报告'} onRecommended={recommended} onTaskOpen={openSupplementTask} onFlowChange={value=>{reviewFlow.current=value;}} requestsOpen={requestsOpen} onRequestsShown={()=>setRequestsOpen(false)}/>);
}
