import { isReviewTarget, restoreCoverage, reviewDisplayMessage, referencePage } from './harness.js';
import { authorizationOnly } from './review.js';
import { materialMessage } from './material-issues.js';

export const nativeAvailable = () => typeof globalThis.__TAURI__?.core?.invoke === 'function';
export const nativeImportPickerAvailable = () => nativeAvailable() && /^Win/i.test(globalThis.navigator?.platform || '');

function invoke(command, input, options) {
  return globalThis.__TAURI__.core.invoke(command, input, options);
}

// 系统选择器只返回已选文件的授权编号及元数据，原件仍由既有入卷流程保存。
const importMimeTypes = {
  docx:'application/vnd.openxmlformats-officedocument.wordprocessingml.document', doc:'application/msword',
  pdf:'application/pdf', xlsx:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', xls:'application/vnd.ms-excel',
  png:'image/png', jpg:'image/jpeg', jpeg:'image/jpeg', webp:'image/webp', gif:'image/gif', bmp:'image/bmp',
  svg:'image/svg+xml', tif:'image/tiff', tiff:'image/tiff', csv:'text/csv', txt:'text/plain', md:'text/markdown', json:'application/json', log:'text/plain',
};

export async function pickImportFiles(accept, {multiple=true, allowDirectory=true}={}) {
  const [entries,directoryChosen] = await invoke('pick_import_files',{documentsOnly:false});
  if(directoryChosen&&!allowDirectory) throw new Error('请选择材料文件。');
  if(!multiple&&entries.length>1) throw new Error('请选择一份材料文件。');
  const extensions=accept.split(','),files=[],rejected=[];
  for(const [id,name,relativePath,size,lastModified] of entries){
    const extension=/\.([^.]+)$/.exec(name)?.[1]?.toLowerCase();
    if(!size||!extensions.includes('.'+extension)){rejected.push(name);continue;}
    const bytes=new Uint8Array(await invoke('read_import_file',{id}));
    if(bytes.byteLength!==size) throw new Error('所选文件已发生变化，请重新选择：'+name);
    const file=new File([bytes],name,{lastModified,type:importMimeTypes[extension]||''});
    if(relativePath) Object.defineProperty(file,'webkitRelativePath',{value:relativePath});
    files.push(file);
  }
  return {files,rejected};
}

function bridgeReply(raw) {
  let response;
  try { response=JSON.parse(raw); }
  catch { throw new Error('本机服务回执无效，请重试。'); }
  if(!response||typeof response!=='object'||Array.isArray(response))throw new Error('本机服务回执无效，请重试。');
  return response;
}

function result(raw,displayError=reviewDisplayMessage) {
  const response = bridgeReply(raw);
  if(('error' in response)===('result' in response)||('error' in response&&(typeof response.error!=='string'||!response.error.trim())))
    throw new Error('本机服务回执无效，请重试。');
  if (response.error === 'VERSION_CONFLICT') throw new Error('案卷版本已变化，请重新打开已保存的最新版本。');
  if (response.error === 'DUPLICATE_CASE_NAME') throw new Error('已经存在同名案卷。');
  if (response.error) throw new Error(displayError(response.error));
  return response.result;
}

export async function workspace(op, fields = {}) {
  return result(await invoke('workspace_snapshot', {
    payload: JSON.stringify({protocolVersion:1, op, ...fields}),
  }));
}

export async function deleteWorkspaceCase(caseId, revision) {
  if (!Number.isSafeInteger(revision) || revision < 1) throw new Error('案卷版本不可用，请重新打开案件库。');
  const deleted = await workspace('deleteWorkspaceCase', {caseId, revision});
  if (deleted !== true) throw new Error('未能确认删除结果，请重新打开案件库核对。');
}

export async function storeBlob(file, caseId) {
  const hash = result(await invoke('store_workspace_blob', new Uint8Array(await file.arrayBuffer()),
    {headers:{'x-lawverify-case':caseId}}));
  if(typeof hash!=='string'||!/^[a-f0-9]{64}$/.test(hash))throw new Error('原件保存回执无效，请重新导入。');
  return {hash, name:file.name, type:file.type, size:file.size, lastModified:file.lastModified,
    relativePath:file.webkitRelativePath || ''};
}

