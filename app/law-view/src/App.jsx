import { useEffect, useRef, useState } from 'react';
import { Auth, AccountPage, CaseLibrary } from './features/Library.jsx';
import { CaseOverview } from './features/CaseOverview.jsx';
import { ReviewWorkspace } from './features/ReviewWorkspace.jsx';
import { MaterialsPage } from './features/Materials.jsx';
import { ReportPage } from './features/Report.jsx';
import { PreparationPage } from './features/Preparation.jsx';
import { HarnessRunContent, VerificationRunPage } from './features/HarnessRun.jsx';
import { WorkflowShell, WorkflowEmpty } from './components/WorkflowShell.jsx';
import { caseDocuments } from './lib/case-documents.js';
import { registerFile, downloadFile, parseImportedMaterial, loadFile, sha256 } from './lib/files.js';
import { reviseWord, exportReviewedWord } from './lib/word.js';
import { applyDatePlan, canPass, changeMaterial, closed, confirmMaterialChange, dateLabel, markReferences, needsSupply, nextItem, priorityItem, registerSupplement, updateItem } from './lib/review.js';
import { canResumeReview, claimReviewFragmentReady, claimReviewReady, claimReviewNote, importHarnessReceipt, isReviewTarget, needsRevisionReview, pendingReviewDocuments, rebindRevisionContext, recordClaimDecision, reviewCaseCause, reviewDisplayMessage, reviewReceiptMessage, revisedReviewItem, revisionReviewRequestMatches } from './lib/harness.js';
import { finishHarnessProgress, mergeHarnessProgress } from './lib/harness-run.js';
import { accountRequest, claimDecompositionPage, currentReview, editClaim, fromSnapshot, loadCases, nativeAvailable, preparationStatus, runPreparation, runReview, saveWord, toSnapshot, workspace } from './lib/native.js';
import { invalidateExcludedEvidence, staleEvidenceReview } from './lib/material-scope.js';
import demo from './data/demo.json';

const keys={cases:'hengye.react.cases.v1',active:'hengye.react.active',profile:'hengye.react.profile.v1',session:'hengye.react.session.v1'};
function read(storage,key,fallback){try{return JSON.parse(storage.getItem(key))??fallback;}catch{return fallback;}}
function readCases(){if(nativeAvailable())return [];const value=read(localStorage,keys.cases,[demo]);return Array.isArray(value)&&value.length?value:[demo];}
const emptyRecord={id:'',title:'',type:'',stage:'',documents:[],materials:[],items:[],history:[]};
const workingVersion=value=>typeof value==='string'?{workingFileId:value}:{workingFileId:value.hash,workingFile:value};
const profileOf=data=>({name:data.user.name,organization:data.organization.name,email:data.user.email,phone:data.user.phone,pointsBalance:data.pointsBalance});
const awaiting=record=>nativeAvailable()&&!record.demo?{...record,documents:record.documents.map(doc=>({...doc,phase:'awaiting'}))}:record;
const reviewStage=(record,document)=>['first_instance','second_instance','final_award'].includes(document?.reviewContext?.stage)?document.reviewContext.stage:
  record.stage?.includes('二审')?'second_instance':record.stage?.includes('仲裁')?'final_award':'first_instance';
