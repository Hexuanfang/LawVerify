import './workspace-1207.css';
import { SelectionArea } from '../file-selection/SelectionArea.jsx';
import { documentCandidate } from '../file-selection/document-candidates.mjs';
import { useEffect, useRef, useState } from 'react';
import { Button, Modal } from '../../components/ui/primitives.jsx';
import { Topbar } from '../cases/Cases.jsx';
import { SuperDocView } from '../document-editor/SuperDocView.jsx';
import { numberReviewItems, orderReviewItems } from '../document-editor/review-boxes.mjs';
import { fileKey, supportsDocument, types, uniqueFiles } from '../../services/local-api/mock.mjs';
import { Review } from './Review.jsx';
import { legalSourceKey } from './legal-review.mjs';
import { reviewSummary } from './review-details.mjs';
import { Citation } from './Citation.jsx';

export function FileList({ materials, pick, selected, search = '' }) {
  const rows = materials.filter(material => material.name.toLowerCase().includes(search.trim().toLowerCase()));
  return <ul className="source-tree-list">{rows.map(material => <li className="source-file-row" key={material.id}>
    <button className={`mat-it material-button ${material.id === selected ? 'on' : ''}`} onClick={() => pick(material)}>
      <span className="fico l1">材</span><span className="source-file-text"><span className="mat-nm" title={material.name}>{material.name}</span></span>
    </button>
    {material.status === 'error' && <button className="source-supplement-trigger" onClick={() => pick(material, true)}>补充解析</button>}
  </li>)}</ul>;
}

export function Upload({ close, submit }) {
  const [rows, setRows] = useState([]);
  const [busy, setBusy] = useState(false);
  const [errors, setErrors] = useState([]);
  const valid = rows.length && rows.every(row => row.type && supportsDocument(row.file));
  function add(selection) {
    setRows(previous => {
      const existing = new Set(previous.map(row => fileKey(row.file)));
      const added = uniqueFiles(selection).filter(file => !existing.has(fileKey(file)));
      return [...previous, ...added.map(file => documentCandidate(file) || { file, type:'' })];
    });
    setErrors([]);
  }
  function remove(row) {
    setRows(previous => previous.filter(value => value !== row));
  }
  async function run(event) {
    event.preventDefault();
    if (!valid || busy) return;
    setBusy(true);
    try {
      const failures = await submit(rows);
      setErrors(failures);
    } finally {
      setBusy(false);
    }
  }
  return <Modal open close={() => { if (!busy) close(); }} title="上传待核验文书">
    <form className="fm-box ingest-upload-box" onSubmit={run}>
      <div className="fm-h"><b>上传待核验文书</b><Button type="button" kind="text" disabled={busy} onClick={close}>关闭</Button></div>
      <SelectionArea title="待核验文书" count={rows.length} accept=".docx,.txt,.md" onChoose={add} disabled={busy} />
      <ul className="ingest-docs">{rows.map((row,index) => <li key={index}>
        <span>{row.file.webkitRelativePath || row.file.name}{!supportsDocument(row.file) && <small role="alert"> 格式暂不支持</small>}</span>
        <select aria-label={`文书类型 ${row.file.name}`} disabled={busy} value={row.type} onChange={event => setRows(previous => previous.map((other,i) => i === index ? { ...other, type:event.target.value } : other))}>
          <option value="">选择文书类型</option>{types.map(type => <option key={type}>{type}</option>)}
        </select>
        <Button type="button" kind="text" disabled={busy} onClick={() => remove(row)}>移除</Button>
      </li>)}</ul>
      {errors.length > 0 && <ul role="alert">{errors.map(error => <li key={error}>{error}</li>)}</ul>}
      <footer className="fm-ft"><Button kind="primary" disabled={!valid || busy}>{busy ? '正在读取文书' : '上传并开始核验'}</Button></footer>
    </form>
  </Modal>;
}