export async function readBlob(ref) {
  const data = await invoke('read_workspace_blob', {hash:ref.hash});
  return new File([Array.isArray(data) ? new Uint8Array(data) : data], ref.name,
    {type:ref.type, lastModified:ref.lastModified});
}

export async function accountRequest(action, body, token) {
  const {status,envelope}=bridgeReply(await invoke('account_request', {
    payload:JSON.stringify({action,body,token}),
  }));
  if(status>=200&&status<300&&envelope?.success===true) {
    if(['profile','entitlements','login','register','phone/login','phone/register','saved-login','resume'].includes(action)
        &&(!envelope.data||typeof envelope.data!=='object'||Array.isArray(envelope.data)))
      throw new Error('账号服务回执无效，请重试。');
    return envelope.data;
  }
  throw Object.assign(new Error(envelope?.error?.message||'账号请求失败。'),{status});
}

export const openAccountWebsite = page => invoke('open_account_website',{page});
export const openLegalSource = url => invoke('open_legal_source',{url});
export const currentAppVersion = () => invoke('current_app_version');
export const checkSystemUpdate = () => invoke('check_system_update');
export const prepareModelAssets = () => invoke('prepare_model_assets');

export async function parseMaterial(file, entry, caseId, supplement = false, update = () => {}, cloudAuthorized = false, companion = false) {
  const extension = /\.([a-z0-9]{1,12})$/i.exec(file.name)?.[1]?.toLowerCase();
  if (!extension) throw new Error('无法确定材料格式。');
  const revision = (entry.parseRevision || 0) + 1;
  const listener = event => {
    if (!Array.isArray(event.detail)) return;
    const [material,version,done,total,phase='local'] = event.detail;
    if (material===entry.id && version===revision && Number.isInteger(done) && Number.isInteger(total)
        && done>=0 && done<=total && total<=500 && ['local','regions','cache','finalize'].includes(phase)) {
      update({done,total,phase});
    }
  };
  globalThis.addEventListener?.('lawverify:parse-progress', listener);
  let parsed;
  try { update({done:0,total:0,phase:'local'}); parsed = result(await invoke('process_docling_file', new Uint8Array(await file.arrayBuffer()), {
    headers:{
      'x-lawverify-extension':extension, 'x-lawverify-mode':supplement?'supplement':'parse',
      'x-lawverify-material':entry.id, 'x-lawverify-revision':String(revision), 'x-lawverify-parse-case':caseId,
      'x-lawverify-ocr-authorized':String(cloudAuthorized),
      ...(companion?{'x-lawverify-import-lane':'small'}:{}),
    },
  }),materialMessage); }
  finally { globalThis.removeEventListener?.('lawverify:parse-progress', listener); }
  const pageCount=parsed?.coverage?.pageCount;
  if(!Array.isArray(parsed?.segments)||('materialId' in parsed&&parsed.materialId!==entry.id)
      ||('parseRevision' in parsed&&parsed.parseRevision!==revision)
      ||(pageCount!=null&&(!Number.isInteger(pageCount)||pageCount<1||pageCount>500)))
    throw new Error('材料解析回执与当前任务不符，请重试。');
  const regions = parsed.segments;
  const pages = {};
  for (const region of regions) {
    const page=region.locator?.page || 1;
    (pages[page] ||= []).push(region.text);
  }
  return {...entry, parseRevision:revision, regions, coverage:parsed.coverage, warnings:parsed.warnings,
    parserVersion:parsed.parserVersion, parserSupplement:parsed.parserSupplement,
    unparsedRegions:parsed.unparsedRegions, requiresManualInput:parsed.requiresManualInput,
    parsedText:regions.map(row=>row.text).join('\n'),
    parsedByPage:Object.fromEntries(Object.entries(pages).map(([page,lines])=>[page,lines.join('\n')])),
    pages:Array.from({length:parsed.coverage?.pageCount||1},(_,index)=>pages[index+1]||[]),
    status:regions.length?'ready':'error', error:regions.length?null:'材料需要补充识别或补录。'};
}

// 旧案卷的显示字段在读取时补齐，未实际修改材料时保留原始投影及其核验绑定。
const materialProjections=new WeakMap();

export function toSnapshot(record) {
  const {items, ...rest}=record;
  return {...rest, name:record.title, schemaVersion:1, materials:record.materials.map(material=>materialProjections.get(material)||material),documents:record.documents.map(doc=>({
    ...doc,items:items.filter(item=>item.docId===doc.id),
  }))};
}

