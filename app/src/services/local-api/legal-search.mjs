const reusableStates = ['ready', 'empty', 'unknown'];

function legacyArticleKey(entry) {
  const { regulation_name:law, keyword:article, query_text:text } = entry.query ?? {};
  if (entry.tool === 'yuandian_search_legal_articles' && law && article) {
    return `《${law}》${article}`;
  }
  if (entry.tool === 'search_law_articles' && text?.startsWith('《')) return text;
  return '';
}

export function prepareLegalSearch(baseline, chunks) {
  const retained = {};
  const completed = {};
  const reusable = new Map();
  function keepArticle(key, entry) {
    const rank = reusableStates.indexOf(entry.state);
    if (!key || rank < 0 || entry.state === 'empty') return;
    const previous = reusable.get(key);
    if (!previous || rank < reusableStates.indexOf(previous.state)) reusable.set(key, entry);
  }
  for (const chunk of chunks) {
    const previous = baseline.chunks?.[chunk.id - 1];
    if (!previous || previous.id !== chunk.id || previous.text !== chunk.text ||
        previous.start !== chunk.start || previous.end !== chunk.end) continue;
    for (const [kind, result] of Object.entries(baseline.legalSources?.[chunk.id] ?? {})) {
      if (kind === 'statute' && result.articles) {
        (retained[chunk.id] ??= {})[kind] = result;
        for (const article of result.articles) keepArticle(article.key, article);
      } else if (reusableStates.includes(result.state) || kind === 'case' && result.state === 'skipped') {
        (retained[chunk.id] ??= {})[kind] = result;
        (completed[chunk.id] ??= {})[kind] = true;
        if (kind === 'statute') keepArticle(legacyArticleKey(result), result);
      }
    }
  }
  const completedArticles = [...reusable.keys()].sort((a, b) =>
    reusableStates.indexOf(reusable.get(a).state) - reusableStates.indexOf(reusable.get(b).state));
  return { retained, completed, completedArticles, reusable };
}

function statuteState(articles) {
  return ['running', 'unknown', 'failed', 'paused', 'ready']
    .find(state => articles.some(article => article.state === state)) ?? 'empty';
}

export function mergeLegalSearchUpdates(previous, updates, reusable) {
  const sources = { ...previous };
  for (const { chunkId, kind, articles, articleKey, ...result } of updates) {
    const chunk = sources[chunkId] ?? {};
    let entry = { chunkId, kind, ...result };
    if (articles) {
      const planned = articles.map(({ reuseKey, ...citation }) => {
        if (!reuseKey) return { ...citation, state:'running' };
        const { state, message, sources, tool, query, requestId, checkedAt } = reusable.get(reuseKey);
        return { ...citation, state, message, sources, tool, query, requestId, checkedAt };
      });
      entry = { ...entry, articles:planned, state:statuteState(planned) };
    } else if (articleKey) {
      const updated = chunk[kind].articles.map(article => article.key === articleKey ? { ...article, ...result } : article);
      entry = { chunkId, kind, articles:updated, state:statuteState(updated) };
    }
    sources[chunkId] = { ...chunk, [kind]:entry };
  }
  return sources;
}
