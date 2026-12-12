import { useId, useRef, useState } from 'react';
import { Button, Modal, Sheet } from '../../components/ui/primitives.jsx';
import { OriginalMaterial } from '../materials/OriginalMaterial.jsx';
import { cases, sampleReviewDetails, statutes } from '../../services/local-api/samples.mjs';
import { regionList } from '../../services/local-api/mock.mjs';
import { materialRegionLocation } from '../../services/local-api/review-rules.mjs';
import { legalChunkId, legalCitationMetadata, legalSearchState, legalSourceKey, legalSourcesForChunk, reviewSourceKind } from './legal-review.mjs';
import { reviewDetails } from './review-details.mjs';

const sourceTypes = { material:'案件材料', statute:'法律法条', case:'案例' };

function SourcePicker({ label, selected, options, choose, disabled }) {
  const [open,setOpen] = useState(false);
  const [query,setQuery] = useState('');
  const button = useRef(null);
  const listId = useId();
  const current = options.find(option => option.id === selected);
  const matches = options.filter(option => option.name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  return <div className="search-select review-source-picker" onBlur={event => {
    if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false);
  }} onKeyDown={event => {
    if (event.key === 'Escape' && open) {
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      button.current.focus();
    }
  }}>
    <button type="button" ref={button} className="search-select-trigger" aria-label={label} aria-expanded={open}
      aria-controls={listId} disabled={disabled || !options.length} onClick={() => { setQuery(''); setOpen(!open); }}>
      <span>{current?.name || (options.length ? '请选择' : '暂无已上传材料')}</span><i className="search-select-arrow" aria-hidden="true" />
    </button>
    {open && <div id={listId} className="review-source-options">
      <input aria-label={`搜索${label}`} placeholder={`搜索${label}`} value={query} autoFocus onChange={event => setQuery(event.target.value)} />
      <ul>{matches.map(option => <li key={option.id}>
        <button type="button" aria-current={selected === option.id ? 'true' : undefined} onClick={() => {
          choose(option.id);
          setOpen(false);
          button.current.focus();
        }}>{option.name}</button>
      </li>)}</ul>
      {!matches.length && <p role="status">未找到匹配的出处。</p>}
    </div>}
  </div>;
}

function MaterialSelection({ material, picked, pick, supplement, disabled }) {
  const [draft,setDraft] = useState('');
  const [preview,setPreview] = useState(false);
  function chooseText(event) {
    const root = event.currentTarget;
    const selection = root.ownerDocument.getSelection();
    if (!selection?.rangeCount || selection.isCollapsed) return;
    const range = selection.getRangeAt(0);
    if (!root.contains(range.startContainer) || !root.contains(range.endContainer)) return;
    const parts = Array.from(root.querySelectorAll('p[data-region]')).flatMap((node) => {
      if (!range.intersectsNode(node)) return [];
      const part = root.ownerDocument.createRange();
      part.selectNodeContents(node);
      if (node.contains(range.startContainer)) part.setStart(range.startContainer,range.startOffset);
      if (node.contains(range.endContainer)) part.setEnd(range.endContainer,range.endOffset);
      const text = part.toString();
      return text.trim() ? [{ id:node.dataset.region, text }] : [];
    });
    if (parts.length) pick(parts);
  }
  const regions = material.regions.filter(region => region.text.trim());
  return <section className="source-reference-preview" aria-label="可选原文">
    <b>{material.name}</b>
    {regions.length ? <>
      <p>可选原文</p>
      <p>拖选拟关联的原文段落。选中后可在下方核对位置和摘录。</p>
      <div className="source-selectable-copy" onPointerUp={chooseText} onKeyUp={chooseText}>
        {regions.map((region,index) => {
          const location = materialRegionLocation(region,index);
          return <div key={region.id} data-picked={picked.some(part => part.id === region.id) || undefined}>
            <small>{location}</small><p data-region={region.id}>{region.text}</p>
            <button type="button" className="review-select-region" disabled={disabled} onClick={() => {
              pick(picked.some(part => part.id === region.id) ? picked.filter(part => part.id !== region.id)
                : [...picked,{ id:region.id, text:region.text }]);
            }}>{picked.some(part => part.id === region.id) ? '取消选择' : '选择'}{location}</button>
          </div>;
        })}
      </div>
    </> : <p>暂无可选文本。可打开原文件并补录准确的摘录后关联。</p>}
    {material.file && <details onToggle={event => setPreview(event.currentTarget.open)}>
      <summary>预览原文件</summary>
      {preview && <OriginalMaterial file={material.file} />}
    </details>}
    {!regions.length && <div className="source-supplement">
      <label>补录原文<textarea rows={5} value={draft} disabled={disabled} onChange={event => setDraft(event.target.value)} /></label>
      <Button type="button" small disabled={disabled || !draft.trim()} onClick={() => supplement(material.id,regionList(draft),draft)}>保存补录</Button>
    </div>}
  </section>;
}

