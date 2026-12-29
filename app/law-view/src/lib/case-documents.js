import { businessLabel, canResumeReview, claimDecisionCurrent, claimReviewReady, reviewDiagnosticGroups, isReviewTarget, pendingReviewDocuments } from './harness.js';
import { progress } from './review.js';
import { materialBlocksPlan } from './material-scope.js';
import { pendingEditReview } from './claim-adjustment.js';

export function workingDocumentLabel(document) {
  const name = document.workingFile?.name || document.name || document.title || '当前文书';
  const hash = document.workingFile?.hash || document.workingFileId;
  const version = document.version;
  if (Number.isInteger(version) && version > 0) return `${name} · v${version}`;
  if (!hash || hash === (document.file?.hash || document.fileId)) return `${name} · v1`;
  return `${name} · 工作稿`;
}

export function caseDocuments(record, native = false) {
  const pending = native && !record.demo ? new Set(pendingReviewDocuments(record).map(doc => doc.id)) : new Set();
  return record.documents.map(document => {
    const items = record.items.filter(item => item.docId === document.id);
    const receipt = record.harnessReceipts?.[document.id];
    const review = receipt?.claimReview;
    const claims = review?.checks || [];
    const hash = document.workingFile?.hash || document.workingFileId || document.file?.hash || document.sha256;
    const receiptStale = Boolean((receipt && hash && receipt.document?.sha256 !== hash) ||
      (review && (!hash || receipt.document?.sha256 !== hash || review.binding?.document_version !== hash ||
        !receipt.scope?.index_generation || review.binding?.index_generation !== receipt.scope.index_generation)) ||
      (document.claimEdits && (review?.binding?.edit_revision !== document.claimEdits.revision || review?.binding?.edit_digest !== document.claimEdits.digest)) ||
      document.reviewContext?.claimConfirmationPending === true);
    const partial = !receiptStale && !document.evidenceScopeStale && canResumeReview(record, document);
    const needsMachine = receiptStale || pending.has(document.id) || document.phase === 'awaiting' || document.evidenceScopeStale === true;
    const stale = needsMachine && !partial;
    const counts = progress(items);
    const confirmed = stale ? 0 : claims.filter(claim => claimDecisionCurrent(receipt, claim)).length;
    const state = !isReviewTarget(document) ? 'reference' : needsMachine || !items.length ? 'machine' : counts.pending || !claimReviewReady(record, document.id) ? 'review' : 'complete';
    const diagnostics=reviewDiagnosticGroups(receipt,items).filter(({row})=>row.kind!=='MISSING_FIELD').length;
    return { document, items, counts, claims: claims.length, confirmed, stale, partial, diagnostics, state };
  });
}

export const documentStateLabels = { machine:'待核验', review:'待律师复核', complete:'复核完成', reference:'专项对照' };

// 工作台仅根据实际状态选择既有入口，核验与导出许可继续由原业务函数判定。
export function documentWorkAction(record,row,{native=false,preparation=null,run=null}={}) {
  const {document,state,partial,stale}=row;
  if(state==='reference')return {label:'专项对照',button:'查看对照',view:'review'};
  if(state==='complete')return {label:'复核完成',button:'查看复核记录',view:'review'};
  if(state==='review')return {label:'待律师复核',button:'进入律师复核',view:'review'};
  if(!native||record.demo)return {label:'待核验',button:'查看文书',view:'review'};
  if(run?.documentId===document.id&&run.state==='recovering')return {label:'等待服务恢复',button:'查看进度',view:'harness'};
  if(run?.documentId===document.id&&['running','saving','cancelling','cancelled','failed','partial'].includes(run.state)){
    const running=['running','saving','cancelling'].includes(run.state);
    return {label:running?'核验中':run.state==='partial'?'部分完成':run.state==='cancelled'?'已暂停':'核验未完成',button:running?'查看进度':'继续核验任务',view:'harness'};
  }
  if(preparation?.caseId===record.id&&preparation.currentDocumentId===document.id&&['running','pausing','paused','error'].includes(preparation.state)){
    return {label:preparation.state==='running'?'准备中':preparation.state==='paused'?'已暂停':'准备待完成',button:'查看准备任务',view:'preparation'};
  }
  if(record.materials.some(materialBlocksPlan))return {label:'待整理材料',button:'整理材料',view:'materials'};
  if(!document.reviewContext?.confirmed)return {label:'待确认方案',button:'确认核验方案',view:'settings'};
  if(document.reviewContext.claimConfirmationPending)return {label:'待确认方案',button:'继续批准主张',view:'claims'};
  if(pendingEditReview(record,document))return {label:'待定向重核',button:'确认定向重核',view:'run'};
  if(partial)return {label:'部分完成',button:'继续核验',view:'run'};
  if(stale&&record.harnessReceipts?.[document.id])return {label:'核验待更新',button:'更新核验',view:'run'};
  return {label:'待智能核验',button:'开始智能核验',view:'run'};
}

// 导航只编号律师的三项工作。内部阶段及回执状态沿用原值，避免把批准误算为核验完成。
export function workflowSteps(stage,states=[],schemeTarget=2) {
  const verification=states.slice(1,4);
  const verified=verification.length===3&&verification.every(state=>state==='done');
  const started=verification.some(state=>state==='done'||state==='warning');
  return [
    {label:'材料整理',target:1,current:stage===1,state:states[0]},
    {label:'确认核验',target:schemeTarget,current:[2,3,4].includes(stage),state:verified?'done':started?'warning':'pending'},
    {label:'律师复核',target:5,current:[0,5,6].includes(stage),state:states[4]},
  ];
}

export function caseReferenceNumbers(record) {
  return [...new Set((record.documents||[]).filter(document=>document.reviewContext?.confirmed).flatMap(document=>{
    const details=document.reviewContext.caseDetails;
    return [details?.caseNumber,details?.arbitrationNumber];
  }).filter(Boolean))].join('、');
}

const procedureLabels = new Map([
  ['first_instance','民事一审'], ['second_instance','民事二审'], ['final_award','商事仲裁'],
]);
const partyRoles = new Set(['PLAINTIFF','DEFENDANT','APPLICANT','RESPONDENT','APPELLANT','APPELLEE','OTHER','UNKNOWN']);

// 兼容旧案卷中的英文枚举，只格式化界面文字。
export function caseStageLabel(value) {
  const stage = typeof value === 'string' ? value.trim() : '';
  return procedureLabels.get(stage.toLowerCase()) || (/\p{Script=Han}/u.test(stage) ? stage : '程序待确认');
}

export function caseSideLabel(value) {
  const side = typeof value === 'string' ? value.trim() : '';
  const role = side.toUpperCase();
  if(role === 'THIRD_PARTY') return '第三人';
  if(partyRoles.has(role)) return businessLabel(role);
  return /\p{Script=Han}/u.test(side) ? side : '立场待确认';
}

export function caseProcedureLabel(record) {
  return `${caseStageLabel(record.stage)} · ${caseSideLabel(record.side)}`;
}
