import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ContextMenu, Dialog } from 'radix-ui';
import { Button } from '../../components/ui/primitives.jsx';
import { applyContextEdit, projectedNote, projectedRange, readBodyBlocks, reanchorNotes, reviewEditTarget, updateProjectedBody } from './context-edits.mjs';
import { boxExcerpt, nearestBodyCaret, numberReviewItems, pointInReviewText, rebaseReviewBoxes, reviewNodeText } from './review-boxes.mjs';

async function positionAt(viewport, x, y) {
  const result = await viewport.positionAt({ x, y });
  return result.status === 'resolved' ? result.target : null;
}

function insideSelection(x, y, rects, drag) {
  if (!(x || y)) return true;
  if (rects.length) return rects.some(rect => x >= rect.left - 2 && x <= rect.right + 2
    && y >= rect.top - 2 && y <= rect.bottom + 2);
  if (!drag) return false;
  const [first, last] = drag.start[1] <= drag.end[1] ? [drag.start, drag.end] : [drag.end, drag.start];
  if (last[1] - first[1] <= 4) return Math.abs(y - first[1]) <= 8
    && x >= Math.min(first[0],last[0]) - 2 && x <= Math.max(first[0],last[0]) + 2;
  return y >= first[1] - 8 && y <= last[1] + 8
    && (y > first[1] + 8 || x >= first[0] - 2) && (y < last[1] - 8 || x <= last[0] + 2);
}

