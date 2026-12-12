import { useEffect, useState } from 'react';
import { Button, Sheet } from '../../components/ui/primitives.jsx';
import { runLegalJob } from '../../services/local-api/workspace.mjs';
import { LegalCitationDocument } from './LegalCitationDocument.jsx';
import { citationKind, legalReviewTypes, legalSourceKey } from './legal-review.mjs';

export function Citation({ source, materials = [], close, locate, cache }) {
  const material = materials.find(row => row.id === source.material);
  const regions = material?.regions ?? [];
  const kind = citationKind(source);
  const remote = Boolean(kind && source.id);
  const key = legalSourceKey(source);
  const [detail, setDetail] = useState(() => remote ? cache.current.get(key) : undefined);
  const [failure, setFailure] = useState('');
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!remote) return;
    const cached = cache.current.get(key);
    if (cached) { setDetail(cached); return; }
    let active = true;
    setFailure('');
    void runLegalJob('startLegalDetail', { source }, { active:() => active }).then(result => {
      if (!active || !result) return;
      if (!result.detail) { setFailure(result.message || '暂未取得原文。'); return; }
      cache.current.set(key, result.detail);
      setDetail(result.detail);
    }).catch(error => {
      if (active) setFailure(error?.message || String(error));
    });
    return () => { active = false; };
  }, [remote, source, key, cache, attempt]);
  const visible = detail ? { ...source, ...detail } : source;
  const title = visible.name || source.name;
  const metadata = [material ? '案件材料' : legalReviewTypes[kind]?.sourceLabel || '引用来源',
    visible.location || visible.loc].filter(Boolean);
  return <Sheet title={title} close={close} className={`source-panel citation-preview${kind ? ' legal-citation-preview' : ''}`}>
    <header className="source-panel-header">
      <div><h2>{title}</h2><p>{metadata.join(' · ')}</p></div>
      {kind ? <Button small kind="text" onClick={close} aria-label="关闭">×</Button> : <Button small onClick={close}>关闭</Button>}
    </header>
    <div className="source-panel-scroll">
      {material && <section className="citation-context" aria-label="材料摘录">
        {regions.map(region => <p key={region.id}>{region.id === source.region ? <mark>{region.text}</mark> : region.text}</p>)}
      </section>}
      {remote && !detail && !failure && <p role="status">正在获取原文…</p>}
      {failure && <p role="alert">{failure} <Button small onClick={() => setAttempt(value => value + 1)}>重试</Button></p>}
      {kind ? <LegalCitationDocument kind={kind} source={visible} /> :
        visible.text && <section className="citation-quote"><h3>原文摘录</h3><p className="citation-text">{visible.text}</p></section>}
      {kind && visible.url && <a href={visible.url} target="_blank" rel="noreferrer">查看来源网页</a>}
    </div>
    {material && <footer className="source-panel-footer"><Button onClick={() => { close(); locate(source); }}>打开证据源</Button></footer>}
  </Sheet>;
}