export function SourceSheet({ doc, item, materials, close, submit, replaceIndex, retryLegal, supplement }) {
  const info = reviewDetails(item,null,sampleReviewDetails(doc,item));
  const prior = info.sources[replaceIndex];
  const [type,setType] = useState(() => prior ? reviewSourceKind(prior,item) : 'material');
  const [selected,setSelected] = useState(() => prior?.material || (prior ? 'current' : ''));
  const [picked,setPicked] = useState([]);
  const [name,setName] = useState('');
  const [location,setLocation] = useState('');
  const [quote,setQuote] = useState('');
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState('');
  const material = type === 'material' ? materials.find(row => row.id === selected) : undefined;
  const chunkId = legalChunkId(item);
  const entry = doc.legalSources?.[chunkId]?.[type];
  const unfinishedStatute = entry?.articles?.some(article => ['empty','failed','paused'].includes(article.state));
  const canRetryLegal = !doc.run && doc.chunks?.length > 0 &&
    (unfinishedStatute || ['failed','disabled','interrupted'].includes(doc.legalStatus));
  const candidates = legalSourcesForChunk(doc,chunkId,type).map(source => ({
    id:legalSourceKey(source),
    name:[source.name, ...legalCitationMetadata(source,type)].filter(Boolean).join(' · '), source,
  }));
  const demoOptions = doc.id.startsWith('sample-doc-') ? (type === 'statute' ? statutes : cases)
    .map(name => ({ id:name, name })) : [];
  const values = type === 'material' ? materials.map(row => ({ id:row.id, name:row.name }))
    : [...(prior && reviewSourceKind(prior,item) === type ? [{ id:'current',name:prior.name,source:prior }] : []),
      ...candidates, ...demoOptions, { id:'manual',name:type === 'statute' ? '手动填写法条' : '手动填写案例' }];
  const option = values.find(row => row.id === selected);
  const legalSource = option?.source;
  const regions = material?.regions.map((region,index) => ({ ...region, position:materialRegionLocation(region,index) }))
    .filter(region => picked.some(part => part.id === region.id && region.text.includes(part.text))) ?? [];
  const materialExcerpt = regions.map(region => picked.find(part => part.id === region.id).text).join('\n');
  const positions = [...new Set(regions.map(region => region.position))];
  const materialLocation = positions.length > 1 ? positions[0] + ' 至 ' + positions.at(-1) : positions[0];
  const sourceName = material?.name || legalSource?.name || (selected === 'manual' ? name.trim() : option?.name);
  const sourceLocation = materialLocation || (legalSource?.location || legalSource?.loc || location.trim());
  const excerpt = materialExcerpt || (legalSource?.excerpt || legalSource?.text || quote.trim());
  const canSave = Boolean(sourceName && sourceLocation && excerpt && (material ? regions.length === picked.length : option));
  const title = prior ? '更换关联出处' : '新增关联出处';

  function choose(id) {
    setSelected(id);
    setPicked([]);
    setName('');
    setLocation('');
    setQuote('');
    setError('');
  }
  async function save() {
    if (!canSave || busy) return;
    setBusy(true);
    setError('');
    const source = material ? { name:sourceName, location:sourceLocation, material:material.id,
      region:regions[0].id, materialRegionIds:regions.map(region => region.id), parseRevision:material.parseRevision,
      text:regions.map(region => region.text).join('\n'), excerpt }
      : { ...legalSource, kind:type, name:sourceName, location:sourceLocation, text:excerpt, excerpt };
    try { await submit({ kind:'source', source, index:replaceIndex }); }
    catch (failure) { setError(failure?.message || String(failure)); }
    finally { setBusy(false); }
  }
  return <Sheet title={title} className="source-panel" close={() => { if (!busy) close(); }}>
    <header className="source-panel-header"><div><h2>{title}</h2><p>{info.position}</p></div><Button type="button" small disabled={busy} onClick={close}>关闭</Button></header>
    <div className="source-panel-scroll">
      <fieldset className="source-form-controls" disabled={busy}>
        <label>出处类型<select value={type} onChange={event => { setType(event.target.value); choose(''); }}>
          {Object.entries(sourceTypes).map(([id,label]) => <option key={id} value={id}>{label}</option>)}
        </select></label>
        <div className="source-control"><span>{type === 'material' ? '选择案件原材料' : '选择出处'}</span>
          <SourcePicker label={sourceTypes[type]} selected={selected} options={values} choose={choose} disabled={busy} />
        </div>
      </fieldset>
      {material && <MaterialSelection key={material.id} material={material} picked={picked} pick={setPicked} supplement={supplement} disabled={busy} />}
      {type !== 'material' && legalSource && <section className="source-reference-preview">
        <b>{sourceName}</b><p>{sourceLocation}</p><p>{excerpt}</p>
      </section>}
      {type !== 'material' && option && !legalSource && <fieldset className="source-supplement" disabled={busy}>
        {selected === 'manual' && <label>{type === 'statute' ? '法规名称' : '案号或案例标题'}<input value={name} onChange={event => setName(event.target.value)} /></label>}
        <label>原文位置<input value={location} placeholder="如条款、页码或裁判要旨" onChange={event => setLocation(event.target.value)} /></label>
        <label>原文摘录<textarea rows={5} value={quote} onChange={event => setQuote(event.target.value)} /></label>
      </fieldset>}
      {entry?.articles?.length > 0 && <ul className="review-meta" aria-label="逐条检索状态">
        {entry.articles.map(article => <li key={article.key}>
          《{article.regulation}》{article.article}
          {article.references.some(reference => reference !== article.article) && <>（原文 {article.references.join('、')}）</>}
          {' · '}{article.state === 'ready' ? '已命中' : legalSearchState(doc,article)}
        </li>)}
      </ul>}
      {type !== 'material' && chunkId && (canRetryLegal || !selected && !legalSource && (doc.legalError || !candidates.length)) &&
        <p className="review-meta" role="status">{doc.legalError || legalSearchState(doc,entry)}
          {canRetryLegal && <Button type="button" small kind="text" onClick={retryLegal}>继续检索法源</Button>}
        </p>}
      {materialExcerpt && <div className="source-selection-summary" role="status"><b>已选原文 · {materialLocation}</b><p>{materialExcerpt}</p></div>}
      {error && <p role="alert" className="material-error">{error}</p>}
    </div>
    <footer className="source-panel-footer"><Button type="button" onClick={close} disabled={busy}>取消</Button>
      <Button type="button" kind="primary" disabled={!canSave || busy} onClick={save}>{busy ? '正在保存…' : '确认关联'}</Button></footer>
  </Sheet>;
}