export function Workspace({ caseFile, doc, home, openDoc, upload, materials, filter, setFilter, item, detail, report, action, locate, rerun, editorStatus, editDocument, author,
  difference, focusRequest, legalCache }) {
  const nav = useRef(null);
  const [openedCitation, setCitation] = useState(null);
  const citation = openedCitation?.documentId === doc?.id && openedCitation?.version === doc?.docVersion ? openedCitation?.source : null;
  const [pageInfo, setPageInfo] = useState(null);
  const pageLayout = pageInfo?.id === doc?.id ? pageInfo : null;
  const numbered = doc ? numberReviewItems(doc).items : [];
  const ordered = orderReviewItems(numbered, pageLayout?.positions);
  const reviewNumbers = Object.fromEntries(numbered.map(issue => [issue.id, issue.reviewNumber]));
  useEffect(() => {
    nav.current?.querySelector('[aria-current]')?.scrollIntoView({ block:'nearest', inline:'nearest' });
  }, [doc?.id]);
  function changeDocument(id) {
    setPageInfo(null);
    openDoc(id);
  }
  function pickFromDocument(id) {
    if (id && filter) setFilter('');
    detail(id);
  }
  return <div id="pg-ws" className="page active">
    <Topbar caseFile={caseFile} home={home} />
    <div className="ws mvp-workspace p0-workspace workspace-1207">
      <main className="pane-c">
        <div className="ctool mvp-document-bar review-workspace-documents">
          <Button small className="source-manage-mat" onClick={materials}><svg aria-hidden="true" width="16" height="16"
            viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7">
            <path d="M3.5 7.5h6l2 2H20a1 1 0 0 1 1 1v7.75a1.25 1.25 0 0 1-1.25 1.25H4.25A1.25 1.25 0 0 1 3 18.25V8a.5.5 0 0 1 .5-.5Z" />
            <path d="M6 7.5v-3h8l3 3v2m-3-5v3h3" />
          </svg>证据源</Button>
          {!doc ? <span>待核验文书</span> : <div className="document-tools">
          <div className="document-tabs"><nav ref={nav} aria-label="案件文书">{caseFile.documents.map(value => {
            const { blocking, busy, tone } = reviewSummary(value);
            return <button key={value.id} type="button" aria-current={value.id === doc.id ? 'page' : undefined} onClick={() => changeDocument(value.id)}>
              {tone && <i aria-hidden="true" className={`tab-dot ${tone}`} />}<span title={value.title}>{value.title}</span>
              {blocking > 0 && <b className="tab-n" aria-label={`${blocking} 项红灯`}>{blocking}</b>}
              {(busy || value.phase === 'awaiting') && <small className="p0-doc-status">{value.phase === 'awaiting' ? '待核验' : '核验中'}</small>}
            </button>;
          })}</nav>
            {caseFile.documents.length > 3 && <div className="document-tab-controls">
              <button type="button" aria-label="向左浏览文书" onClick={() => nav.current.scrollBy({ left:-nav.current.clientWidth * .75, behavior:'smooth' })}>‹</button>
              <button type="button" aria-label="向右浏览文书" onClick={() => nav.current.scrollBy({ left:nav.current.clientWidth * .75, behavior:'smooth' })}>›</button>
            </div>}
          </div>
          <div className="document-actions"><Button small className="doc-act" onClick={upload} data-surface-focus>＋ 上传文书</Button></div>
        </div>}</div>
        {doc ? <SuperDocView key={doc.id} document={doc} active={item} difference={difference} focusRequest={focusRequest}
          onPick={pickFromDocument} onPickNote={pickFromDocument} onStatus={editorStatus} onEdit={editDocument}
          onPageInfo={setPageInfo} reviewNumbers={reviewNumbers} author={author} onRerun={rerun} />
          : <div className="empty-doc"><b>上传文书，开始核验</b><p>可选择一份或多份文书，并逐份确认类型。</p>
            <Button kind="primary" onClick={upload} data-surface-focus>上传文书</Button></div>}
      </main>
      <Review key={doc?.id} doc={doc} item={item} ordered={ordered} numbers={reviewNumbers} pages={pageLayout?.pages}
        filter={filter} setFilter={setFilter} detail={detail} report={report} action={action}
        difference={difference} focusRequest={focusRequest}
        locate={source => source.material && source.region && caseFile.materials.some(row => row.id === source.material)
          ? locate(source) : setCitation({ source, documentId:doc?.id, version:doc?.docVersion })} />
    </div>
    {citation && <Citation key={legalSourceKey(citation)} source={citation} cache={legalCache}
      materials={caseFile.materials} close={() => setCitation(null)} locate={locate} />}
  </div>;
}
