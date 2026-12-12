import { asBrowserFile } from './local-file.mjs';
import { elementType, materialRegionLocation, requiredReviewSources, sameReviewText, verifySelectedPassage } from './review-rules.mjs';
import { chunkTableText, verifiedReviewItems } from '../../features/document-editor/review-boxes.mjs';

const MAX_FILE_SIZE = 100 * 1024 * 1024;
const LARGE_MATERIAL_SIZE = 20 * 1024 * 1024;
const MAX_MATCH_REGIONS = 3000;
const MAX_MATCH_BYTES = 8 * 1024 * 1024;
const MAX_MATCH_CANDIDATES = 3;

export function materialImportLanes(materials) {
  const small = [], large = [];
  for (const material of materials) {
    const queue = material.file?.size > LARGE_MATERIAL_SIZE ? large : small;
    queue.push(material);
  }
  return { small, large };
}

export function createMaterialImportQueue() {
  const large = [], small = [];
  const primary = { busy:false }, companion = { busy:false };

  function start(channel, job, lane) {
    if (!job) return;
    channel.busy = true;
    void job(lane).finally(() => {
      channel.busy = false;
      dispatch();
    });
  }

  function dispatch() {
    if (!primary.busy) {
      const nextLarge = large.shift();
      if (nextLarge) start(primary, nextLarge, 'large');
      else start(primary, small.shift(), '');
    }
    if (!companion.busy) start(companion, small.shift(), 'small');
  }

  return (materials, process) => {
    const batch = materialImportLanes(materials);
    const enqueue = (queue, material) => new Promise((resolve, reject) => {
      queue.push(async lane => {
        try { await process(material, lane); resolve(); }
        catch (error) { reject(error); }
      });
    });
    const done = [...batch.large.map(material => enqueue(large, material)), ...batch.small.map(material => enqueue(small, material))];
    dispatch();
    return Promise.all(done);
  };
}

export function usesDocling(caseFile) {
  return !caseFile?.sample && Boolean(globalThis.__TAURI__?.core?.invoke);
}

async function call(command, input, options) {
  const response = JSON.parse(await globalThis.__TAURI__.core.invoke(command, input, options));
  if (response.error) throw Error(response.error);
  return response.result;
}

async function processFile(file, mode, materialId = '', revision = 1, page = 0, parseCase = '', importLane = '') {
  if (file.size > MAX_FILE_SIZE) throw Error('文件超过 100 MB。');
  const source = await asBrowserFile(file);
  if (source.size > MAX_FILE_SIZE) throw Error('文件超过 100 MB。');
  // 语义分片始终接收 DOCX，SuperDoc 导出的工作稿可能没有文件名。
  const extension = mode === 'segment' ? 'docx' : /\.([a-z0-9]{1,12})$/i.exec(source.name)?.[1]?.toLowerCase();
  if (!extension) throw Error('无法确定文件格式。');
  const result = await call('process_docling_file', await source.arrayBuffer(), {
    headers: {
      'x-lawverify-extension': extension,
      'x-lawverify-mode': mode,
      'x-lawverify-material': materialId,
      'x-lawverify-revision': String(revision),
      'x-lawverify-page': String(page),
      ...(parseCase ? { 'x-lawverify-parse-case': parseCase } : {}),
      ...(importLane ? { 'x-lawverify-import-lane': importLane } : {}),
    },
  });
  return { source, result };
}

export async function renderPdfPage(file, page) {
  const { result } = await processFile(file, 'render', '', 1, page);
  const bytes = Uint8Array.from(atob(result.image), char => char.charCodeAt(0));
  return { count: result.count,
    image:new File([bytes], `${file.name} · 第 ${page} 页`, { type:'image/jpeg' }) };
}

export async function parseMaterial(material, supplement = false, reportProgress, caseId = '', importLane = '') {
  const revision = (material.parseRevision ?? 0) + 1;
  const progress = event => {
    const [id, receivedRevision, done, total] = event.detail ?? [];
    if (id === material.id && receivedRevision === revision && Number.isInteger(done) &&
      Number.isInteger(total) && done >= 0 && done <= total && total <= 500) {
      reportProgress(total > 1 ? { done, total } : null);
    }
  };
  if (reportProgress) globalThis.addEventListener('lawverify:parse-progress', progress);
  try {
    const { source:file, result:parsed } = await processFile(
      material.file, supplement ? 'supplement' : 'parse', material.id, revision, 0, caseId, importLane,
    );
    const regions = parsed.segments.map(segment => ({
      ...segment,
      sourceLine: /\.(txt|csv|tsv)$/i.test(file.name) && segment.locator.paragraph
        ? segment.locator.paragraph - 1 : undefined,
    }));
    const readingMarkdown = regions.length && /\.(md|markdown)$/i.test(file.name) ? await file.text() : null;
    return {
      file, regions, status: regions.length ? 'ready' : 'error',
      error: regions.length ? null : parsed.warnings[0] || '本文件未提取到可读文字，可补充识别或手动补录。',
      parseRevision: parsed.parseRevision, coverage: parsed.coverage, warnings: parsed.warnings,
      readingMarkdown, readingFromSource: readingMarkdown !== null,
    };
  } catch (error) {
    return { status:'error', error:error?.message || String(error || '本机解析失败。') };
  } finally {
    if (reportProgress) globalThis.removeEventListener('lawverify:parse-progress', progress);
  }
}

export async function segmentDocument(file) {
  return (await processFile(file, 'segment')).result;
}

