const unread = Symbol('unread');
const coverageLabels = {
  FULL: '现有证据能够完整支持该项主张。',
  PARTIAL: '现有证据只能部分支持该项主张。',
  NONE: '现有证据未能支持该项主张。',
  UNCERTAIN: '现有证据的含义尚不明确，暂无法判断。',
};
const referenceLabels = {SUPPORT: '支持材料', OPPOSE: '反向材料', CONTEXT: '背景材料'};
const completeStringFields = new Set(['coverage', 'relation', 'fragment_id', 'claim_id', 'evidence_id', 'span_id']);

// 只读取符合 JSON 语法的已接收前缀，未闭合的字符串仍可显示已完整到达的字符。
function readJsonPrefix(text) {
  let offset = 0;
  const stringToken = /"((?:[^"\\\u0000-\u001f]|\\(?:["\\/bfnrt]|u[\da-fA-F]{4}))*)(")?/y;
  const scalarToken = /(?:true|false|null|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?)/y;
  function skipSpace() {
    while (offset < text.length && /\s/.test(text[offset])) offset++;
  }
  function readString() {
    stringToken.lastIndex = offset;
    const match = stringToken.exec(text);
    if (!match) return null;
    offset = stringToken.lastIndex;
    let value = JSON.parse(`"${match[1]}"`);
    if (!match[2]) value = value.replace(/[\uD800-\uDBFF]$/, '');
    return {value, closed: Boolean(match[2])};
  }
  function readObject(depth) {
    const output = Object.create(null);
    offset++;
    skipSpace();
    while (offset < text.length && text[offset] !== '}') {
      const key = readString();
      if (!key?.closed) return output;
      skipSpace();
      if (text[offset] !== ':') return output;
      offset++;
      const value = readValue(depth, !completeStringFields.has(key.value));
      if (value === unread) return output;
      output[key.value] = value;
      skipSpace();
      if (text[offset] !== ',') break;
      offset++;
      skipSpace();
    }
    if (text[offset] === '}') offset++;
    return output;
  }
  function readArray(depth) {
    const output = [];
    offset++;
    skipSpace();
    while (offset < text.length && text[offset] !== ']') {
      const value = readValue(depth);
      if (value === unread) return output;
      output.push(value);
      skipSpace();
      if (text[offset] !== ',') break;
      offset++;
      skipSpace();
    }
    if (text[offset] === ']') offset++;
    return output;
  }
  function readValue(depth, allowPartialString = true) {
    if (depth > 32) return unread;
    skipSpace();
    if (text[offset] === '"') {
      const token = readString();
      return token && (token.closed || allowPartialString) ? token.value : unread;
    }
    if (text[offset] === '{') return readObject(depth + 1);
    if (text[offset] === '[') return readArray(depth + 1);
    scalarToken.lastIndex = offset;
    const match = scalarToken.exec(text);
    if (!match) return unread;
    offset = scalarToken.lastIndex;
    if (offset < text.length && !/[\s,}\]]/.test(text[offset])) return unread;
    return JSON.parse(match[0]);
  }
  return readValue(0);
}

const list = value => Array.isArray(value) ? value : [];
const asText = value => typeof value === 'string' ? value.trim() : '';

function appendLine(lines, label, value, tone = '') {
  const text = asText(value);
  if (text) lines.push({label, text, tone});
}

function appendAssessment(lines, assessment) {
  if (!assessment || typeof assessment !== 'object') return;
  const coverage = asText(assessment.coverage);
  appendLine(lines, '模型判断', coverageLabels[coverage], coverage === 'FULL' ? 'supported' : 'review');
  appendLine(lines, '判断依据', assessment.reason);
  for (const reference of list(assessment.references)) {
    if (!reference || typeof reference !== 'object') continue;
    const quote = asText(reference.quote);
    const reason = asText(reference.reason);
    const sourceId = asText(reference.span_id) || asText(reference.evidence_id);
    const text = [quote && `“${quote}”`, reason, sourceId && `（模型引用编号 ${sourceId}）`].filter(Boolean).join(' ');
    appendLine(lines, asText(referenceLabels[reference.relation]) || '证据说明', text);
  }
  for (const missing of list(assessment.missing)) appendLine(lines, '待补材料', missing, 'review');
}

