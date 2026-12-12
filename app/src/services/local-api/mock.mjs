import { asBrowserFile } from './local-file.mjs';
import { refreshLinkedLegalReview } from './review-rules.mjs';

export const types = ['民事起诉状', '民事答辩状（一审）', '民事反诉状', '证据清单', '质证意见', '民事代理词', '民事上诉状', '二审答辩状'];
const textExtensions = /\.(txt|md|markdown|csv|tsv)$/i;
const documentExtensions = /\.(docx|txt|md)$/i;
export const id = () => globalThis.crypto.randomUUID();
export const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
export const isRed = item => ['fail', 'miss'].includes(item.status);
export const isYellow = item => item.status === 'warn';
export const canExport = doc => !!doc && doc.phase === 'ready' && !doc.blocked && doc.consistency?.status !== 'blocked' &&
  (doc.file || doc.paragraphs.some(paragraph => paragraph.trim())) &&
  !doc.items.some(item => isRed(item) || item.rechecking || item.awaitingRecheck);
export const splitText = value => value.trim().split(/\n\s*\n|\n/).map(text => text.trim()).filter(Boolean);
export const regionList = value => splitText(value).map((text, index) => ({ id: `r${index + 1}`, text, page: 1 }));
export const fileKey = file => [file.webkitRelativePath || file.name, file.size, file.lastModified].join('\0');
export const uniqueFiles = files => [...new Map(files.map(file => [fileKey(file), file])).values()];
export const queuedMaterials = files => uniqueFiles(files).map(file => ({
  id: id(), name: file.webkitRelativePath || file.name, file, status: 'queued', regions: [],
}));

export const duplicateCaseNameMessage = '案件名称已存在，请换一个名称。';

export function hasCaseName(cases, name) {
  const trimmed = name.trim();
  return !!trimmed && cases.some(value => !value.sample && value.name.trim() === trimmed);
}

export function createCase(form, files, cases = []) {
  if (![form.name, form.plaintiff, form.defendant, form.side].every(value => value?.trim()) || !files.length) {
    throw Error('请填写案件信息并选择至少一份案件原材料。');
  }
  if (hasCaseName(cases, form.name)) throw Error(duplicateCaseNameMessage);
  return { ...form, name: form.name.trim(), id: id(), materials: queuedMaterials(files), documents: [] };
}

export async function nextMaterial(material) {
  try {
    const file = textExtensions.test(material.file.name) ? await asBrowserFile(material.file) : null;
    const value = file ? await file.text() : '';
    const lines = value.split(/\r\n|\r|\n/);
    const regions = lines.flatMap((line, index) => line.trim() ? [{ text: line.trim(), sourceLine: index }] : [])
      .map((region, index) => ({ ...region, id: `r${index + 1}`, page: 1 }));
    if (!regions.length) throw Error(value ? '文件无可读文字' : '模拟解析未提取文字，请在材料页补录');
    const readingMarkdown = /\.(md|markdown)$/i.test(material.file.name) ? value : null;
    return { ...material, file, status: 'ready', regions, readingMarkdown, readingFromSource: readingMarkdown !== null };
  } catch (error) {
    return { ...material, status: 'error', error: error.message };
  }
}

export const supportsDocument = file => documentExtensions.test(file.name);

export async function createDocument(file, title) {
  if (!types.includes(title) || !supportsDocument(file)) throw Error('请选择支持的文书格式和类型');
  file = await asBrowserFile(file);
  const docx = /\.docx$/i.test(file.name);
  const paragraphs = docx ? [] : splitText(await file.text()).filter((line, index) => index !== 0 || line !== title);
  if (docx) {
    const bytes = new Uint8Array(await file.slice(0, 4).arrayBuffer());
    if (bytes.length !== 4 || bytes[0] !== 80 || bytes[1] !== 75) throw Error('DOCX 文件无法读取');
  } else if (!paragraphs.length) {
    throw Error('文书没有可读正文');
  }
  return {
    id: id(), title, name: file.name, file: docx ? file : null, paragraphs, phase: 'running',
    items: [{ id: id(), block: 0, label: '事实陈述', text: paragraphs[0] || '请核对原文中的事实陈述。', title: '核实事实依据', reason: '需要补充或人工核对证据来源。', status: 'miss' }],
  };
}

export const linkedReviewSources = item => item.sources ?? (item.source ? [item.source] : []);

export function refreshMaterialSources(item, material) {
  const sources = linkedReviewSources(item);
  if (!sources.some(source => source.material === material.id)) return item;
  let detached = false;
  const updated = sources.flatMap(source => {
    if (source.material !== material.id) return [source];
    const ids = source.materialRegionIds ?? [source.region];
    const selected = ids.map(id => material.regions.find(region => region.id === id)).filter(Boolean);
    if (selected.length === ids.length && selected.map(region => region.text).join('\n') === source.text) {
      return [{ ...source, parseRevision:material.parseRevision }];
    }
    const matches = material.regions.filter(region => region.text === source.text);
    if (matches.length === 1) return [{ ...source, region:matches[0].id, materialRegionIds:[matches[0].id], parseRevision:material.parseRevision }];
    detached = true;
    return [];
  });
  return { ...item, source:updated[0], ...(item.sources ? { sources:updated } : {}),
    ...(detached ? { status:'pending', clearedWarning:false, reason:'材料摘录已变更，请重新选择出处。',
      audit:reviewAudit(item,{},'材料解析已更新，原出处待重新选择') } : {}) };
}

export function reviewItem(item, action) {
  if (action.kind === 'clear-warning' && !item.rechecking && !item.awaitingRecheck && ['fail','miss','warn'].includes(item.status)) {
    return { ...item, status:'pass', issue:undefined, diff:undefined, impact:undefined, clearedWarning:true,
      reason:'已人工清除预警，按人工确认通过。',
      audit:reviewAudit(item,action,`人工清除预警 · 原判定 ${action.verdict} · ${item.impact?.reason || item.reason || '暂无判据'}`),
    };
  }
  if (action.kind === 'note') {
    const note = action.reason.trim();
    return { ...item, note, audit:reviewAudit(item, action, note ? '保存手写批注' : '清除手写批注') };
  }
  if (action.kind === 'source') {
    const sources = [...(action.sources ?? linkedReviewSources(item))];
    const added = { ...action.source, manual:true };
    if (action.index !== undefined && !sources[action.index]) throw Error('出处已更新，请重新选择要更换的出处。');
    const current = sources[action.index];
    const duplicate = source => ['kind','material','region','name','location','text'].every(key => source[key] === added[key]) &&
      (source.excerpt ?? source.text) === (added.excerpt ?? added.text);
    const index = action.index ?? sources.findIndex(duplicate);
    if (index < 0) sources.push(added);
    else sources[index] = added;
    const linked = sources.filter(source => source === added || !duplicate(source));
    return refreshLinkedLegalReview({ ...item, sources:linked, source:linked[0],
      audit:reviewAudit(item, action, `${current ? '更换' : '新增'}关联出处 · ${added.name}`),
    });
  }
  return item;
}

export function reviewAudit(item, { actor, t }, msg) {
  const history = Array.isArray(item.audit) ? item.audit : item.audit ? [{ msg:item.audit }] : [];
  return [...history, { actor, t, msg }];
}
