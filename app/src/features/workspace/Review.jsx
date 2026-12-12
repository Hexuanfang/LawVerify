import { useEffect, useRef, useState } from 'react';
import { Button } from '../../components/ui/primitives.jsx';
import { isRed, isYellow } from '../../services/local-api/mock.mjs';
import { sampleReviewDetails } from '../../services/local-api/samples.mjs';
import { isDocumentCheck, reviewDetails, reviewStatus, reviewSummary, reviewType } from './review-details.mjs';
import { itemLegalKind, legalChunkId, legalReviewTypes, legalSourceKey, legalSourcesForChunk, matchesReviewSource, reviewSourceKind } from './legal-review.mjs';
export const green = item => ['pass','note'].includes(item.status);
export const groups = [['red','红灯',isRed],['yellow','黄灯',isYellow],['green','绿灯',green]];
const phases = ['划分原文段落与核验块', '复核切块与原文覆盖', '按块核对元素与必要来源', '校验全篇一致性'];

function ReviewDetails({ doc, item, info, filter, action, detail, locate }) {
  const chunkId = legalChunkId(item);
  const { label, position, sources:allSources, advice, diff, checks, elementChecks, statusLabel, reason:detailReason } = info;
  const legalKind = itemLegalKind(item);
  const sources = allSources.map((source,index) => ({ source,index })).filter(({ source }) =>
    !filter || reviewSourceKind(source,item) === filter);
  const linkedKeys = new Set(allSources.map(source => legalSourceKey({ ...source, kind:reviewSourceKind(source,item) })));
  const legalHits = legalSourcesForChunk(doc,chunkId,filter).filter(source => !linkedKeys.has(legalSourceKey(source)));
  const openSource = source => locate(legalKind && !source.kind && !source.material ? { ...source, kind:legalKind } : source);
  const compareRows = checks.flatMap(check => (check.finding?.rows ?? []).filter(row => row.equal === false)
    .map(row => ({ ...row, code:check.code })));
  const rows = item.clearedWarning ? [] : diff?.rows?.map(([field, claim, compared]) => ({ field, claim, compared })) ?? compareRows;
  const tone = isRed(item) ? 'attention' : item.status === 'warn' ? 'warning' : item.status === 'pending' ? 'pending' : 'neutral';
  const awaiting = item.awaitingRecheck || (item.status === 'pending' && doc.phase === 'awaiting');
  const heading = item.rechecking ? '正在局部重核' : awaiting ? '等待点击 AI 核验' : statusLabel ?? reviewStatus(item);
  const reason = (!item.impact?.detached && item.impact?.reason) || detailReason;
  const coverage = item.kind === 'coverage';
  const omission = item.kind === 'omission' && !item.inserted;
  const ready = !item.rechecking && !awaiting;
  const audits = Array.isArray(item.audit) ? item.audit : item.audit ? [{ msg:item.audit }] : [];
  return <div className="review-result-detail">
    <div className="rc mvp-result">
      <div className="result-status" data-tone={tone} aria-live="polite">{heading}</div>
      <p className="result-conclusion">{reason || '已完成核验。'}</p>
      {item.clearedWarning && <p className="review-meta">预警已手动清除</p>}
      {rows.length > 0 && <table className="result-diff">
        <thead><tr>{(diff?.head || ['核对项','文书','原材料']).map((name,index) => <th key={index} scope="col">{name || '核对项'}</th>)}</tr></thead>
        <tbody>{rows.map(({ field, claim, compared, code },index) => <tr key={index} data-dimension={code}>
          <th scope="row">{field}</th><td>{claim}</td><td>{compared}</td>
        </tr>)}</tbody>
      </table>}
      <section className="result-source" aria-label="关联出处"><h4>关联出处</h4>
        {sources.length ? sources.map(({source,index}) => <div className="result-source-row" key={index}>
          <button type="button" className="mvp-source" onClick={() => openSource(source)}>
            <span><b>{source.name}</b>{(source.location || source.loc || source.manual) &&
              <small>{[source.location || source.loc, source.manual && '人工关联'].filter(Boolean).join(' · ')}</small>}</span>
            <span aria-hidden="true">↗</span>
          </button>
          {!coverage && <button type="button" className="btn-txt" disabled={item.rechecking}
            aria-label={`更换出处 ${source.name}`} onClick={() => action('replace-source',index)}>更换</button>}
        </div>) : <p className="review-meta">{filter ? '此来源下暂无关联出处' : '暂无关联出处'}</p>}
      </section>
      {legalHits.length > 0 && <section className="result-source" aria-label="检索法源">
        <h4>检索法源 <small className="review-meta">待复核</small></h4>
        {legalHits.map(source => <button type="button" className="mvp-source" key={legalSourceKey(source)} onClick={() => locate(source)}>
          <span><b>{source.name}</b><small>{[legalReviewTypes[source.kind].label,source.location].filter(Boolean).join(' · ')}</small></span>
          <span aria-hidden="true">↗</span>
        </button>)}
      </section>}
      {advice && <p className="result-advice">{advice}</p>}
      {item.note && <div className="result-note"><b>我的批注</b><p>{item.note}</p></div>}
      <div className="result-actions">
        {omission && <Button small kind="primary" disabled={!ready || doc.phase === 'running'} onClick={() => action('omit')}>补写缺失要素</Button>}
        <Button small onClick={() => action('note')}>手写批注</Button>
        {!coverage && <button type="button" className="btn-txt" disabled={item.rechecking} onClick={() => action('source')}>添加出处</button>}
        {(isRed(item) || item.status === 'warn') && !item.rechecking && <button type="button" className="btn-txt result-clear-warning"
          disabled={awaiting} onClick={() => action('clear-warning')}>手动清除预警</button>}
      </div>
      <details className="result-details">
        <summary>核验详情</summary>
        <p className="review-meta">{label} · {position}</p>
        {(item.text || item.quote) && <blockquote>{item.text || item.quote}</blockquote>}
        {elementChecks.length > 1 && <ul className="p0-block-elements" aria-label="块内元素核验">
          {elementChecks.map((element,index) => <li key={element.id || index}>
            <b>{reviewType(element)} · {element.statusLabel ?? reviewStatus(element)}</b>
            {(element.text || element.quote) && <p>{element.text || element.quote}</p>}
            {element.reason && <small>{element.reason}</small>}
          </li>)}
        </ul>}
        {sources.map(({source,index}) => (source.excerpt || source.text) &&
          <blockquote key={index}>{source.name} · {source.excerpt || source.text}</blockquote>)}
        {item.impact?.from && !item.impact.detached && doc.items.some(row => row.id === item.impact.from) &&
          <button type="button" className="btn-txt" onClick={() => detail(item.impact.from)}>查看关联声明</button>}
        {!!item.timing?.length && <ul>{item.timing.map((entry,index) => <li key={index}>{entry}</li>)}</ul>}
        {!!audits.length && <div className="audit" aria-label="操作记录"><div className="audit-t">操作记录</div>
          {audits.map(({t,actor,msg},index) => <div key={index} className="audit-i">
            {t && <time>{t}</time>}<span>{[actor,msg].filter(Boolean).join(' · ')}</span>
          </div>)}
        </div>}
      </details>
    </div>
  </div>;
}

