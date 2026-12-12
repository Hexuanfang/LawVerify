import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { SuperDoc } from 'superdoc';
import { Button } from '../../components/ui/primitives.jsx';
import 'superdoc/style.css';

import { DocumentContextMenu } from './DocumentContextMenu.jsx';
import { DocumentMarginNotes } from './DocumentMarginNotes.jsx';
import { ReviewBlockPopover } from './ReviewBlockPopover.jsx';
import { noteTarget, readBodyBlocks, readReviewTargets, readTableRanges, reviewEditTarget, reviewSelection } from './context-edits.mjs';
import { bodyProjection, fallbackProjection, titleProjection, wordNamespaces, xmlEscape } from './projection.mjs';
import { boxExcerpt, boxTarget, clipReviewSelection, numberReviewItems, pointInReviewText, removeReviewBlock, reviewExcerptTargets, reviewNodeText } from './review-boxes.mjs';
import { elementType } from '../../services/local-api/review-rules.mjs';
import { reviewType } from '../workspace/review-details.mjs';

function blankDocumentPage(target) {
  const story = target.closest('[data-layout-story]');
  if (story && story.dataset.layoutStory !== 'body') return null;
  if (target.closest('.superdoc-text-run, img, svg, button, a, input, textarea, select')) return null;
  return target.closest('.superdoc-page');
}

function isBodyText(target) {
  return Boolean(target.closest('.superdoc-text-run') &&
    target.closest('[data-layout-story]')?.dataset.layoutStory === 'body');
}

function mount(selector, item, { mode, onReady, onError, highlights }) {
  return new SuperDoc({
    selector, document: item.workingFile || item.file || null, documentMode: 'editing', role: 'editor',
    user: { name: 'LawVerify', email: 'review@example.invalid' },
    ui: { toolbar: false, ruler: false, comments: false, loading: false, contextMenu: false },
    onReady: async ({ superdoc }) => {
      try {
        if (!item.file) {
          const doc = superdoc.activeEditor.doc;
          const samplePreview = mode === 'viewing' && Number.isInteger(item.previewPageBreak);
          const target = { kind: 'story', storyType: 'body' };
          const title = await doc.replace({ target, type: 'html', value: titleProjection(item.title, samplePreview ? 30 : 20) });
          if (title.success === false) throw Error('SuperDoc 无法构建文书标题');
          // SuperDoc's native insert needs an existing paragraph with text.
          const body = await doc.insert({
            type: 'ooxml', value: bodyProjection(item, highlights, samplePreview), namespaces: wordNamespaces,
          });
          if (body.success === false) {
            const fallback = await doc.replace({ target, type: 'html', value: fallbackProjection(item, highlights) });
            if (fallback.success === false) throw Error(fallback.failure?.message || 'SuperDoc 无法构建正文');
          }
          if (samplePreview) {
            const { items } = await doc.sections.list();
            if (items?.length) await doc.sections.setPageMargins({ target:items[0].address, top:.82, right:.72, bottom:.72, left:.72 });
          }
        }
        if (mode === 'viewing') {
          superdoc.setZoomMode('fit-width');
          superdoc.setDocumentMode('viewing');
        }
        onReady(superdoc);
      } catch (error) { onError(error); }
    },
    onContentError: ({ error }) => onError(error),
    onException: ({ error }) => onError(error),
  });
}

