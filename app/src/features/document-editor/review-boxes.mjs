const bodyRuns = '[data-layout-story="body"] .superdoc-text-run[data-pm-start]';

export function numberReviewItems(document, items = document.items) {
  const existing = new Map();
  let next = document.nextReviewNumber ?? 1;
  for (const item of document.items) {
    if (!Number.isInteger(item.reviewNumber)) continue;
    existing.set(item.id, item.reviewNumber);
    next = Math.max(next, item.reviewNumber + 1);
  }
  for (const item of [...document.items].sort((a, b) => (a.block ?? Infinity) - (b.block ?? Infinity))) {
    if (item.kind && !item.inserted) continue;
    if (!existing.has(item.id)) existing.set(item.id, next++);
  }
  const numbered = items.map(item => item.kind && !item.inserted ? item : { ...item, reviewNumber:existing.get(item.id) ?? next++ });
  return { items:numbered, nextReviewNumber:next };
}

export function orderReviewItems(items, positions = {}) {
  const block = item => item.box?.current[0]?.block ?? (item.block === undefined ? Infinity : item.block + 1);
  const anchors = items.filter(item => positions[item.id] && Number.isFinite(block(item)))
    .sort((a,b) => block(a)-block(b));
  function position(item) {
    if (positions[item.id]) return positions[item.id];
    const next = anchors.find(anchor => block(anchor) > block(item));
    if (next) {
      const { page, top } = positions[next.id];
      return { page, top, left:-Infinity };
    }
    return { page:Infinity, top:block(item), left:0 };
  }
  return [...items].sort((a, b) => {
    const left = position(a);
    const right = position(b);
    return left.page-right.page || left.top-right.top || left.left-right.left || block(a)-block(b) || a.reviewNumber-b.reviewNumber;
  });
}

function inlineText(inlines = []) {
  return inlines.map(inline => inline.run?.text ?? (inline.kind === 'tab' ? '\t'
    : inline.kind === 'lineBreak' ? '\n' : inlineText(inline.hyperlink?.inlines))).join('');
}

export function reviewNodeText(row) {
  return typeof row === 'string' ? row : row?.text ?? inlineText(row?.paragraph?.inlines);
}

export async function boxTarget(api, rows, range) {
  const row = range.block === null
    ? await Promise.resolve().then(() => api.getNodeById({ nodeId:range.nodeId })).then(result => result.node).catch(() => null)
    : rows[range.block];
  if (!row || reviewNodeText(row).slice(range.start, range.end) !== range.text) return null;
  return { kind:'text', blockId:range.block === null ? range.nodeId : row.nodeId,
    range:{ start:range.start, end:range.end } };
}

export function boxExcerpt(ranges) {
  return ranges.map((range, index) => {
    const previous = ranges[index - 1];
    if (!previous) return range.text;
    const sameBlock = previous.block === range.block && previous.nodeId === range.nodeId;
    return (sameBlock ? '…' : '\n') + range.text;
  }).join('');
}

export function reviewExcerptTargets(textRanges, targets, excerpt) {
  if (!excerpt || !textRanges.length || targets.length !== textRanges.length) return [];
  const positions = [];
  let normalized = '';
  for (const [index, { text }] of textRanges.entries()) {
    let offset = 0;
    for (const character of text) {
      const value = character.normalize('NFKC').replace(/\s/gu, '');
      normalized += value;
      for (let i = 0; i < value.length; i++) {
        positions.push({ index, start:offset, end:offset + character.length });
      }
      offset += character.length;
    }
  }
  const needle = excerpt.normalize('NFKC').replace(/\s/gu, '');
  if (!needle) return [];
  const start = normalized.indexOf(needle);
  if (start < 0 || normalized.indexOf(needle, start + 1) >= 0) return [];
  const first = positions[start];
  const last = positions[start + needle.length - 1];
  return targets.slice(first.index, last.index + 1).map((target,index,part) => ({
    ...target,
    range:{
      start:target.range.start + (index === 0 ? first.start : 0),
      end:index === part.length - 1 ? target.range.start + last.end : target.range.end,
    },
  }));
}

export function rangeInBlock(rows, block, start, end) {
  const quote = reviewNodeText(rows[block]).slice(start, end);
  return quote.trim() ? [{ block, start, end, text:quote }] : [];
}

const compact = value => value.replace(/\s/gu, '');

export function chunkTableText(text) {
  const lines = text.split('\n');
  const separator = /^\s*\|(?:\s*:?-+:?\s*\|)+\s*$/;
  if (!lines.every(line => /^\s*\|.*\|\s*$/.test(line)) || !lines.some(line => separator.test(line))) return null;
  return lines.filter(line => !separator.test(line))
    .map(line => (line.trim().slice(1,-1).match(/(?:\\.|[^|\\])+/g) ?? []).map(cell => cell.trim()
      .replace(/\\([|_\\])/g, '$1')
      .replace(/&(?:amp|lt|gt);/g, entity => ({ '&amp;':'&', '&lt;':'<', '&gt;':'>' })[entity]))
      .filter(Boolean).join('　')).join('\n');
}

