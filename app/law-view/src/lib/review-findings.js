import { businessLabel, claimDecisionCurrent, fieldReviewCurrent, providerProblems, reviewDiagnosticGroups, reviewDisplayMessage } from './harness.js';
import { closed, needsSupply } from './review.js';

export const findingGroups = [
  ['conflict', '证据冲突'], ['missing', '缺少必要依据'], ['legal', '法源待核'],
  ['incomplete', '核验未完成'], ['review', '待律师复核'], ['supported', '系统支持'], ['confirmed', '律师已确认'], ['retained', '已确认保留'],
];

const legalFailures = {
  MODEL_REQUEST_UNCONFIRMED:businessLabel('MODEL_REQUEST_UNCONFIRMED'),
  MCP_GATEWAY_STATUS_UNKNOWN:businessLabel('MCP_GATEWAY_STATUS_UNKNOWN'),
  AI_CONCURRENCY_LIMIT:businessLabel('AI_CONCURRENCY_LIMIT'),
  CASE_BALANCE_INSUFFICIENT:businessLabel('CASE_BALANCE_INSUFFICIENT'),
  CASE_BUDGET_EXCEEDED:businessLabel('CASE_BUDGET_EXCEEDED'),
  MCP_EGRESS_NOT_AUTHORIZED: '未获法源查询授权', ACCESS_DENIED: '法源访问权限不足',
  RATE_LIMITED: '法源调用额度受限', MCP_QUOTA_EXHAUSTED: '法源调用额度受限',
  TIMEOUT: '法源查询超时', NETWORK_ERROR: '法源网络请求失败',
  SOURCE_UNAVAILABLE: '法源暂不可用', NOT_CONFIGURED: '法源服务未配置',
  PROVISION_NOT_FOUND: '未定位指定条款', NOT_FOUND: '未找到对应法源',
  LAW_TITLE_UNRESOLVED: '法规名称待确认', INVALID_SOURCE_NAME: '法源名称无效',
  PROVISION_REQUIRED: '缺少具体条款', SOURCE_CATEGORY_UNCONFIRMED: '法源类型待确认',
  PROFILE_QUOTE_UNVERIFIED: '引用原文未核实', LEGAL_REFERENCE_LIMIT: '部分法源引用尚未执行',
};

export function statuteReplacement(reference) {
  const verification = reference?.verification;
  const candidate = verification?.verified_replacement;
  const source = candidate?.source;
  if (reference?.kind !== 'statute' || reference.status !== 'REVIEW_REQUIRED' ||
      verification?.temporal_status !== 'OUTSIDE_DOCUMENTED_WINDOW' ||
      candidate?.temporal_status !== 'WITHIN_DOCUMENTED_WINDOW' ||
      !candidate.name || !source?.locator || !source.version || !source.authority ||
      !candidate.verifiedText?.trim() || !candidate.verifiedSources?.length) return null;
  const locator = /^\d+$/.test(source.locator) ? `第${source.locator}条` : source.locator;
  return {label: `《${candidate.name}》${locator}`, text: candidate.verifiedText, authority: source.authority,
    version: source.version, url: source.url, original: reference.anchor?.quote};
}

