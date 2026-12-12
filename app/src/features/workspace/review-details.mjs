import { legalReviewIssue, passageFinding } from '../../services/local-api/review-rules.mjs';

const dimensions = {
  A:['溯源性','一致性','完整性','边界性','自洽性'],
  B:['真实性','有效性','准确性','适配性','层级性','遗漏'],
  C:['真实性','可回查性','准确性','相关性','效力层级','时效性','去重'],
};

export const reportedDimensions = dimensions.A.slice(1).map((name,index) => ({ code:`A${index + 2}`, name }));

const elementTypes = {
  'E-SUBJ':['主体身份','A'], 'E-CLAIM':['诉讼请求','B'], 'E-FACT':['事实陈述','A'], 'E-CALC':['数额计算','AB'],
  'E-EVID':['证据项','A'], 'E-PURP':['证明目的','A'], 'E-LAW':['法条引用','B'], 'E-CASE':['案例引用','C'],
  'E-FOCUS':['争议焦点','ABC'], 'E-PROC':['程序事项','B'], 'E-CROSS':['质证回应','AB'], 'E-ERR':['前审指错','AB'],
};

export const statusText = { fail:'不通过·矛盾', miss:'不通过·缺源', warn:'预警', pass:'通过', note:'通过·标注', pending:'待核验' };

export function reviewStatus(item) {
  const status = item.status ?? item.verdict;
  if ((status === 'fail' || status === 'miss') && item.issue) return '不通过·' + item.issue;
  return statusText[status] ?? '暂未判定';
}

export function reviewType(item) {
  return item.field || (item.kind === 'coverage' ? '原文覆盖' : elementLabel(item));
}

export const elementLabel = item => elementTypes[item.type]?.[0] || item.label || '核验项';
export const isDocumentCheck = item => Boolean(item.kind && !item.inserted);

export function reviewSummary(doc) {
  const counts = { red:0, yellow:0, green:0, pending:0 };
  let documentRed = 0;
  let sourcedPass = false;
  let busy = doc.phase === 'running';
  for (const item of doc.items) {
    const red = item.status === 'fail' || item.status === 'miss';
    busy ||= Boolean(item.rechecking);
    if (item.kind === 'coverage' || item.kind === 'omission') documentRed += Number(red);
    else if (red) counts.red++;
    else if (item.status === 'warn') counts.yellow++;
    else if (item.status === 'pass' || item.status === 'note') {
      counts.green++;
      sourcedPass ||= Boolean(item.requiredSources?.length || item.sources?.length || item.source);
    }
    else counts.pending++;
  }
  const blocking = counts.red + documentRed + Number(doc.consistency?.status === 'blocked');
  const message = busy ? '正在核验' : counts.pending ? `有 ${counts.pending} 个标注待核验`
    : doc.phase === 'awaiting' ? '等待点击 AI 核验' : blocking ? `有 ${blocking} 项需处理`
    : counts.yellow ? `有 ${counts.yellow} 项建议复核` : '本轮核验已完成';
  const tone = blocking ? 'bad' : busy || counts.pending || doc.phase === 'awaiting' ? ''
    : counts.yellow || doc.consistency?.status === 'review' ? 'warn' : sourcedPass ? 'ok' : '';
  return { ...counts, blocking, busy, message, tone };
}

export function reviewDetails(item, page, sample, retrievedStatutes = []) {
  const label = elementLabel(item);
  const typeLabel = label === '类案引用' ? '案例引用' : label;
  const kind = elementTypes[item.type] ?? Object.values(elementTypes).find(([name]) => name === typeLabel);
  const checks = item.checks ?? sample?.checks;
  const pageNumbers = Array.isArray(page) ? page : page ? [page] : [];
  const position = pageNumbers.length ? `第 ${pageNumbers.join('、')} 页` : item.position || item.loc ||
    (Number.isInteger(item.block) ? `第 ${item.block + 2} 段` : item.kind ? '文书级' : '正文');
  const sources = item.sources ?? sample?.sources ?? (item.source ? [item.source] : []);
  function present(element) {
    if (element.type !== 'E-LAW' || element.status !== 'miss') return element;
    if (element.issue === legalReviewIssue) {
      return item.clearedWarning && item.status === 'pass' ? { ...element, statusLabel:legalReviewIssue } : element;
    }
    if (!retrievedStatutes.length || !element.text || element.issue && element.issue !== '缺源') return element;
    const evidence = (element.sources ?? sources).filter(source => source.material && !source.manual);
    const finding = passageFinding('E-LAW',element.text,evidence,{ sources },retrievedStatutes);
    return finding.issue === legalReviewIssue ? { ...element, statusLabel:legalReviewIssue, reason:finding.reason } : element;
  }
  const elementChecks = (item.elementChecks ?? []).map(present);
  const blockers = elementChecks.filter(row => row.status === 'miss' || row.status === 'fail');
  const allRetrieved = item.status === 'miss' && blockers.some(row => row.statusLabel === legalReviewIssue) &&
    blockers.every(row => row.type === 'E-LAW' && (row.statusLabel === legalReviewIssue || row.issue === legalReviewIssue));
  const detail = allRetrieved
    ? { statusLabel:legalReviewIssue, reason:'已检索到对应法条，待复核原文、版本及适用性。' }
    : !elementChecks.length ? present(item) : null;
  return {
    label, position,
    elementChecks,
    statusLabel:detail?.statusLabel,
    reason:detail?.statusLabel ? detail.reason : item.reason,
    sources:sources.filter(Boolean),
    advice:item.advice ?? sample?.advice,
    diff:item.diff ?? sample?.diff,
    checks:item.kind === 'coverage' ? [] : [...(kind?.[1] ?? 'A')].flatMap(group => dimensions[group].map((name,index) => {
      const code = group + (index + 1);
      const finding = item.dimensionFindings?.[code];
      return { code, name, status:checks?.[code] || finding?.status || '未核实', ...(finding ? { finding } : {}) };
    })),
  };
}
