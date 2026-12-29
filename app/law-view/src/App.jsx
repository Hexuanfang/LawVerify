import { taskOverview } from './lib/audit-tasks.js';
import { useEffect, useRef, useState } from 'react';
import { Auth, AccountPage, CaseLibrary } from './features/Library.jsx';
import { newCaseId } from './features/BatchIntake.jsx';
import { CaseOverview } from './features/CaseOverview.jsx';
import { ReviewWorkspace } from './features/ReviewWorkspace.jsx';
import { MaterialsPage } from './features/Materials.jsx';
import { ReportPage } from './features/Report.jsx';
import { PreparationPage } from './features/Preparation.jsx';
import { TaskCenter } from './features/TaskCenter.jsx';
import { persistTasks, preparationFailure, restoreTasks, reusableJob, resumableReviewTask, taskKey, updateTask } from './lib/task-ledger.js';
import { ClaimRecheckDialog } from './features/ClaimRecheckDialog.jsx';
import { HarnessRunContent, SavedVerificationPage, VerificationRunPage } from './features/HarnessRun.jsx';
import { WorkflowShell, WorkflowEmpty } from './components/WorkflowShell.jsx';
import { caseDocuments, documentWorkAction } from './lib/case-documents.js';
import {savedApprovalProgress} from './lib/claim-approval.js';
import { firstAffectedReview, pendingEditReview } from './lib/claim-adjustment.js';
import { registerFile, downloadFile, parseImportedMaterial, loadFile, sha256, isVisualOcr, removeLocalCaseFiles } from './lib/files.js';
import { parseMaterialQueue } from './lib/material-parse-queue.js';
import { materialIssues, materialMessage } from './lib/material-issues.js';
import { cloudAccessDenied, defaultServicePermissions, migrateServicePermissions, sessionAllowsOnline } from './lib/service-permissions.js';
import { reviseWord, exportReviewedWord } from './lib/word.js';
import {saleReportLines} from './lib/sale-balance.js';
import {caseReportLines} from './lib/case-findings.js';
import { canPass, changeMaterial, closed, confirmMaterialChange, markReferences, needsSupply, priorityItem, registerSupplement, updateItem } from './lib/review.js';
import { canResumeReview, pendingEvidenceCompletion, claimReviewFragmentReady, claimReviewReady, claimReviewNote, importHarnessReceipt, isReviewTarget, needsConnectionRecovery, needsRevisionReview, pendingReviewDocuments, rebindRevisionContext, recordClaimDecision, reviewCaseCause, reviewDisplayMessage, reviewReceiptMessage, revisedReviewItem, revisionReviewRequestMatches } from './lib/harness.js';
import { finishHarnessProgress, mergeHarnessProgress } from './lib/harness-run.js';
import { accountRequest, checkReviewRecovery, claimDecompositionPage, currentReview, deleteWorkspaceCase, editClaim, fromSnapshot, loadCases, nativeAvailable, preparationStatus, runPreparation, runReview, saveWord, toSnapshot, workspace } from './lib/native.js';
import { applyMaterialDraft, needsMaterialParsing, materialBlocksPlan, invalidateExcludedEvidence } from './lib/material-scope.js';
import { pendingReportSupplements, pendingSupplementTasks, recordSupplementDecision, recordSupplementRun, registerSupplementTask, supplementReportLines, supplementTaskState, taskLocation, trackSupplementMaterialChanges } from './lib/supplement-tasks.js';
import { claimDirectory, nextContinuousReview, rowClaimId } from './lib/claim-directory.js';
import demo from './data/demo.json';

const keys={cases:'hengye.react.cases.v1',active:'hengye.react.active',profile:'hengye.react.profile.v1',session:'hengye.react.session.v1',accountReturn:'lawverify.account.return.v1',activeDocuments:'lawverify.active-documents.v1'};
function read(storage,key,fallback){try{return JSON.parse(storage.getItem(key))??fallback;}catch{return fallback;}}
function readCases(){
  if(nativeAvailable())return [];
  const fallback=import.meta.env.DEV?[demo]:[];
  const value=read(localStorage,keys.cases,fallback);
  return Array.isArray(value)?value:fallback;
}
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
  ...record.materials.map(row=>{
    const {summary}=materialIssues(row);
    return {id:row.id,name:row.name||row.title,role:'material',state:unparsedIntake(row)?'queued':summary?'warning':'ready',
      detail:summary||`${row.regions?.length||0} 个解析分段`};
  })];
const unparsedIntake=needsMaterialParsing;
function projectMaterialPage(row,page,text){
  const prior=row.regions||[];
  return {...row,previousRegions:row.previousRegions||prior,parseRevision:(row.parseRevision||0)+1,
    regions:[...prior.filter(region=>(region.locator?.page||1)!==page),{id:`manual-${page}`,text,locator:{page},label:`第 ${page} 页（人工补录）`} ]};
}


