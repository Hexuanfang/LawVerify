import { useEffect, useState } from 'react';
import { nativeAvailable, storeBlob, readBlob, parseMaterial } from './native.js';

const DATABASE = 'hengye-react-files-v1';

function fileStore(mode, operation) {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE, 1);
    request.onupgradeneeded = () => request.result.createObjectStore('files');
    request.onerror = () => reject(request.error);
    request.onsuccess = () => {
      const db = request.result;
      const tx = db.transaction('files', mode);
      const query = operation(tx.objectStore('files'));
      tx.oncomplete = () => { db.close(); resolve(query.result); };
      tx.onerror = tx.onabort = () => { db.close(); reject(tx.error || new Error('本地文件存储失败')); };
    };
  });
}

export function formatOf(name) {
  const extension = name.split('.').at(-1).toLowerCase();
  if (extension === 'docx' || extension === 'pdf') return extension;
  if (['png','jpg','jpeg','webp','gif','bmp','svg'].includes(extension)) return 'image';
  if (['txt','md','csv','json','log'].includes(extension)) return 'text';
  return 'file';
}

export const isVisualOcr = name => /\.(pdf|png|jpe?g|webp)$/i.test(name||'');

export async function sha256(blob) {
  const digest = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
  return Array.from(new Uint8Array(digest), value => value.toString(16).padStart(2, '0')).join('');
}

// 原件和工作稿分别以不同 ID 持久化；不覆盖任何已入卷的原始文件。
export async function registerFile(file, role = 'material', caseId = '') {
  if (!file?.size) throw new Error('请选择非空文件。');
  const id = crypto.randomUUID();
  const reference = nativeAvailable() && caseId ? await storeBlob(file,caseId) : null;
  const hash = reference?.hash || await sha256(file);
  if (!reference) await fileStore('readwrite', store => store.add(file, id));
  return { id, fileId: reference?.hash || id, ...(reference?{file:reference}:{}), role, name: file.name, title: file.name.replace(/\.[^.]+$/, ''),
    kind: formatOf(file.name), mime: file.type, bytes: file.size, sha256: hash, type:'evidence', group:'补充材料', pages:[] };
}

export async function saveWorkingFile(blob, name, caseId = '') {
  const id = crypto.randomUUID();
  const file = new File([blob], name, { type:'application/vnd.openxmlformats-officedocument.wordprocessingml.document' });
  if(nativeAvailable()&&caseId) return storeBlob(file,caseId);
  await fileStore('readwrite', store => store.add(file, id));
  return id;
}

export async function removeLocalCaseFiles(record, remaining) {
  const keys = row => [...row.documents, ...row.materials].flatMap(entry =>
    [entry.fileId, entry.workingFileId].filter(id => typeof id === 'string' && id));
  const unused = new Set(keys(record));
  for (const other of remaining) {
    for (const id of keys(other)) unused.delete(id);
  }
  if (!unused.size) return;
  await fileStore('readwrite', store => {
    let request;
    for (const id of unused) request = store.delete(id);
    return request;
  });
}

export async function loadFile(entry, working = false) {
  if (!entry) return null;
  const ref=working?entry.workingFile||entry.file:entry.file;
  if(nativeAvailable()&&ref?.hash) return readBlob(ref);
  const key = working ? entry.workingFileId || entry.fileId : entry.fileId;
  if (key) {
    const file = await fileStore('readonly', store => store.get(key));
    if (!file) throw new Error('本地原文件不可用，请重新导入。');
    return file;
  }
  if (import.meta.env.DEV && entry.asset) {
    const response = await fetch(import.meta.env.BASE_URL + 'fixtures/' + encodeURIComponent(entry.asset));
    if (!response.ok) throw new Error('示例原文件加载失败。');
    return new File([await response.blob()], entry.name, { type: entry.kind === 'docx' ? 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' : entry.kind === 'pdf' ? 'application/pdf' : response.headers.get('content-type') || '' });
  }
  throw new Error('尚未导入原文件。');
}

export function useLocalFile(entry, working = false) {
  const key = entry ? `${entry.id}:${working ? entry.workingFile?.hash || entry.workingFileId || '' : ''}:${entry.file?.hash || entry.fileId || entry.asset || ''}` : '';
  const [state, setState] = useState({ key:'', file:null, loading:false, error:'' });
  useEffect(() => {
    let active = true;
    if (!entry) { setState({ key, file:null, loading:false, error:'' }); return; }
    setState({ key, file:null, loading:true, error:'' });
    loadFile(entry, working).then(file => {
      if (active) setState({ key, file, loading:false, error:'' });
    }, error => {
      if (active) setState({ key, file:null, loading:false, error:error.message });
    });
    return () => { active = false; };
  }, [key]);
  return state.key===key?state:{file:null,loading:Boolean(key),error:''};
}

export function useObjectUrl(file) {
  const [url, setUrl] = useState('');
  useEffect(() => {
    if (!file) { setUrl(''); return; }
    const objectUrl = URL.createObjectURL(file);
    setUrl(objectUrl);
    return () => URL.revokeObjectURL(objectUrl);
  }, [file]);
  return url;
}

export function downloadFile(file, name = file.name) {
  const url = URL.createObjectURL(file);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}

export async function initialParsed(file) {
  if (formatOf(file.name) === 'text') return file.text();
  return '';
}

export async function parseImportedMaterial(file,entry,caseId,supplement=false,update=()=>{},cloudAuthorized=false,companion=false){
  if(nativeAvailable()&&caseId){
    const visual=isVisualOcr(file.name);
    if(visual&&!cloudAuthorized)return {...entry,status:'error',error:'请登录后继续解析此材料。',parseRevision:entry.parseRevision||0};
    try{return await parseMaterial(file,entry,caseId,supplement,update,visual&&cloudAuthorized,companion);}
    catch(issue){return {...entry,status:'error',error:issue.message||String(issue),parseRevision:(entry.parseRevision||0)+1};}
  }
  update({done:0,total:0,phase:'local'});
  return {...entry,parsedText:await initialParsed(file)};
}