const sourceFilters = [
  ['', '全部'], ['material', '案件材料'], ['statute', '法条'], ['case', '类案'],
];

export function Review({ doc, item, ordered, numbers, pages, filter, setFilter, detail, report, action, locate,
  difference, focusRequest }) {
  const results = useRef(null);
  const [allDocumentChecksOpen, setDocumentChecksOpen] = useState(false);
  const matches = (issue, sourceFilter) => !sourceFilter || matchesReviewSource(issue,
    reviewDetails(issue, null, sampleReviewDetails(doc,issue)).sources, sourceFilter) ||
    legalSourcesForChunk(doc,legalChunkId(issue),sourceFilter).length > 0;
  const displayed = ordered.filter(issue => !isDocumentCheck(issue) && matches(issue,filter));
  const documentChecks = filter ? [] : ordered.filter(isDocumentCheck);
  const selectedIndex = [...displayed, ...documentChecks].findIndex(issue => issue.id === item?.id);
  const activeDocumentCheck = documentChecks.some(issue => issue.id === item?.id);
  useEffect(() => {
    if (selectedIndex < 0 || !results.current) return;
    const frame = results.current;
    const row = frame.querySelector('.review-result-1207[data-expanded="true"]');
    if (!row) return;
    const target = difference ? row.querySelector(`[data-dimension="${difference.code}"]`) ?? row : row;
    const top = target.getBoundingClientRect().top;
    const visible = frame.getBoundingClientRect();
    if (difference || top < visible.top || top + 36 > visible.bottom) frame.scrollTop += top - visible.top - 8;
  }, [item?.id, selectedIndex, filter, difference, focusRequest]);
  const summary = doc && reviewSummary(doc);
  const stage = doc?.phase === 'running' && phases[doc.step ?? 0];

  function renderIssue(issue) {
    const expanded = item?.id === issue.id;
    const page = pages?.[issue.id];
    const info = reviewDetails(issue,page,sampleReviewDetails(doc,issue),legalSourcesForChunk(doc,legalChunkId(issue),'statute'));
    const position = page ? `第 ${Array.isArray(page) ? page.join('、') : page} 页`
      : issue.box && !issue.box.current?.length ? '需重新框选' : issue.position || (isDocumentCheck(issue) ? '文书级' : '正文');
    return <article key={issue.id} className="review-result-1207" data-expanded={expanded} data-legal-kind={itemLegalKind(issue)}>
      <button type="button" className="review-result-trigger" aria-expanded={expanded}
        onClick={() => detail(expanded ? null : issue.id)}>
        <span className="review-result-heading">
          {!isDocumentCheck(issue) && <b className="review-number">{numbers[issue.id]}</b>}
          <strong>{reviewType(issue)}</strong><small>{position}</small>
          <span className="review-status-label" data-verdict={issue.status}>{info.statusLabel ?? reviewStatus(issue)}</span>
        </span>
        {issue.text && <span className="review-result-quote">{issue.text}</span>}
        {!expanded && <span className="review-result-reason">{(!issue.impact?.detached && issue.impact?.reason) || info.reason || '等待核验'}</span>}
        {!expanded && issue.note && <small className="review-note-tag">已批注</small>}
      </button>
      {expanded && <ReviewDetails doc={doc} item={item} info={info} filter={filter} action={action} detail={detail} locate={locate} />}
    </article>;
  }

  return <aside className="pane-r mvp-review review-1207" aria-label="核验结果">
    <div className="review-pane-head"><b>核验结果</b>{doc && <button type="button" className="btn-txt" onClick={report}>查看报告</button>}</div>
    {!doc ? <p className="review-results-empty">上传文书后可查看核验结果。</p> : <>
      <section className="review-summary-1207" aria-label="核验总结" aria-live="polite">
        <header><h2>核验总结</h2><span>{summary.message}</span></header>
        <div className="review-summary-counts">
          <span data-tone="red"><b>{summary.red}</b> 处红灯</span>
          <span data-tone="yellow"><b>{summary.yellow}</b> 处预警</span>
          <span data-tone="green"><b>{summary.green}</b> 处通过</span>
          {summary.pending > 0 && <span><b>{summary.pending}</b> 处待核</span>}
        </div>
        {stage && <ol className="p0-check-steps review-current-stage" aria-label="核验进度"><li aria-current="step">{stage}</li></ol>}
      </section>
      <div className="review-source-filters" role="group" aria-label="按核验数据源筛选">
        {sourceFilters.map(([key,label]) => <button type="button" key={key} aria-pressed={filter === key}
          onClick={() => setFilter(key)}>{label}</button>)}
      </div>
      <div className="review-results-scroll" ref={results}>
        {doc.verifyError && <p className="review-results-empty" role="alert">{doc.verifyError}</p>}
        <div className="review-results-list" aria-label="按文书标注位置排列的核验项">
          {displayed.map(renderIssue)}
          {!displayed.length && <p className="review-results-empty">{summary.busy ? '正在生成核验项。'
            : filter ? '当前数据源暂无对应核验项。' : '暂无核验项。'}</p>}
        </div>
        {documentChecks.length > 0 && <details className="review-document-checks" open={allDocumentChecksOpen || activeDocumentCheck}
          onToggle={event => { if (!activeDocumentCheck) setDocumentChecksOpen(event.currentTarget.open); }}>
          <summary>文书级核验 <small>{documentChecks.length} 项</small></summary>
          <div className="review-results-list">{documentChecks.map(renderIssue)}</div>
        </details>}
      </div>
    </>}
  </aside>;
}