export function DocumentContextMenu({ editor, host, document, enabled, request, commit, reset, author }) {
  const [context, setContext] = useState(null);
  const [input, setInput] = useState(null);
  const [failure, setFailure] = useState('');
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState(null);
  const [undo, setUndo] = useState(null);
  const locked = useRef(false);
  const dragged = useRef(null);
  const latestDocument = useRef(document);
  const handledRequest = useRef(null);
  latestDocument.current = document;

  useEffect(() => {
    const instance = editor.current;
    if (!request || !enabled || !instance || pending || handledRequest.current === request) return;
    handledRequest.current = request;
    let active = true;
    async function prepare() {
      const { x, y, block, page } = request;
      const viewport = instance.ui.viewport;
      const api = instance.activeEditor.doc;
      const rows = await readBodyBlocks(api);
      let target;
      let quote = '';
      if (page) {
        const bodyIds = new Set(rows.slice(document.file ? 0 : 1).map(row => row.nodeId));
        const point = await positionAt(viewport, x, y);
        target = point?.start.kind === 'text' && bodyIds.has(point.start.blockId) ? { ...point, end:point.start }
          : nearestBodyCaret(page, x, y, bodyIds);
        if (!target) throw Error('此页没有可插入的位置，请双击正文附近的空白处。');
      } else if (block) {
        target = await reviewEditTarget(api, rows, block.textRanges);
        if (!target) throw Error('此核验块的原文范围不连续或已变更，请直接选择要编辑的正文。');
        quote = boxExcerpt(block.textRanges);
      } else {
        const point = await positionAt(viewport, x, y) ?? pointInReviewText(host.current, x, y);
        if (point?.start.kind !== 'text') throw Error('请点击有正文的段落。');
        const nodeId = point.start.blockId;
        const row = rows.find(entry => entry.nodeId === nodeId) ?? (await api.getNodeById({ nodeId })).node;
        quote = reviewNodeText(row);
        if (!quote?.trim()) throw Error('请点击有正文的段落。');
        target = { ...point, start:{ ...point.start, offset:0 }, end:{ ...point.start, offset:quote.length } };
      }
      if (active && instance === editor.current && latestDocument.current === document) {
        setFailure('');
        const rects = block?.ranges.flatMap(target => viewport.getRect({ target }).rects) ?? [];
        setInput({ action:page ? '新增内容' : '编辑', context:{ instance, document, point:target, paragraphs:rows, quote, rects, anchor:{ x, y, top:y }, issueId:block?.id },
          text:quote, value:quote });
      }
    }
    void prepare().catch(error => { if (active) setFailure(error.message); });
    return () => { active = false; };
  }, [request, enabled, editor, host, document, pending]);

  useEffect(() => {
    const root = host.current;
    if (!root) return;
    const doc = root.ownerDocument;
    const view = doc.defaultView;
    let dragStart;
    function rememberSelection() {
      const selection = doc.getSelection();
      if (!selection?.rangeCount || selection.isCollapsed
        || !root.contains(selection.anchorNode) || !root.contains(selection.focusNode)) return;
      const range = selection.getRangeAt(0);
      const endpoint = collapseToStart => {
        const edge = range.cloneRange();
        edge.collapse(collapseToStart);
        const rect = edge.getBoundingClientRect();
        return [rect.left, (rect.top + rect.bottom) / 2];
      };
      dragged.current = { document:latestDocument.current, start:endpoint(true), end:endpoint(false),
        rects:Array.from(range.getClientRects()), text:selection.toString() };
    }
    function start(event) {
      if (event.button !== 0) return;
      dragged.current = null;
      dragStart = root.contains(event.target) && event.target.closest?.('.superdoc-text-run')
        ? [event.clientX, event.clientY] : null;
    }
    function end(event) {
      if (event.button !== 0) return;
      rememberSelection();
      if (!dragged.current && dragStart && root.contains(event.target) &&
        Math.hypot(event.clientX - dragStart[0], event.clientY - dragStart[1]) > 4) {
        dragged.current = { document:latestDocument.current, start:dragStart, end:[event.clientX,event.clientY],
          rects:[], text:null };
      }
      dragStart = null;
    }
    view.addEventListener('mousedown', start, true);
    view.addEventListener('mouseup', end, true);
    doc.addEventListener('selectionchange', rememberSelection, true);
    return () => {
      view.removeEventListener('mousedown', start, true);
      view.removeEventListener('mouseup', end, true);
      doc.removeEventListener('selectionchange', rememberSelection, true);
    };
  }, [host]);

  function capture(event) {
    setFailure('');
    const instance = editor.current;
    if (!enabled || locked.current || pending || !instance || !event.target.closest('.superdoc-page, .superdoc-fragment')) {
      event.preventDefault();
      return;
    }
    const { selection, viewport } = instance.ui;
    const { clientX:x, clientY:y } = event;
    const snapshot = selection.getSnapshot();
    const drag = dragged.current?.document === document ? dragged.current : null;
    const saved = drag && insideSelection(x, y, drag.rects, drag) ? drag : null;
    const currentRects = !snapshot.empty ? selection.getRects() : [];
    const hasSelection = Boolean(saved || (!snapshot.empty && snapshot.status === 'ready' && snapshot.selectionTarget
      && insideSelection(x, y, currentRects)));
    if (!hasSelection) {
      dragged.current = null;
      event.preventDefault();
      return;
    }
    const paragraphs = readBodyBlocks(instance.activeEditor.doc).catch(() => null);
    const point = saved ? Promise.all([positionAt(viewport, ...saved.start), positionAt(viewport, ...saved.end), paragraphs])
      .then(([from, to, rows]) => {
        if (!from || !to) return null;
        const start = from.start;
        const end = to.end;
        const order = start.blockId === end.blockId ? start.offset > end.offset
          : (rows?.findIndex(row => row.nodeId === start.blockId) ?? -1) > (rows?.findIndex(row => row.nodeId === end.blockId) ?? -1);
        return { ...from, start:order ? end : start, end:order ? start : end };
      }, () => null) : Promise.resolve(snapshot.selectionTarget);
    const quote = saved && saved.text === null
      ? Promise.all([point, paragraphs]).then(([target, rows]) => {
        if (!target || !rows) return '';
        const from = rows.findIndex(row => row.nodeId === target.start.blockId);
        const to = rows.findIndex(row => row.nodeId === target.end.blockId);
        if (from < 0 || to < from) return '';
        return rows.slice(from, to + 1).map((row, i) => (row.text ?? '').slice(
          i === 0 ? target.start.offset : 0, from + i === to ? target.end.offset : undefined)).join('\n');
      }) : Promise.resolve(saved?.text ?? snapshot.quotedText ?? '');
    const rects = saved?.rects ?? currentRects;
    const anchor = rects[0] ? { x:rects[0].left, y:rects[0].bottom, top:rects[0].top } : { x, y, top:y };
    setContext({ instance, document, point, paragraphs, quote, rects, anchor });
  }

  async function run(action, selected, text = '') {
    if (locked.current || !enabled || editor.current !== selected.instance || document !== selected.document) return false;
    locked.current = true;
    setBusy(true);
    setFailure('');
    let mutated = false;
    let staged = pending;
    const instance = selected.instance;
    async function save(change) {
      staged = change;
      setPending(change);
      const committed = await commit(change.updated);
      if (!committed) throw Error('文书未保存，请重新打开案卷后重试。');
      setPending(null);
      dragged.current = null;
      setUndo({ before:document, after:committed, label:action });
      return true;
    }
    try {
      if (staged) return await save(staged);
      const target = await selected.point;
      if (target?.start.kind !== 'text' || target.end.kind !== 'text') throw Error('请在正文中重新选择文字或放置光标。');
      const api = instance.activeEditor.doc;
      const before = await selected.paragraphs;
      if (!before) throw Error('暂时无法读取正文，请重试。');
      if (editor.current !== instance) return false;
      const ids = [...new Set([target.start.blockId, target.end.blockId])];
      if (!document.file && ids.includes(before[0]?.nodeId)) throw Error('请选择正文中的有效段落位置。');
      let updated;
      if (action === '批注') {
        const note = document.file ? { quote:await selected.quote, text } : projectedNote(before, target, text);
        if (!note || !note.quote.trim()) throw Error('请先选中需要批注的正文。');
        note.id = crypto.randomUUID();
        note.author = author;
        if (document.file) {
          instance.setDocumentMode('editing');
          const result = await api.comments.create({ target, text, author, externalId:note.id });
          if (!result.success) throw Error('无法为当前选区添加批注。');
          mutated = true;
        }
        updated = { ...document, selectionNotes:[...(document.selectionNotes || []), note] };
      } else {
        instance.setDocumentMode('editing');
        const result = await applyContextEdit(api, action, target, text);
        if (!result.success) throw Error('当前段落或选区无法执行此操作。');
        mutated = true;
        const after = !document.file || document.items.some(item => item.box) ? await readBodyBlocks(api) : [];
        if (document.file) {
          updated = { ...document, phase:'awaiting', items:document.items.map(issue => (
            { ...issue, status:'pending', audit:'正文已修改，待重新核验' })) };
        } else {
          updated = updateProjectedBody(document, before, after, ids);
          const range = projectedRange(before, target);
          if (range && document.selectionNotes?.length) {
            const oldLength = document.paragraphs.join('').length;
            const newLength = updated.paragraphs.join('').length;
            updated.selectionNotes = reanchorNotes(document.selectionNotes, range.start, range.end,
              newLength - oldLength + range.end - range.start);
          }
        }
        const anchor = point => ({ block:before.findIndex(row => row.nodeId === point.blockId), offset:point.offset });
        updated = rebaseReviewBoxes(document, updated, before, after, {
          start:anchor(target.start), end:anchor(target.end), nodeIds:ids,
        });
        if (selected.issueId) updated.items = updated.items.map(issue => issue.id === selected.issueId
          ? { ...issue, text:issue.box ? issue.text : text, status:'pending', candidates:[], source:undefined,
            audit:'正文已修改，待重新核验' }
          : issue);
      }
      if (document.file) updated.workingFile = await instance.export({ triggerDownload:false });
      if (editor.current !== instance) return false;
      return await save({ updated, selected, action, mutated });
    } catch (error) {
      if (editor.current === instance) {
        setFailure(error.message || String(error || '正文修改失败，请重试。'));
        if (mutated && !staged) reset();
      }
      return false;
    } finally {
      if (editor.current === instance) instance.setDocumentMode('viewing');
      setBusy(false);
      locked.current = false;
    }
  }

  async function choose(action) {
    if (action === '编辑' || action === '批注') {
      const text = await context.quote;
      if (!text) { setFailure('请重新选中需要处理的正文。'); return; }
      if (context.instance === editor.current) setInput({ action, context, text, value:action === '编辑' ? text : '' });
    } else {
      void run(action, context);
    }
  }

  async function undoEdit() {
    if (locked.current || document !== undo?.after) return;
    locked.current = true;
    setBusy(true);
    try {
      const committed = await commit({ ...undo.before, ...numberReviewItems(document, undo.before.items) });
      if (!committed) throw Error('撤销未保存，请重新打开案卷后重试。');
      dragged.current = null;
      setUndo(null);
    } catch (error) { setFailure(error.message || String(error)); }
    finally { locked.current = false; setBusy(false); }
  }

  function cancelInput() {
    if (locked.current) return;
    if (pending?.mutated) reset();
    setPending(null);
    setInput(null);
    setFailure('');
  }

  const view = host.current?.ownerDocument.defaultView;
  const notes = document.selectionNotes ?? [];
  const title = input?.action === '编辑' ? '编辑选中文本' : input?.action === '批注' ? '添加批注' : input?.action;
  const anchor = input?.context.anchor;
  const dialogStyle = anchor && view && {
    left:Math.max(8, Math.min(anchor.x, view.innerWidth - Math.min(360, view.innerWidth - 16) - 8)),
    top:anchor.y + 264 <= view.innerHeight ? anchor.y + 5 : undefined,
    bottom:anchor.y + 264 > view.innerHeight ? Math.min(view.innerHeight - 200, Math.max(8, view.innerHeight - anchor.top + 5)) : undefined,
  };
  return <>
    {notes.length > 0 && <details className="document-selection-notes">
      <summary>批注（{notes.length}）</summary>
      <ul>{notes.map(note => <li key={note.id}><q>{note.quote}</q><span>{note.text}</span>
        {note.detached && <small>原选区已变更</small>}</li>)}</ul>
    </details>}
    <ContextMenu.Root>
      <ContextMenu.Trigger asChild onContextMenu={capture}><div className="superdoc-content" ref={host} /></ContextMenu.Trigger>
      <ContextMenu.Portal><ContextMenu.Content className="document-context-menu" aria-label="文书操作">
        {['编辑', '删除', '批注'].map(action => <ContextMenu.Item key={action}
          disabled={!context || busy} onSelect={() => choose(action)}>{action}</ContextMenu.Item>)}
      </ContextMenu.Content></ContextMenu.Portal>
    </ContextMenu.Root>
    {failure && !input && <div className="superdoc-status" role="alert">{failure}
      {pending && <>
        <Button small disabled={busy} onClick={() => void run(pending.action, pending.selected)}>重试保存</Button>
        <Button small disabled={busy} onClick={cancelInput}>取消更改</Button>
      </>}
    </div>}
    {undo?.after === document && view && createPortal(<div className="document-undo" role="status">
      <span>{undo.label === '批注' ? '已添加批注' : '已更新文书'}</span>
      <Button small disabled={busy} onClick={undoEdit}>撤销</Button>
    </div>, view.document.body)}
    {input && <Dialog.Root open onOpenChange={open => { if (!open) cancelInput(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="ui-overlay document-context-overlay" />
        {input.context.rects.map((rect, index) => <div aria-hidden="true" key={index} className="document-context-selection"
          style={{ left:rect.left, top:rect.top, width:rect.width, height:rect.height }} />)}
        <Dialog.Content className="ui-dialog document-context-input" style={dialogStyle} aria-describedby={undefined}>
          <form className="fm-box" onSubmit={async event => {
            event.preventDefault();
            const value = new FormData(event.currentTarget).get('text');
            const text = input.action === '批注' ? value.trim() : value;
            if (input.action === '批注' && !text) { setFailure('请输入批注内容。'); return; }
            if ((!pending && text === input.value) || await run(input.action, input.context, text)) setInput(null);
          }}>
            <div className="fm-h"><Dialog.Title>{title}</Dialog.Title></div>
            {input.action === '批注' && <blockquote>{input.text}</blockquote>}
            <label className="fld">{input.action === '批注' ? '批注内容' : '正文内容'}
              <textarea name="text" rows={4} readOnly={Boolean(pending)} required={input.action !== '编辑'}
                placeholder={input.action === '编辑' ? '留空并确认将删除这段原文' : undefined} defaultValue={input.value} /></label>
            {failure && <p role="alert">{failure}</p>}
            <footer className="fm-ft"><Button type="button" disabled={busy} onClick={cancelInput}>取消</Button>
              <Button kind="primary" disabled={busy}>{pending ? '重试保存' : input.action === '批注' ? '保存批注' : '确认'}</Button></footer>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>}
  </>;
}
