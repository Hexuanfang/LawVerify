import { asBrowserFile } from './local-file.mjs';
import { duplicateCaseNameMessage } from './mock.mjs';
import { refreshLinkedLegalReview } from './review-rules.mjs';

const cachedFiles = new WeakMap();

export function workspaceAvailable() {
  return typeof globalThis.__TAURI__?.core?.invoke === 'function';
}

function result(raw) {
  const reply = JSON.parse(raw);
  if (reply.error === 'VERSION_CONFLICT') throw Error('此案件已在另一窗口保存。当前更改仍可查看，请重新打开应用读取新的已保存版本。');
  if (reply.error === 'DUPLICATE_CASE_NAME') throw Error(duplicateCaseNameMessage);
  if (reply.error) throw Error(reply.error);
  return reply.result;
}

async function call(op, fields = {}) {
  const payload = JSON.stringify({ protocolVersion:1, op, ...fields });
  return result(await globalThis.__TAURI__.core.invoke('workspace_snapshot', { payload }));
}

export async function runLegalJob(op, legal, { active = () => true, update = () => {} } = {}) {
  if (!active()) return null;
  const started = await call(op, { legal });
  if (!started.jobId) return started;
  const { jobId } = started;
  try {
    let after = 0;
    while (active()) {
      const reply = await call('readLegalJob', { legal:{ jobId, after } });
      if (!active()) break;
      if (reply.updates.length) await update(reply.updates);
      after = reply.after;
      if (reply.done) return reply;
      if (!reply.more) await new Promise(resolve => setTimeout(resolve, 500));
    }
    return null;
  } finally {
    await call('cancelLegalJob', { legal:{ jobId } }).catch(() => {});
  }
}

function fileOwners(source) {
  if (!cachedFiles.has(source)) cachedFiles.set(source, new Map());
  return cachedFiles.get(source);
}

function saveFile(source, fallbackName, caseId) {
  if (!source) return null;
  const owners = fileOwners(source);
  if (!owners.has(caseId)) {
    const stored = (async () => {
      const file = await asBrowserFile(source);
      const hash = result(await globalThis.__TAURI__.core.invoke('store_workspace_blob', new Uint8Array(await file.arrayBuffer()),
        { headers:{ 'x-lawverify-case':caseId } }));
      return { hash, name:file.name || fallbackName, type:file.type, size:file.size,
        lastModified:file.lastModified, relativePath:source.webkitRelativePath || file.webkitRelativePath || '' };
    })().catch(error => { owners.delete(caseId); throw error; });
    owners.set(caseId, stored);
  }
  return owners.get(caseId);
}

async function restoreFile(ref, caseId) {
  if (!ref) return null;
  const raw = await globalThis.__TAURI__.core.invoke('read_workspace_blob', { hash:ref.hash });
  const file = new File([Array.isArray(raw) ? new Uint8Array(raw) : raw], ref.name, { type:ref.type, lastModified:ref.lastModified });
  if (file.size !== ref.size) throw Error('恢复的工作稿文件大小与保存记录不符。');
  Object.defineProperty(file, 'webkitRelativePath', { value:ref.relativePath });
  fileOwners(file).set(caseId, Promise.resolve(ref));
  return file;
}

function restoreMaterial(ref, caseId) {
  if (!ref) return null;
  let loaded;
  const file = { name:ref.name, type:ref.type, size:ref.size, lastModified:ref.lastModified, webkitRelativePath:ref.relativePath,
    toBrowserFile() { return loaded ??= restoreFile(ref, caseId).catch(error => { loaded = undefined; throw error; }); },
    async text() { return (await this.toBrowserFile()).text(); },
  };
  fileOwners(file).set(caseId, Promise.resolve(ref));
  return file;
}

export async function saveWorkspaceCase(caseFile, revision) {
  if (!workspaceAvailable()) return revision;
  const materials = [];
  for (const material of caseFile.materials) {
    materials.push({ ...material, file:await saveFile(material.file, material.name, caseFile.id) });
  }
  const documents = await Promise.all(caseFile.documents.map(async ({ run, ...document }) => ({ ...document,
    file:await saveFile(document.file, document.name, caseFile.id), workingFile:await saveFile(document.workingFile, document.name, caseFile.id),
  })));
  return call('saveDocumentProjection', { caseId:caseFile.id, revision,
    snapshot:{ ...caseFile, schemaVersion:1, materials, documents } });
}

export async function deleteWorkspaceCase(caseId, revision) {
  if (!workspaceAvailable()) return;
  await call('deleteWorkspaceCase', { caseId, revision });
}

export async function loadWorkspaceCases() {
  if (!workspaceAvailable()) return [];
  const ids = await call('listWorkspaceCases');
  return Promise.allSettled(ids.map(async id => {
    const saved = await call('loadWorkspaceCase', { caseId:id });
    if (!saved) return null;
    const { schemaVersion, ...snapshot } = saved.snapshot;
    if (schemaVersion !== 1 || snapshot.id !== id) throw Error('工作区快照版本或归属无效。');
    const materials = snapshot.materials.map(material => ({ ...material,
      ...(['queued','running'].includes(material.status) ? { status:'error', error:'上次解析已中断，可以重新解析。' } : {}),
      file:restoreMaterial(material.file, id),
    }));
    const documents = await Promise.all(snapshot.documents.map(async document => ({ ...document,
      items:document.items.map(refreshLinkedLegalReview),
      phase:document.phase === 'running' ? 'awaiting' : document.phase,
      ...(document.legalStatus === 'running' ? { legalStatus:'interrupted', legalError:'上次法源检索已中断。' } : {}),
      file:await restoreFile(document.file, id), workingFile:await restoreFile(document.workingFile, id),
    })));
    return { revision:saved.revision, caseFile:{ ...snapshot, materials, documents } };
  }));
}