export function ReviewModal({ kind, item, close, submit }) {
  const omission = kind === 'omit';
  const title = omission ? '补写缺失要素' : '手写批注';
  const [value, setValue] = useState(omission ? '' : item.note || '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const canSave = !omission || Boolean(value.trim());
  const quote = omission || item.kind === 'coverage' || (item.kind === 'omission' && !item.inserted) ? '' : item.text || item.quote;

  async function save(event) {
    event.preventDefault();
    if (!canSave || busy) return;
    setBusy(true);
    setError('');
    try { await submit({ kind, reason:value.trim() }); }
    catch (failure) { setError(failure?.message || String(failure)); }
    finally { setBusy(false); }
  }

  return <Modal open close={() => { if (!busy) close(); }} title={title} className="review-note-dialog">
    <form onSubmit={save}>
      <header><h2>{title}</h2><p>{omission ? '保存后自动复核此处，原批注随内容变更清除。' : '批注会随当前文书导出到 Word。'}</p></header>
      <div className="review-note-content">
        {quote && <details><summary>查看原文</summary><p>{quote}</p></details>}
        <label><span>{omission ? '补写内容' : '批注内容'}</span><textarea autoFocus disabled={busy} value={value} onChange={event => setValue(event.target.value)} /></label>
        {error && <p role="alert" className="material-error">{error}</p>}
      </div>
      <footer><Button type="button" disabled={busy} onClick={close}>取消</Button>
        <Button kind="primary" disabled={!canSave || busy}>{busy ? '正在保存…' : omission ? '保存并重核' : '保存批注'}</Button></footer>
    </form>
  </Modal>;
}