export function SuperDocView({ document: item, active, difference, focusRequest, onPick, onPickNote, onStatus, onEdit, onPageInfo, reviewNumbers, author, onRerun }) {
  const element = useRef(null);
  const editor = useRef(null);
  const paper = useRef(null);
  const scroll = useRef(null);
  const jumped = useRef(null);
  const drag = useRef(null);
  const dragged = useRef(false);
  const dragVersion = useRef(0);
  const latest = useRef(item);
  latest.current = item;
  const savingBlock = useRef(false);
  const status = useRef(onStatus);
  status.current = onStatus;
  const [readyEditor, setReadyEditor] = useState(null);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);
  const [layout, setLayout] = useState({ pages:[], marks:[] });
  const [current, setCurrent] = useState(0);
  const [zoom, setZoom] = useState(100);
  const [showThumbnails, setShowThumbnails] = useState(true);
  const thumbnailsId = useId();
  const [editingParagraph, setEditingParagraph] = useState(false);
  const [request, setRequest] = useState(null);
  const [popover, setPopover] = useState(null);
  const [blockBusy, setBlockBusy] = useState(false);
  const [blockError, setBlockError] = useState('');
  const [selectionHighlight, setSelectionHighlight] = useState(null);
  const ready = readyEditor !== null;
  const editable = ready && item.phase !== 'running';
  const notes = useMemo(() => new Map(item.items.filter(issue => (!issue.kind || issue.inserted) && issue.note?.trim())
    .map(issue => [issue.id, issue])), [item.items]);
  const hasMarginNotes = ready && layout.editor === readyEditor && notes.size > 0 &&
    layout.targets.some(target => notes.has(target.id) && target.ranges.length > 0);
  const openPopover = popover?.document === item ? popover : null;
  const differenceTargets = useMemo(() => {
    if (!difference || active?.id !== difference.itemId || layout.editor !== readyEditor || layout.items !== item.items) return null;
    const block = layout.targets?.find(entry => entry.id === difference.itemId);
    return block ? reviewExcerptTargets(block.textRanges, block.ranges, difference.claim) : null;
  }, [difference, active?.id, layout.editor, layout.items, layout.targets, readyEditor, item.items]);
  const highlightTargets = openPopover?.highlightTargets ?? (differenceTargets?.length ? differenceTargets : null);

  useLayoutEffect(() => {
    if (!highlightTargets || !readyEditor) return;
    const viewport = readyEditor.ui.viewport;
    function measure() {
      const rects = highlightTargets.flatMap(target => viewport.getRect({ target, relativeTo:paper.current }).rects);
      setSelectionHighlight({ targets:highlightTargets, rects });
    }
    measure();
    return viewport.observe(measure);
  }, [highlightTargets, readyEditor]);

  useEffect(() => {
    setReadyEditor(null);
    setError('');
    let disposed = false;
    let instance;
    const onError = error => {
      if (disposed) return;
      setError(error?.message || '无法打开文书');
      status.current?.(false);
    };
    try {
      instance = mount(element.current, item, {
        mode: 'viewing', onError,
        onReady: loaded => { if (!disposed) { setReadyEditor(loaded); status.current?.(true); } },
      });
      editor.current = instance;
    } catch (error) { onError(error); }
    return () => { disposed = true; editor.current = null; instance?.destroy(); };
  }, [item.id, item.paragraphs, item.file, item.workingFile, reload]);

  useEffect(() => {
    if (!readyEditor || readyEditor !== editor.current) return;
    const root = element.current;
    const frame = scroll.current;
    const instance = readyEditor;
    const api = instance.activeEditor.doc;
    let targets = [];
    let disposed = false;
    let task;
    let pageNodes;
    function pageInView() {
      const top = frame.getBoundingClientRect().top + 24;
      const visible = pageNodes?.findIndex(page => page.getBoundingClientRect().bottom > top);
      if (visible >= 0) setCurrent(visible);
    }
    function measure() {
      const origin = paper.current.getBoundingClientRect();
      pageNodes = [...root.querySelectorAll('.superdoc-page')];
      const marks = [];
      const locations = {};
      const positions = {};
      const pageBounds = Object.fromEntries(pageNodes.map((page, index) => {
        const rect = page.getBoundingClientRect();
        return [Number(page.dataset.pageIndex ?? index), { left:rect.left - origin.left, top:rect.top - origin.top, width:rect.width, height:rect.height }];
      }));
      const previews = pageNodes.map(page => [...page.querySelectorAll('.superdoc-fragment')]
        .map(fragment => fragment.textContent.trim()).filter(Boolean).slice(0,24));
      for (const {id, ranges, manual} of targets) {
        const rects = ranges.flatMap(target => instance.ui.viewport.getRect({ target }).rects ?? [])
          .sort((a,b) => a.pageIndex-b.pageIndex || a.top-b.top || a.left-b.left);
        if (rects.length) locations[id] = [...new Set(rects.map(rect => rect.pageIndex+1))];
        rects.forEach((rect,index) => {
          const left = rect.left-origin.left;
          const top = rect.top-origin.top;
          positions[id] ??= { page:rect.pageIndex+1, top, left };
          marks.push({ id, first:index === 0, manual, page:rect.pageIndex, left, top, width:rect.width, height:rect.height });
        });
      }
      setLayout({ pages:previews, pageBounds, marks, targets, items:item.items, editor:instance });
      onPageInfo({ id:item.id, pages:locations, positions });
      pageInView();
    }
    function schedule() {
      cancelAnimationFrame(task);
      task = requestAnimationFrame(measure);
    }
    const observer = new MutationObserver(schedule);
    observer.observe(root, { childList:true, subtree:true, attributes:true, attributeFilter:['style'] });
    const resize = new ResizeObserver(schedule);
    resize.observe(paper.current);
    const unobserve = instance.ui.viewport.observe(schedule);
    frame.addEventListener('scroll', pageInView, { passive:true });
    void readBodyBlocks(api).then(rows => readReviewTargets(api,item,rows)).then(result => {
      if (!disposed) { targets = result; schedule(); }
    }).catch(error => { if (!disposed) setError(error.message); });
    return () => {
      disposed = true;
      unobserve?.();
      observer.disconnect();
      resize.disconnect();
      frame.removeEventListener('scroll', pageInView);
      cancelAnimationFrame(task);
    };
  }, [item.id, item.items, onPageInfo, readyEditor]);

  function goPage(index) {
    const node = element.current?.querySelectorAll('.superdoc-page')[index];
    if (!node) return;
    scroll.current.scrollTop += node.getBoundingClientRect().top - scroll.current.getBoundingClientRect().top - 12;
    setCurrent(index);
  }
  useEffect(() => {
    if (!active || !readyEditor || readyEditor !== editor.current) { jumped.current = null; return; }
    const key = difference ? focusRequest : active.id;
    if (jumped.current === key || layout.editor !== readyEditor || layout.items !== item.items) return;
    if (differenceTargets?.length) {
      const rect = readyEditor.ui.viewport.getRect({ target:differenceTargets[0] }).rects[0];
      if (!rect) return;
      const frame = scroll.current;
      const visible = frame.getBoundingClientRect();
      if (rect.top < visible.top + 24 || rect.top + rect.height > visible.bottom - 24) frame.scrollTop += rect.top - visible.top - 48;
      jumped.current = key;
      return;
    }
    const selected = layout.marks.find(mark => mark.id === active.id);
    if (!selected) {
      const target = layout.targets?.find(entry => entry.id === active.id)?.ranges[0];
      if (target) {
        jumped.current = key;
        void editor.current.ui.viewport.scrollIntoView({ target, block:'nearest' }).catch(() => {});
      }
      return;
    }
    jumped.current = key;
    const frame = scroll.current;
    const target = paper.current.getBoundingClientRect().top + selected.top;
    const visible = frame.getBoundingClientRect();
    if (target < visible.top || target + selected.height > visible.bottom) frame.scrollTop += target - visible.top - 24;
  }, [active?.id, readyEditor, layout, item.items, difference, differenceTargets, focusRequest]);

  function changeZoom(value) {
    const instance = editor.current;
    if (!instance || !ready) return;
    const fit = instance.getZoomState().fitZoom || instance.getZoom() || 100;
    if (value === 100) instance.setZoomMode('fit-width');
    else instance.setZoom(Math.max(10, fit * value / 100));
    setZoom(value);
  }

  function beginSelection(event) {
    if (event.button !== 0) return;
    paper.current?.removeAttribute('data-review-pointer');
    dragVersion.current++;
    drag.current = null;
    dragged.current = false;
    if (!editable || editingParagraph || !element.current?.contains(event.target)) return;
    const point = { x:event.clientX, y:event.clientY };
    // 鼠标拖动可让页面滚动，起点必须在滚动前定位。
    drag.current = { ...point, target:dragPosition(readyEditor,point) };
  }

  async function dragPosition(instance, point) {
    try {
      const fallback = pointInReviewText(element.current,point.x,point.y);
      const result = await instance.ui.viewport.positionAt(point);
      return result.target ?? fallback;
    } catch { return null; }
  }

  function endSelection(event) {
    const start = drag.current;
    drag.current = null;
    const {clientX:x, clientY:y} = event;
    if (!start || Math.hypot(x-start.x,y-start.y) < 4) return;
    dragged.current = true;
    if (!editable || layout.editor !== readyEditor || layout.items !== item.items) return;
    const version = ++dragVersion.current;
    const instance = readyEditor;
    requestAnimationFrame(async () => {
      try {
        if (instance !== editor.current || version !== dragVersion.current) return;
        const { selection, viewport } = instance.ui;
        const api = instance.activeEditor.doc;
        const snapshot = selection.getSnapshot();
        let target = snapshot.status === 'ready' && !snapshot.empty ? snapshot.selectionTarget : null;
        if (!target) {
          const [from, to] = await Promise.all([start.target, dragPosition(instance, { x, y })]);
          if (from && to) target = { ...from, end:to.end };
        }
        const rows = await readBodyBlocks(api);
        const ranges = await reviewSelection(api, rows, target, item.file ? 0 : 1);
        if (!ranges.length || version !== dragVersion.current || instance !== editor.current || latest.current !== item) return;
        const blocks = layout.targets.map(block => ({ id:block.id, ranges:block.textRanges }));
        const rects = selection.getRects();
        const last = rects.at(-1);
        const clipped = clipReviewSelection(ranges, blocks);
        const highlightTargets = (await Promise.all(ranges.map(range => boxTarget(api, rows, range)))).filter(Boolean);
        const pages = await Promise.all(clipped.groups.map(async group => {
          const targets = await Promise.all(group.map(range => boxTarget(api, rows, range)));
          const locations = targets.flatMap(point => point ? (viewport.getRect({ target:point }).rects ?? []) : []);
          return [...new Set(locations.map(rect => rect.pageIndex + 1))].sort((a,b) => a-b);
        }));
        if (version !== dragVersion.current || instance !== editor.current || latest.current !== item) return;
        setBlockError('');
        const ids = clipped.groups.map(() => crypto.randomUUID());
        setPopover({ document:item, x:last?.left ?? x, y:last?.bottom ?? y, ...clipped, pages, ids, highlightTargets });
      } catch (error) {
        if (version === dragVersion.current && editor.current === instance) setBlockError(error.message);
      }
    });
  }

  function markAt(event) {
    if (layout.editor !== readyEditor || layout.items !== item.items) return null;
    const origin = paper.current.getBoundingClientRect();
    const x = event.clientX - origin.left;
    const y = event.clientY - origin.top;
    return layout.marks.find(mark => x >= mark.left && x <= mark.left + mark.width &&
      y >= mark.top && y <= mark.top + mark.height);
  }

  function updateReviewCursor(event) {
    const overBlock = editable && !editingParagraph && event.pointerType === 'mouse' && !event.buttons &&
      element.current?.contains(event.target) && isBodyText(event.target) && markAt(event);
    paper.current?.toggleAttribute('data-review-pointer', Boolean(overBlock));
  }

  function pickFromDocument(id) {
    jumped.current = id;
    onPick?.(id);
  }

  function pickMarginNote({ issue, top, bottom }) {
    const frame = scroll.current;
    const frameRect = frame.getBoundingClientRect();
    const origin = paper.current.getBoundingClientRect().top;
    if (origin + bottom < frameRect.top || origin + top > frameRect.bottom) frame.scrollTop += origin + top - frameRect.top - 24;
    jumped.current = issue.id;
    onPickNote(issue.id);
  }

  async function placeCaret(x, y) {
    const instance = readyEditor;
    const version = dragVersion.current;
    const target = await dragPosition(instance, { x, y });
    if (!target || editor.current !== instance || version !== dragVersion.current) return;
    await instance.ui.selection.applyAndWait({ ...target, end:target.start });
  }

  function blockActions(id, event) {
    if (!editable || layout.editor !== readyEditor || layout.items !== item.items) return;
    const block = layout.targets?.find(value => value.id === id && value.textRanges.length);
    if (!block) return;
    dragVersion.current++;
    pickFromDocument(id);
    setBlockError('');
    setPopover({ document:item, block, x:event.clientX, y:event.clientY });
  }

  function closeBlock() {
    if (savingBlock.current) return;
    setPopover(null);
    setBlockError('');
  }

  async function saveBlockChange(update, selected = null) {
    if (!editable || popover?.document !== item || savingBlock.current) return;
    savingBlock.current = true;
    setBlockBusy(true);
    setBlockError('');
    try {
      await onEdit(update, selected);
      setPopover(null);
    } catch (error) { setBlockError(error.message || String(error)); }
    finally { savingBlock.current = false; setBlockBusy(false); }
  }

  function createBlocks(note) {
    if (!popover?.groups?.length) return;
    const added = popover.groups.map((ranges,index) => {
      const quote = boxExcerpt(ranges);
      return { id:popover.ids[index], type:elementType(quote,item.title), title:'核对选中文本', status:'pending', text:quote, note, author,
        reason:'请核对选中的正文。', box:{ original:{ revision:item.boxRevision ?? 0, quote, ranges, pages:popover.pages[index] }, current:ranges } };
    });
    return saveBlockChange({ ...item, ...numberReviewItems(item, [...item.items, ...added]) }, added[0].id);
  }

  const colors = new Map(Object.entries(layout.marks.reduce((positions, mark) => {
    positions[mark.id] ??= mark.top;
    return positions;
  }, {})).sort((a,b) => a[1] - b[1]).map(([id],index) => [id,index % 5]));
  return <>
    <div className="document-tools-1207 doc-head-ops">
      <Button small disabled={!editable} aria-pressed={editingParagraph} onClick={() => setEditingParagraph(value => !value)}>编辑正文</Button>
      <Button small aria-expanded={showThumbnails} aria-controls={thumbnailsId}
        onClick={() => setShowThumbnails(visible => !visible)}>{showThumbnails ? '收起缩略图' : '显示缩略图'}</Button>
      {(item.phase === 'awaiting' || item.phase === 'ready' && (item.chunks?.length || item.items.some(issue => issue.chunk))) &&
        <Button small kind="primary" onClick={onRerun}>AI 核验</Button>}
      {editingParagraph && <small role="status">点击要编辑的正文段落</small>}
    </div>
    <div className="document-view-1207" data-thumbnails-hidden={!showThumbnails || undefined}>
      <nav id={thumbnailsId} hidden={!showThumbnails} className="document-thumbnails-1207" aria-label="文书页面缩略图">
        {layout.pages.map((lines,index) => <button type="button" key={index} aria-label={'转到第 ' + (index+1) + ' 页'}
          aria-current={current === index ? 'page' : undefined} onClick={() => goPage(index)}>
          <span className="document-mini-1207" aria-hidden="true">{lines.map((line,i) => <span key={i}>{line}</span>)}</span>
          <span className="document-thumbnail-number">{index+1}</span>
        </button>)}
      </nav>
      <div className="doc-scroll document-pages-1207" data-margin-notes={hasMarginNotes || undefined} ref={scroll}
        onScroll={() => paper.current?.removeAttribute('data-review-pointer')}>
        <article className="doc-paper mvp-paper superdoc-paper document-paper-1207" ref={paper} data-editor-ready={ready}
          data-review-selection={openPopover ? true : undefined}
          data-review-cursor-enabled={editable && !editingParagraph || undefined}
          onPointerMoveCapture={updateReviewCursor}
          onPointerLeave={() => paper.current?.removeAttribute('data-review-pointer')}
          onPointerDownCapture={beginSelection} onPointerUpCapture={endSelection}
          onDoubleClick={event => {
            if (!editable || editingParagraph || event.button !== 0 || !element.current?.contains(event.target) ||
                event.target.closest('button')) return;
            const mark = markAt(event);
            if (mark) {
              blockActions(mark.id, event);
              return;
            }
            if (isBodyText(event.target) && !event.target.closest('a')) {
              dragVersion.current++;
              setBlockError('');
              setPopover({ document:item, editOnly:true, x:event.clientX, y:event.clientY });
              return;
            }
            const page = blankDocumentPage(event.target);
            if (page) setRequest({ x:event.clientX, y:event.clientY, page });
          }}
          onClick={event => {
            if (!ready || !element.current?.contains(event.target) || event.target.closest('button') || dragged.current) return;
            if (editingParagraph) {
              if (blankDocumentPage(event.target)) return;
              setEditingParagraph(false);
              setRequest({ x:event.clientX, y:event.clientY });
            } else if (event.detail < 2) {
              void placeCaret(event.clientX,event.clientY).catch(() => {});
              const mark = markAt(event);
              if (mark) pickFromDocument(mark.id);
            }
          }}>
          {!ready && <p className="superdoc-status" role={error ? 'alert' : 'status'}>{error || '正在加载文书…'}</p>}
          <DocumentContextMenu host={element} editor={editor} document={item} enabled={editable} request={request}
            commit={onEdit} reset={() => setReload(value => value + 1)} author={author} />
          {ready && <div className="document-mark-layer">{layout.marks.map(({id,first,manual,left,top,width,height}, index) =>
            <div key={id + ':' + index} className="document-review-mark" data-review-id={id} data-color={colors.get(id)}
              data-manual={manual || undefined} data-compact={height < 12 || undefined}
              data-active={(openPopover?.block?.id ?? active?.id) === id} style={{left,top,width,height}}>
              {first && <button type="button" aria-label={'标注 ' + reviewNumbers[id]} onClick={() => pickFromDocument(id)}
                onKeyDown={event => {
                  if (event.key === 'F10' && event.shiftKey) {
                    event.preventDefault();
                    const rect = event.currentTarget.getBoundingClientRect();
                    blockActions(id, { clientX:rect.left, clientY:rect.bottom });
                  }
                }}>{reviewNumbers[id]}</button>}
            </div>)}</div>}
          {hasMarginNotes && !editingParagraph && <DocumentMarginNotes pages={layout.pageBounds} marks={layout.marks}
            notes={notes} activeId={active?.id} onPick={pickMarginNote} />}
          {highlightTargets && selectionHighlight?.targets === highlightTargets && <div className="document-mark-layer" aria-hidden="true">
            {selectionHighlight.rects.map(({left,top,width,height,pageIndex},index) =>
              <div key={pageIndex + ':' + index} className="document-review-selection"
                data-difference-highlight={highlightTargets === differenceTargets || undefined} style={{ left,top,width,height }} />)}
          </div>}
          {openPopover && <ReviewBlockPopover value={openPopover} numbers={reviewNumbers} busy={blockBusy} error={blockError} close={closeBlock}
            create={createBlocks} edit={() => { setRequest({ x:popover.x, y:popover.y, block:popover.block }); closeBlock(); }}
            remove={() => saveBlockChange(removeReviewBlock(item, item.items.find(issue => issue.id === popover.block.id),popover.block.textRanges))} />}
          {blockError && !popover && <p role="alert" className="superdoc-status">{blockError}</p>}
        </article>
      </div>
    </div>
    <div className="document-footer-1207">
      <div><Button small aria-label="上一页" disabled={current === 0} onClick={() => goPage(current-1)}>‹</Button>
        <span aria-live="polite">{layout.pages.length ? '第 ' + (current+1) + ' / ' + layout.pages.length + ' 页' : '—'}</span>
        <Button small aria-label="下一页" disabled={current+1 >= layout.pages.length} onClick={() => goPage(current+1)}>›</Button></div>
      <div><Button small aria-label="缩小" disabled={!ready || zoom <= 40} onClick={() => changeZoom(zoom-10)}>−</Button>
        <Button small aria-label="还原预览大小" disabled={!ready} onClick={() => changeZoom(100)}>{zoom}%</Button>
        <Button small aria-label="放大" disabled={!ready || zoom >= 200} onClick={() => changeZoom(zoom+10)}>＋</Button></div>
    </div>
  </>;
}

