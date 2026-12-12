import { automaticRanges, boxTarget, chunkTableText, rangeInBlock, reviewNodeText } from './review-boxes.mjs';

export async function readBodyBlocks(doc) {
  const rows = [];
  for (;;) {
    const page = await doc.blocks.list({ offset:rows.length, limit:200, includeText:true });
    rows.push(...page.blocks);
    if (rows.length >= page.total || !page.blocks.length) return rows;
  }
}

export async function readTableRanges(doc, rows) {
  const tables = new Map();
  for (const [block, row] of rows.entries()) {
    if (row.nodeType !== 'table') continue;
    const ranges = [];
    const within = { kind:'block', nodeType:'table', nodeId:row.nodeId };
    for (let offset = 0;;) {
      const page = await doc.find({ select:{type:'node', nodeType:'paragraph'}, within, includeNodes:true, offset, limit:200 });
      for (const { address, node } of page.items) {
        const text = reviewNodeText(node);
        if (text.trim()) ranges.push({ block:null, nodeId:address.nodeId, start:0, end:text.length, text });
      }
      offset += page.items.length;
      if (offset >= page.total || !page.items.length) break;
    }
    tables.set(block, ranges);
  }
  return tables;
}

export async function readReviewTargets(api, item, rows) {
  const hasTableChunk = item.items.some(issue => issue.chunk && chunkTableText(issue.chunk.text ?? issue.text) !== null);
  const tables = hasTableChunk ? await readTableRanges(api, rows).catch(() => undefined) : undefined;
  const automatic = automaticRanges(item.items, rows, item.file ? 0 : 1, tables);
  const occurrences = new Map();
  return Promise.all(item.items.map(async issue => {
    const cell = issue.position?.match(/^表格第 (\d+) 行第 (\d+) 列$/);
    let textRanges = issue.box?.current ?? automatic.get(issue.id) ?? [];
    if (!issue.box && !issue.chunk && cell && rows[issue.block]?.nodeType === 'table') {
      const key = JSON.stringify([issue.block,issue.position,issue.text]);
      const occurrence = occurrences.get(key) ?? 0;
      occurrences.set(key,occurrence+1);
      const { cells } = await api.tables.getCells({ nodeId:rows[issue.block].nodeId, rowIndex:Number(cell[1]) - 1,
        columnIndex:Number(cell[2]) - 1 });
      if (cells[0]) {
        const { items } = await api.find({ select:{ type:'text', pattern:issue.text }, within:cells[0].address });
        const found = items[occurrence];
        if (found) {
          const { nodeId } = found.address;
          const text = reviewNodeText(found.node ?? (await api.getNodeById({ nodeId })).node);
          let start = text.indexOf(issue.text);
          for (const other of items.slice(0,occurrence)) {
            if (other.address.nodeId === nodeId && start >= 0) start = text.indexOf(issue.text,start+issue.text.length);
          }
          if (start >= 0) textRanges = [{ block:null,nodeId,start,end:start+issue.text.length,text:issue.text }];
        }
      }
    }
    const ranges = await Promise.all(textRanges.map(range => boxTarget(api, rows, range)));
    return { id:issue.id, manual:Boolean(issue.box), textRanges, ranges:ranges.filter(Boolean) };
  }));
}

export async function applyContextEdit(doc, action, target, text) {
  if (action === '删除' || (action === '编辑' && text === '')) return doc.delete({ target, behavior:'exact' });
  if (action === '编辑') return doc.replace({ target, text });
  if (action === '新增内容') return doc.insert({ target, type:'text', value:text });
  throw Error('不支持此正文操作。');
}

export async function reviewSelection(api, rows, target, firstBodyBlock) {
  if (target?.start.kind !== 'text' || target.end.kind !== 'text') return [];
  const points = [target.start, target.end].map(point => ({ ...point, block:rows.findIndex(row => row.nodeId === point.blockId) }));
  const [first, last] = points.sort((a,b) => a.block-b.block || a.offset-b.offset);
  if (first.block < firstBodyBlock) {
    if (first.block !== -1 || first.blockId !== last.blockId) return [];
    const found = await api.getNodeById({ nodeId:first.blockId });
    const text = reviewNodeText(found.node).slice(first.offset,last.offset);
    return text?.trim() ? [{ block:null, nodeId:first.blockId, start:first.offset, end:last.offset, text }] : [];
  }
  return rows.slice(first.block, last.block + 1).flatMap((row, index) => {
    const block = first.block + index;
    return rangeInBlock(rows, block, index === 0 ? first.offset : 0, block === last.block ? last.offset : row.text?.length ?? 0);
  });
}