export function readableModelOutput(text, {gap = false, missingPrefix = false} = {}) {
  if (missingPrefix) return [];
  if (typeof text !== 'string' || !text.trim()) return [];
  // 丢失中间内容时只读取缺口之前的可验证文本，避免把两侧内容拼成一个模型结论。
  const prefix = gap ? text.split('\n[部分输出未接收]\n', 1)[0] : text;
  if (gap && !/^\s*(?:\{|\[)/.test(prefix)) return [];
  const root = readJsonPrefix(prefix);
  if (typeof root === 'string' && root.trim()) return [{fragmentId: '', lines: [{label: '', text: root, tone: ''}]}];
  if (!root || typeof root !== 'object') return [];
  const blocks = [];
  const items = Array.isArray(root) ? root : Array.isArray(root.items) ? root.items : [root];
  for (const item of items) {
    if (!item || typeof item !== 'object') continue;
    const fragmentId = asText(item.fragment_id);
    const add = (lines, claimId = '') => {if (lines.length || claimId) blocks.push({fragmentId, claimId, lines});};
    for (const claim of list(item.claims)) {
      if (!claim || typeof claim !== 'object') continue;
      const lines = [];
      const statement = asText(claim.statement);
      appendLine(lines, statement ? '核对事实' : '原文表述', statement || claim.quote, 'fact');
      appendAssessment(lines, claim.assessment || claim);
      add(lines, asText(claim.claim_id));
    }
    for (const assessment of list(item.assessments)) {
      const lines = [];
      appendAssessment(lines, assessment);
      add(lines, asText(assessment?.claim_id));
    }
    for (const excluded of list(item.excluded_spans)) {
      if (!excluded || typeof excluded !== 'object') continue;
      const lines = [];
      appendLine(lines, '暂不纳入事实核对', excluded.quote);
      appendLine(lines, '排除理由', excluded.reason);
      add(lines);
    }
    if (item.overflow === true) add([{label: '核验范围', text: '模型报告本轮仍有事实未完整列出。', tone: 'review'}]);
    if (!item.claims && !item.assessments && !item.excluded_spans) {
      const lines = [];
      appendLine(lines, '核对事实', item.statement || item.quote, 'fact');
      appendAssessment(lines, item.assessment || item);
      add(lines);
    }
  }
  return blocks;
}

// 批量模型只收到 b1、b2 等批内编号，按该批原始片段的开始/无效事件顺序回切。
export function resolveModelFragment(row, fragmentId, activity, eventsDropped = false) {
  if (row.id) return {id: row.id, label: ''};
  const slot = /^b([1-9]\d*)$/.exec(fragmentId || '');
  const fallback = {id: '', label: slot ? `本批第 ${slot[1]} 个片段` : fragmentId ? `模型片段 ${fragmentId}` : ''};
  if (!row.batch || eventsDropped || !fragmentId) return fallback;
  const ids = [];
  for (const event of activity) {
    if (event.seq >= row.seq) break;
    if (event.batch !== row.batch) continue;
    if (event.kind === 'gap') return fallback;
    if (event.kind === 'progress' && event.stage === 'fragment' && ['started', 'invalid'].includes(event.state) && event.id && !ids.includes(event.id)) ids.push(event.id);
  }
  const id = slot ? ids[Number(slot[1]) - 1] : ids.includes(fragmentId) ? fragmentId : '';
  return id ? {id, label: ''} : fallback;
}

export function modelClaimLabel(id) {
  if (!id) return '';
  const fact = /^c([1-9]\d*)$/.exec(id);
  return fact ? `第 ${fact[1]} 项待证事实` : `待核要点 ${id}`;
}
