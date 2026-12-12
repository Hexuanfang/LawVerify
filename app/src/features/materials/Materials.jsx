import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Button, Tabs, UnsavedAlert } from '../../components/ui/primitives.jsx';
import { Topbar } from '../cases/Cases.jsx';
import { FileList } from '../workspace/Workspace.jsx';
import { Citation } from '../workspace/Citation.jsx';
import { OriginalMaterial } from './OriginalMaterial.jsx';
import { MarkdownReading } from './MarkdownReading.jsx';
import { alignedRegionLayout, mapAlignedOffset } from './aligned-region-layout.mjs';
import { sampleReviewDetails } from '../../services/local-api/samples.mjs';
import './materials-1207.css';
import { isRed, isYellow, linkedReviewSources, regionList } from '../../services/local-api/mock.mjs';
import { reviewDetails, reviewType } from '../workspace/review-details.mjs';
import { caseLegalSources, legalCitationMetadata, legalSearchState } from '../workspace/legal-review.mjs';

function sourceAnchor(file, region) {
  if (!file) return null;
  if (Number.isInteger(region.sourceLine) && region.sourceLine >= 0 && !/\.(md|markdown)$/i.test(file.name)) {
    return { kind:'line', index:region.sourceLine };
  }
  const pdf = file.type === 'application/pdf' || /\.pdf$/i.test(file.name);
  const image = file.type?.startsWith('image/') || /\.(png|jpe?g|webp)$/i.test(file.name);
  if (!pdf && !image) return null;
  const { page, box, boxes } = region.locator || {};
  if (!Number.isSafeInteger(page) || page < 1) return null;
  const valid = value => Array.isArray(value) && value.length === 4 && value.every(n => Number.isFinite(n) && n >= 0 && n <= 1)
    && value[0] < value[2] && value[1] < value[3];
  const lineBoxes = Array.isArray(boxes) ? boxes.filter(valid) : [];
  if (image && !lineBoxes.length && !valid(box)) return null;
  return { kind:pdf ? 'pdf' : 'image', page, box:valid(box) ? box : undefined, boxes:lineBoxes };
}

function ReadingRegions({ material, target, locate, reading }) {
  if (!material?.regions.length) return <p className="material-original-unavailable">暂无可读解析文本。</p>;
  return <section className={reading ? 'material-reading' : 'material-ocr-unplaced'} aria-label={reading ? '阅读视图' : '文本区域'}>
    {material.regions.map(region => {
      const anchor = sourceAnchor(material.file, region);
      return <div key={region.id} id={`region-${region.id}`} className="material-ocr-unplaced-row material-reading-block"
        data-selected={target === region.id}>
        {anchor && <Button small className="material-locate" onClick={() => locate(anchor)}>定位原件</Button>}
        {!reading && <small>{anchor?.kind === 'pdf' ? `第 ${anchor.page} 页` : anchor?.kind === 'line' ? `第 ${anchor.index + 1} 行` : '文本摘录'}</small>}
        <p onClick={anchor ? () => { if (!window.getSelection()?.toString()) locate(anchor); } : undefined}>{region.text}</p>
      </div>;
    })}
  </section>;
}

function parsedDraft(material) {
  return material?.readingMarkdown ?? (material?.regions.map(region => region.text).join('\n\n') || '');
}

const categories = [['l1','案件材料'],['l2','法条'],['l3','类案']];
const statusGroups = [['red','红灯',isRed],['yellow','黄灯',isYellow],['green','绿灯',issue => ['pass','note'].includes(issue.status)]];

function LegalEvidence({ entry, label, emptyText, open, jump }) {
  if (!entry) return <section className="material-legal-1207"><h2>{label}</h2><p role="status">{emptyText}</p></section>;
  const { source, references } = entry;
  const metadata = legalCitationMetadata({ ...source, location:source.location || source.loc },source.kind);
  return <article className="material-legal-1207">
    <header><div><h2>{source.name}</h2>{metadata.length > 0 && <p>{metadata.join(' · ')}</p>}</div>
      <Button small aria-haspopup="dialog" data-surface-focus onClick={open}>预览出处</Button>
    </header>
    <section aria-label={label + '摘录'}><h3>{source.kind === 'statute' ? '条文摘录' : '案例摘录'}</h3>
      <p className="material-legal-excerpt">{source.excerpt || source.text || '暂无可显示的摘录。'}</p>
    </section>
    <section aria-label="关联文书"><h3>关联文书 <small>{references.size} 处</small></h3>
      <ul>{[...references].map(([key,{documentId,documentTitle,item,confirmed}]) => <li key={key}>
        <Button small kind="text" onClick={() => jump(documentId,item.id)}>{documentTitle} · {
          item.reviewNumber ? `核验块 ${item.reviewNumber}` : reviewDetails(item).position}</Button>
        <span className="review-meta">{confirmed ? '已关联出处' : '待复核'}</span>
        {(item.text || item.quote) && <blockquote>{item.text || item.quote}</blockquote>}
        {item.reason && <p>{item.reason}</p>}
      </li>)}</ul>
    </section>
  </article>;
}