function normalizeEntry(entry) {
  const name=entry.name||entry.file?.name||entry.title;
  const ext=name?.split('.').at(-1)?.toLowerCase();
  const kind=entry.kind||(['pdf','docx'].includes(ext)?ext:['png','jpeg','jpg','webp','bmp'].includes(ext)?'image':['txt','md','csv','tsv'].includes(ext)?'text':'file');
  return {...entry, name, kind, title:entry.title||name,
    fileId:entry.file?.hash||entry.fileId, workingFileId:entry.workingFile?.hash||entry.workingFileId,
    mime:entry.mime||entry.file?.type, bytes:entry.bytes||entry.file?.size, sha256:entry.file?.hash||entry.sha256};
}

export function fromSnapshot(snapshot) {
  const documents=snapshot.documents.map(normalizeEntry);
  const materials=snapshot.materials.map(material=>{
    const entry=normalizeEntry(material);
    const regions=entry.regions||[];
    const projected={...entry, type:entry.type||'evidence', group:entry.group||'案件证据',
      parsedText:entry.parsedText??regions.map(row=>row.text).join('\n'),
      pages:entry.pages||[], status:['queued','running'].includes(entry.status)?'error':entry.status};
    materialProjections.set(projected,material);
    return projected;
  });
  const items=(snapshot.items||documents.flatMap(doc=>(doc.items||[]).map(item=>({...item,docId:doc.id}))))
    .map(item=>{
      const blocked=item.status==='missing'&&!item.supplement?.pending&&authorizationOnly(item.harnessResult);
      return {...item,title:item.title||item.type||'待复核事项',refs:(item.refs||[]).map(ref=>item.harnessResult&&ref.source?{...ref,page:referencePage(ref.source)}:ref),text:item.text||'',status:blocked?'review':item.status||'pending'};
    });
  return restoreCoverage({...snapshot, title:snapshot.title||snapshot.name, documents, materials, items, history:snapshot.history||[]});
}

export async function loadCases(onInvalid) {
  const ids=await workspace('listWorkspaceCases');
  if(!Array.isArray(ids)||ids.some(id=>typeof id!=='string'||!/^[a-zA-Z0-9-]{1,80}$/.test(id))||new Set(ids).size!==ids.length)
    throw new Error('案卷清单回执无效，请重试。');
  const rows=await Promise.allSettled(ids.map(async caseId=>{
    const saved=await workspace('loadWorkspaceCase',{caseId});
    if(!saved) return null;
    if(!Number.isSafeInteger(saved.revision)||saved.revision<1||saved.snapshot?.schemaVersion!==1||saved.snapshot.id!==caseId)
      throw new Error('案卷快照版本或归属无效。');
    return {revision:saved.revision,record:fromSnapshot(saved.snapshot)};
  }));
  const cases=[];
  rows.forEach((row,index)=>{
    if(row.status==='fulfilled'){if(row.value)cases.push(row.value);return;}
    if(!onInvalid)throw row.reason;
    onInvalid(ids[index]);
  });
  return cases;
}

function reviewInput(document,stage,allowOnline){
  return {documentId:document?.id||null,hash:document?.workingFile?.hash||document?.workingFileId||document?.file?.hash||null,
    stage,forceFull:true,allowOnline};
}

export function preparationStatus(caseId,revision,document,stage,allowOnline,retryIncomplete,viewSaved=false){
  const review=reviewInput(document,stage,allowOnline);
  if(retryIncomplete)review.retryIncomplete=retryIncomplete;
  if(viewSaved)review.viewSaved=true;
  return workspace('getEvidencePreparation',{caseId,revision,review});
}

export function sameTaskIdentity(actual,expected){
  return actual&&expected&&['caseId','revision','documentId','hash','kind','stage','allowOnline','runId','forceFull','retryDecomposition','maxPoints'].every(key=>actual[key]===expected[key])&&JSON.stringify(actual.claimSelection??null)===JSON.stringify(expected.claimSelection??null)&&JSON.stringify(actual.caseLookup??null)===JSON.stringify(expected.caseLookup??null);
}