export function statuteRevision(item) {
  const proposals = (item?.harnessResult?.legal_references?.items || []).map(statuteReplacement).filter(Boolean);
  if (proposals.length !== 1) return null;
  const proposal = proposals[0];
  const original = proposal.original;
  if (!original || !item.text?.includes(original) || item.text.indexOf(original) !== item.text.lastIndexOf(original) ||
      /[”"\r\n]/.test(proposal.text)) return null;
  return {...proposal, revised: item.text.replace(original, () => `${proposal.label}规定：“${proposal.text}”`)};
}

function legalFindings(item) {
  const legal = item.harnessResult?.legal_references;
  const represented = new Set();
  const failures = (legal?.items || []).flatMap(reference => {
    const verification = reference.verification || {};
    const issue = (legal?.issues || []).find(row => row.citation_id && row.citation_id === reference.citation_id);
    const code = verification.error || issue?.code || verification.source_status;
    if (!legalFailures[code] && (!reference.status || reference.status === 'SOURCE_LINKED')) return [];
    const identity = reference.identity || {};
    const name = [identity.name || identity.public_case_label || identity.case_number, identity.provision].filter(Boolean).join(' ');
    if (issue) represented.add(issue);
    const candidate = statuteReplacement(reference);
    const providers = reference.status === 'INCOMPLETE' ? providerProblems(verification).join('，') : '';
    const reason = candidate ? `原条文超出适用期，建议复核${candidate.label}（${candidate.authority} · ${candidate.version}）` :
      providers || legalFailures[code] || (verification.temporal_status === 'OUTSIDE_DOCUMENTED_WINDOW' ? '事实日期超出原条文适用期' :
        verification.citation?.status ? '引用文本仍待核实' : verification.temporal_status ? '法源适用时点仍待核实' : '法源仍待核实');
    return [{key:reference.citation_id || reference.id || name || code, title:name, reason}];
  });
  for (const issue of legal?.issues || []) if (!represented.has(issue)) {
    const key = issue.citation_id || issue.code;
    if (!failures.some(row => row.key === key)) failures.push({key, title:'', reason:legalFailures[issue.code] || '部分法源核验尚未完成'});
  }
  return [...new Map(failures.map(row => [row.key, row])).values()];
}

function claimCategory(claim) {
  if (claim.dispatch_state === 'NOT_EXECUTED' || claim.status === 'INCOMPLETE') return 'incomplete';
  if (claim.status === 'CONTRADICTED' || claim.source_results?.some(source => source.status === 'CONTRADICTED')) return 'conflict';
  if (claim.source_results?.some(source => source.required && ['STATUTE', 'PRECEDENT'].includes(source.source_kind) && source.status !== 'SUPPORTED')) return 'legal';
  if (claim.status === 'MISSING_EVIDENCE') return 'missing';
  if (claim.status === 'SUPPORTED' && !claim.source_results?.some(source => source.required && source.status !== 'SUPPORTED')) return 'supported';
  return 'review';
}

function itemCategory(item) {
  const status = item.harnessResult?.conclusion?.status;
  if (['INCOMPLETE', 'INVALID_INPUT'].includes(status) || item.status === 'pending') return 'incomplete';
  if (item.harnessResult?.evidence?.claims?.some(claim => claim.verdict === 'CONTRADICTED') || Object.values(item.marks || {}).includes('矛盾')) return 'conflict';
  if (needsSupply(item)) return 'missing';
  if (item.status === 'retained') return 'retained';
  if (status === 'ALL_CHECKED_SUPPORTED') return 'supported';
  if (item.status === 'pass') return 'confirmed';
  if (status === 'NO_VERIFIABLE_CONTENT' && closed(item)) return null;
  return 'review';
}

export function reviewFindings(record, documentRows) {
  const findings = [];
  for (const [documentOrder, { document, items, stale, state }] of documentRows.entries()) {
    if (state === 'reference') continue;
    const receipt = record.harnessReceipts?.[document.id];
    const review = receipt?.claimReview;
    const base = { documentId: document.id, documentTitle: document.title || document.name || '待核文书', documentOrder };
    if (stale) {
      findings.push({ ...base, id: JSON.stringify([document.id, 'stale']), category: 'incomplete', title: '当前文书待核验',
        detail: '请先完成当前版本的准备、确认或重核。', reviewState: '待更新' });
      continue;
    }
    const mapped = new Map();
    const checks = new Map();
    const diagnostics=reviewDiagnosticGroups(receipt,items);
    const linkedDiagnostics=new Map(diagnostics.filter(group=>group.claim).map(group=>[group.claim.check_id,group]));
    const fragmentItems = new Map(items.map((item, index) => [item.fragmentId, {item, index}]));
    const failuresByItem = new Map(items.map(item => [item.id, legalFindings(item)]));
    const representedLegal = new Map();
    for (const claim of review?.checks || []) {
      if (checks.has(claim.check_id)) continue;
      const linked=linkedDiagnostics.get(claim.check_id);
      const match = fragmentItems.get(claim.fragment_id||linked?.item.fragmentId);
      const item = match?.item;
      const canLocate = Boolean(item && claim.anchors?.some(anchor => anchor.quote && item.text?.includes(anchor.quote)));
      const category = canLocate ? claimCategory(claim) : 'incomplete';
      if (item) {
        if (!mapped.has(item.id)) mapped.set(item.id, new Set());
        mapped.get(item.id).add(category);
      }
      checks.set(claim.check_id, claim);
      const sourceReasons = (claim.source_results || []).filter(source => source.required && source.status !== 'SUPPORTED')
        .map(source => legalFailures[source.reason] || (source.reason && reviewDisplayMessage(source.reason))).filter(Boolean);
      const legalIds = new Set([...(claim.result_refs || []).filter(ref => ref.kind === 'LEGAL_REFERENCE').map(ref => ref.result_id),
        ...(claim.source_results || []).filter(source => ['STATUTE','PRECEDENT'].includes(source.source_kind)).flatMap(source => source.reference_ids || [])]);
      if (item && category === 'legal') {
        if (!representedLegal.has(item.id)) representedLegal.set(item.id, new Set());
        for (const failure of failuresByItem.get(item.id) || []) if (legalIds.has(failure.key)) {
          representedLegal.get(item.id).add(failure.key);
          sourceReasons.push([failure.title, failure.reason].filter(Boolean).join(' · '));
        }
      }
      const detail = [...new Set([...sourceReasons, claim.reason && reviewDisplayMessage(claim.reason),
        ...[...(linked?.reasons||[])].map(reviewDisplayMessage), !canLocate && '当前主张尚无法绑定可定位的核验原文。'].filter(Boolean))].join(' · ');
      findings.push({ ...base, id: JSON.stringify([document.id, 'claim', claim.check_id]), category,
        title: claim.statement, detail, itemId: canLocate ? item.id : undefined, claimId: canLocate && claim.fragment_id ? claim.check_id : undefined, itemOrder:match?.index,
        reviewState: category === 'supported' && claimDecisionCurrent(receipt, claim) ? '律师已确认' : '待复核' });
    }
    for (const [itemOrder, item] of items.entries()) {
      const category = itemCategory(item);
      const categories = mapped.get(item.id);
      const needsSeparateRisk = ['conflict','missing','incomplete'].includes(category) && !categories?.has(category);
      if (category && (!categories || needsSeparateRisk)) findings.push({ ...base, id: JSON.stringify([document.id, 'fragment', item.id]), category,
        title: item.title || item.text, detail: reviewDisplayMessage(item.reason), itemId: item.id, itemOrder,
        reviewState: ['supported','confirmed','retained'].includes(category) && closed(item) ? '律师已处理' : '待复核' });
      for (const {key, title, reason} of failuresByItem.get(item.id) || []) {
        if (representedLegal.get(item.id)?.has(key)) continue;
        findings.push({ ...base, id: JSON.stringify([document.id, 'legal', item.id, key]), category: 'legal',
          title: title || item.title || item.text, detail: reason, itemId: item.id, itemOrder, reviewState: '待复核' });
      }
    }
    const seenDiagnostics = new Set();
    for (const {row:diagnostic,anchor,reasons,quotes:rangeQuotes,claim:linkedClaim} of diagnostics) {
      if(linkedClaim&&checks.has(linkedClaim.check_id))continue;
      if (diagnostic.kind === 'CLAIM_NOT_EXECUTED' && checks.has(diagnostic.check_id)) continue;
      const quotes = diagnostic.anchor_refs?.map(anchor => anchor.quote).filter(Boolean) || [];
      const id = JSON.stringify([document.id, 'diagnostic', diagnostic.kind, diagnostic.field_id, diagnostic.check_id, diagnostic.anchor_refs, diagnostic.reason]);
      if (seenDiagnostics.has(id)) continue;
      seenDiagnostics.add(id);
      if(diagnostic.field_id&&diagnostic.kind==='MISSING_FIELD'){
        const confirmed=fieldReviewCurrent(receipt,diagnostic);
        findings.push({...base,id,category:confirmed?'confirmed':'review',title:diagnostic.field,
          detail:confirmed?receipt.fieldDecisions[diagnostic.field_id].reason:diagnostic.reason,reviewState:confirmed?'已确认不适用':'待确认适用性'});
        continue;
      }
      const claim = checks.get(diagnostic.check_id);
      const matches=anchor?items.filter(row=>row.fragmentId===anchor.block_id &&
        [...rangeQuotes].every(quote=>row.text?.includes(quote))):[];
      const item = anchor ? (matches.length===1?matches[0]:null) :
        items.find(row => row.fragmentId === claim?.fragment_id && Boolean(claim?.fragment_id));
      findings.push({ ...base, id, category: 'incomplete', decompositionGap:diagnostic.kind==='DECOMPOSITION_UNRESOLVED',
        title: [...rangeQuotes].join(' / ') || quotes.join(' / ') || item?.text || '待核原文范围',
        detail: [...reasons].map(reviewDisplayMessage).join(' · ') || '请检查拆解结果与待核范围。', itemId: item?.id,
        claimId: item && claim?.check_id, reviewState: '待处理' });
    }
    if (!items.length && !review?.checks?.length) findings.push({ ...base, id: JSON.stringify([document.id, 'pending']), category: 'incomplete',
      title: '等待核验结果', detail: '请完成文书核验准备。', reviewState: '待处理' });
  }
  return findings;
}

export function countReviewFindings(findings) {
  return Object.fromEntries(findingGroups.map(([key]) => [key, findings.filter(row => row.category === key).length]));
}

export function filterReviewFindings(findings, category, sort = 'risk') {
  const selected = category === 'all' ? findings : findings.filter(row => row.category === category);
  if (sort === 'document') return [...selected].sort((a,b)=>a.documentOrder-b.documentOrder || (a.itemOrder ?? Number.MAX_SAFE_INTEGER)-(b.itemOrder ?? Number.MAX_SAFE_INTEGER));
  const order = findingGroups.map(([key]) => key);
  return [...selected].sort((a, b) => order.indexOf(a.category) - order.indexOf(b.category));
}