export function automaticRanges(items, rows, firstBodyBlock, tables = new Map()) {
  const sourceRows = rows.map(row => row.nodeType === 'table' ? '\0' : reviewNodeText(row));
  const offsets = blockOffsets(sourceRows);
  const source = sourceRows.join('');
  const bodyStart = offsets[firstBodyBlock] ?? source.length;
  const body = compact(source.slice(bodyStart));
  const indices = [];
  const tableOffsets = new Map();
  for (let i = bodyStart; i < source.length; i++) {
    if (/\s/u.test(source[i])) continue;
    if (source[i] === '\0') tableOffsets.set(i, indices.length);
    indices.push(i);
  }
  let cursor = 0;
  const offsetsInBlock = new Map();
  const ranges = new Map();
  for (const item of items) {
    if (item.box || !item.chunk && item.position?.startsWith('表格第 ')) continue;
    const tableText = item.chunk ? chunkTableText(item.chunk.text ?? item.text) : null;
    if (tableText !== null) {
      for (const [block, table] of tables) {
        const position = tableOffsets.get(offsets[block]);
        if (position === undefined || position < cursor || !table.length ||
            compact(table.map(range => range.text).join('')) !== compact(tableText)) continue;
        ranges.set(item.id, table);
        cursor = position + 1;
        break;
      }
      continue;
    }
    const quote = compact(item.text ?? '');
    if (!quote) continue;
    if (!item.chunk && Number.isInteger(item.block)) {
      const block = item.block + firstBodyBlock;
      const text = reviewNodeText(rows[block]);
      const start = text.indexOf(item.text, offsetsInBlock.get(block) ?? 0);
      if (start >= 0) {
        offsetsInBlock.set(block, start + item.text.length);
        ranges.set(item.id, rangeInBlock(rows, block, start, start + item.text.length));
        continue;
      }
      if (compact(text) === quote) {
        ranges.set(item.id, rangeInBlock(rows, block, 0, text.length));
        continue;
      }
    }
    const matches = body.indexOf(quote, cursor);
    if (matches < 0 || (!item.chunk && body.indexOf(quote, matches + 1) >= 0)) continue;
    const start = indices[matches];
    cursor = matches + quote.length;
    const end = indices[cursor - 1] + 1;
    const matched = sourceRows.flatMap((text, block) => {
      const from = Math.max(0, start - offsets[block]);
      const to = Math.min(text.length, end - offsets[block]);
      return to > from ? rangeInBlock(rows, block, from, to) : [];
    });
    ranges.set(item.id, matched);
  }
  return ranges;
}

export function clipReviewSelection(selection, blocks) {
  const groups = [];
  const conflicts = new Set();
  let group = [];
  function cut() {
    if (group.length) groups.push(group);
    group = [];
  }
  for (const range of selection) {
    const overlaps = blocks.flatMap(({id, ranges}) => ranges.flatMap(occupied => {
      if (occupied.block !== range.block || occupied.nodeId !== range.nodeId ||
          occupied.start >= range.end || occupied.end <= range.start) return [];
      conflicts.add(id);
      return [occupied];
    })).sort((a,b) => a.start-b.start);
    const append = (start, end) => {
      const text = range.text.slice(start - range.start, end - range.start);
      if (text.trim()) group.push({ ...range, start, end, text });
    };
    let start = range.start;
    for (const occupied of overlaps) {
      if (occupied.start > start) append(start, occupied.start);
      cut();
      start = Math.max(start, occupied.end);
    }
    if (start < range.end) append(start, range.end);
  }
  cut();
  return { groups, conflicts:[...conflicts] };
}

export function removeReviewBlock(document, issue, ranges) {
  const updated = { ...document, ...numberReviewItems(document, document.items.filter(item => item.id !== issue.id)) };
  if (issue.box) return updated;
  const { id, text } = issue;
  return { ...updated, deletedReviewBlocks:[...(document.deletedReviewBlocks ?? []), { id, text, ranges }] };
}

export function verifiedReviewItems(document, generated) {
  const byId = new Map(generated.map(item => [item.id, item]));
  if (!document.deletedReviewBlocks?.length && !document.items.some(item => item.box || keepsEditedReviewBlock(item) && !byId.has(item.id))) {
    return numberReviewItems(document, generated);
  }
  // 人工调整过的文书沿用当前分界。新的自动分块结果可以更新同一块的核验，但不能恢复已删除的块。
  const items = document.items.map(issue => {
    const match = byId.get(issue.id);
    if (match && match.text === issue.text) return match;
    if (issue.box) return issue;
    return { ...issue, candidates:[], reason:'自动核验未返回此范围的结果，请人工核对。' };
  });
  return numberReviewItems(document, items);
}

export const keepsEditedReviewBlock = item => Boolean(!item.kind &&
  (item.note || item.clearedWarning || item.sources?.some(source => source.manual) || item.source?.manual));

function mergeRanges(ranges) {
  const merged = [];
  for (const range of ranges) {
    const last = merged.at(-1);
    if (last && last.block === range.block && last.nodeId === range.nodeId && last.end >= range.start) {
      if (range.end > last.end) {
        last.text += range.text.slice(last.end - range.start);
        last.end = range.end;
      }
    } else merged.push({ ...range });
  }
  return merged;
}