export async function reviewEditTarget(api, rows, ranges) {
  const first = ranges[0];
  const last = ranges.at(-1);
  if (ranges.some((range, index) => {
    if (index === 0) return false;
    const prior = ranges[index-1];
    return range.block === null || prior.block === null || range.block <= prior.block || range.start !== 0 ||
      rows[prior.block]?.text?.length !== prior.end || rows.slice(prior.block + 1, range.block).some(row => row.text?.trim());
  })) return null;
  const left = await boxTarget(api, rows, first);
  const right = await boxTarget(api, rows, last);
  if (!left || !right) return null;
  const point = (target, offset) => ({ kind:'text', blockId:target.blockId, offset });
  return { kind:'selection', start:point(left,left.range.start), end:point(right,right.range.end) };
}

export function updateProjectedBody(document, before, after, ids) {
  const oldBody = before.slice(1);
  const body = after.slice(1);
  const locations = new Map(body.map(({nodeId}, index) => [nodeId, index]));
  const oldLocations = new Map(oldBody.map(({nodeId}, index) => [nodeId, index]));
  const fallback = locations.get(ids[0]) ?? 0;
  const paragraphs = body.map(row => row.text ?? '');
  let previousFormat;
  const format = body.map(({nodeId}) => {
    if (oldLocations.has(nodeId)) previousFormat = document.format?.[oldLocations.get(nodeId)];
    return previousFormat;
  });
  const items = document.items.map(issue => {
    if (issue.box || (issue.kind && !issue.inserted)) return issue;
    if (issue.chunk) return { ...issue, status:'pending', audit:'正文已修改，待重新核验' };
    const old = oldBody[issue.block];
    const located = locations.get(old?.nodeId);
    const block = located ?? fallback;
    if (located !== undefined && old.text === paragraphs[block]) return { ...issue, block };
    return { ...issue, block, text:paragraphs[block] ?? '', status:'pending', audit:'正文已修改，待重新核验' };
  });
  return { ...document, paragraphs, format, items, phase:'awaiting' };
}

function coordinates(blocks) {
  let offset = 0;
  return blocks.map(row => {
    const start = offset;
    offset += row.text?.length ?? 0;
    return { ...row, start, end:offset };
  });
}

export function projectedRange(rows, target) {
  const body = coordinates(rows.slice(1));
  const first = body.find(row => row.nodeId === target.start.blockId);
  const last = body.find(row => row.nodeId === target.end.blockId);
  if (!first || !last) return null;
  return { start:first.start + target.start.offset, end:last.start + target.end.offset };
}

export function projectedNote(rows, target, text) {
  const range = projectedRange(rows, target);
  if (!range || range.end <= range.start) return null;
  const quote = rows.slice(1).map(row => row.text ?? '').join('').slice(range.start, range.end);
  return { ...range, quote, text };
}

export function noteTarget(blocks, note) {
  if (note.detached || note.start >= note.end || !note.quote || blocks.map(row => row.text ?? '').join('').slice(note.start,note.end) !== note.quote) return null;
  const body = coordinates(blocks);
  const first = body.find(row => row.start <= note.start && note.start < row.end);
  const last = body.find(row => row.start < note.end && note.end <= row.end);
  const point = (row, offset) => ({ kind:'text', blockId:row.nodeId, offset:offset - row.start });
  return first && last ? { kind:'selection', start:point(first,note.start), end:point(last,note.end) } : null;
}

export function reanchorNotes(notes, start, end, insertedLength) {
  const shift = insertedLength - (end - start);
  return notes?.map(note => {
    if (note.detached || note.end <= start) return note;
    if (note.start >= end) return { ...note, start:note.start + shift, end:note.end + shift };
    return { ...note, detached:true };
  });
}