export function App(){
  const [cases,setCases]=useState(readCases);
  const [caseId,setCaseId]=useState(()=>read(localStorage,keys.active,import.meta.env.DEV?demo.id:''));
  const libraryPosition=useRef(null);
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
  const [notice,setNotice]=useState(null),[undo,setUndo]=useState(null),[roundEnd,setRoundEnd]=useState(false),[localSaved,setLocalSaved]=useState(true);
  const [reviewReset,setReviewReset]=useState(0);
  const [saveStates,setSaveStates]=useState(()=>new Map());
  const [caseLoadError,setCaseLoadError]=useState('');
  const [loadingCases,setLoadingCases]=useState(nativeAvailable),[reviewRun,setReviewRun]=useState(null);
  const [recheckPrompt,setRecheckPrompt]=useState(null);
  const [preparation,setPreparation]=useState(null);
  const [materialAutoAdvance,setMaterialAutoAdvance]=useState(null);
  const workflowMode='three';
  const [prepareStage,setPrepareStage]=useState(2);
  const native=nativeAvailable(),revisions=useRef(new Map()),pending=useRef(new Map()),reviewActive=useRef(false);
  const prepActive=useRef(false);
  const prepDrafts=useRef(new Set());
  const materialDraftDirty=useRef(false),materialScopeCache=useRef(new Map());
  const autoReview=useRef(null);
  const reviewFlow=useRef({mode:'doc',filter:'pending',sort:'risk'});
  const approvedDocumentRun=useRef(null);
  const [reportOpen,setReportOpen]=useState(false),[reportBusy,setReportBusy]=useState(false);
  useEffect(()=>{if(view!=='review')setReportOpen(false);},[view]);
  const caseFlow=useRef(null);
  const returnToPreparation=useRef(false);
  const materialsReturnView=useRef('review');
  const record=cases.find(row=>row.id===caseId)||cases[0]||emptyRecord;
  const saved=native?!saveStates.has(record.id):localSaved;
  const failedSaveId=saveStates.get(record.id)==='failed'?record.id:null;
  const item=record.items.find(row=>row.id===selection.itemId);
  const canUseCloud=()=>sessionAllowsOnline(session);
  const online=canUseCloud(),prepKey=preparationKey(record,online);
  const preparationReady=preparation?.key===prepKey&&preparation.state==='ready'&&!preparation.needsContextRefresh&&contextReady(record,preparation.results||[]);
  useEffect(()=>{
    if(!record.documents.some(doc=>doc.id===selection.documentId))return;
    const active=read(localStorage,keys.activeDocuments,{});
    if(active[record.id]!==selection.documentId){try{localStorage.setItem(keys.activeDocuments,JSON.stringify({...active,[record.id]:selection.documentId}));}catch{}}
  },[record.id,selection.documentId]);


  useEffect(()=>{const rows=preparation?.results?.[0]?.result?.materialScope;if(preparation?.caseId&&Array.isArray(rows))materialScopeCache.current.set(preparation.caseId,rows);},[preparation]);
  useEffect(()=>{if(native)return;try{localStorage.setItem(keys.cases,JSON.stringify(cases));setLocalSaved(true);}catch{setLocalSaved(false);}},[cases,native]);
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
        const invalid=[];
        try{
          const rows=await loadCases(id=>invalid.push(id));
          if(!live)return;
          rows.forEach(row=>revisions.current.set(row.record.id,row.revision));
          setCases(rows.map(row=>row.record));
          if(invalid.length)setCaseLoadError(`${invalid.length} 份案卷无法读取，请核对本机数据目录后重新打开工作台。案卷编号 ${invalid.join('、')}`);
        }catch(issue){
          if(!live)return;
          setCaseLoadError(issue.message||'无法读取案卷清单，请重试。');
        }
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
  function savedVerificationRun(target,document){
    if(!document?.reviewContext?.confirmed||document.reviewContext.claimConfirmationPending)return null;
    const unfinished=task=>['running','restoring','paused','failed','partial'].includes(task?.state);
    const review=taskFor(target.id,document.id,'review'),binding=taskFor(target.id,document.id,'preparation');
    const task=unfinished(review)?review:unfinished(binding)&&!binding.identity.retryDecomposition?binding:null;
    if(!task&&review?.state==='confirmation'&&canResumeReview(target,document)){
      return {state:'partial',documentId:document.id,documentTitle:document.name||document.title,
        fromApproval:true,message:'已保存部分回执，可重试未完成项。'};
    }
    if(!task)return null;
    const recovery=task.recovery?.revision===revisions.current.get(target.id)&&
      task.recovery.runId===target.harnessReceipts?.[document.id]?.historyRunId?task.recovery:null;
    return {state:task.state==='failed'?'failed':task.state==='partial'?(recovery?'recovering':'partial'):'cancelled',recovery,documentId:document.id,
      documentTitle:document.name||document.title,fromApproval:true,bindingPreparation:task===binding,message:task.message,claimSelection:task.identity.claimSelection,savedProgress:task.progress,localOnly:task.identity.allowOnline===false};
  }
  function saveCase(next){
    if(!native||next.demo)return Promise.resolve(0);
    const id=next.id;
    setSaveStates(previous=>new Map(previous).set(id,'pending'));
    const task=(pending.current.get(id)||Promise.resolve()).catch(()=>{}).then(async()=>{
      const revision=await workspace('saveDocumentProjection',{caseId:id,revision:revisions.current.get(id)||0,snapshot:toSnapshot(next)});
      revisions.current.set(id,revision);
      return revision;
    });
    pending.current.set(id,task);
    task.then(()=>{
      if(pending.current.get(id)!==task)return;
      pending.current.delete(id);
      setSaveStates(previous=>{const states=new Map(previous);states.delete(id);return states;});
    },issue=>{
      if(pending.current.get(id)!==task)return;
      setSaveStates(previous=>new Map(previous).set(id,'failed'));
      setNotice({message:issue.message||String(issue)});
    });
    return task;
  }
  function writeCase(next){setCases(previous=>previous.map(row=>row.id===next.id?next:row));return saveCase(next);}
  async function deleteCase(id){
    const target=cases.find(row=>row.id===id);
    if(!target||target.demo||target.sample)throw new Error('该案件不可删除。');
    if(busy||pending.current.has(id)||saveStates.has(id)||Object.values(taskRows.current).some(task=>
      task.identity.caseId===id&&task.state==='running')){
      throw new Error('案件仍有任务或保存操作未完成，请处理后再删除。');
    }
    const remaining=cases.filter(row=>row.id!==id);
    let cleanupFailed=false;
    if(native)await deleteWorkspaceCase(id,revisions.current.get(id));
    else{
      localStorage.setItem(keys.cases,JSON.stringify(remaining));
      try{await removeLocalCaseFiles(target,remaining);}catch{cleanupFailed=true;}
    }
    revisions.current.delete(id);
    materialScopeCache.current.delete(id);
    const nextTasks=Object.fromEntries(Object.entries(taskRows.current).filter(([,task])=>task.identity.caseId!==id));
    taskRows.current=nextTasks;
    setTasks(nextTasks);
    persistTasks(localStorage,nextTasks);
    const active=read(localStorage,keys.activeDocuments,{});
    delete active[id];
    try{localStorage.setItem(keys.activeDocuments,JSON.stringify(active));}catch{}
    setCases(remaining);
    if(record.id===id){
      setCaseId(remaining[0]?.id||'');
      setSelection({itemId:'',documentId:'',citation:null});
      setReviewRun(null);
      setPreparation(null);
      setMaterialLocation(null);
      setUndo(null);
      caseFlow.current=null;
      autoReview.current=null;
      approvedDocumentRun.current=null;
    }
    setNotice({message:'已删除案件「'+target.title+'」。'+(cleanupFailed?'部分本地文件未能清理。':'')});
  }
  function selectItem(id,target=record,citation=null,claimId=null){
    setReportOpen(false);
    const found=target.items.find(row=>row.id===id);
    setSelection({itemId:found?.id||'',documentId:found?.docId||target.documents[0]?.id||'',citation,claimId});
    setSupply('');setEditing(false);setError('');setRoundEnd(false);
  }
  function selectDocument(id){
    setReportOpen(false);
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
    const run=reviewRun?.documentId===id?reviewRun:savedVerificationRun(record,row.document);
    const action=documentWorkAction(record,row,{native,preparation,run});
    selectDocument(id);
    caseFlow.current=null;autoReview.current=null;approvedDocumentRun.current=null;
    if(action.view==='review'){setView('review');return;}
    if(action.view==='harness'){if(run)setReviewRun(run);setView('harness');return;}
    if(action.view==='materials'){setPrepareStage(2);showMaterials();return;}
    if(action.view==='preparation'){setView('preparation');return;}
    if(action.view==='settings'||action.view==='claims'){showPreparation(action.view==='claims'?3:2,id);return;}
    startReview(id,false,{fromApproval:true});
  }
  function openCase(id,preferred,resumeFlow=false){
    const target=cases.find(row=>row.id===id);if(!target)return;
    autoReview.current=null;
    caseFlow.current=null;
    approvedDocumentRun.current=null;
    setRecheckPrompt(null);
    setReviewRun(null);setPrepareStage(2);
    setCaseId(id);setNotice(null);setUndo(null);
    const rows=caseDocuments(target,native),targets=rows.filter(row=>row.state!=='reference');
    const remembered=read(localStorage,keys.activeDocuments,{})[target.id];
    const previous=targets.find(row=>row.document.id===(target.id===record.id?selection.documentId:remembered)&&row.state!=='complete');
    const next=previous||targets.find(row=>row.state!=='complete');
    const activeItems=target.items.filter(item=>isReviewTarget(target.documents.find(doc=>doc.id===item.docId))&&(!resumeFlow||!next||item.docId===next.document.id));
    const chosen=activeItems.find(item=>item.id===preferred)||priorityItem(activeItems)||activeItems.find(item=>!claimReviewFragmentReady(target,item))||activeItems[0];
    selectItem(chosen?.id,target);
    if(!resumeFlow){setView('case');return;}
    if(!next){setView(targets.length?'report':'materials');return;}
    setSelection({itemId:chosen?.id||'',documentId:next.document.id,citation:null,claimId:null});
    if(next.state==='review'){setView('review');return;}
    if(!native||target.demo){setView('review');return;}
    if(target.materials.some(materialBlocksPlan)){setView('materials');return;}
    const run=savedVerificationRun(target,next.document);
    if(run){setReviewRun(run);setView('harness');return;}
    if(next.document.reviewContext?.confirmed&&!next.document.reviewContext.claimConfirmationPending){
      approvedDocumentRun.current={caseId:target.id,documentId:next.document.id,confirmedAt:next.document.reviewContext.confirmedAt};
      setReviewRun({state:'running',documentId:next.document.id,documentTitle:next.document.name||next.document.title,fromApproval:true,bindingPreparation:true});
      prepareCase(target,{show:true,resumeStage:3,approvalBinding:true,documentId:next.document.id});return;
    }
    const stage=next.document.reviewContext?.confirmed?3:2;
    setPrepareStage(stage);
    prepareCase(target,{show:true,resumeStage:stage,documentId:next.document.id});
  }

  async function prepareCase(target,{show=false,files=preparedFiles(target),retryDocumentId=null,resumeStage=resumePreparationStage(target),approvalBinding=false,permissionDocumentId=null,documentId=null,localOnly=false,viewSaved=false}={}){
    if(!native||target.demo||prepActive.current)return;
    const online=!localOnly&&canUseCloud();
    const base={key:preparationKey(target,canUseCloud()),caseId:target.id,state:'running',files,results:[],fileProgress:null,cancellable:true,retryDocumentId,resumeStage,approvalBinding,documentId};
    let activeJob=null;
    prepActive.current=true;setBusy(true);setPreparation(base);
    const progressView=approvalBinding?'harness':'preparation';
    if(show)setView(progressView);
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
      let parsedCount=0;
      await parseMaterialQueue(queued,{active:()=>prepActive.current,
        parse:async(entry,_,companion)=>{
          if(isVisualOcr(visualName(entry))&&!canUseCloud())throw new Error('登录已失效，请重新登录后继续解析。');
          const task=()=>({done:parsedCount,total:queued.length,name:entry.name,phase:'parse'});
          setPreparation(value=>({...value,files:value.files.map(file=>file.id===entry.id?{...file,state:'parse'}:file),fileProgress:task()}));
          return parseImportedMaterial(await loadFile(entry),entry,target.id,false,
            page=>setPreparation(value=>({...value,fileProgress:{...task(),page}})),canUseCloud(),companion);
        },
        commit:async(entry,parsed)=>{
          target=trackSupplementMaterialChanges({...target,materials:target.materials.map(row=>row.id===entry.id?parsed:row)},[entry.id]);
          await writeCase(target);
          base.key=preparationKey(target,online);base.files=preparedFiles(target);
          setPreparation(value=>({...value,key:base.key,files:base.files,fileProgress:null}));
          if(cloudAccessDenied(parsed.error))throw new Error(parsed.error);
          parsedCount++;
          putTask(intakeIdentity,{progress:{done:parsedCount,total:queued.length}});
        }});
      if(queued.length){putTask(intakeIdentity,{state:!prepActive.current?'paused':target.materials.some(row=>queued.some(entry=>entry.id===row.id)&&row.status!=='ready')?'partial':'complete',message:'已保存材料解析结果。'});activeJob=null;}
      if(!prepActive.current)throw new Error('核验已暂停。');
      const request=autoReview.current;
      const automatic=revisionReviewRequestMatches(request,target,online,preparationKey(target,online,request?.documentId))?request:null;
      if(!automatic)autoReview.current=null;
      await pending.current.get(target.id);
      const revision=revisions.current.get(target.id);
      if(!revision)throw new Error('案卷尚未保存，请重新打开案卷。');
      const documents=documentId?target.documents.filter(doc=>doc.id===documentId):target.documents.length?target.documents:[null];
      const statuses=[];
      for(const doc of documents){
        if(!prepActive.current)throw new Error('核验已暂停。');
        statuses.push(await preparationStatus(target.id,revision,doc,reviewStage(target,doc),online,null,viewSaved));
      }
      if(!prepActive.current)throw new Error('准备已取消。');
      const missing=statuses.some(row=>!row.ready);
      if(missing)setView(progressView);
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
          result=await runPreparation(target.id,revision,doc,reviewStage(target,doc),{allowOnline:online,maxPoints:online?target.maxPoints:undefined,retryDecomposition:resumeJob?.identity.retryDecomposition??doc?.id===retryDocumentId,active:()=>prepActive.current,resumeJob,
            onWaiting:()=>{
              const message='已保存完成的批次，正在等待云端服务恢复。';
              setPreparation(value=>({...value,waitingForService:true}));
              if(approvalBinding)setReviewRun(value=>({...value,message}));
              if(activeJob)putTask(activeJob.identity,{message});
            },
            onJob:job=>{activeJob=job;setPreparation(value=>({...value,waitingForService:false}));
              if(approvalBinding)setReviewRun(value=>({...value,message:''}));
              putTask(job.identity,{jobId:job.jobId,state:'running',message:'',progress:null,approvalBinding});},
             update:value=>{progress=value;setPreparation(task=>({...task,progress:value}));if(activeJob){const phase=value.phase||value;putTask(activeJob.identity,{progress:{stage:phase.stage,done:phase.done,total:phase.total}});}}});
          if(activeJob){putTask(activeJob.identity,{state:'complete',message:'准备产物已保存。'});activeJob=null;}
          if(doc?.id===retryDocumentId){base.retryDocumentId=null;setPreparation(value=>({...value,retryDocumentId:null}));}
        }
        const existingTask=taskFor(target.id,doc?.id,'preparation');if(result.ready&&existingTask?.state==='restoring'&&existingTask.identity.revision===revision)putTask(existingTask.identity,{state:'complete',message:'已恢复当前准备产物。'});
        results.push({name,result,progress});
        setPreparation(value=>({...value,results:[...results],current:null,currentDocumentId:null,progress:null}));
      }
      if(!prepActive.current)throw new Error('准备已取消。');
      const checked=invalidateExcludedEvidence(target,results);
      if(checked!==target){await writeCase(checked);setView(progressView);}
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
        if(approvalBinding){setReviewRun(null);setPrepareStage(2);}
        const next=pendingReviewDocuments(target)[0]||unconfirmedDocument(target,results);
        if(next&&caseFlow.current===target.id){setSelection({itemId:'',documentId:next.id,citation:null,claimId:null});setPrepareStage(settingsCurrent(next,results)?3:2);}
        setView('preparation');
      }
    }catch(issue){
      const failure=preparationFailure(prepActive.current,issue);
      if(activeJob)putTask(activeJob.identity,failure.task);
      autoReview.current=null;
      caseFlow.current=null;
      setPreparation(value=>({...value,key:preparationKey(target,canUseCloud()),...failure.preparation}));
      if(approvalBinding){setReviewRun(value=>({...value,state:failure.preparation.state==='paused'?'cancelled':'failed',message:failure.preparation.error,bindingPreparation:true}));}
      if(localOnly)setError(failure.preparation.error);
      else setView(progressView);
    }finally{prepActive.current=false;setBusy(false);}
  }

  useEffect(()=>{
    if(!native||record.demo||view!=='case'||record.documents.length||!record.materials.length||busy||!saved||loadingCases||prepActive.current)return;
    if(preparation?.key===prepKey&&['ready','running','error','paused','blocked'].includes(preparation.state))return;
    const revision=revisions.current.get(record.id);
    if(!revision)return;
    let active=true;
    preparationStatus(record.id,revision,null,reviewStage(record,null),false).then(result=>{
      if(!active||result.revision!==revisions.current.get(record.id)||prepActive.current)return;
      if(result.ready){
        setPreparation({caseId:record.id,key:prepKey,state:'ready',results:[{result}]});
      }else if(!record.materials.some(materialBlocksPlan)&&record.materials.some(row=>row.evidenceScope!=='exclude')){
        // 仅材料案卷首次打开时只建立本地索引，既有解析结果可复用。
        prepareCase(record,{localOnly:true});
      }
    }).catch(issue=>{if(active)setError(issue.message||'材料索引读取失败。');});
    return ()=>{active=false;};
  },[native,prepKey,view,busy,saved,loadingCases]);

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
      startReview(request.documentId,false,{itemId:request.itemId});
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
    if(!request||busy||!saved||!['preparation','harness'].includes(view)||preparation?.state!=='ready'||preparation.key!==prepKey)return;
    approvedDocumentRun.current=null;
    const document=record.documents.find(row=>row.id===request.documentId);
    const result=preparation.results?.find(row=>row.result.documentId===request.documentId);
    if(request.caseId!==record.id||!document||document.reviewContext?.confirmedAt!==request.confirmedAt||!result?.result.document?.upstream||!contextReady(record,[result])){
      setReviewRun(null);setPrepareStage(settingsCurrent(document,result?[result]:[])?3:2);setView('preparation');setNotice({message:'当前文书的准备绑定有变化，请核对最新方案与主张后继续。'});return;
    }
    if(result.result.document.upstream.unmappedApprovals?.length){
      setReviewRun(null);setView('preparation');setPrepareStage(2);setNotice({message:'部分已批准专项未能绑定最新准备结果，请在核验方案中重新确认。'});return;
    }
    if(pendingEditReview(record,document)){requestClaimRecheck(document,[],{editRevision:document.claimEdits.revision,localOnly:request.localOnly});return;}
    startReview(document.id,false,{fromApproval:true,localOnly:request.localOnly});
  },[record,preparation,busy,saved,view,prepKey]);

  async function showPreparation(stage=prepareStage,id=selection.documentId){
    if(![2,3].includes(stage))stage=2;
    caseFlow.current=null;autoReview.current=null;approvedDocumentRun.current=null;
    const document=record.documents.find(doc=>doc.id===id)||record.documents.find(isReviewTarget);
    if(!document){setView('materials');return;}
    if(record.materials.some(materialBlocksPlan)){setView('materials');return;}
    const result=preparation?.results?.find(row=>row.result.documentId===document.id);
    const requested=stage===3&&!settingsCurrent(document,result?[result]:[])?2:stage;
    setPrepareStage(requested);setView('preparation');
    if(prepActive.current||!native||record.demo)return;
    if(preparation?.key===prepKey&&preparation.state==='ready'&&result?.result.ready)return;
    await prepareCase(record,{show:true,resumeStage:requested,documentId:document.id,viewSaved:Boolean(record.harnessReceipts?.[document.id]?.claimReview)});
  }
  function continueCaseFlow(documentId=null,completeEvidence=false){
    const document=record.documents.find(row=>row.id===(typeof documentId==='string'?documentId:selection.documentId))||record.documents.find(isReviewTarget);
    if(!document){setView('case');return;}
    caseFlow.current=null;
    if(!isReviewTarget(document)){setView('case');return;}
    if(!document.reviewContext?.confirmed||document.reviewContext.claimConfirmationPending){showPreparation(document.reviewContext?.confirmed?3:2,document.id);return;}
    if(!pendingReviewDocuments(record).some(row=>row.id===document.id)&&
       !(completeEvidence&&canUseCloud()&&pendingEvidenceCompletion(record,document))){openDocument(document.id);return;}
    startReview(document.id,false,{fromApproval:true});
  }
  function retryPreparation(){
    if(preparation?.retryDocumentId){
      caseFlow.current=null;autoReview.current=null;
      prepareCase(record,{show:true,retryDocumentId:preparation.retryDocumentId,resumeStage:preparation.resumeStage||3});return;
    }
    caseFlow.current=null;
    prepareCase(record,{show:true,resumeStage:preparation?.resumeStage||prepareStage,approvalBinding:preparation?.approvalBinding===true,documentId:preparation?.documentId||selection.documentId});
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
      const document=next.documents.find(row=>row.id===id);
      setReviewRun({state:'running',documentId:id,documentTitle:document.name||document.title,bindingPreparation:true,fromApproval:true});
      setView('harness');
      await prepareCase(next,{show:true,resumeStage:3,approvalBinding:true,documentId:id});
    }finally{setBusy(false);}
  }
  async function applyReviewSettings(id,reviewContext,maxPoints){
    if(busy)throw new Error('当前任务正在执行，请稍后提交。');
    if([...prepDrafts.current].some(docId=>docId!==id)&&!window.confirm('其他文书还有未保存的核验设置。本次保存后将重新载入这些设置，是否继续？'))throw new Error('已保留当前设置，请先保存其他文书的修改。');
    caseFlow.current=null;autoReview.current=null;approvedDocumentRun.current=null;
    const confirmed={...defaultServicePermissions(reviewContext),confirmed:true,claimConfirmationPending:true,claimApproval:{},originalApproval:{},claimEditApprovalRevision:record.documents.find(doc=>doc.id===id)?.claimEdits?.revision||0,confirmedAt:new Date().toISOString(),confirmedBy:online?profile.name||'当前登录账户':'本机操作人'};
    const next={...record,...(maxPoints===undefined?{}:{maxPoints}),documents:record.documents.map(row=>row.id===id?{...row,reviewContext:confirmed,phase:'awaiting'}:row)};
    setBusy(true);
    try{
      await saveCase(next);prepDrafts.current.delete(id);
      setCases(previous=>previous.map(row=>row.id===next.id?next:row));
      setPrepareStage(3);
      await prepareCase(next,{show:true,resumeStage:3,documentId:id});
    }finally{setBusy(false);}
  }
  async function enter(identity,isCurrent=()=>true){
    if(!isCurrent())return;
    libraryPosition.current=null;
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
    setNotice(identity.autoLoginUnavailable?{message:'自动登录凭据保存失败，下次请重新登录。'}:balanceNotice);
    setError('');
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
  function showReport(){if(record.documents.length&&!busy&&mayLeavePreparation()&&mayLeaveMaterials()){setSupply('');setEditing(false);if(view==='review')setReportOpen(true);else setView('report');}}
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
    if(view==='preparation'){if(!mayLeavePreparation())return;selectDocument(id);showPreparation(selected.reviewContext?.confirmed?3:2,id);return;}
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
    if(stage===4||stage===5){
      const selected=record.documents.find(doc=>doc.id===selection.documentId)||record.documents[0];
      if(native&&!record.demo&&record.materials.some(materialBlocksPlan)){showMaterials();return;}
      if(native&&!record.demo&&isReviewTarget(selected)&&(!selected.reviewContext?.confirmed||selected.reviewContext.claimConfirmationPending)){showPreparation(selected.reviewContext?.confirmed?3:2,selected.id);return;}
      if(stage===4&&selected&&reviewRun?.documentId!==selected.id){const run=savedVerificationRun(record,selected);if(run)setReviewRun(run);}
      setView(stage===4?'harness':'review');return;
    }
    showReport();
  }
  function advance(next,fromId,skip=[],claimId=selection.claimId){
    const row=nextContinuousReview(record,next,selection.documentId,fromId,claimId,{...reviewFlow.current,native,stopAtBoundary:true},skip);
    if(row){selectItem(row.item.id,next,null,rowClaimId(row));return;}
    const targets=caseDocuments(next,native).filter(row=>row.state!=='reference');
    setRoundEnd(true);
    if(targets.length&&targets.every(row=>row.state==='complete'))setReportOpen(true);
  }
  function commit(next,message,{move=false,undoable=false,returnId=null}={}){
    setUndo(undoable?{record,selection}:null);const saving=writeCase(next);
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
    setReportOpen(false);writeCase(undo.record);setSelection(undo.selection);setRoundEnd(false);setUndo(null);setNotice({message:'已撤销最近一次操作。'});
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
    libraryPosition.current=null;
    setCases(previous=>[initial,...previous]);setCaseId(id);setSelection({itemId:'',documentId:'',citation:null});setReviewRun(null);setPrepareStage(2);autoReview.current=null;caseFlow.current=null;setPreparation(null);
    if(!batch.length){setView('materials');return;}
    setBusy(true);
    try{
      const result=await storeIntakeBatch(initial,batch,updateProgress),next=result.record;
      selectItem(null,next);setNotice({message:intakeMessage(result)});
      materialsReturnView.current='case';returnToPreparation.current=false;setMaterialLocation(null);
      setView('materials');
      if(native&&!result.failedIds.length)setMaterialAutoAdvance(next.id);
      return {message:intakeMessage(result),failedIds:result.failedIds};
    }finally{setBusy(false);}
  }
  async function importBatch(batch,updateProgress=()=>{}){
    if(busy)return {message:'当前有核验任务，请稍后入卷。',failedIds:batch.map(row=>row.id)};
    setBusy(true);caseFlow.current=null;autoReview.current=null;
    try{
      const result=await storeIntakeBatch(record,batch,updateProgress);let next=result.record;
      if(result.documentsAdded||result.materialsAdded.length)setPreparation(null);
      if(result.documentsAdded||result.materialsAdded.length){
        materialsReturnView.current='case';returnToPreparation.current=false;setMaterialLocation(null);setView('materials');
        if(native&&!next.demo&&!result.failedIds.length)setMaterialAutoAdvance(next.id);
      }
      const message=intakeMessage(result);setNotice({message});
      return {message,failedIds:result.failedIds};
    }finally{setBusy(false);}
  }
  function stopRecovery(message){
    const task=taskFor(record.id,reviewRun.documentId,'review');
    if(task?.recovery?.runId===reviewRun.recovery?.runId)putTask(task.identity,{recovery:null,message});
    setReviewRun(value=>({...value,state:'partial',recovery:null,message}));
    setNotice({message});
  }
  useEffect(()=>{
    if(view!=='harness'||reviewRun?.state!=='recovering'||busy||!saved)return;
    if(!online){stopRecovery('登录状态已变化，请重新登录后继续核验。');return;}
    const {documentId,recovery}=reviewRun;
    const document=record.documents.find(row=>row.id===documentId);
    if(!recovery||recovery.revision!==revisions.current.get(record.id)||
      record.harnessReceipts?.[documentId]?.historyRunId!==recovery.runId||!canResumeReview(record,document)){
      stopRecovery('当前文书或核验回执已变化，请核对后继续。');return;
    }
    let cancelled=false,timer,checking=false,delay=2000;
    async function check(){
      if(cancelled||checking)return;
      checking=true;
      try{
        const status=await checkReviewRecovery(record.id,recovery.revision,documentId,recovery.runId);
        if(cancelled)return;
        if(status.state==='ready'){
          setReviewRun(value=>({...value,state:'running',recovery:null,message:'已恢复连接，继续核验未完成项。'}));
          void startReview(documentId,false,{fromApproval:true,incompleteOnly:true,recoveryAttempts:recovery.attempts+1});
          return;
        }
        if(status.state!=='waiting'){
          stopRecovery('已保留核验进度，请确认登录状态和请求账务后继续。');return;
        }
        delay=Math.min(30000,delay*2);
        timer=setTimeout(check,delay);
      }catch(error){
        if(!cancelled)stopRecovery(error.message||'请确认当前任务后继续核验。');
      }finally{checking=false;}
    }
    function reconnect(){clearTimeout(timer);void check();}
    window.addEventListener('online',reconnect);
    timer=setTimeout(check,delay);
    return ()=>{cancelled=true;clearTimeout(timer);window.removeEventListener('online',reconnect);};
  },[view,reviewRun?.state,reviewRun?.recovery,busy,saved,online,record]);

  async function startReview(id,forceFull=true,{itemId=null,continuous=false,claimSelection=null,fromApproval=false,incompleteOnly=false,auditOnly=false,localOnly=false,recoveryAttempts=0}={}){
    if(!native||busy||!id)return;
    const document=record.documents.find(row=>row.id===id);
    if(!document||!isReviewTarget(document))return;
    if(record.materials.some(materialBlocksPlan)){showMaterials();return;}
    if(!document.reviewContext?.confirmed){showPreparation(2,id);return;}
    if(document.reviewContext?.claimConfirmationPending===true){if(selection.documentId!==id)selectDocument(id);setNotice({message:'请先完成本份文书的主张批准。'});showPreparation(3);return;}
    const online=!localOnly&&canUseCloud();
    const savedTask=taskFor(record.id,id,'review');
    if(incompleteOnly&&(!online||!canResumeReview(record,document))){
      setNotice({message:'当前部分回执已变化，请核对未完成项。'});return;
    }
    if(auditOnly&&(!online||!record.harnessReceipts?.[id]?.historyRunId||canResumeReview(record,document))){
      setNotice({message:'请核对当前完整回执和登录状态。'});return;
    }
    const savedResume=!forceFull&&!incompleteOnly&&!auditOnly?resumableReviewTask(savedTask,revisions.current.get(record.id),document,online):null;
    const resumeJob=reusableJob(savedResume,revisions.current.get(record.id),document,online);
    if(savedResume){claimSelection=savedResume.identity.claimSelection||null;forceFull=savedResume.identity.forceFull;}
    if(online&&defaultServicePermissions(document.reviewContext)!==document.reviewContext){
      if(selection.documentId!==id)selectDocument(id);
      const next={...record,documents:record.documents.map(row=>row.id===id?{...row,phase:'awaiting'}:row)};
      approvedDocumentRun.current={caseId:record.id,documentId:id,confirmedAt:document.reviewContext.confirmedAt};
      setReviewRun({state:'running',documentId:id,documentTitle:document.title||document.name,fromApproval:true,bindingPreparation:true});
      await prepareCase(next,{show:true,resumeStage:3,permissionDocumentId:id,approvalBinding:true,documentId:id});
      return;
    }
    const supplements=pendingSupplementTasks(record,document);
    if((pendingEditReview(record,document)&&claimSelection?.editRevision!==document.claimEdits.revision)||supplements.length&&JSON.stringify(claimSelection?.supplementTaskIds)!==JSON.stringify(supplements.map(task=>task.id).sort())){
      await requestClaimRecheck(document,[],{editRevision:pendingEditReview(record,document)?document.claimEdits.revision:null,localOnly});return;
    }
    const selectedConfirmed=document.reviewContext?.confirmed===true&&document.reviewContext.claimConfirmationPending!==true;
    // 单份已确认文书可以直接检查自己的准备回执，其他文书暂待更新不会阻止本份核验。
    if(!preparationReady&&!claimSelection&&!selectedConfirmed){await prepareCase(record,{show:true,resumeStage:resumePreparationStage(record)});return;}
    autoReview.current=null;
    if(selection.documentId!==id)selectDocument(id);
    setBusy(true);setError('');setNotice(null);reviewActive.current=true;
    let activeJob=null;
    setReviewRun({state:'running',documentId:id,documentTitle:document.title||document.name,claimSelection,fromApproval,localOnly,savedProgress:savedResume?.progress,
      progress:{total:0,fragments:[],phase:{stage:'harness_start',done:0,total:0}}});setView('harness');
    const finishRun=(state,message)=>setReviewRun(value=>({...value,state,message}));
    try{
      await pending.current.get(record.id);
      const revision=revisions.current.get(record.id);
      if(!revision)throw new Error('请先保存案卷再启动核验。');
      const stage=reviewStage(record,document);
      const prior=record.harnessReceipts?.[id];
      const retryIncomplete=online&&!forceFull&&!claimSelection&&(auditOnly||canResumeReview(record,document))?prior.historyRunId:null;
      const ready=await preparationStatus(record.id,revision,document,stage,online,retryIncomplete);
      if(!reviewActive.current)throw new Error('当前任务已取消。');
      if(!ready.ready||!contextReady(record,[{result:ready}])){
        if(localOnly)throw new Error('本机准备结果已变化，请重新确认本机重核范围。');
        if(retryIncomplete)throw new Error('核验输入已变化，已停止定向重试。');
        if(ready.ready&&!contextReady(record,[{result:ready}])){
          setReviewRun(null);setPrepareStage(2);await prepareCase(record,{show:true,resumeStage:2,documentId:id});return;
        }
        approvedDocumentRun.current={caseId:record.id,documentId:id,confirmedAt:document.reviewContext.confirmedAt};
        setReviewRun(value=>({...value,bindingPreparation:true}));
        await prepareCase(record,{show:true,resumeStage:3,approvalBinding:true,documentId:id});
        return;
      }
      if(online&&!canUseCloud())throw new Error('登录已失效，请重新登录后继续核验。');
      const receipt=await runReview(record.id,revision,document,stage,{resumeJob,resumeRunId:!resumeJob?savedResume?.identity.runId:null,onJob:job=>{activeJob=job;putTask(job.identity,{jobId:job.jobId,state:'running',message:'',recovery:null,progress:savedResume?.progress||null});},update:progress=>{setReviewRun(value=>({...value,progress:mergeHarnessProgress(value.progress,progress)}));if(activeJob){const phase=progress.phase||progress;const done=progress.fragments?.filter(row=>row.status).length||0;putTask(activeJob.identity,{progress:{stage:phase.stage,done:progress.total?done:phase.done,total:progress.total||phase.total}});}},
        active:()=>reviewActive.current,allowOnline:online,maxPoints:online?record.maxPoints:undefined,forceFull,claimSelection,retryIncomplete,auditOnly});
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
      const savedRevision=await writeCase(next);
      const recovery=online&&!auditOnly&&!claimSelection&&recoveryAttempts<2&&needsConnectionRecovery(receipt)
        ?{runId:receipt.history_run_id,revision:savedRevision,attempts:recoveryAttempts}:null;
      const message=recovery?'已保存核验进度，正在检查服务和账务状态。恢复后将继续核验未完成项。':reviewReceiptMessage(receipt,{resuming:!forceFull});
      if(activeJob)putTask(activeJob.identity,{state:receipt.summary?.complete?'complete':'partial',message,recovery,receiptRunId:receipt.history_run_id});
      const affected=firstAffectedReview(next,id,receipt);
      const first=claimDirectory(next,id,'doc','pending','',native,{sort:'risk'}).navigation.find(row=>!row.stale);
      selectItem(affected?.itemId||next.items.find(row=>row.id===itemId&&row.docId===id)?.id||first?.item.id||next.items.find(row=>row.docId===id)?.id,next,null,affected?.claimId??(first?rowClaimId(first):null));
      if(!receipt.summary?.complete)caseFlow.current=null;
      setReviewRun(value=>({...value,state:receipt.summary?.complete?'complete':recovery?'recovering':'partial',message,recovery,
        progress:finishHarnessProgress(value.progress,receipt)}));setNotice({message});
      if(receipt.summary?.complete){caseFlow.current=null;setView('review');}
    }catch(issue){
      caseFlow.current=null;
      const message=reviewActive.current?issue.message||String(issue):'核验已暂停。继续时复用已保存回执，尚未保存的片段可能重核。';
      finishRun(reviewActive.current?'failed':'cancelled',message);setNotice({message});
      const task=activeJob||resumeJob;if(task)putTask(task.identity,{state:message.includes('重新确认重核范围')?'confirmation':reviewActive.current?'failed':'paused',message});
    }finally{reviewActive.current=false;setBusy(false);}
  }
  async function loadClaimPage(document,query,allowOnline=online){
    await pending.current.get(record.id);
    return claimDecompositionPage(record.id,revisions.current.get(record.id),document,reviewStage(record,document),allowOnline,query);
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
        setCases(previous=>previous.map(row=>row.id===next.id?next:row));setNotice({message:'显示标题已保存。'});return saved;
      }
      prepDrafts.current.clear();caseFlow.current=null;autoReview.current=null;setUndo(null);
      setCases(previous=>previous.map(row=>row.id===next.id?next:row));
      setPreparation(null);setPrepareStage(3);setNotice({message:'主张编辑已保存，正在重新准备并独立复核。'});
      await prepareCase(next,{show:true,resumeStage:3});
      return saved;
    }finally{setBusy(false);}
  }
  async function requestClaimRecheck(document,targets=[],{editRevision=null,localOnly=false,intent='recheck'}={}){
    if(!document||busy||!native)return;
    const allowOnline=!localOnly&&online;
    if(document.reviewContext?.claimConfirmationPending){setNotice({message:'请先完成当前文书主张确认，再发起指定主张重核。'});return;}
    const revision=editRevision||(pendingEditReview(record,document)?document.claimEdits.revision:null);
    const supplementTaskIds=pendingSupplementTasks(record,document).map(task=>task.id).sort();
    if(!revision&&!targets?.length&&!supplementTaskIds.length)return;
    // 绑定准备已经结束，等待确认期间还没有可暂停的核验任务。
    if(reviewRun?.bindingPreparation&&reviewRun.documentId===document.id){
      setReviewRun(null);
      setView('case');
    }
    setBusy(true);
    try{
      // 重启或升级后，待确认任务仍在，但原准备缓存可能已失效。只重新准备，重核仍需用户确认。
      await pending.current.get(record.id);
      const status=await preparationStatus(record.id,revisions.current.get(record.id),document,reviewStage(record,document),allowOnline);
      if(!status.ready||!contextReady(record,[{result:status}])){
        if(localOnly&&status.ready)throw new Error("本机核验方案已变化，请重新核对当前主张。");
        if(targets.length||status.ready){
          setNotice({message:'准备结果已变化，请核对当前方案后重新选择重核范围。'});
          await showPreparation(2,document.id);
          return;
        }
        approvedDocumentRun.current={caseId:record.id,documentId:document.id,confirmedAt:document.reviewContext.confirmedAt,localOnly};
        setReviewRun({state:'running',documentId:document.id,documentTitle:document.name||document.title,fromApproval:true,bindingPreparation:true,localOnly});
        await prepareCase(record,{show:true,resumeStage:3,approvalBinding:true,documentId:document.id,localOnly});
        return;
      }
      const page=await loadClaimPage(document,{kind:'claims',limit:1,...(revision?{editRevision:revision}:targets?.length?{targets}:{}),...(supplementTaskIds.length?{supplementTaskIds}:{})},allowOnline);
      const scope=page.selectionScope;
      if(!scope?.required_fragment_ids?.length)throw new Error('当前没有可确认的重核范围。');
      putTask({caseId:record.id,documentId:document.id,revision:page.revision,hash:document.workingFile?.hash||document.workingFileId||document.file?.hash,kind:'review',stage:reviewStage(record,document),allowOnline},{jobId:null,state:'confirmation',progress:null,message:localOnly?'待确认本机重核范围':'待确认定向重核范围',targets,editRevision:revision});
      setRecheckPrompt({caseId:record.id,documentId:document.id,documentTitle:document.title||document.name,workspaceRevision:page.revision,
        planBinding:page.planBinding,scope,targets,editRevision:revision,supplementTaskIds,localOnly,intent:revision||supplementTaskIds.length?'recheck':intent});
    }catch(issue){setNotice({message:issue.message||String(issue)});}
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
    await startReview(prompt.documentId,false,{fromApproval:true,localOnly:prompt.localOnly,claimSelection:{...(prompt.editRevision?{editRevision:prompt.editRevision}:prompt.targets?.length?{targets:prompt.targets}:{}),...(prompt.supplementTaskIds?.length?{supplementTaskIds:prompt.supplementTaskIds}:{}),
      planBinding:prompt.planBinding,requiredFragmentIds:prompt.scope.required_fragment_ids,allowExpansion}});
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
      if(native&&!next.demo){
        if(next.materials.some(materialBlocksPlan))throw new Error('请完成已纳入材料的解析或人工补录。');
        const selected=next.documents.find(doc=>doc.id===selection.documentId&&isReviewTarget(doc))||next.documents.find(isReviewTarget);
        await prepareCase(next,{show:true,resumeStage:2,documentId:selected.id});
      }
      else setView('preparation');
    }
    if(!continueToScheme&&native&&!next.demo&&Object.values(changes).some(change=>change.evidenceScope!==undefined||change.evidenceExcludedPages!==undefined))setMaterialAutoAdvance(next.id);
    return {changed:next!==record,invalidates:result.invalidates};
  }
  async function reparseMaterial(ids,updateProgress=()=>{},{advance=false,onUnavailable}={}){
    if(busy||prepActive.current)throw new Error('当前存在正在处理的材料或核验任务。');
    const materialIds=[...new Set(Array.isArray(ids)?ids:[ids])];
    let next=record;
    setBusy(true);
    try{
      const failures=[];
      const entries=materialIds.map(id=>next.materials.find(row=>row.id===id));
      if(entries.some(entry=>!entry))throw new Error('材料已不存在。');
      let handled=0;
      await parseMaterialQueue(entries,{
        parse:async(entry,_,companion)=>{
          if(isVisualOcr(entry.name)&&!canUseCloud())return {unavailable:'PDF 和图片需要在线识别，请登录后重新解析。'};
          try{return await parseImportedMaterial(await loadFile(entry),entry,next.id,(entry.parseRevision||0)>0,
            page=>updateProgress(page,entry,handled,entries.length),canUseCloud(),companion);}
          catch(issue){return {unavailable:materialMessage(issue.message||issue)||'本地原文件不可用，请重新导入。'};}
        },
        commit:async(entry,parsed)=>{
          handled++;
          // 未发起解析时不覆盖原有解析结果，也不递增修订号。
          if(parsed.unavailable){
            onUnavailable?.(entry.id,parsed.unavailable);
            failures.push(`${entry.name} · ${parsed.unavailable}`);
            if(cloudAccessDenied(parsed.unavailable))throw new Error(failures.at(-1));
            return;
          }
          next=awaiting(trackSupplementMaterialChanges({...next,materials:next.materials.map(row=>row.id===entry.id?parsed:row)},[entry.id]));
          await writeCase(next);
          if(cloudAccessDenied(parsed.error))throw new Error(`${entry.name} · ${parsed.error}`);
          if(parsed.status==='error'||materialBlocksPlan(parsed))failures.push(`${entry.name} · ${materialIssues(parsed).summary}`);
        }});
      if(failures.length)throw new Error(failures.length===1?failures[0]:`${failures.length} 份材料未完成解析，请在证据目录查看各文件原因。`);
    }finally{setBusy(false);}
    if(advance&&!next.materials.some(materialBlocksPlan)){
      const selected=next.documents.find(doc=>doc.id===selection.documentId&&isReviewTarget(doc))||next.documents.find(isReviewTarget);
      if(selected&&pendingReviewDocuments(next).some(doc=>doc.id===selected.id)){
        setPrepareStage(2);await prepareCase(next,{show:true,resumeStage:2,documentId:selected.id});
      }
    }
    return next;
  }
  function confirmMaterial(){
    const change=item.materialChanges?.[0]||item.materialChange;if(!change)return;
    commit(confirmMaterialChange(record,change.material,change.page),'已一次复核该材料页的关联事项。');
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
    commit(recordSupplementDecision(next,item,null,'FRAGMENT_CONFIRMED',reason),'核验结论已保存。',{move:true,undoable:true});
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
      if(decision==='CONFIRMED'||record.harnessReceipts?.[docId]?.claimDecisions?.[claim.check_id]?.decision!=='CONFIRMED')advance(next,item.id,[],claim.check_id);
      return true;
    }catch(issue){setError(issue.message||'主张复核保存失败。');return false;}finally{setBusy(false);}
  }
  function resume(){if(item?.id==='due'&&item.step==='parse')return setSupply('pending');update({status:'review'},'继续复核已保存的待办。','已恢复本项核验，沿用已保存的独立判断。');}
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
      else advance(next,target.id,[target.id]);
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
  function continueSupplementTask(task,localOnly=false){
    const state=supplementTaskState(record,task);
    if(state==='restore'){showPreparation(3,task.documentId);return;}
    if(state==='parsing'||state==='scope'){showMaterials();return;}
    if(state==='recheck'){
      const id=task.affectedDocuments.find(id=>pendingSupplementTasks(record,record.documents.find(doc=>doc.id===id)).some(row=>row.id===task.id)||record.documents.find(doc=>doc.id===id)?.phase==='awaiting');
      if(!id){openSupplementTask(task);return;}
      if(!localOnly){resumeDocument(id);return;}
      caseFlow.current=null;autoReview.current=null;approvedDocumentRun.current=null;
      selectDocument(id);
      requestClaimRecheck(record.documents.find(doc=>doc.id===id),[],{localOnly:true});
      return;
    }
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
    onPause:(reason,step='review')=>native&&!record.demo&&needsSupply(item)&&step==='review'?saveSupplementTask(item,{requirement:reason,materialIds:[],newMaterials:[]}).catch(()=>{}):update({status:'waiting',step,reason},'暂存待办 · '+reason,'已保存待核事项，后续可从待办或报告返回。',true),
    onPass:pass,onClaimDecision:confirmClaim,onRetain:reason=>commit(recordSupplementDecision(updateItem(record,item.id,{status:'retained',reason},'确认保留 · '+reason),item,null,'FRAGMENT_RETAINED',reason),'保留结论已记录。',{move:true,undoable:true}),onReopen:resume,
    onEditSave:editSave,onMaterialConfirm:confirmMaterial,
    onMark:(ids,value)=>writeCase(updateItem(record,item.id,markReferences(item,ids,value),'引用判断 · '+(value||'集中确认')+' · '+ids.length+' 份')),
    onLevel:level=>writeCase(updateItem(record,item.id,{level},'整句支持程度 · '+level)),
    onNote:note=>{if(note!==item.note)writeCase(updateItem(record,item.id,{note},'更新核验备注'));},
    onLinkSource:(refId,source)=>writeCase(updateItem(record,item.id,{refs:item.refs.map(ref=>ref.id===refId?{...ref,material:source}:ref)},'人工关联入卷原件。')),
  };
  async function confirmMissingField({doc,receipt,field,confirmed,reason}){
    if(!native||busy||!reason.trim()||record.harnessReceipts?.[doc.id]?.historyRunId!==receipt.historyRunId)
      throw new Error('复核版本已变化，请重新打开当前报告。');
    setBusy(true);
    try{
      await pending.current.get(record.id);
      const decision=await workspace('appendEvidenceReviewDecision',{caseId:record.id,review:{runId:receipt.historyRunId,
        decision:{targetType:'FIELD',checkId:field.field_id,decision:confirmed?'NEEDS_REVIEW':'NOT_APPLICABLE',reason:reason.trim(),reviewer:profile.name||'本机操作人'}}});
      const fieldDecisions={...receipt.fieldDecisions,[field.field_id]:{decisionId:decision.decision_id,runId:decision.run_id,decision:decision.decision,reason:decision.reason}};
      await writeCase({...record,harnessReceipts:{...record.harnessReceipts,[doc.id]:{...receipt,fieldDecisions}}});
    }finally{setBusy(false);}
  }
  async function exportWord(id,format,coverage){
    const entry=record.documents.find(row=>row.id===id),items=record.items.filter(row=>row.docId===id);
    const reviewDocuments=record.documents.filter(isReviewTarget),reviewItems=record.items.filter(row=>reviewDocuments.some(doc=>doc.id===row.docId));
    if(native)await pending.current.get(record.id);
    const revision=revisions.current.get(record.id);
    if(!entry||!isReviewTarget(entry)||!items.length||reviewDocuments.some(doc=>!reviewItems.some(row=>row.docId===doc.id))||reviewItems.some(row=>!closed(row)))throw new Error('请先完成本案所有待核文书和主张。');
    if(native&&!currentReview(record))throw new Error('文书或材料已经变化，请重新核验保存的当前版本后导出。');
    if(reviewDocuments.some(doc=>!claimReviewReady(record,doc.id)))throw new Error('当前文书的独立主张、必要依据或复核审计尚未完成。');
    if(pendingReportSupplements(record).length)throw new Error('请先完成补证待办及相关文书的核验与复核。');
    const exportDecisions=new Map();
    if(native)for(const doc of reviewDocuments){
      const receipt=record.harnessReceipts?.[doc.id];if(!receipt?.historyRunId)continue;
      const history=await workspace('getEvidenceReview',{caseId:record.id,review:{runId:receipt.historyRunId}});
      if(history.decisionConflicts?.length)throw new Error('本轮复核意见存在冲突，请核对各位复核人的意见后再导出。');
      exportDecisions.set(receipt.historyRunId,JSON.stringify(history.decisions));
      if(!receipt.claimReview)continue;
      const fields=new Map((history.decisions||[]).filter(row=>row.targetType==='FIELD').map(row=>[row.checkId,row]));
      for(const field of receipt.claimReview.diagnostics||[]){
        const decision=fields.get(field.field_id),cached=receipt.fieldDecisions?.[field.field_id];
        if(!decision||decision.decision!=='NOT_APPLICABLE'||decision.decision_id!==cached?.decisionId||decision.reason!==cached.reason)
          throw new Error('缺项复核记录已变化，请重新确认。');
        if(doc.id===id)coverage=[...coverage,[field.field,'律师确认不适用',decision.reason]];
      }
      const decisions=new Map((history.decisions||[]).filter(row=>row.targetType==='CLAIM').map(row=>[row.checkId,row]));
      if(JSON.stringify(history.receipt?.claim_review)!==JSON.stringify(receipt.claimReview)||receipt.claimReview.checks.some(claim=>{
        const decision=decisions.get(claim.check_id);return !decision||decision.decision!=='CONFIRMED'||decision.claimBinding!==claim.binding||decision.decision_id!==receipt.claimDecisions?.[claim.check_id]?.decisionId;
      }))throw new Error('本轮独立主张复核审计未完成或版本已变化，请重新确认。');
    }
    const withNames=items.map(item=>({...item,reason:[reviewDisplayMessage(item.reason),claimReviewNote(record,item)].filter(Boolean).join('；'),refs:item.refs.map(ref=>({...ref,title:record.materials.find(source=>source.id===ref.material)?.title||ref.title||'未匹配原件'}))}));
    const result=await exportReviewedWord(entry,withNames,format,coverage,[
      ...caseReportLines(record.harnessReceipts?.[id],items),
      ...supplementReportLines(record,id),
      ...saleReportLines(record.harnessReceipts?.[id],record.materials,items,entry.reviewContext)
    ]);
    const name=entry.name.replace(/\.docx$/i,'')+(format==='annotated'?'-带批注':'-清洁版')+'.docx';
    if(native){
      return saveWord(result,name,{caseId:record.id,revision,decisions:exportDecisions,hasPending:()=>pending.current.has(record.id)});
    }
    downloadFile(result,name);
  }
  function recommended(){
    setReviewReset(value=>value+1);
    const rows=caseDocuments(record,native).filter(row=>row.state!=='reference');
    const current=rows.find(row=>row.document.id===selection.documentId);
    if(current?.state==='review'){
      const candidates=claimDirectory(record,current.document.id,'doc','pending','',native,{sort:'risk'}).navigation.filter(row=>!row.stale);
      const target=candidates.find(row=>row.item.status!=='waiting')||candidates[0];
      if(target){selectItem(target.item.id,record,null,rowClaimId(target));return;}
    }
    const next=rows.find(row=>row.document.id!==selection.documentId&&row.state!=='complete');
    if(next){resumeDocument(next.document.id);return;}
    showReport();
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
    if(task.identity.kind==='preparation'){
      if(!doc){setView('materials');setMaterialAutoAdvance(record.id);return;}
      selectDocument(doc.id);
      if(doc.reviewContext?.confirmed&&!doc.reviewContext.claimConfirmationPending&&!task.identity.retryDecomposition){
        approvedDocumentRun.current={caseId:record.id,documentId:doc.id,confirmedAt:doc.reviewContext.confirmedAt};
        setReviewRun({state:'running',documentId:doc.id,documentTitle:doc.name||doc.title,bindingPreparation:true,fromApproval:true});
        prepareCase(record,{show:true,resumeStage:3,approvalBinding:true,documentId:doc.id});return;
      }
      prepareCase(record,{show:true,resumeStage:doc.reviewContext?.confirmed?3:2,retryDocumentId:task.identity.retryDecomposition?doc.id:null,documentId:doc.id});return;
    }
    if(!doc)return;selectDocument(doc.id);
    if(task.state==='confirmation'){requestClaimRecheck(doc,task.targets||task.identity.claimSelection?.targets||[],{editRevision:task.editRevision||task.identity.claimSelection?.editRevision,localOnly:task.identity.allowOnline===false});return;}
    startReview(doc.id,false,{fromApproval:true,localOnly:task.identity.allowOnline===false});
  },[record.id,view,busy,taskResumeNonce]);
  if(loadingCases)return <p className="empty" role="status">正在恢复本地案卷…</p>;
  if(view==='auth')return <Auth onEnter={enter} initialError={error}/>;
  const accountBackLabels={library:'返回案件库',case:'返回案件工作台',materials:'返回材料整理',preparation:'返回核验确认',harness:'返回智能核验',review:'返回律师复核',report:'返回核验报告'};
  const workSurface=child=><div className="app-workspace-host prototype-shell"><div className="app-workspace-content" inert={accountOpen||taskCenterOpen||undefined} aria-hidden={accountOpen||taskCenterOpen||undefined}>{child}</div>{accountOpen&&<div className="account-workspace-overlay"><AccountPage profile={profile} session={session} onSave={setProfile} backLabel={accountBackLabels[view]} onBack={closeAccountSettings} onLogout={async()=>{if(native&&session?.token)await accountRequest('logout',{},session.token).catch(()=>{});sessionStorage.removeItem(keys.session);setSession(null);setPointsWarning(null);closeAccountSettings();setView('auth');}}/></div>}{taskCenterOpen&&<TaskCenter tasks={tasks} cases={cases} busy={busy} onClose={()=>setTaskCenterOpen(false)} onResume={resumeTask}/>} {recheckPrompt&&<ClaimRecheckDialog key={recheckPrompt.planBinding.planDigest} prompt={recheckPrompt} onClose={closeClaimRecheck} onConfirm={confirmClaimRecheck}/>}</div>;
  const displayItems=record.items.filter(item=>isReviewTarget(record.documents.find(doc=>doc.id===item.docId))).map(item=>{
    const reason=reviewDisplayMessage(item.reason);
    return reason===item.reason?item:{...item,reason};
  });
  const displayType=reviewCaseCause(record);
  const displayRecord=displayType!==record.type||displayItems.length!==record.items.length||displayItems.some((item,index)=>item!==record.items[index])?{...record,type:displayType,items:displayItems}:record;
  const activeTaskCount=Object.values(tasks).filter(task=>task.state!=='complete'&&cases.some(row=>row.id===task.identity.caseId)).length;
  if(view==='library')return workSurface(<CaseLibrary position={libraryPosition} cases={cases} active={displayRecord} onOpen={openCase} onCreate={createCase} onDelete={deleteCase} busy={busy} onAccount={openAccountSettings} onTasks={()=>setTaskCenterOpen(true)} taskCount={activeTaskCount} notice={notice} caseLoadError={caseLoadError} pointsWarning={pointsWarning} onDismissPointsWarning={()=>setPointsWarning(null)}/>);
  const workflowDocument=displayRecord.documents.find(doc=>doc.id===selection.documentId)||displayRecord.documents[0];
  const preparedCurrent=preparation?.caseId===record.id&&preparation?.key===prepKey&&preparation.state==='ready';
  const contexts=preparedCurrent?preparation.results?.filter(row=>row.result.document?.upstream)||[]:[];
  const docRows=caseDocuments(displayRecord,native);
  const targets=docRows.filter(row=>row.state!=='reference');
  const hasDocuments=record.documents.length>0;
  const selectedContext=workflowDocument?.reviewContext;
  const currentRow=docRows.find(row=>row.document.id===workflowDocument?.id);
  const prepared=Boolean(contexts.some(row=>row.result.documentId===workflowDocument?.id)||currentRow?.items.length);
  const configured=Boolean(selectedContext?.confirmed||currentRow?.items.length);
  const claimsConfigured=configured&&selectedContext?.claimConfirmationPending!==true;
  const hasResults=Boolean(currentRow?.items.length&&!currentRow.stale);
  const currentRechecked=currentRow?.state==='complete';

  const flowStage=!hasDocuments||view==='materials'||view==='case'?1:view==='preparation'?(preparedCurrent||!preparation?prepareStage:preparation.resumeStage||prepareStage):view==='harness'?4:view==='report'?6:5;
  const requestCount=taskOverview(displayRecord).count;

  const reviewProgress=currentRow&&!currentRow.stale?
    currentRow.claims>0?{done:currentRow.confirmed,total:currentRow.claims}:currentRow.counts.total>0?currentRow.counts:null:null;
  const schemeProgress=savedApprovalProgress(workflowDocument?.reviewContext);
  const runState=workflowDocument&&(reviewRun?.documentId===workflowDocument.id
    ?reviewRun.state:savedVerificationRun(record,workflowDocument)?.state);
  const workflow={record:displayRecord,document:workflowDocument,reviewProgress,schemeProgress,runState,taskCount:activeTaskCount,stage:flowStage,schemeTarget:flowStage===2||flowStage===3?flowStage:settingsCurrent(workflowDocument,preparation?.results)?3:2,overview:view==='case',states:[record.documents.length||record.materials.length?(!record.materials.some(materialBlocksPlan)?'done':'warning'):'pending',configured?'done':prepared?'warning':'pending',claimsConfigured?'done':contexts.length?'warning':'pending',hasResults?(currentRow?.partial?'warning':'done'):reviewRun?.state==='running'?'warning':'pending',currentRechecked?'done':hasResults?'warning':'pending'],mode:workflowMode,onStage:goWorkflowStage,onLibrary:showLibrary,onCase:()=>goWorkflowStage(1),onMaterials:showMaterials,onReview:()=>goWorkflowStage(5),onReport:showReport,onDocumentPick:pickWorkflowDocument,onRequests:showRequests,requestCount,onAccount:openAccountSettings,onTasks:()=>setTaskCenterOpen(true),onRetrySave:failedSaveId===record.id?()=>saveCase(record).catch(()=>{}):null,accountOpen,online,canUseCloud,busy,saved};
  const wrap=child=>workSurface(<WorkflowShell {...workflow}>{child}</WorkflowShell>);
  if(view==='case')return wrap(<CaseOverview budgetRevision={native&&online&&!record.demo&&saved&&record.maxPoints!==undefined?revisions.current.get(record.id):null} key={record.id} record={displayRecord} native={native} busy={busy} notice={notice} preparation={preparation?.key===prepKey?preparation:null} onPrepareMaterials={()=>prepareCase(record,{localOnly:true})} run={reviewRun} restoredRun={document=>savedVerificationRun(record,document)} requestCount={requestCount} preferredDocumentId={workflowDocument?.id} onDocument={resumeDocument} onMaterials={showMaterials} onReport={showReport} onRequests={showRequests} onImport={importBatch}/>);
  const materialScope=(preparation?.caseId===record.id?preparation.results?.[0]?.result?.materialScope:null)||materialScopeCache.current.get(record.id)||[];
  if(view==='preparation'||view==='harness'){
    const verifying=view==='harness'&&reviewRun?.documentId===workflowDocument?.id&&reviewRun;
    if(view==='harness'&&!verifying){
      const current=docRows.find(row=>row.document.id===workflowDocument?.id),action=current&&documentWorkAction(record,current,{native,preparation});
      return wrap(<SavedVerificationPage record={displayRecord} row={current} action={action} onContinue={()=>resumeDocument(current.document.id)} onDocument={resumeDocument} onGo={(id,citation,claimId)=>{selectItem(id,record,citation,claimId);setView('review');}}/>);
    }
    if(view==='preparation'&&(!native||record.demo||!record.documents.length)&&!preparation)return wrap(<WorkflowEmpty title="尚无当前文书的准备回执" description="请导入待核文书，并在桌面工作台完成入卷准备后确认核验信息。" action="返回案件工作台" onAction={()=>goWorkflowStage(1)}/>);
    return wrap(<VerificationRunPage record={record} document={workflowDocument} verifying={Boolean(verifying)}
      preparingClaims={prepareStage===3&&['running','pausing'].includes(preparation?.state)}>
      {verifying?<HarnessRunContent key={reviewRun.documentId} record={record} task={reviewRun.bindingPreparation?{...reviewRun,preparationProgress:preparation?.progress,preparationState:preparation?.state}:reviewRun} onGo={(id,citation,claimId)=>{if(!busy){selectItem(id,record,citation,claimId);setView('review');}}} onDocument={resumeDocument}
        onCancel={()=>{if(reviewRun.state==='recovering')return stopRecovery('已暂停自动恢复，核验进度已保存。');caseFlow.current=null;if(reviewRun.bindingPreparation)prepActive.current=false;else reviewActive.current=false;setReviewRun(value=>({...value,state:'cancelling'}));}}
        onResume={()=>{
          const document=record.documents.find(doc=>doc.id===reviewRun.documentId);
          if(reviewRun.bindingPreparation){
            approvedDocumentRun.current={caseId:record.id,documentId:document.id,confirmedAt:document.reviewContext.confirmedAt,localOnly:reviewRun.localOnly};
            setReviewRun(value=>({...value,state:'running',message:''}));
            prepareCase(record,{show:true,resumeStage:3,approvalBinding:true,documentId:document.id,localOnly:reviewRun.localOnly});
            return;
          }
          if(reviewRun.state==='complete')return continueCaseFlow();
          if(reviewRun.state==='partial'&&canResumeReview(record,document)){
            caseFlow.current=null;
            return startReview(document.id,false,{fromApproval:true,incompleteOnly:true,localOnly:reviewRun.localOnly});
          }
          if(reviewRun.claimSelection&&!resumableReviewTask(taskFor(record.id,document.id,'review'),revisions.current.get(record.id),document,online)){
            return requestClaimRecheck(document,reviewRun.claimSelection.targets,{editRevision:reviewRun.claimSelection.editRevision,localOnly:reviewRun.localOnly});
          }
          caseFlow.current=reviewRun.fromApproval?null:record.id;
          startReview(document.id,false,{continuous:!reviewRun.fromApproval,fromApproval:reviewRun.fromApproval,localOnly:reviewRun.localOnly});
        }}
        onContinue={()=>{caseFlow.current=null;approvedDocumentRun.current=null;setReviewRun(null);setView(reviewRun.bindingPreparation?'case':'review');}}/>:
        preparation?<PreparationPage record={record} task={preparation} online={online} busy={busy} canContinue={preparationReady} onConfirm={confirmReviewContext} onApplySettings={applyReviewSettings} onMaterials={showMaterials} stage={prepareStage} onStage={setPrepareStage} selectedDocumentId={workflowDocument?.id} selectedClaimId={selection.claimId} onDocumentPick={selectDocument} onDraftChange={updatePrepDraft} onClaimPage={loadClaimPage} onClaimEdit={updateClaimEdit} onClaimRecheck={requestClaimRecheck} reviewer={profile.name||'本机操作人'}
          onContinue={continueCaseFlow} onRetry={retryPreparation} onRetryDecomposition={retryClaimDecomposition} onBack={showLibrary} onReview={()=>{caseFlow.current=null;setView('review');}} onCancel={()=>{caseFlow.current=null;prepActive.current=false;setPreparation(value=>({...value,state:'pausing',cancellable:false}));}}/>:
          <p className="empty" role="status">正在检查已保存的核验进度…</p>}
    </VerificationRunPage>);
  }
  if(view==='materials')return wrap(<MaterialsPage key={record.id} record={record} initial={materialLocation} scope={materialScope} onApplyScope={applyMaterialChanges} scopeBusy={busy} onDraftChange={dirty=>{materialDraftDirty.current=dirty;}} onBack={returnFromMaterials} backLabel={materialsReturnView.current==='review'&&materialLocation?.material?'返回当前主张':null} onSave={saveMaterial} onReparse={native?reparseMaterial:null} autoParse={materialAutoAdvance===record.id} onAutoParseConsumed={()=>setMaterialAutoAdvance(null)} onImportBatch={importBatch}/>);
  const report=<ReportPage embedded={view==='review'} onBusyChange={setReportBusy}
    revision={revisions.current.get(record.id)} workflow={workflow} record={displayRecord} selection={selection}
    onFieldReview={native?confirmMissingField:null} onDocument={resumeDocument} onExport={exportWord}
    onTask={task=>{setReportOpen(false);continueSupplementTask(task);}}
    onGo={(id,citation,claimId)=>{selectItem(id,record,citation,claimId);setView('review');}}
    onGate={target=>{
      setReportOpen(false);
      if(target.itemId){selectItem(target.itemId,record,null,target.claimId);setView('review');return;}
      if(target.stage===4){resumeDocument(target.documentId);return;}
      selectDocument(target.documentId);
      if(target.stage===3)showPreparation(3,target.documentId);
      else setView('review');
    }}/>;
  if(view==='report')return workSurface(report);
  return workSurface(<ReviewWorkspace key={record.id} workflow={workflow} report={reportOpen?report:null} reportBusy={reportBusy} onCloseReport={()=>setReportOpen(false)} record={displayRecord} selection={selection} initialSource={reviewReturnSource} onSourceRestored={()=>setReviewReturnSource(null)} onCitation={citation=>setSelection(value=>({...value,citation}))} onClaimPick={claimId=>setSelection(value=>({...value,claimId}))} onDocumentPick={selectDocument} onPick={(id,citation,claimId)=>selectItem(id,record,citation,claimId)} onLibrary={showLibrary} onCase={()=>{setSupply('');setEditing(false);setView('case');}} onMaterials={showMaterials} onReport={showReport} onStartReview={native&&!record.demo?startReview:null} onClaimRecheck={native&&!record.demo?requestClaimRecheck:null} preparationReady={preparationReady} onPreparation={native&&!record.demo?showPreparation:null} notice={notice} onDismissNotice={()=>setNotice(null)} onUndo={undoLast} supply={supply} setSupply={setSupply} editing={editing} setEditing={setEditing} busy={busy} error={error} callbacks={callbacks} roundEnd={roundEnd} reviewReset={reviewReset} roundAction={currentRow?.state==='review'?'继续其他待复核事项':targets.some(row=>row.document.id!==workflowDocument?.id&&row.state!=='complete')?'继续下一份文书':'查看核验报告'} onRecommended={recommended} onTaskOpen={openSupplementTask} onFlowChange={value=>{reviewFlow.current=value;}} requestsOpen={requestsOpen} onRequestsShown={()=>setRequestsOpen(false)}/>);
}