function positionedRuns(host) {
  return Array.from(host.querySelectorAll(bodyRuns), run => {
    const block = run.closest('[data-para-id]');
    // 渲染层的段落首字偏移为 1，文字区间从 0 开始。
    return { nodeId:block?.dataset.paraId, run, text:run.textContent, start:Number(run.dataset.pmStart) - 1,
      length:Number(run.dataset.pmEnd) - Number(run.dataset.pmStart), rect:run.getBoundingClientRect() };
  }).filter(run => run.nodeId && run.rect.width && run.rect.height && run.text);
}

function textNodes(run) {
  const walker = run.ownerDocument.createTreeWalker(run, 4);
  const nodes = [];
  let offset = 0;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    nodes.push({ node, start:offset, end:offset + node.length });
    offset += node.length;
  }
  return nodes;
}

export function pointInReviewText(host, x, y) {
  const runs = positionedRuns(host);
  const hit = runs.find(({rect}) => x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom);
  if (!hit) return null;
  const caret = host.ownerDocument.caretRangeFromPoint?.(x, y);
  const part = caret && textNodes(hit.run).find(({node}) => node === caret.startContainer);
  const point = { kind:'text', blockId:hit.nodeId, offset:hit.start + (part ? part.start + caret.startOffset : 0) };
  return { kind:'selection', start:point, end:point };
}

export function nearestBodyCaret(page, x, y, editableIds) {
  let closest;
  let distance = Infinity;
  for (const run of positionedRuns(page)) {
    if (!editableIds.has(run.nodeId)) continue;
    const { rect } = run;
    const vertical = Math.max(rect.top - y, y - rect.bottom, 0);
    const horizontal = Math.max(rect.left - x, x - rect.right, 0);
    const nextDistance = Math.hypot(vertical, horizontal);
    if (nextDistance >= distance) continue;
    distance = nextDistance;
    closest = run;
  }
  if (!closest) return null;
  const { rect, nodeId, start, length } = closest;
  const before = y < rect.top || (y <= rect.bottom && x < rect.left);
  const point = { kind:'text', blockId:nodeId, offset:before ? start : start + length };
  return { kind:'selection', start:point, end:point };
}

function blockOffsets(rows) {
  let offset = 0;
  return rows.map(row => {
    const start = offset;
    offset += reviewNodeText(row).length;
    return start;
  });
}

function changedText(before, after, start, end) {
  if (before === after) return { start:0, end:0, newEnd:0 };
  const suffix = before.slice(end);
  if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end < start ||
      !after.startsWith(before.slice(0,start)) || !after.endsWith(suffix)) return null;
  let newEnd = after.length - suffix.length;
  if (start > newEnd) return null;
  while (start < end && start < newEnd && before[start] === after[start]) start++;
  while (end > start && newEnd > start && before[end - 1] === after[newEnd - 1]) { end--; newEnd--; }
  return { start, end, newEnd };
}

function mapRange(from, to, edit) {
  if (to <= edit.start) return [from, to];
  const shift = edit.newEnd - edit.end;
  if (from >= edit.end) return [from + shift, to + shift];
  if (from <= edit.start && to >= edit.end && to + shift > from) return [from, to + shift];
  return null;
}

export function rebaseReviewBoxes(previous, updated, before, after, target) {
  const revision = (previous.boxRevision ?? 0) + 1;
  if (!previous.items.some(item => item.box)) return { ...updated, boxRevision:revision };
  const oldOffsets = blockOffsets(before);
  const newOffsets = blockOffsets(after);
  const start = target ? oldOffsets[target.start.block] + target.start.offset : -1;
  const end = target ? oldOffsets[target.end.block] + target.end.offset : -1;
  const edit = changedText(before.map(reviewNodeText).join(''), after.map(reviewNodeText).join(''), start, end);
  const items = updated.items.map(item => {
    if (!item.box?.current.length) return item;
    const current = [];
    for (const range of item.box.current) {
      if (range.block === null) {
        if (target?.nodeIds?.includes(range.nodeId)) return detached(item);
        current.push(range);
        continue;
      }
      const bounds = edit && mapRange(oldOffsets[range.block] + range.start, oldOffsets[range.block] + range.end, edit);
      if (!bounds) return detached(item);
      after.forEach((row, block) => {
        const text = reviewNodeText(row);
        const from = Math.max(0, bounds[0] - newOffsets[block]);
        const to = Math.min(text.length, bounds[1] - newOffsets[block]);
        if (to > from) current.push({ block, start:from, end:to, text:text.slice(from,to) });
      });
    }
    if (!current.length) return detached(item);
    const ranges = mergeRanges(current);
    return { ...item, text:boxExcerpt(ranges), box:{ ...item.box, current:ranges } };
  });
  return { ...updated, boxRevision:revision, items };
}

function detached(item) {
  return { ...item, status:'pending', reason:'正文已变更，请重新定位。', box:{ ...item.box, current:[] } };
}
