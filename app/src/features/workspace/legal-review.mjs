export const legalReviewTypes = {
  statute:{ label:'法条', itemLabel:'法条引用', type:'E-LAW', sourceLabel:'法律法条' },
  case:{ label:'类案', itemLabel:'案例引用', type:'E-CASE', sourceLabel:'案例' },
};

const legalStates = {
  running:'正在检索', empty:'暂无命中', disabled:'未配置在线法源', failed:'检索失败',
  skipped:'缺少查询条件', paused:'检索已暂停', interrupted:'上次检索已中断', unknown:'请求状态待核对',
};

export function itemLegalKind(item) {
  const name = item.field || item.label;
  return Object.keys(legalReviewTypes).find(key => {
    const entry = legalReviewTypes[key];
    return item.type === entry.type || name === entry.itemLabel || (key === 'case' && name === '类案引用');
  });
}

export function citationKind(source) {
  if (source.material) return undefined;
  return Object.hasOwn(legalReviewTypes, source.kind) ? source.kind : undefined;
}

export function legalCitationMetadata(source, kind) {
  if (kind === 'statute') return [source.location, source.level, source.date && source.date + ' 施行'].filter(Boolean);
  return [source.location, source.court, source.date, source.level].filter(Boolean);
}

export function legalSourceKey(source) {
  return JSON.stringify([source.kind, source.version || '', source.id || '',
    ...(source.id ? [] : [source.name, source.location || source.loc || ''])]);
}

export function legalChunkId(item) {
  // 正文分片的 ID 独立于 Docling 材料匹配的返回结果。
  return item.chunk?.id ?? item.chunkId;
}

export function legalSourcesForChunk(doc, chunkId, filter) {
  const entries = doc.legalSources?.[chunkId];
  if (!entries) return [];
  const sources = new Map();
  for (const kind of Object.keys(legalReviewTypes)) {
    if (filter && filter !== kind) continue;
    const entry = entries[kind];
    const hits = entry?.articles ? entry.articles.flatMap(article => article.sources ?? []) : entry?.sources ?? [];
    for (const hit of hits) {
      const source = hit.kind === kind ? hit : { ...hit, kind };
      sources.set(legalSourceKey(source), source);
    }
  }
  return [...sources.values()];
}

export function caseLegalSources(documents, confirmedSources) {
  const catalog = { statute:new Map(), case:new Map() };
  function collect(source) {
    const key = legalSourceKey(source);
    const entries = catalog[source.kind];
    if (!entries.has(key)) entries.set(key, { key, source, references:new Map() });
    return entries.get(key);
  }
  for (const doc of documents) {
    const hits = new Map();
    for (const chunk of doc.chunks ?? []) {
      hits.set(chunk.id, legalSourcesForChunk(doc,chunk.id).map(collect));
    }
    for (const item of doc.items) {
      const reference = { documentId:doc.id, documentTitle:doc.title, item };
      const key = JSON.stringify([doc.id,item.id]);
      for (const entry of hits.get(legalChunkId(item)) ?? []) entry.references.set(key, reference);
      for (const source of confirmedSources(doc,item)) {
        const kind = citationKind(source) || (!source.material && !source.kind && itemLegalKind(item));
        if (kind) collect(source.kind === kind ? source : { ...source, kind }).references.set(key, { ...reference, confirmed:true });
      }
    }
  }
  return { statute:[...catalog.statute.values()], case:[...catalog.case.values()] };
}

export function legalSearchState(doc, entry) {
  return entry?.message || legalStates[entry?.state || doc.legalStatus] || '待检索';
}

const sourceAliases = { l1:'material', l2:'statute', l3:'case' };

export function reviewSourceKind(source,item) {
  return citationKind(source) || (source.material ? 'material' : itemLegalKind(item) || 'material');
}

export function matchesReviewSource(item, sources, filter) {
  if (!filter) return true;
  if (sourceAliases[item.src] === filter ||
      item.requiredSources?.some(source => (sourceAliases[source] || source) === filter) ||
      sources.some(source => reviewSourceKind(source,item) === filter)) return true;
  return Boolean(item.elementChecks?.some(element => matchesReviewSource(element,element.sources ?? [],filter)) ||
    (item.requiredSources == null && itemLegalKind(item) === filter));
}