async function runEvidenceTask(op,caseId,revision,review,{update=()=>{},active=()=>true,onJob=()=>{},resumeJob=null}={}){
  const expected={caseId,revision,documentId:review.documentId,hash:review.hash,kind:review.caseLookup?'caseLookup':op==='startEvidenceReview'?'review':'preparation',stage:review.stage,allowOnline:review.allowOnline,forceFull:review.forceFull,claimSelection:review.claimSelection??null,retryDecomposition:review.retryDecomposition??false};
  if(review.maxPoints!==undefined)expected.maxPoints=review.maxPoints;
  if(review.caseLookup)expected.caseLookup=review.caseLookup;
  let started;
  if(resumeJob&&sameTaskIdentity(resumeJob.identity,{...expected,runId:resumeJob.identity?.runId})){
    try{
      const prior=await workspace('readEvidenceReview',{caseId,revision,review:{jobId:resumeJob.jobId,after:0}});
      if(!sameTaskIdentity(prior.identity,resumeJob.identity))throw new Error('后台任务的案卷或输入版本不符，请重新打开任务。');
      started=resumeJob;
    }catch(issue){if(!String(issue.message).includes('已失效'))throw issue;if(op==='startEvidenceReview')review.resumeRunId=resumeJob.identity.runId;}
  }
  if(!started)started=await workspace(op,{caseId,revision,review});
  if(started.identity&&!sameTaskIdentity(started.identity,{...expected,forceFull:review.forceFull,runId:started.identity.runId}))throw new Error('本机任务的案卷或输入身份不符。');
  let after=0;
  let ownsTask=true;
  try {
    onJob({...started,identity:started.identity||expected});
    while(active()){
      const reply=await workspace('readEvidenceReview',{caseId,revision,review:{jobId:started.jobId,after}});
      if(!active())break;
      if(typeof reply?.done!=='boolean')throw new Error('后台任务回执无效，请重新打开任务。');
      if(started.identity&&!sameTaskIdentity(reply.identity,started.identity)){
        ownsTask=false;
        throw new Error('后台任务的案卷或输入版本不符，请重新打开任务。');
      }
      if(reply.progress){
        if(!Number.isSafeInteger(reply.progress.version)||reply.progress.version<after)
          throw new Error('后台任务进度无效，请重新打开任务。');
        after=reply.progress.version;update(reply.progress);
      }
      if(reply.done){
        if(reply.error) throw Object.assign(new Error(reviewDisplayMessage(reply.error)),{
          recoverable:reply.recoverable===true,runId:started.identity?.runId
        });
        return reply.result;
      }
      await new Promise(resolve=>setTimeout(resolve,500));
    }
    throw new Error('当前任务已取消。');
  } finally {
    if(ownsTask)await workspace('cancelEvidenceReview',{caseId,revision,review:{jobId:started.jobId}}).catch(()=>{});
  }
}

export async function runPreparation(caseId,revision,document,stage,{allowOnline=false,retryDecomposition=false,maxPoints,...options}={}){
  const review={...reviewInput(document,stage,allowOnline),...(retryDecomposition?{retryDecomposition:true}:{})};
  if(maxPoints!==undefined)review.maxPoints=maxPoints;
  let prepared;
  for(let attempt=0;attempt<3;attempt++){
    try{
      prepared=await runEvidenceTask('startEvidencePreparation',caseId,revision,review,options);
      break;
    }catch(error){
      if(!allowOnline||!error.recoverable||!error.runId||attempt===2)throw error;
      options.onWaiting?.();
      let delay=2000;
      while(options.active?.()!==false){
        await new Promise(resolve=>setTimeout(resolve,delay));
        if(options.active?.()===false)break;
        const status=await checkReviewRecovery(caseId,revision,document?.id,error.runId,true);
        if(status.state==='ready')break;
        if(status.state!=='waiting')throw error;
        delay=Math.min(delay*2,30000);
      }
      if(options.active?.()===false)throw new Error('当前任务已取消。');
      options={...options,resumeJob:null};
    }
  }
  if(!prepared?.ready||prepared.revision!==revision||prepared.documentId!==(document?.id||null))
    throw new Error('准备产物已过期或与当前文书不符。');
  return prepared;
}

export async function lookupCase(caseId,revision,document,caseLookup,maxPoints){
  const review={...reviewInput(document,document.reviewContext.stage,true),forceFull:false,caseLookup,maxPoints};
  return runEvidenceTask('startEvidenceReview',caseId,revision,review);
}