export function Materials({ caseFile, selected, target, initialEdit, choose, supplement, back, home, commit, jump, retry, legalCache }) {
  const material = caseFile.materials.find(row => row.id === selected) || caseFile.materials[0];
  const sourcePane = useRef(null);
  const textPane = useRef(null);
  const alignedText = useRef(null);
  const alignedPoints = useRef([]);
  const syncedScroll = useRef(new WeakMap());
  const [kind,setKind] = useState('l1');
  const [legal,setLegal] = useState(null);
  const [legalDrawer,setLegalDrawer] = useState(null);
  const [search,setSearch] = useState('');
  const [editing,setEditing] = useState(initialEdit);
  const [draft,setDraft] = useState(() => parsedDraft(material));
  const [reading,setReading] = useState(!target || !!material?.regions.some(region => region.id === target && sourceAnchor(material.file, region)?.kind === 'image'));
  const [location,setLocation] = useState(null);
  const [height,setHeight] = useState(0);
  const [summary,setSummary] = useState(false);
  const [confirm,setConfirm] = useState(null);
  const [links,setLinks] = useState('');
  const [activeRegion,setActiveRegion] = useState(target);
  const [inlineId,setInlineId] = useState('');
  const [fileError,setFileError] = useState('');
  const references = material ? caseFile.documents.flatMap(doc => doc.items.flatMap(item => {
    const sources = linkedReviewSources(item).filter(source => source.material === material.id);
    return sources.length ? [{ doc,item,sources }] : [];
  })) : [];
  const markers = useMemo(() => (material?.regions ?? []).flatMap(region => {
    const anchor = sourceAnchor(material?.file, region);
    const box = anchor?.kind === 'image' && (anchor.box ?? anchor.boxes[0]);
    return box ? [{ id:region.id, label:region.label || region.text, box }] : [];
  }).sort((a,b) => a.box[1]-b.box[1] || a.box[0]-b.box[0]), [material]);
  const positioned = markers.length > 0;
  const aligned = positioned && reading && !editing;
  const targetRegion = material?.regions.find(region => region.id === target);
  const targetAnchor = targetRegion ? sourceAnchor(material.file, targetRegion) : null;
  const catalog = useMemo(() => caseLegalSources(caseFile.documents, (doc,item) =>
    reviewDetails(item,null,sampleReviewDetails(doc,item)).sources), [caseFile.documents]);
  const lists = { l2:catalog.statute, l3:catalog.case };
  const totals = { l1:caseFile.materials.length, l2:lists.l2.length, l3:lists.l3.length };
  const legalSelection = lists[kind]?.find(entry => entry.key === legal) ?? lists[kind]?.[0];
  const legalStatus = ['running','failed','disabled','interrupted','paused','unknown']
    .find(status => caseFile.documents.some(doc => doc.legalStatus === status));

  useLayoutEffect(() => {
    const section = alignedText.current;
    if (!section) return;
    const rows = Array.from(section.children);
    function measureRows() {
      const heights = rows.map(row => row.getBoundingClientRect().height);
      const { points, height:contentHeight } = alignedRegionLayout(markers, height, heights, 4);
      alignedPoints.current = points;
      rows.forEach((row,index) => { row.style.top = `${points[index].text}px`; });
      section.style.height = `${contentHeight}px`;
    }
    function placeRows() {
      const width = section.clientWidth;
      measureRows();
      // 滚动条占宽后，文字可能重新换行，首帧按新的行高定位。
      if (section.clientWidth !== width) measureRows();
    }
    section.style.height = `${height}px`;
    placeRows();
    const observer = new ResizeObserver(placeRows);
    rows.forEach(row => observer.observe(row));
    return () => { observer.disconnect(); alignedPoints.current = []; };
  }, [aligned, height, markers]);

  useEffect(() => {
    if (!target) return;
    reveal(textPane.current, document.getElementById('region-' + target));
    if (aligned) reveal(sourcePane.current, imageMarker(target));
  }, [target, material?.id, reading, editing, aligned, height]);
  function leave(next) { if (editing) setConfirm(() => next); else next(); }
  function edit() { setDraft(parsedDraft(material)); setEditing(true); }
  function save() {
    const regions = regionList(draft);
    if (!regions.length) return;
    commit(material.id, regions, draft);
    setLocation(null);
    setReading(true);
    setEditing(false);
  }
  function locate(anchor) { setLocation({ materialId: material.id, anchor }); }
  function pick(row, startEdit) {
    leave(() => {
      if (startEdit && retry) void retry(row);
      else choose(row.id, !!startEdit);
      setEditing(!!startEdit && !retry);
      setDraft(parsedDraft(row));
      setLocation(null);
      setActiveRegion(null);
      setInlineId('');
      setSummary(false);
      setLinks('');
      setFileError('');
      if (material?.id !== row.id) setHeight(0);
      if (sourcePane.current) sourcePane.current.scrollTop = 0;
      if (textPane.current) textPane.current.scrollTop = 0;
    });
  }
  function changeKind(next) {
    leave(() => {
      setKind(next);
      setSearch('');
      setLegal(null);
      setLegalDrawer(null);
      setEditing(false);
    });
  }
  function jumpRegion(id, fromImage) {
    setActiveRegion(id);
    if (fromImage) {
      if (!editing) reveal(textPane.current, document.getElementById('region-' + id));
    } else {
      reveal(sourcePane.current, imageMarker(id));
    }
  }
  function imageMarker(id) {
    const index = markers.findIndex(marker => marker.id === id);
    return sourcePane.current?.querySelectorAll('.material-region-marker')[index];
  }
  function setPaneScroll(pane, top) {
    const previous = pane.scrollTop;
    pane.scrollTop = top;
    if (Math.abs(previous-pane.scrollTop) > 1) syncedScroll.current.set(pane,pane.scrollTop);
  }
  function reveal(pane, row) {
    if (!pane || !row) return;
    const viewport = pane.getBoundingClientRect();
    const bounds = row.getBoundingClientRect();
    if (bounds.top < viewport.top || bounds.height > pane.clientHeight) {
      setPaneScroll(pane,pane.scrollTop + bounds.top - viewport.top - 4);
    } else if (bounds.bottom > viewport.bottom) {
      setPaneScroll(pane,pane.scrollTop + bounds.bottom - viewport.bottom + 4);
    }
  }
  function sync(event, from) {
    const pane = event.currentTarget;
    const syncedTop = syncedScroll.current.get(pane);
    syncedScroll.current.delete(pane);
    if (!aligned || !alignedPoints.current.length || (syncedTop != null && Math.abs(pane.scrollTop-syncedTop) <= 1)) return;
    const image = sourcePane.current?.querySelector('.material-positioned-image');
    const text = alignedText.current;
    if (!image || !text) return;
    const other = from === 'source' ? textPane.current : sourcePane.current;
    const origin = (from === 'source' ? image : text).getBoundingClientRect().top;
    const otherOrigin = (from === 'source' ? text : image).getBoundingClientRect().top;
    const focus = pane.getBoundingClientRect().top + pane.clientHeight / 3;
    const otherFocus = other.getBoundingClientRect().top + other.clientHeight / 3;
    const offset = mapAlignedOffset(alignedPoints.current, focus-origin, from, from === 'source' ? 'text' : 'source');
    setPaneScroll(other,other.scrollTop + otherOrigin + offset - otherFocus);
  }
  function saveInline(region, value) {
    setInlineId('');
    const text = value.trim();
    if (!text || text === region.text) return;
    commit(material.id, material.regions.map(row => row === region ? { ...row, text } : row), null);
  }
  async function downloadOriginal(file) {
    try {
      const blob = await asBrowserFile(file);
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = blob.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setFileError('无法读取原文件。');
    }
  }

  return <div id="pg-materials" className="page active">
    <Topbar caseFile={caseFile} home={() => leave(home)}><Button small className="material-return" onClick={() => leave(back)}>返回核验界面</Button></Topbar>
    <div className="material-workbench material-1207">
      <aside className="pane-l" aria-label="证据源">
        <Tabs.Root className="source-tab-root" value={kind} onValueChange={changeKind}>
          <div className="pane-head source-pane-head">
            <Tabs.List className="source-tabs" aria-label="证据分类">{categories.map(([key,label]) =>
              <Tabs.Trigger key={key} value={key}><span>{label}</span><b>{totals[key]}</b></Tabs.Trigger>)}</Tabs.List>
            <div className="search"><input aria-label={'搜索'+categories.find(([key]) => key===kind)[1]}
              placeholder={'搜索'+categories.find(([key]) => key===kind)[1]} value={search} onChange={event => setSearch(event.target.value)} /></div>
          </div>
          <Tabs.Content className="mat-scroll source-scroll" value="l1"><FileList materials={caseFile.materials} search={search} selected={material?.id} pick={pick} /></Tabs.Content>
          {categories.slice(1).map(([key,label]) => {
            const query = search.trim().toLocaleLowerCase();
            const rows = lists[key].filter(({source,references}) =>
              [source.name,source.location || source.loc,source.court,source.excerpt].join(' ').toLocaleLowerCase().includes(query) ||
              [...references.values()].some(({documentTitle,item}) =>
                [documentTitle,item.text || item.quote].join(' ').toLocaleLowerCase().includes(query)));
            return <Tabs.Content key={key} className="mat-scroll source-scroll" value={key}>
              <ul className="source-tree-list">{rows.map(({key:id,source,references}) => <li key={id}>
                <button type="button" className="mat-it material-button" aria-current={id===legalSelection?.key || undefined}
                  onClick={() => { setLegal(id); setLegalDrawer(null); }}>
                  <span className={'fico '+key} aria-hidden="true">{key === 'l2' ? '法' : '例'}</span>
                  <span className="source-file-text"><span className="mat-nm" title={source.name}>{source.name}</span>
                    {(source.location || source.loc) && <small>{source.location || source.loc}</small>}</span>
                  <small className="material-legal-count">{references.size} 处</small>
                </button>
              </li>)}</ul>
              {!rows.length && <p className="material-legal-state">{query ? '未找到匹配的出处' : `暂无${label}`}</p>}
            </Tabs.Content>;
          })}
        </Tabs.Root>
        {kind === 'l1' && <div className="sidebar-footer"><button className="add-mat" onClick={() => leave(supplement)}>＋ 补充案件材料</button></div>}
      </aside>
      <main className="material-main">{kind === 'l1' ? <div className="material-comparison">
        <section className="material-preview-pane"><header className="material-pane-heading"><h2>原材料预览</h2>
          {material?.file && <Button small kind="text" onClick={() => downloadOriginal(material.file)}>下载原件</Button>}
        </header>
          <div ref={sourcePane} onScroll={event => sync(event,'source')} className={'material-original-scroll material-source-scroll'+(positioned ? ' is-positioned' : '')}>
            {fileError && <p role="alert">{fileError}</p>}
            {material?.file ? <OriginalMaterial key={material.id} file={material.file}
              anchor={location?.materialId === material.id ? location.anchor : targetAnchor}
              markers={markers} selected={activeRegion} onSelect={id => jumpRegion(id,true)} onHeight={setHeight} /> :
              <p className="material-original-unavailable">此材料未附原文件。</p>}
          </div>
        </section>
        <section className="material-preview-pane material-ocr-pane"><header className="material-pane-heading material-ocr-heading">
          <h2>解析文本</h2><div className="material-heading-tags">
            <button className="material-summary-tag" aria-expanded={summary} onClick={() => { setSummary(!summary); setLinks(''); }}>AI 解析摘要</button>
            {statusGroups.map(([key,label,match]) => <button className="material-evidence-tag" data-tone={key} key={key} aria-expanded={links===key}
              onClick={() => { setLinks(links===key ? '' : key); setSummary(false); }}>
              <span className="material-evidence-dot" />{label} <b>{references.filter(({item}) => match(item)).length}</b>
            </button>)}
            {!editing && material?.readingMarkdown != null && <div className="material-reading-toggle" role="group" aria-label="解析文本视图">
              <Button small aria-pressed={reading} onClick={() => setReading(true)}>阅读视图</Button>
              <Button small aria-pressed={!reading} onClick={() => setReading(false)}>文本区域</Button>
            </div>}
          </div>
          {material && <div className="material-edit-actions">{editing ? <><Button small onClick={() => setEditing(false)}>取消编辑</Button><Button small kind="primary" disabled={!draft.trim()} onClick={save}>保存并重新解析</Button></>
            : aligned ? <span className="material-autosave-1207">自动保存</span> : <Button small kind="text" onClick={edit}>编辑原位文本</Button>}</div>}
          {summary && <section className="material-info-1207" aria-label="AI 解析摘要">
            <h3>{material?.summary?.title || '材料解析'}</h3>
            {!!material?.summary?.dates?.length && <p>时间　{material.summary.dates.join('、')}</p>}
            <p>{material?.regions.length || 0} 个可读区域 · {new Set(references.flatMap(({sources}) =>
              sources.flatMap(source => source.materialRegionIds ?? [source.region])).filter(Boolean)).size} 个区域有关联核验</p>
            {material?.coverage?.pageCount != null && <p>可读 {material.coverage.readablePages.length}/{material.coverage.pageCount} 页</p>}
          </section>}
          {links && <div className="material-info-1207" aria-label="关联核验">
            {references.filter(({item}) => statusGroups.find(row => row[0] === links)[2](item)).map(({doc,item}) =>
              <p key={doc.id + ':' + item.id}><Button small onClick={() => leave(() => jump(doc.id,item.id))}>{doc.title} · {reviewType(item)}</Button></p>)}
            {!references.some(({item}) => statusGroups.find(row => row[0] === links)[2](item)) && <p>暂无核验引用。</p>}
          </div>}
        </header>
        <div ref={textPane} onScroll={event => sync(event,'text')} className="material-original-scroll material-ocr-scroll">
          {material?.status === 'running' && <p role="status">正在解析材料…</p>}
          {material?.warnings?.filter(warning => warning !== material.error).map(warning => <p key={warning} className="material-error">{warning}</p>)}
          {material?.error && <p className="material-error" role="alert">{material.error}</p>}
          {editing ? <label className="fld material-manual">原位文本<textarea rows={10} value={draft} onChange={event => setDraft(event.target.value)} /></label> :
            aligned && height > 0 ? <>
              <div ref={alignedText} className="material-aligned-1207">
                {markers.map(({id}) => {
                  const region = material.regions.find(row => row.id === id);
                  return <div key={id} id={'region-'+id} className="material-aligned-region" data-selected={activeRegion===id}>
                    {inlineId === id ?
                      <textarea aria-label={region.label || '修订解析文本'} autoFocus defaultValue={region.text}
                        onBlur={event => saveInline(region,event.target.value)}
                        onKeyDown={event => {
                          if (event.key === 'Escape') { event.target.value = region.text; event.target.blur(); }
                          if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) event.target.blur();
                        }} /> : <>
                        <button className="material-aligned-text" aria-pressed={activeRegion===id} onClick={() => jumpRegion(id,false)} onDoubleClick={() => setInlineId(id)}>{region.text}</button>
                        <Button kind="text" small className="material-edit-region" onClick={() => setInlineId(id)}>编辑</Button>
                      </>}
                  </div>;
                })}
              </div>
              {markers.length < material.regions.length && <ReadingRegions material={{ ...material, regions:material.regions.filter(row => !markers.some(marker => marker.id === row.id)) }} target={target} locate={locate} reading={false} />}
            </> : reading && material?.readingMarkdown != null
              ? <MarkdownReading key={material.id} source={material.readingMarkdown} onLocate={material.file && material.readingFromSource ? locate : undefined} />
              : <ReadingRegions material={material} target={activeRegion} locate={locate} reading={reading} />}
        </div></section>
      </div> : <LegalEvidence entry={legalSelection} label={kind === 'l2' ? '法条' : '类案'}
        emptyText={legalStatus ? legalSearchState({legalStatus}) : `本案暂无关联${kind === 'l2' ? '法条' : '类案'}。`}
        open={() => setLegalDrawer(legalSelection.key)} jump={jump} />}</main>
    </div>
    {legalDrawer && legalDrawer === legalSelection?.key && <Citation key={legalDrawer} source={legalSelection.source}
      cache={legalCache} close={() => setLegalDrawer(null)} />}
    {confirm && <UnsavedAlert cancel={() => setConfirm(null)} discard={() => { setEditing(false); const next=confirm; setConfirm(null); next(); }} save={() => { if (!draft.trim()) return; save(); const next=confirm; setConfirm(null); next(); }} />}
  </div>;
}