async function withWordEditor(item, work) {
  const host = window.document.createElement('div');
  host.className = 'superdoc-export-host';
  window.document.body.append(host);
  let instance;
  let timeout;
  try {
    await new Promise((resolve, reject) => {
      timeout = window.setTimeout(() => reject(Error('SuperDoc 导出准备超时')), 15000);
      instance = mount(host, item, { mode: 'editing', onReady: resolve, onError: reject });
    });
    return await work(instance);
  } finally {
    clearTimeout(timeout);
    instance?.destroy();
    host.remove();
  }
}

export function readWordBody(item) {
  return withWordEditor(item, async instance => {
    const api = instance.activeEditor.doc;
    const blocks = await readBodyBlocks(api);
    const rows = await Promise.all(blocks.map(async (row,block) => {
      if (row.nodeType !== 'table') {
        return [{ text:row.text ?? '', block, heading:row.nodeType === 'heading' || /^(?:Title|Heading[1-9])$/i.test(row.styleId ?? '') }];
      }
      const { cells } = await api.tables.getCells({ nodeId:row.nodeId });
      return Promise.all(cells.map(async cell => {
        const { node } = await api.getNodeById({ nodeId:cell.nodeId });
        return { text:node?.text ?? '', block, position:`表格第 ${cell.rowIndex + 1} 行第 ${cell.columnIndex + 1} 列` };
      }));
    }));
    return rows.flat();
  });
}