const preparationKey=(record,online,rebindDocumentId=null)=>JSON.stringify([record.id,record.stage,record.type,record.plaintiff,record.defendant,record.side,record.court,record.range,online,
  record.materials.map(row=>[row.id,row.file?.hash,row.file?.name,row.parseRevision,row.status,row.evidenceScope,row.evidenceScopeMatch,row.evidenceExcludedPages]),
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
const unparsedIntake=row=>row.parseRevision===0&&['queued','error'].includes(row.status);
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
  const [view,setView]=useState(()=>sessionStorage.getItem(keys.session)?'library':'auth');
  const [selection,setSelection]=useState({itemId:'due',documentId:'claim',citation:null});
  const [materialLocation,setMaterialLocation]=useState(null);
  const [supply,setSupply]=useState(''),[editing,setEditing]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [notice,setNotice]=useState(null),[undo,setUndo]=useState(null),[skipped,setSkipped]=useState([]),[roundEnd,setRoundEnd]=useState(false),[saved,setSaved]=useState(true);
  const [loadingCases,setLoadingCases]=useState(nativeAvailable),[reviewRun,setReviewRun]=useState(null);
  const [preparation,setPreparation]=useState(null);
  const workflowMode='three';
  const [prepareStage,setPrepareStage]=useState(2);
  const native=nativeAvailable(),revisions=useRef(new Map()),pending=useRef(new Map()),reviewActive=useRef(false);
  const prepActive=useRef(false);
  const prepDrafts=useRef(new Set());
  const autoReview=useRef(null);
  const caseFlow=useRef(null);
  const returnToPreparation=useRef(false);
  const materialsReturnView=useRef('review'),reportReturnView=useRef('review');
  const materialsOriginStage=useRef(1);
  const record=cases.find(row=>row.id===caseId)||cases[0]||emptyRecord;
  const item=record.items.find(row=>row.id===selection.itemId);
  const online=session?.mode==='online',prepKey=preparationKey(record,online);
  const preparationReady=preparation?.key===prepKey&&preparation.state==='ready'&&!preparation.needsContextRefresh&&contextReady(record,preparation.results||[]);

  useEffect(()=>{if(native)return;try{localStorage.setItem(keys.cases,JSON.stringify(cases));setSaved(true);}catch{setSaved(false);}},[cases,native]);
  useEffect(()=>{try{localStorage.setItem(keys.profile,JSON.stringify(profile));}catch{}},[profile]);
  useEffect(()=>{try{localStorage.setItem(keys.active,JSON.stringify(caseId));}catch{}},[caseId]);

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
          if(live){setProfile(profileOf(data));setSession({...savedSession,mode:'online'});setView('library');}
        }
      }catch(issue){if(live){setError(issue.message);setNotice({message:issue.message});if(read(sessionStorage,keys.session,null)?.token){setSession(null);sessionStorage.removeItem(keys.session);setView('auth');}}}
      finally{if(live)setLoadingCases(false);}
    }
    restore();return ()=>{live=false;};
  },[native]);

  function saveCase(next){
    if(!native||next.demo)return Promise.resolve(0);
    setSaved(false);
    const id=next.id;
    const task=(pending.current.get(id)||Promise.resolve()).catch(()=>{}).then(async()=>{
      const revision=await workspace('saveDocumentProjection',{caseId:id,revision:revisions.current.get(id)||0,snapshot:toSnapshot(next)});
      revisions.current.set(id,revision);
      return revision;
    });
    pending.current.set(id,task);
    task.then(()=>{if(pending.current.get(id)===task){pending.current.delete(id);setSaved(true);}},issue=>{setSaved(false);setNotice({message:issue.message||String(issue)});});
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
    const first=priorityItem(items)||items.find(row=>!claimReviewFragmentReady(record,row))||items[0];
    setSelection({itemId:first?.id||'',documentId:id,citation:null});setSupply('');setEditing(false);setError('');setRoundEnd(false);
  }
  function openDocument(id){selectDocument(id);setView('review');}
  function openCase(id,preferred,resumeFlow=false){
    const target=cases.find(row=>row.id===id);if(!target)return;
    autoReview.current=null;
    caseFlow.current=null;
    setReviewRun(null);setPrepareStage(2);
    setCaseId(id);setNotice(null);setUndo(null);setSkipped([]);
    const activeItems=target.items.filter(item=>isReviewTarget(target.documents.find(doc=>doc.id===item.docId)));
    selectItem(preferred||priorityItem(activeItems)?.id||activeItems[0]?.id,target);
    const ready=preparation?.key===preparationKey(target,online)&&preparation.state==='ready'&&!preparation.needsContextRefresh&&contextReady(target,preparation.results||[]);
    if(resumeFlow&&native&&!target.demo&&pendingReviewDocuments(target).length){
      caseFlow.current=id;
      setReviewRun(null);
      const stage=resumePreparationStage(target);
      setPrepareStage(stage===1?2:stage);
      if(!ready)prepareCase(target,{show:true,resumeStage:stage});else setView('preparation');
      return;
    }
    setView(preferred&&target.documents.length?'review':'case');
  }

  async function prepareCase(target,{show=false,files=preparedFiles(target),retryDocumentId=null,resumeStage=resumePreparationStage(target),approvalBinding=false}={}){
    if(!native||target.demo||prepActive.current)return;
    const base={key:preparationKey(target,online),caseId:target.id,state:'running',files,results:[],fileProgress:null,cancellable:true,retryDocumentId,resumeStage,approvalBinding};
    prepActive.current=true;setBusy(true);setPreparation(base);
    if(show)setView('preparation');
    try{
      const queued=target.materials.filter(unparsedIntake);
      for(const [index,entry] of queued.entries()){
        if(!prepActive.current)throw new Error('核验已暂停。');
        const task={done:index,total:queued.length,name:entry.name,phase:'parse'};
        setPreparation(value=>({...value,files:value.files.map(file=>file.id===entry.id?{...file,state:'parse'}:file),fileProgress:task}));
        const parsed=await parseImportedMaterial(await loadFile(entry),entry,target.id,false,
          page=>setPreparation(value=>({...value,fileProgress:{...task,page}})));
        target={...target,materials:target.materials.map(row=>row.id===entry.id?parsed:row)};
        await writeCase(target);
        base.key=preparationKey(target,online);base.files=preparedFiles(target);
        setPreparation(value=>({...value,key:base.key,files:base.files,fileProgress:null}));
      }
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
          progress=null;
          setPreparation(value=>({...value,current:name,currentDocumentId:doc?.id||null,progress:null}));
          result=await runPreparation(target.id,revision,doc,reviewStage(target,doc),{allowOnline:online,retryDecomposition:doc?.id===retryDocumentId,active:()=>prepActive.current,
            update:value=>{progress=value;setPreparation(task=>({...task,progress:value}));}});
          if(doc?.id===retryDocumentId){base.retryDocumentId=null;setPreparation(value=>({...value,retryDocumentId:null}));}
        }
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
        const next=unconfirmedDocument(target,results);
        if(next&&caseFlow.current===target.id){setSelection({itemId:'',documentId:next.id,citation:null,claimId:null});setPrepareStage(settingsCurrent(next,results)?3:2);}
        setView('preparation');
      }
    }catch(issue){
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
    if(caseFlow.current!==record.id||busy||!saved||!preparationReady)return;
    if(view!=='preparation'&&!(view==='harness'&&reviewRun?.state==='complete'))return;
    const next=pendingReviewDocuments(record)[0];
    if(next)startReview(next.id,false,{continuous:true});
    else caseFlow.current=null;
  },[record,preparationReady,busy,saved,view,reviewRun?.state]);

  async function showPreparation(stage=prepareStage){
    if(![2,3].includes(stage))stage=prepareStage;
    caseFlow.current=null;autoReview.current=null;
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
  function continueCaseFlow(){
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
    caseFlow.current=pendingReviewDocuments(record).length?record.id:null;
    prepareCase(record,{show:true,resumeStage:preparation?.resumeStage||resumePreparationStage(record),approvalBinding:preparation?.approvalBinding===true});
  }
  async function retryClaimDecomposition(document){
    if(busy||!online||document.reviewContext?.modelTransfer===false)return;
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
    if(busy)return;
    if([...prepDrafts.current].some(docId=>docId!==id)&&!window.confirm('其他文书还有未保存的核验设置。本次保存后将重新载入这些设置，是否继续？'))throw new Error('已保留当前设置，请先保存其他文书的修改。');
    if(autoReview.current?.documentId!==id)autoReview.current=null;
    const confirmed={...reviewContext,claimConfirmationPending:false,confirmedAt:new Date().toISOString(),confirmedBy:session?.mode==='online'?profile.name||'当前登录账户':'本机操作人'};
    const phase=isReviewTarget({reviewContext:confirmed})?'awaiting':'reference';
    const next={...record,documents:record.documents.map(row=>row.id===id?{...row,reviewContext:confirmed,phase}:row)};
    caseFlow.current=null;
    setBusy(true);
    try{
      await saveCase(next);
      prepDrafts.current.delete(id);
      setCases(previous=>previous.map(row=>row.id===next.id?next:row));
      const nextDocument=unconfirmedDocument(next,preparation?.results||[]);
      if(nextDocument){
        // 先逐份保存确认，再统一更新准备产物；其间禁止启动旧绑定的核验。
        setPreparation(value=>({...value,key:preparationKey(next,online),needsContextRefresh:true}));
        setSelection({itemId:'',documentId:nextDocument.id,citation:null,claimId:null});
        setPrepareStage(settingsCurrent(nextDocument,preparation.results)?3:2);
        return;
      }
      caseFlow.current=next.documents.some(doc=>isReviewTarget(doc)&&doc.phase==='awaiting')?next.id:null;
      setPrepareStage(3);
      await prepareCase(next,{show:true,resumeStage:3,approvalBinding:true});
    }finally{setBusy(false);}
  }
  async function applyReviewSettings(id,reviewContext){
    if(busy)return;
    if([...prepDrafts.current].some(docId=>docId!==id)&&!window.confirm('其他文书还有未保存的核验设置。本次保存后将重新载入这些设置，是否继续？'))throw new Error('已保留当前设置，请先保存其他文书的修改。');
    caseFlow.current=null;autoReview.current=null;
    const confirmed={...reviewContext,confirmed:true,claimConfirmationPending:true,confirmedAt:new Date().toISOString(),confirmedBy:online?profile.name||'当前登录账户':'本机操作人'};
    const next={...record,documents:record.documents.map(row=>row.id===id?{...row,reviewContext:confirmed,phase:'awaiting'}:row)};
    setBusy(true);
    try{
      await saveCase(next);prepDrafts.current.delete(id);
      setCases(previous=>previous.map(row=>row.id===next.id?next:row));
      setPrepareStage(3);
      await prepareCase(next,{show:true,resumeStage:3});
    }finally{setBusy(false);}
  }
  function enter(identity){
    if(identity.profile)setProfile(identity.profile);
    const next={mode:identity.mode,identity:identity.identity||'',...(identity.token?{token:identity.token}:{})};
    setSession(next);sessionStorage.setItem(keys.session,JSON.stringify(next));setView('library');
  }
  function updatePrepDraft(id,dirty){if(dirty)prepDrafts.current.add(id);else prepDrafts.current.delete(id);}
  function mayLeavePreparation(){return view!=='preparation'||!prepDrafts.current.size||window.confirm('核验设置或主张批准尚未保存，是否离开当前准备页面？');}
  function showLibrary(){if(!busy&&mayLeavePreparation()){autoReview.current=null;caseFlow.current=null;setSupply('');setEditing(false);setNotice(null);setView('library');}}
  function showMaterials(ref=null){if(!busy&&mayLeavePreparation()){
    caseFlow.current=null;autoReview.current=null;
    if(view!=='materials'){
      returnToPreparation.current=view==='preparation';materialsReturnView.current=view;
      materialsOriginStage.current=view==='preparation'?prepareStage:view==='case'?1:view==='harness'?4:view==='report'?6:5;
    }
    setMaterialLocation(ref?.material?ref:null);setView('materials');
  }}
  function returnFromMaterials(){
    if(returnToPreparation.current){returnToPreparation.current=false;showPreparation(prepareStage);return;}
    const affected=record.items.find(row=>row.materialChanges?.length||row.materialChange);
    if(affected&&materialsReturnView.current==='review')selectItem(affected.id);setView(materialsReturnView.current);
  }
  function showReport(){if(record.documents.length&&!busy&&mayLeavePreparation()){reportReturnView.current=view==='case'?'case':'review';setSupply('');setEditing(false);setView('report');}}
  function goWorkflowStage(stage){
    if(busy)return;
    if(stage>1&&!record.documents.length){setView('case');return;}
    if(editing&&!window.confirm('当前正文修改尚未采纳，是否离开？'))return;
    if(stage!==2&&stage!==3&&stage!==6&&!mayLeavePreparation())return;
    setEditing(false);setSupply('');caseFlow.current=null;autoReview.current=null;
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
  function advance(next,fromId,skip=skipped){
    const items=next.items.filter(item=>isReviewTarget(next.documents.find(doc=>doc.id===item.docId)));
    const position=items.findIndex(row=>row.id===fromId),index=nextItem(items,position,skip);
    if(index>=0&&items[index].id!==fromId)selectItem(items[index].id,next);else setRoundEnd(true);
  }
  function commit(next,message,{move=false,undoable=false,returnId=null}={}){
    setUndo(undoable?{record,selection,skipped}:null);const saving=writeCase(next);
    setNotice({message,returnId,undoable});setError('');setSupply('');setEditing(false);
    setSelection(value=>({...value,citation:null}));if(move)advance(next,item?.id);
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

  async function createCase(data,batch,updateProgress=()=>{},start=true){
    const id=`CASE-${new Date().getFullYear()}-${crypto.randomUUID().slice(0,6).toUpperCase()}`,documents=[],materials=[];
    const initial={...data,id,demo:false,documents:[],materials:[],items:[],history:[]};
    if(native){
      await saveCase(initial);
      caseFlow.current=start&&batch.some(row=>row.role==='document')?id:null;
      setCases(previous=>[initial,...previous]);
      setCaseId(id);setSelection({itemId:'',documentId:'',citation:null});setReviewRun(null);setPrepareStage(2);autoReview.current=null;
      if(!batch.length){setPreparation(null);setView('case');return;}
      setBusy(true);
      setPreparation({caseId:id,state:'running',files:batch.map(row=>({id:row.id,name:row.file.name,role:row.role,state:'queued'})),
        results:[],fileProgress:null,cancellable:false,resumeStage:1});
      setView('preparation');
    }
    const rows=batch.map(row=>({id:row.id,name:row.file.name,role:row.role,state:'queued'}));
    const updateFile=(index,state,detail)=>{
      rows[index]={...rows[index],state,detail};
      if(native)setPreparation(value=>({...value,files:[...rows]}));
    };
    const progress=value=>{if(native)setPreparation(task=>({...task,fileProgress:value}));else updateProgress(value);};
    try{
      for(const [index,row] of batch.entries()){
        const task={done:index,total:batch.length,name:row.file.name,phase:'store'};
        updateFile(index,'store');progress(task);
        const entry=await registerFile(row.file,row.role==='document'?'document':'material',id);entry.path=row.path;
        if(row.role==='document'){documents.push({...entry,documentType:row.type,...(native?{phase:'awaiting'}:{})});updateFile(index,'ready');}
        else{
          const material={...entry,type:'evidence',group:'案件证据',...(row.confirmedEvidence?{evidenceScope:'include'}:{})};
          if(native){materials.push({...material,status:'queued',parseRevision:0});updateFile(index,'queued');}
          else{
            updateFile(index,'parse');
            const parsed=await parseImportedMaterial(row.file,material,id,false,page=>progress({...task,phase:'parse',page}));
            materials.push(parsed);updateFile(index,'ready');
          }
        }
        if(native)await writeCase({...initial,documents:[...documents],materials:[...materials]});
      }
      const next={...initial,documents,materials};
      progress({done:batch.length,total:batch.length,phase:'save'});
      setCases(previous=>native?previous.map(row=>row.id===id?next:row):[next,...previous]);setCaseId(id);selectItem(null,next);
      if(native&&batch.length&&start)await prepareCase(next,{show:true,resumeStage:1});
      else{setBusy(false);setView('case');}
    }catch(issue){
      if(!native)throw issue;
      caseFlow.current=null;
      const next={...initial,documents,materials};
      await writeCase(next).catch(()=>{});
      setPreparation(value=>({...value,key:preparationKey(next,online),state:'error',error:`${issue.message||String(issue)}。尚未保存的文件请重新导入。`,cancellable:false}));
      setBusy(false);
    }
  }
  async function importDocuments(files,updateProgress=()=>{}){
    if(busy)return '当前有核验任务，请稍后添加文书。';
    setBusy(true);
    let next=record,added=0,duplicates=0;
    const failures=[];
    try{
      for(const [index,file] of files.entries()){
        updateProgress({done:index,total:files.length,name:file.name});
        try{
          if(!/\.docx$/i.test(file.name)||!file.size||file.size>64*1024*1024)throw new Error('请选择非空且不超过 64 MiB 的 DOCX 文件。');
          const hash=await sha256(file);
          if(next.documents.some(doc=>(doc.file?.hash||doc.sha256)===hash)){duplicates++;continue;}
          const entry=await registerFile(file,'document',next.demo?'':next.id);
          const candidate={...next,documents:[...next.documents,{...entry,documentType:'待识别',...(native&&!next.demo?{phase:'awaiting'}:{})}]};
          await saveCase(candidate);next=candidate;
          setCases(previous=>previous.map(row=>row.id===candidate.id?candidate:row));added++;
        }catch(issue){failures.push(`${file.name}：${issue.message||String(issue)}`);}
      }
      if(added){setPreparation(null);setNotice(null);}
      return [`已添加 ${added} 份文书`,duplicates?`跳过 ${duplicates} 份相同原件`:'',...failures].filter(Boolean).join('。');
    }finally{setBusy(false);}
  }
  async function importDocument(files){
    const message=await importDocuments(files);
    setNotice({message});setView('case');
  }
  async function startReview(id,forceFull=true,{automatic=false,itemId=null,continuous=false,claimSelection=null}={}){
    if(!native||busy||!id)return;
    const document=record.documents.find(row=>row.id===id);
    if(!document||!isReviewTarget(document))return;
    const selectedConfirmed=document.reviewContext?.confirmed===true&&document.reviewContext.claimConfirmationPending!==true;
    // 单份已确认文书可以直接检查自己的准备回执，其他文书暂待更新不会阻止本份核验。
    if(!preparationReady&&!claimSelection&&!selectedConfirmed){await prepareCase(record,{show:true,resumeStage:resumePreparationStage(record)});return;}
    autoReview.current=null;
    if(selection.documentId!==id)selectDocument(id);
    setBusy(true);setError('');setNotice(null);reviewActive.current=true;
    setReviewRun({state:'running',documentId:id,documentTitle:document.title||document.name,claimSelection,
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
      const receipt=await runReview(record.id,revision,document,stage,{update:progress=>setReviewRun(value=>({...value,progress:mergeHarnessProgress(value.progress,progress)})),
        active:()=>reviewActive.current,allowOnline:session?.mode==='online',forceFull,claimSelection});
      if(!reviewActive.current)throw new Error('当前任务已取消。');
      if(!receipt.items?.length){
        caseFlow.current=null;
        const message='本轮未生成可核验片段，请核对文书正文或解析限制。';
        finishRun('partial',message);setNotice({message});return;
      }
      finishRun('saving');
      const next=importHarnessReceipt(receipt,record,id,document.workingFile?.hash||document.workingFileId||document.sha256);
      next.history=[{message:`智能深度核验 ${receipt.summary?.complete?'完成':'未完成'} · ${document.title} · ${receipt.items.length} 项`,
        time:new Date().toLocaleString('zh-CN',{hour12:false}),runId:receipt.history_run_id},...next.history];
      await writeCase(next);selectItem(next.items.find(row=>row.id===itemId&&row.docId===id)?.id||priorityItem(next.items.filter(row=>row.docId===id))?.id,next);
      const message=reviewReceiptMessage(receipt,{resuming:!forceFull});
      if(!receipt.summary?.complete)caseFlow.current=null;
      setReviewRun(value=>({...value,state:receipt.summary?.complete?'complete':'partial',message,
        progress:finishHarnessProgress(value.progress,receipt)}));setNotice({message});
    }catch(issue){
      caseFlow.current=null;
      const message=reviewActive.current?issue.message||String(issue):'核验已暂停。继续时复用已保存回执，尚未保存的片段可能重核。';
      finishRun(reviewActive.current?'failed':'cancelled',message);setNotice({message});
    }finally{reviewActive.current=false;setBusy(false);}
  }
  async function loadClaimPage(document,query){
    await pending.current.get(record.id);
    return claimDecompositionPage(record.id,revisions.current.get(record.id),document,reviewStage(record,document),online,query);
  }
  async function updateClaimEdit(document,edit,commit=false){
    await pending.current.get(record.id);
    if(!commit)return editClaim(record.id,revisions.current.get(record.id),document,reviewStage(record,document),online,edit);
    if(prepDrafts.current.size&&!window.confirm('存在尚未保存的核验设置。提交主张结构后将重新读取当前保存配置，是否继续？'))throw new Error('已保留当前设置。');
    setBusy(true);
    try{
      const saved=await editClaim(record.id,revisions.current.get(record.id),document,reviewStage(record,document),online,edit,true);
      const next=fromSnapshot(saved.snapshot);
      revisions.current.set(record.id,saved.revision);
      prepDrafts.current.clear();caseFlow.current=null;autoReview.current=null;setUndo(null);setSaved(true);
      setCases(previous=>previous.map(row=>row.id===next.id?next:row));
      setPreparation(null);setPrepareStage(3);setNotice({message:'主张编辑已保存，正在重新准备并独立复核。'});
      await prepareCase(next,{show:true,resumeStage:3});
      return saved;
    }finally{setBusy(false);}
  }
  async function requestClaimRecheck(document,targets){
    if(!document||busy||!native)return;
    if(document.reviewContext?.claimConfirmationPending){setNotice({message:'请先完成当前文书主张确认，再发起指定主张重核。'});return;}
    try{
      const page=await loadClaimPage(document,{kind:'claims',limit:1,targets});
      const scope=page.selectionScope;
      const count=scope.required_fragment_ids.length,total=scope.max_fragment_ids.length;
      const allowExpansion=total===count||window.confirm(`本轮涉及 ${scope.affected_check_ids.length} 项主张、${count} 个片段。如已有结果无法安全复用，可能扩大到该文书全部 ${total} 个片段。确认允许扩大；取消则仅在其余片段均可安全复用时执行。`);
      await startReview(document.id,false,{claimSelection:{targets,planBinding:page.planBinding,requiredFragmentIds:scope.required_fragment_ids,allowExpansion}});
    }catch(issue){setNotice({message:issue.message||String(issue)});if(!preparationReady){setPrepareStage(3);showPreparation(3);}}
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
    await writeCase(awaiting(next));setNotice({message:'解析修正已保存，关联事项已更新。'});
  }
  async function setMaterialScope(id,patch){
    if(busy||prepActive.current)return;
    autoReview.current=null;
    const matchKey=preparation?.caseId===record.id?preparation.results?.[0]?.result?.materialScope?.find(row=>row.materialId===id)?.matchKey:undefined;
    const next=staleEvidenceReview({...record,materials:record.materials.map(row=>row.id===id?{...row,...patch,evidenceScopeMatch:patch.evidenceScope==='include'?matchKey:undefined}:row)});
    setBusy(true);
    try{
      await saveCase(next);
      setCases(previous=>previous.map(row=>row.id===next.id?next:row));
      setSelection(value=>({...value,citation:null}));
      if(view==='preparation')await prepareCase(next,{show:true,resumeStage:prepareStage});
      else {setPreparation(null);setNotice({message:'证据范围已保存，继续核验时将更新关联结果。'});}
    }catch(issue){
      if(view==='preparation')setPreparation(value=>({...value,error:issue.message||String(issue)}));
      else throw issue;
    }finally{setBusy(false);}
  }
  async function reparseMaterial(id,updateProgress=()=>{}){
    const entry=record.materials.find(row=>row.id===id);
    const parsed=await parseImportedMaterial(await loadFile(entry),entry,record.id,true,updateProgress);
    await writeCase(awaiting({...record,materials:record.materials.map(row=>row.id===id?parsed:row)}));
    if(parsed.error)throw new Error(parsed.error);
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
      const authorized=!recheck||!online||window.confirm('保存修订后自动准备并局部重核。已授权的文书段落、案件背景和证据摘录可能发送至在线模型，已批准法源可再次查询，并按账户规则计费。无法安全复用的片段也将重核。是否授权本轮？取消将仅保存修订。');
      const workingFileId=await reviseWord(doc,changes,record.demo?'':record.id);
      const dates=value=>value.match(/\d{4} 年 \d{1,2} 月 \d{1,2} 日/g)?.slice(1).join('|');
      const dateChanged=record.demo&&item.id==='due'&&dates(item.text)!==dates(text),hasAnchors=/付款期限于 .*届满.*故应自 .*起承担/.test(text);
      const needsDates=hasAnchors&&(dateChanged||!item.dateChecks);
      const step=item.id==='due'?(needsDates?item.receiptDate?'impact':'receipt':'references'):'review';
      const recheckHistory=recheck?(online?(authorized?'（已授权本轮在线局部重核）':'（本轮在线重核尚未授权）'):'（离线局部重核）'):'';
      let next=updateItem({...record,documents:record.documents.map(row=>row.id===doc.id?{...row,...workingVersion(workingFileId),...(native?{phase:'awaiting'}:{})}:row)},item.id,
        {text,originalText:item.originalText||item.text,status:'review',step,confirmedRefs:[],marks:{},level:null,reason:'',...(dateChanged?{dateChecks:null}:{})},`采纳正文修订${recheckHistory}\n修改前：${item.text}\n修改后：${text}`);
      if(dateChanged)next={...next,items:next.items.map(row=>row.id==='loss'?{...row,status:'missing',linkedDate:null,reason:'关联日期正文发生变化，需要重新复核。'}:row)};
      if(recheck)next={...next,items:next.items.map(row=>row.id===item.id?revisedReviewItem(row):row)};
      await commit(next,recheck?(authorized?'修订已保存，正在准备局部重核。':'修订已保存，等待重核授权。'):'修改已写入工作稿，请核对修订后的引用并确认整句。');
      if(recheck&&authorized){
        const previous=preparation?.key===prepKey&&preparationReady?preparation.results.find(row=>row.result.documentId===doc.id)?.result:null;
        autoReview.current={caseId:next.id,documentId:doc.id,hash:workingVersion(workingFileId).workingFileId,itemId:item.id,
          online,previous,changes,inputKey:preparationKey(next,online,doc.id)};
      }else if(recheck){
        autoReview.current=null;
        setPreparation({key:preparationKey(next,online),caseId:next.id,files:preparedFiles(next),results:[],state:'blocked',error:'修订已保存，尚未授权本轮在线重核。',cancellable:false});
      }
    }catch(issue){setError(issue.message);}finally{setBusy(false);}
  }
  function pass(reason){
    if(!canPass(item)||!claimReviewFragmentReady(record,item)||native&&needsRevisionReview(record,record.documents.find(row=>row.id===item.docId)))return;
    update({...markReferences(item,item.refs.map(ref=>ref.id)),status:'pass',level:'充分支持',reason},'整句已通过。','核验结论已保存，继续下一句。',true);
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
      await writeCase(recordClaimDecision(record,docId,claim,result));
      setNotice({message:'独立主张复核已保存。'});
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
  const callbacks={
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
    onPause:(reason,step='review')=>update({status:'waiting',step,reason},'暂存待办 · '+reason,'已保存待核事项，后续可从待办或报告返回。',true),
    onRefsConfirmed:()=>update({...markReferences(item,item.refs.map(ref=>ref.id)),step:'whole'},'集中确认卷内引用用途。','引用用途已确认，请单独确认整句。'),
    onPass:pass,onClaimDecision:confirmClaim,onRetain:reason=>update({status:'retained',reason},'确认保留 · '+reason,'保留结论已记录。',true),onReopen:resume,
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
    setSkipped([]);const target=priorityItem(record.items.filter(item=>isReviewTarget(record.documents.find(doc=>doc.id===item.docId))));
    if(target){selectItem(target.id);if(needsSupply(target))setSupply(target.supplement?.pending?'pending':'new');}else showReport();
  }

  if(loadingCases)return <p className="empty" role="status">正在恢复本地案卷…</p>;
  if(view==='auth')return <Auth onEnter={enter}/>;
  if(view==='account')return <AccountPage profile={profile} session={session} onSave={setProfile} onBack={showLibrary} onLogout={async()=>{if(native&&session?.token)await accountRequest('logout',{},session.token).catch(()=>{});sessionStorage.removeItem(keys.session);setSession(null);setView('auth');}}/>;
  const displayItems=record.items.filter(item=>isReviewTarget(record.documents.find(doc=>doc.id===item.docId))).map(item=>{
    const reason=reviewDisplayMessage(item.reason);
    return reason===item.reason?item:{...item,reason};
  });
  const displayType=reviewCaseCause(record);
  const displayRecord=displayType!==record.type||displayItems.length!==record.items.length||displayItems.some((item,index)=>item!==record.items[index])?{...record,type:displayType,items:displayItems}:record;
  if(view==='library')return <CaseLibrary cases={cases} active={displayRecord} onOpen={openCase} onCreate={createCase} onAccount={()=>setView('account')} profile={profile} notice={notice}/>;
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
  const flowStage=!hasDocuments?1:view==='materials'?materialsOriginStage.current:view==='case'?1:view==='preparation'?(preparedCurrent||!preparation?prepareStage:preparation.resumeStage||prepareStage):view==='harness'?4:view==='report'?6:5;
  const workflow={record:displayRecord,document:workflowDocument,stage:flowStage,states:[record.documents.length||record.materials.length?(!record.materials.some(unparsedIntake)?'done':'warning'):'pending',configured?'done':prepared?'warning':'pending',claimsConfigured?'done':contexts.length?'warning':'pending',hasResults?(targets.some(row=>row.state==='machine')?'warning':'done'):'pending',allRechecked?'done':hasResults?'warning':'pending',allRechecked?'done':'pending'],mode:workflowMode,railActive:view==='materials'?'材料':undefined,onStage:goWorkflowStage,onLibrary:showLibrary,onCase:()=>goWorkflowStage(1),onMaterials:showMaterials,onReview:()=>goWorkflowStage(5),onReport:showReport,busy,saved};
  const wrap=child=><WorkflowShell {...workflow}>{child}</WorkflowShell>;
  if(view==='case')return wrap(<CaseOverview key={record.id} record={displayRecord} native={native} busy={busy} notice={notice} onLibrary={showLibrary} onDocument={openDocument} onMaterials={showMaterials} onReport={showReport} onImport={importDocuments} onContinue={id=>{
    selectDocument(id);
    if(native&&!record.demo&&pendingReviewDocuments(record).length)continueCaseFlow();else setView('review');
  }}/>);
  const materialScope=preparation?.caseId===record.id?preparation.results?.[0]?.result?.materialScope||[]:[];
  if(view==='preparation'||view==='harness'){
    const verifying=view==='harness'&&reviewRun;
    if(view==='harness'&&!reviewRun)return wrap(<section className="workflow-execution-summary"><h1>智能核验</h1><p>根据当前文书和已保存的核验回执继续处理。</p>{docRows.map(row=><div className="between" key={row.document.id}><b>{row.document.title}</b><span>{row.counts.total?`${row.counts.done}/${row.counts.total} 项已复核`:'待核验'}</span></div>)}<button className="btn primary" disabled={!native||!targets.length||busy} onClick={()=>{if(pendingReviewDocuments(record).length)continueCaseFlow();else goWorkflowStage(5);}}>继续核验</button></section>);
    if(view==='preparation'&&(!native||record.demo||!record.documents.length)&&!preparation)return wrap(<WorkflowEmpty title="尚无当前文书的准备回执" description="请导入待核文书，并在桌面工作台完成入卷准备后确认核验信息。" action="返回案件详情" onAction={()=>goWorkflowStage(1)}/>);
    return wrap(<VerificationRunPage record={record} verifying={Boolean(verifying)} busy={busy} onBack={()=>{if(!busy){caseFlow.current=null;autoReview.current=null;setView('case');}}}>
      {verifying?<HarnessRunContent key={reviewRun.documentId} record={record} task={reviewRun}
        onCancel={()=>{caseFlow.current=null;reviewActive.current=false;setReviewRun(value=>({...value,state:'cancelling'}));}}
        onResume={()=>{if(reviewRun.state==='complete')continueCaseFlow();else if(reviewRun.claimSelection){requestClaimRecheck(record.documents.find(doc=>doc.id===reviewRun.documentId),reviewRun.claimSelection.targets);}else{caseFlow.current=record.id;startReview(reviewRun.documentId,false,{continuous:true});}}}
        onContinue={()=>{caseFlow.current=null;setReviewRun(null);setView('review');}}/>:
        preparation?<PreparationPage record={record} task={preparation} online={online} busy={busy} canContinue={preparationReady} onConfirm={confirmReviewContext} onApplySettings={applyReviewSettings} onMaterialScope={setMaterialScope} onMaterials={showMaterials} stage={prepareStage} onStage={setPrepareStage} workflowMode={workflowMode} selectedDocumentId={workflowDocument?.id} onDocumentPick={selectDocument} onDraftChange={updatePrepDraft} onClaimPage={loadClaimPage} onClaimEdit={updateClaimEdit} onClaimRecheck={requestClaimRecheck} reviewer={profile.name||'本机操作人'}
          onContinue={continueCaseFlow} onRetry={retryPreparation} onRetryDecomposition={retryClaimDecomposition} onBack={showLibrary} onReview={()=>{caseFlow.current=null;setView('review');}} onCancel={()=>{caseFlow.current=null;prepActive.current=false;setPreparation(value=>({...value,state:'pausing',cancellable:false}));}}/>:
          <p className="empty" role="status">正在检查已保存的核验进度…</p>}
    </VerificationRunPage>);
  }
  if(view==='materials')return wrap(<MaterialsPage key={record.id} record={record} initial={materialLocation} scope={materialScope} onMaterialScope={native&&!record.demo?setMaterialScope:null} scopeBusy={busy} onBack={returnFromMaterials} onSave={saveMaterial} onReparse={native?reparseMaterial:null} onImport={materials=>writeCase(awaiting({...record,materials:[...record.materials,...materials]}))}/>);
  if(view==='report')return <ReportPage workflow={workflow} record={displayRecord} selection={selection} onDocumentPick={selectDocument} onBack={()=>setView(reportReturnView.current)} onDocument={openDocument} onGo={(id,citation,claimId)=>{selectItem(id,record,citation,claimId);setView('review');}} onExport={exportWord}/>;
  return <ReviewWorkspace key={record.id} workflow={workflow} record={displayRecord} selection={selection} onCitation={citation=>setSelection(value=>({...value,citation}))} onClaimPick={claimId=>setSelection(value=>({...value,claimId}))} onDocumentPick={selectDocument} onPick={(id,citation,claimId)=>selectItem(id,record,citation,claimId)} onLibrary={showLibrary} onCase={()=>{setSupply('');setEditing(false);setView('case');}} onMaterials={showMaterials} onReport={showReport} onImportDoc={importDocument} onImportResult={importResult} onStartReview={native&&!record.demo?startReview:null} onClaimRecheck={native&&!record.demo?requestClaimRecheck:null} preparationReady={preparationReady} onPreparation={native&&!record.demo?showPreparation:null} notice={notice} onDismissNotice={()=>setNotice(null)} onUndo={undoLast} saved={saved} supply={supply} setSupply={setSupply} editing={editing} setEditing={setEditing} busy={busy} error={error} callbacks={callbacks} roundEnd={roundEnd} onRecommended={recommended}/>;
}
