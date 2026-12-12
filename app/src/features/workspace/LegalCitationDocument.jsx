function highlighted(text, words) {
  if (!words?.length) return text;
  const pattern = new RegExp(words.map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|'), 'gu');
  const parts = [];
  let end = 0;
  for (const match of text.matchAll(pattern)) {
    parts.push(text.slice(end, match.index), <mark key={match.index}>{match[0]}</mark>);
    end = match.index + match[0].length;
  }
  return [...parts, text.slice(end)];
}

function StatuteDocument({ source }) {
  const articles = source.articles ?? [source];
  return <article className="legal-citation-paper legal-statute" aria-label="法条原文">
    <h3>{source.title || source.name}</h3>
    {articles.map((article,index) => <section key={index}>
      {article.location && <h4>{article.location}</h4>}
      {article.level || article.date || article.publication ? <p>{[
        article.level, article.date && article.date + ' 施行', article.publication,
      ].filter(Boolean).join(' · ')}</p> : null}
      {article.text && <p className="legal-citation-text">{article.text}</p>}
    </section>)}
    {source.excerpt && source.excerpt !== source.text && <>
      {source.id && !source.text && <h4>检索摘要</h4>}
      <blockquote className="legal-citation-text">{source.excerpt}</blockquote>
    </>}
    {!source.articles?.length && !source.text && !source.excerpt && <p>暂无可显示的条文。</p>}
  </article>;
}

function CaseDocument({ source }) {
  const fields = [
    ['案号',source.caseNumber || source.location], ['审理法院',source.court],
    ['裁判日期',source.date], ['效力层级',source.level],
  ];
  const text = source.text || source.excerpt;
  return <article className="legal-citation-paper legal-case" aria-label="类案原文">
    <h3>{source.title || source.name}</h3>
    {source.documentType && <p className="legal-case-type">{source.documentType}</p>}
    <dl className="legal-case-facts">{fields.map(([label,value]) =>
      <div key={label}><dt>{label}</dt><dd>{value || '未提供'}</dd></div>)}</dl>
    {source.id && !source.text && source.excerpt && <h4>检索摘要</h4>}
    {text ? <blockquote className="legal-case-excerpt legal-citation-text">{highlighted(text,source.highlights)}</blockquote>
      : <p>暂无原文摘录。</p>}
    {source.match && <p className="legal-case-match"><span>{source.match.label}</span>{source.match.reason}</p>}
  </article>;
}

export function LegalCitationDocument({ kind, source }) {
  return kind === 'statute' ? <StatuteDocument source={source} /> : <CaseDocument source={source} />;
}