export function doclingReviewItems(document, materials, waiting = false) {
  const previous = document.items.filter(item => !item.kind && !item.box);
  const reserved = new Set(document.items.map(item => item.id));
  const used = new Set();
  const chunks = document.chunks.map(chunk => ({ chunk, text:chunkTableText(chunk.text) ?? chunk.text }));
  const generated = chunks.map(({ chunk, text }) => {
    const sameText = previous.filter(item => item.text === text);
    const prior = sameText.find(item => item.chunk?.id === chunk.id && !used.has(item.id)) ??
      (sameText.length === 1 && chunks.filter(row => row.text === text).length === 1 &&
        !used.has(sameText[0].id) ? sameText[0] : undefined);
    let id = prior?.id ?? `${document.id}/chunk/${chunk.id}`;
    if (!prior) while (reserved.has(id)) id += '/new';
    used.add(id);
    const type = elementType(text, document.title);
    const item = { ...prior, id, type, text, chunkId:chunk.id, chunk, candidates:undefined };
    if (!waiting) return verifySelectedPassage(item, document.title, materials);
    if (item.clearedWarning || item.status === 'note') return item;
    return { ...item, status:'pending', requiredSources:requiredReviewSources(type,text),
      reason:'等待拆解复核与出处核验。' };
  });
  const generatedIds = new Set(generated.map(item => item.id));
  return verifiedReviewItems(document, generated).items.filter(item => !item.kind).map(item =>
    waiting || generatedIds.has(item.id) ? item : verifySelectedPassage(item, document.title, materials));
}

function isIsolatedDigit(text) {
  // 单个数字区域缺少货币单位和交易上下文，不能充当金额证据。
  return /^[0-9零〇一二两兩三四五六七八九壹贰貳叁參肆伍陆陸柒捌玖][\s,。.!?;、]*$/u.test(text.normalize('NFKC').trim());
}

function* evidenceBatches(request, evidence) {
  const encoder = new TextEncoder();
  const baseBytes = encoder.encode(JSON.stringify({ ...request, evidence:[] })).byteLength;
  let start = 0;
  let bytes = baseBytes;
  for (const [index, region] of evidence.entries()) {
    const size = encoder.encode(JSON.stringify(region)).byteLength;
    if (baseBytes + size > MAX_MATCH_BYTES) throw Error('无效的本机匹配请求。');
    // 每个后续区域还占一个 JSON 数组分隔符。
    if (index - start === MAX_MATCH_REGIONS || bytes + size + Number(index > start) > MAX_MATCH_BYTES) {
      yield evidence.slice(start, index);
      start = index;
      bytes = baseBytes;
    }
    bytes += size + Number(index > start);
  }
  yield start ? evidence.slice(start) : evidence;
}

export async function matchEvidence(caseFile, chunks) {
  const evidence = caseFile.materials.flatMap(material =>
    material.regions.filter(region => region.text.trim() && !isIsolatedDigit(region.text)).map(region => ({
      caseId: caseFile.id, materialId: material.id, regionId: region.id,
      parseRevision: material.parseRevision || 1, text: region.text,
    })),
  );
  const request = { protocolVersion:1, op:'match', caseId:caseFile.id, chunks };
  let result = [];
  let offset = 0;
  for (const batch of evidenceBatches(request, evidence)) {
    const payload = JSON.stringify({ ...request, evidence:batch });
    const rows = await call('match_docling', { payload });
    if (batch === evidence) return rows;
    result = rows.map(({ chunk, matches }, index) => {
      const candidates = matches.map(match => ({ ...match, segment:match.segment + offset }));
      return {
        chunk,
        matches:[...(result[index]?.matches ?? []), ...candidates]
          .sort((a, b) => b.similarity - a.similarity).slice(0, MAX_MATCH_CANDIDATES),
      };
    });
    offset += batch.length;
  }
  return result;
}

export function validCandidate(candidate, materials) {
  if (candidate.basis === basisLabels.amount && isIsolatedDigit(candidate.text)) return false;
  const material = materials.find(row => row.id === candidate.material);
  return !!material && candidate.parseRevision === (material.parseRevision || 1) &&
    material.regions.some(region => region.id === candidate.region && region.text === candidate.text);
}

const basisLabels = {
  text: '文本对应', amount: '仅金额对应', date: '日期对应',
  quarter: '报告季度对应', refund_terms: '退款条件对应',
};

export function associateReviewCandidates(items, rows, caseFile) {
  const comparable = text => text.normalize('NFKC').replace(/[\s，,。；;！？!?]/gu,'');
  const materials = new Map(caseFile.materials.map(material => [material.id,material]));
  const byText = rows.map(({chunk,matches}) => ({
    chunk,
    text:comparable(chunk.text),
    candidates:matches.flatMap(({source,similarity,basis,differences}) => {
      const material = materials.get(source.materialId);
      const index = material?.regions.findIndex(region => region.id === source.regionId) ?? -1;
      if (index === -1) return [];
      return [{
        name:material.name, material:source.materialId, region:source.regionId, parseRevision:source.parseRevision,
        text:source.text, similarity, basis:basisLabels[basis] || basis, differences,
        location:materialRegionLocation(material.regions[index],index),
      }];
    }),
  }));
  const byId = new Map(byText.map(row => [row.chunk.id, row]));
  return items.map(item => {
    const text = comparable(item.text);
    const chunk = byId.get(item.chunk?.id);
    const raw = item.chunk?.text;
    const display = typeof raw === 'string' && (chunkTableText(raw) ?? raw);
    const match = display ? (chunk?.chunk.text === raw && comparable(display) === text ? chunk : undefined)
      : text && byText.find(row => row.text.includes(text));
    if (!match) return { ...item, chunkId:undefined, candidates:undefined };
    const candidates = display || text === match.text ? match.candidates
      : match.candidates.filter(candidate => sameReviewText(item.text,candidate.text));
    return { ...item, chunkId:match.chunk.id, candidates };
  });
}
