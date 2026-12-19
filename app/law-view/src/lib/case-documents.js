import { canResumeReview, claimDecisionCurrent, claimReviewReady, isReviewTarget, pendingReviewDocuments } from './harness.js';
import { progress } from './review.js';

export function caseDocuments(record, native = false) {
  const pending = native && !record.demo ? new Set(pendingReviewDocuments(record).map(doc => doc.id)) : new Set();
  return record.documents.map(document => {
    const items = record.items.filter(item => item.docId === document.id);
    const receipt = record.harnessReceipts?.[document.id];
    const claims = receipt?.claimReview?.checks || [];
    const partial = !document.evidenceScopeStale && canResumeReview(record, document);
    const needsMachine = pending.has(document.id) || document.phase === 'awaiting' || document.evidenceScopeStale === true;
    const stale = needsMachine && !partial;
    const counts = progress(items);
    const confirmed = stale ? 0 : claims.filter(claim => claimDecisionCurrent(receipt, claim)).length;
    const state = !isReviewTarget(document) ? 'reference' : needsMachine || !items.length ? 'machine' : counts.pending || !claimReviewReady(record, document.id) ? 'review' : 'complete';
    return { document, items, counts, claims: claims.length, confirmed, stale, partial, diagnostics:receipt?.claimReview?.diagnostics?.length||0, state };
  });
}

export const documentStateLabels = { machine:'待核验', review:'待律师复核', complete:'复核完成', reference:'专项对照' };

export function caseReferenceNumbers(record) {
  return [...new Set((record.documents||[]).filter(document=>document.reviewContext?.confirmed).flatMap(document=>{
    const details=document.reviewContext.caseDetails;
    return [details?.caseNumber,details?.arbitrationNumber];
  }).filter(Boolean))].join('、');
}