export async function runReview(caseId,revision,document,stage,{allowOnline=false,forceFull=true,claimSelection,resumeRunId,maxPoints,retryIncomplete,auditOnly=false,...options}={}){
  const review={...reviewInput(document,stage,allowOnline),forceFull,...(claimSelection?{claimSelection}:{}),...(resumeRunId?{resumeRunId}:{})};
  if(retryIncomplete)review.retryIncomplete=retryIncomplete;
  if(auditOnly)review.auditOnly=true;
  if(maxPoints!==undefined)review.maxPoints=maxPoints;
  const receipt=await runEvidenceTask('startEvidenceReview',caseId,revision,review,options);
  if(receipt?.scope?.case_id!==caseId||receipt.scope.snapshot_id!==`app-${revision}`||receipt.document?.sha256!==review.hash)
    throw new Error('核验回执已过期或与当前案卷不符。');
  return receipt;
}

export function reconcileEvidenceTaskCharge(caseId,runId,requestId){
  return workspace('reconcileEvidenceTaskCharge',{caseId,review:{runId,requestId}});
}

export function evidenceTaskAudit(caseId,runId,{stateOnly=false}={}){
  return workspace('getEvidenceTaskAudit',{caseId,review:{runId,stateOnly}});
}

export function checkReviewRecovery(caseId,revision,documentId,runId,preparation=false){
  return workspace('getEvidenceTaskAudit',{caseId,revision,review:{runId,documentId,checkRecovery:true,preparation}});
}

export async function previousReview(caseId,documentId,receipt){
  const rows=await workspace('listEvidenceReviews',{caseId,review:{documentId}});
  const index=rows.findIndex(row=>row.run_id===receipt.historyRunId);
  const current=rows[index];
  if(!current||current.document_id!==documentId||current.document_sha256!==receipt.document?.sha256)
    throw new Error('当前回执与历史记录不一致。');
  const prior=rows[index+1];
  if(!prior)return null;
  if(prior.document_id!==documentId||prior.document_sha256!==current.document_sha256||
    !['COMPLETE','PARTIAL'].includes(prior.status)||prior.revision>=current.revision)
    throw new Error('上一轮工作稿或回执身份已变化。');
  const record=await workspace('getEvidenceReview',{caseId,review:{runId:prior.run_id}});
  if(record.case_id!==caseId||record.document_id!==documentId||record.run_id!==prior.run_id||
    record.revision!==prior.revision||record.status!==prior.status)
    throw new Error('上一轮核验记录已变化。');
  return record;
}

export function claimDecompositionPage(caseId,revision,document,stage,allowOnline,claimPage){
  return workspace('getClaimDecompositionPage',{caseId,revision,review:reviewInput(document,stage,allowOnline),claimPage});
}

export function editClaim(caseId,revision,document,stage,allowOnline,claimEdit,commit=false){
  return workspace(commit?'commitClaimEdit':'previewClaimEdit',{caseId,revision,review:reviewInput(document,stage,allowOnline),claimEdit});
}

export async function saveWord(file, name, guard) {
  const buffer=Array.from(new Uint8Array(await file.arrayBuffer()));
  if(guard){
    const {caseId,revision,decisions,hasPending}=guard;
    for(const [runId,prior] of decisions){
      const history=await workspace('getEvidenceReview',{caseId,review:{runId}});
      if(history.decisionConflicts?.length||JSON.stringify(history.decisions)!==prior)
        throw new Error('导出期间复核记录已变化或存在冲突，请重新确认。');
    }
    const latest=await workspace('loadWorkspaceCase',{caseId});
    if(latest?.revision!==revision||hasPending())throw new Error('案卷在导出期间已更新，请重新确认后导出。');
    const reviews=Object.fromEntries([...decisions].map(([runId,prior])=>[runId,JSON.parse(prior)]));
    return invoke('save_word',{fileName:name,buffer,guard:{caseId,revision,reviews}});
  }
  return invoke('save_word',{fileName:name,buffer});
}

export function currentReview(record) {
  if(record.documents.some(doc=>doc.reviewContext?.claimConfirmationPending===true))return false;
  return record.documents.filter(isReviewTarget).every(doc=>{
    const hash=doc.workingFile?.hash||doc.file?.hash;
    return Boolean(hash)&&doc.phase!=='awaiting'&&record.harnessReceipts?.[doc.id]?.document?.sha256===hash;
  });
}