export function exportWord(item, mode, user, additionalParagraphs = []) {
  return withWordEditor(item, async instance => {
    const api = instance.activeEditor.doc;
    if (additionalParagraphs.length) {
      const paragraphs = additionalParagraphs.map(text =>
        `<w:p><w:r><w:t xml:space="preserve">${xmlEscape(text)}</w:t></w:r></w:p>`).join('');
      const result = await api.insert({ type:'ooxml', value:paragraphs, namespaces:wordNamespaces });
      if (result.success === false) throw Error('无法将补写内容写入当前工作稿。');
    }
    if (mode === 'annotated') {
      const notes = item.items.filter(issue => issue.note);
      const selectionNotes = item.file ? [] : item.selectionNotes ?? [];
      const blocks = notes.length || selectionNotes.length ? await readBodyBlocks(api) : [];
      let documentTarget;
      async function addNote(target, text, author) {
        if (!target) {
          if (!documentTarget) {
            const block = blocks.find(row => row.nodeType !== 'table' && reviewNodeText(row).trim());
            if (block) {
              documentTarget = { kind:'text', blockId:block.nodeId, range:{ start:0, end:reviewNodeText(block).length } };
            } else {
              const tableRanges = await readTableRanges(api, blocks);
              const firstCell = [...tableRanges.values()].find(ranges => ranges.length)?.[0];
              documentTarget = firstCell && await boxTarget(api, blocks, firstCell);
            }
          }
          if (!documentTarget) throw Error('无法找到文书级批注可附着的位置。');
          target = documentTarget;
        }
        const receipt = await api.comments.create({ target, text, author:author || user });
        if (!receipt.success) throw Error('无法将批注写入当前文书的对应位置。');
      }
      for (const note of selectionNotes) {
        const target = noteTarget(blocks.slice(1), note);
        await addNote(target, target ? note.text : `文书级批注 · 原选区已变更「${note.quote}」\n${note.text}`, note.author);
      }
      // 完整核验项顺序用于区分重复摘录，即使较早的同文核验项没有批注。
      const located = notes.length ? await readReviewTargets(api, item, blocks) : [];
      const byId = new Map(located.map(target => [target.id, target]));
      for (const issue of notes) {
        const { ranges = [], textRanges = [] } = byId.get(issue.id) ?? {};
        const author = issue.noteAuthor || issue.author;
        if ((issue.kind && !issue.inserted) || !ranges.length) {
          const quote = issue.box?.original?.quote || issue.text;
          await addNote(null, `文书级批注${quote ? ` · 原位置未确认「${quote}」` : ''}\n${issue.note}`, author);
          continue;
        }
        const span = !issue.box && ranges.length > 1 && ranges.length === textRanges.length &&
          await reviewEditTarget(api, blocks, textRanges);
        for (const target of span ? [span] : ranges) await addNote(target, issue.note, author);
      }
    } else if (mode !== 'source') {
      const reportParagraph = (text, title = false) =>
        `<w:p>${title ? '<w:pPr><w:pageBreakBefore/><w:keepNext/></w:pPr>' : ''}<w:r>${title ? '<w:rPr><w:b/><w:sz w:val="32"/></w:rPr>' : ''}<w:t xml:space="preserve">${xmlEscape(text)}</w:t></w:r></w:p>`;
      const report = reportParagraph('核验报告', true) +
        reportParagraph(`${item.title} · 核验结果`) +
        item.items.map(issue => reportParagraph(`${reviewType(issue)} · ${issue.note || issue.reason}`)).join('');
      const receipt = await api.insert({
        type: 'ooxml', value: report,
        namespaces: wordNamespaces,
      });
      if (receipt.success === false) throw Error(receipt.failure?.message || '核验报告无法附至文末');
    }
    return await instance.export({ triggerDownload: false, policies: { comments: mode === 'annotated' ? 'preserve' : 'remove' } });
  });
}

export async function saveWord(fileName, contents) {
  if (window.__TAURI__?.core) {
    const buffer = Array.from(new Uint8Array(await contents.arrayBuffer()));
    return window.__TAURI__.core.invoke('save_word', { fileName, buffer });
  }
  const url = URL.createObjectURL(contents);
  const link = window.document.createElement('a');
  link.href = url;
  link.download = fileName;
  window.document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
  return 'download';
}
