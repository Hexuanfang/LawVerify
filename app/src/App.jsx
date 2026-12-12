import { useEffect, useMemo, useRef, useState } from 'react';
import { LoadingSpinner } from './components/ui/primitives.jsx';
import { Account, CloudAccount } from './features/account/Account.jsx';
import { Home, Ingest, ProgressPage } from './features/cases/Cases.jsx';
import { Workspace, Upload } from './features/workspace/Workspace.jsx';
import { ReviewModal, SourceSheet } from './features/workspace/ReviewDialogs.jsx';
import { isDocumentCheck, reviewDetails, reviewStatus } from './features/workspace/review-details.mjs';
import { reviewDimensionOverview } from './features/workspace/dimension-overview.mjs';
import { Materials } from './features/materials/Materials.jsx';
import { Report } from './features/report/Report.jsx';
import { exportWord, readWordBody, saveWord } from './features/document-editor/SuperDocView.jsx';
import { keepsEditedReviewBlock, numberReviewItems, verifiedReviewItems } from './features/document-editor/review-boxes.mjs';
import { canExport, createCase, createDocument, fileKey, linkedReviewSources, nextMaterial, queuedMaterials, refreshMaterialSources, reviewAudit, reviewItem, splitText, wait } from './services/local-api/mock.mjs';
import { associateReviewCandidates, createMaterialImportQueue, doclingReviewItems, matchEvidence, parseMaterial, segmentDocument, usesDocling, validCandidate } from './services/local-api/docling.mjs';
import { sampleCases, sampleReviewDetails } from './services/local-api/samples.mjs';
import { bodyReviewItems, documentChecks, omissionFinding, reviewBody, verifySelectedPassage } from './services/local-api/review-rules.mjs';
import { deleteWorkspaceCase, loadWorkspaceCases, runLegalJob, saveWorkspaceCase, workspaceAvailable } from './services/local-api/workspace.mjs';
import { mergeLegalSearchUpdates, prepareLegalSearch } from './services/local-api/legal-search.mjs';

export function App({ account } = {}) {
  const [cases,setCases] = useState(sampleCases);
  const casesRef = useRef(cases);
  const workspaceVersions = useRef(new Map());
  const workspaceSaves = useRef(new Map());
  const legalDetailCache = useRef(new Map());
  const [queueMaterialImports] = useState(createMaterialImportQueue);
  const deletingCases = useRef(new Set());
  const [workspaceState,setWorkspaceState] = useState(() => workspaceAvailable() ? 'loading' : 'ready');
  const [route,setRoute] = useState({page:'home'});
  const routeRef = useRef(route);
  const [modal,setModal] = useState('');
  const [replaceIndex,setReplaceIndex] = useState(undefined);
  const [filter,setFilter] = useState('');
  const [demoUser,setDemoUser] = useState({ name:'沈律师', organization:'' });
  const profile = account?.profile;
  const user = profile ? { name:profile.user.name || 'LawVerify 用户', organization:profile.organization.name } : demoUser;
  const [toast,setToast] = useState('');
  const toastTimer = useRef(null);
  const [saving,setSaving] = useState(false);
  const savingLock = useRef(false);
  const [saveError,setSaveError] = useState('');
  const [editorErrors,setEditorErrors] = useState({});
  const [materialProgress,setMaterialProgress] = useState({});
  const caseFile = cases.find(value => value.id === route.case);
  const doc = caseFile?.documents.find(value => value.id === route.doc);
  const selectedItem = doc?.items.find(value => value.id === route.item);
  const materials = caseFile?.materials;
  const { items:docItems, nextReviewNumber, phase } = doc ?? {};
  const overview = useMemo(() => docItems ? reviewDimensionOverview({ items:docItems, nextReviewNumber, phase }, materials) : null,
    [docItems, nextReviewNumber, phase, materials]);
  const item = overview?.blocks.get(selectedItem?.id) ?? (selectedItem?.candidates
    ? { ...selectedItem, candidates:selectedItem.candidates.filter(candidate => validCandidate(candidate, materials)) }
    : selectedItem);
  const difference = overview?.differences.find(entry => entry.key === route.focus?.key);
  const close = () => setModal('');

  useEffect(() => {
    if (!workspaceAvailable()) return;
    let active = true;
    void loadWorkspaceCases().then(results => {
      if (!active) return;
      const saved = results.flatMap(result => result.status === 'fulfilled' && result.value ? [result.value] : []);
      const restored = new Map(saved.map(entry => [entry.caseFile.id, entry.caseFile]));
      workspaceVersions.current = new Map(saved.map(entry => [entry.caseFile.id, entry.revision]));
      casesRef.current = [...casesRef.current.map(row => restored.get(row.id) ?? row),
        ...saved.filter(entry => !casesRef.current.some(row => row.id === entry.caseFile.id)).map(entry => entry.caseFile)];
      setCases(casesRef.current);
      setWorkspaceState(results.some(result => result.status === 'rejected') ? 'partial' : 'ready');
    }).catch(() => { if (active) setWorkspaceState('error'); });
    return () => { active = false; };
  }, []);

  function navigate(value) { routeRef.current = value; setRoute(value); }
  function home() { close(); navigate({page:'home'}); }
  function notify(message) {
    clearTimeout(toastTimer.current);
    setToast(message);
    toastTimer.current = setTimeout(() => setToast(''), 4600);
  }
  function patchCase(caseId, update) {
    casesRef.current = casesRef.current.map(value => value.id === caseId ? update(value) : value);
    setCases(casesRef.current);
  }
  function patchDocument(caseId, docId, update) {
    patchCase(caseId, value => ({ ...value, documents: value.documents.map(document => document.id === docId ? update(document) : document) }));
  }
  async function saveCase(caseId, docId, change) {
    if (deletingCases.current.has(caseId)) return false;
    const task = (workspaceSaves.current.get(caseId) || Promise.resolve()).catch(() => {}).then(async () => {
      const current = casesRef.current.find(row => row.id === caseId);
      if (!current) return false;
      const previous = current.documents.find(row => row.id === docId);
      const updated = change?.(previous, current);
      if (change && (!updated || updated === previous)) return false;
      const state = change ? { ...current, documents:current.documents.map(row => row.id === docId ? updated : row) } : current;
      const revision = await saveWorkspaceCase(state, workspaceVersions.current.get(caseId) ?? 0);
      workspaceVersions.current.set(caseId, revision);
      if (change) patchDocument(caseId, docId, document => document === previous ? updated : document);
      return true;
    });
    workspaceSaves.current.set(caseId, task);
    try {
      return await task;
    } finally {
      if (workspaceSaves.current.get(caseId) === task) workspaceSaves.current.delete(caseId);
    }
  }
  async function commitDocument(caseId, previous, updated) {
    let committed = updated;
    const saved = await saveCase(caseId, previous.id, current => {
      if (current !== previous) throw Error('当前文书正在更新，请稍后重试保存。');
      if (usesDocling(casesRef.current.find(row => row.id === caseId)) && (current.workingFile !== updated.workingFile || current.paragraphs !== updated.paragraphs)) {
        committed = { ...updated, docVersion:(current.docVersion ?? 1) + 1, chunks:undefined,
          legalSources:undefined, legalStatus:undefined, legalError:undefined, run:null };
      }
      return committed;
    });
    return saved ? committed : null;
  }
  function showWorkspace(docId = route.doc, itemId = null, focus = null) {
    navigate({ page:'workspace', case:route.case, doc:docId, item:itemId, focus });
    setFilter('');
  }
  function openCase(value) {
    const inProgress = value.materials.filter(material => ['queued','running'].includes(material.status));
    navigate(inProgress.length ? { page:'progress', case:value.id, doc:value.documents[0]?.id, batch:inProgress.map(row => row.id) } :
      { page:'workspace', case:value.id, doc:value.documents[0]?.id });
    setFilter('');
  }
  async function deleteCase(value) {
    if (value.sample || deletingCases.current.has(value.id)) return;
    deletingCases.current.add(value.id);
    try {
      await workspaceSaves.current.get(value.id)?.catch(() => {});
      await deleteWorkspaceCase(value.id, workspaceVersions.current.get(value.id) ?? 0);
      workspaceVersions.current.delete(value.id);
      casesRef.current = casesRef.current.filter(row => row.id !== value.id);
      setCases(casesRef.current);
      setEditorErrors(previous => Object.fromEntries(Object.entries(previous)
        .filter(([id]) => !value.documents.some(document => document.id === id))));
      notify('案件已删除');
    } finally {
      deletingCases.current.delete(value.id);
    }
  }

  async function importMaterials(form, files) {
    const create = modal === 'new';
    const chosen = create ? createCase(form, files, casesRef.current) : caseFile;
    const seen = new Set(chosen.materials.filter(row => row.file).map(row => fileKey(row.file)));
    const batch = create ? chosen.materials : queuedMaterials(files.filter(file => !seen.has(fileKey(file))));
    if (!batch.length) { close(); notify('选中的材料已存在'); return; }
    if (create) {
      const revision = await saveWorkspaceCase({ ...chosen, materials:[] }, 0);
      workspaceVersions.current.set(chosen.id, revision);
      casesRef.current = [...casesRef.current, chosen];
      setCases(casesRef.current);
    }
    else patchCase(chosen.id, value => ({ ...value, materials: [...value.materials, ...batch] }));
    close();
    const returnRoute = create ? {page:'workspace',case:chosen.id} : { ...route };
    const ids = batch.map(row => row.id);
    navigate({ ...returnRoute, page:'progress', batch:ids });
    const present = () => casesRef.current.some(row => row.id === chosen.id);
    const persist = () => saveCase(chosen.id).catch(error => notify(error?.message || String(error)));
    await persist();
    const update = (id, result) => patchCase(chosen.id, value => ({
      ...value, materials:value.materials.map(material => material.id === id ? { ...material, ...result } : material),
    }));
    const desktop = usesDocling(chosen);
    async function processMaterial(material, lane) {
      if (!present()) return;
      update(material.id, {status:'running'});
      if (!desktop) await wait(430);
      const progressKey = `${chosen.id}:${material.id}`;
      const report = progress => setMaterialProgress(current => {
        if (progress) return { ...current, [progressKey]:progress };
        if (!current[progressKey]) return current;
        const { [progressKey]:_, ...remaining } = current;
        return remaining;
      });
      const result = await (desktop ? parseMaterial(material, false, report, chosen.id, lane) : nextMaterial(material));
      report(null);
      if (!present()) return;
      update(material.id, result);
      await persist();
    }
    if (desktop) await queueMaterialImports(batch, processMaterial);
    else for (const material of batch) await processMaterial(material);
    await wait(450);
    if (routeRef.current.page === 'progress' && routeRef.current.case === chosen.id &&
        routeRef.current.batch.every(id => ids.includes(id))) navigate(returnRoute);
  }
  async function verify(caseId, docId, { legalOnly = false, preparedBody } = {}) {
    const currentCase = () => casesRef.current.find(value => value.id === caseId);
    const baseline = currentCase()?.documents.find(value => value.id === docId);
    if (!baseline) return;
    if (usesDocling(currentCase())) {
      if (legalOnly && (!baseline.chunks?.length || baseline.run)) return;
      const run = Symbol('docling');
      const version = baseline.docVersion ?? 1;
      const currentDocument = () => currentCase()?.documents.find(row => row.id === docId);
      const belongs = document => document?.run === run && document.docVersion === version &&
        document.paragraphs === baseline.paragraphs && document.file === baseline.file && document.workingFile === baseline.workingFile;
      const active = () => belongs(currentDocument());
      const publish = change => saveCase(caseId, docId, (document, value) => belongs(document) ? change(document, value) : null);
      patchDocument(caseId, docId, document => ({ ...document, docVersion:version, run,
        ...(legalOnly ? { legalStatus:'running', legalError:null } : { phase:'running', step:0, verifyError:null }) }));
      try {
        const paragraphs = legalOnly ? undefined : preparedBody ?? (baseline.file ? await readWordBody(baseline) : baseline.paragraphs);
        const splitting = wait(340);
        const source = legalOnly ? null : baseline.workingFile || baseline.file ||
          new File([await exportWord(baseline, 'source', user.name)], '待核验文书.docx',
            { type:'application/vnd.openxmlformats-officedocument.wordprocessingml.document' });
        const chunks = legalOnly ? baseline.chunks : await segmentDocument(source);
        if (!legalOnly) await splitting;
        const { retained, completed, completedArticles, reusable } = prepareLegalSearch(baseline, chunks);
        const started = await publish(document => ({ ...document, chunks, legalSources:retained,
          legalStatus:chunks.length ? 'running' : 'empty', legalError:null,
          ...(legalOnly ? {} : { step:1, ...numberReviewItems(document, [
            ...doclingReviewItems({ ...document, chunks }, [], true),
            ...document.items.filter(issue => issue.kind),
          ]) }) }));
        if (!started || !active()) return;
        const evidence = async () => {
          try {
            while (active() && currentCase()?.materials.some(material => ['queued', 'running'].includes(material.status))) await wait(300);
            await wait(340);
            if (!active() || !await publish(document => ({ ...document, step:2 })) || !active()) return;
            const materials = currentCase().materials;
            const [rows] = await Promise.all([matchEvidence({ id:caseId, materials }, chunks), wait(340)]);
            const published = await publish((document, value) => {
              if (value.materials !== materials) return { ...document, phase:'awaiting', verifyError:'本案材料已更新，请重新匹配证据。' };
              const verified = doclingReviewItems(document, materials);
              const items = associateReviewCandidates(verified,rows,value);
              return { ...document, step:3, verifyError:null, ...completeReview(document,items,paragraphs) };
            });
            if (published) {
              await wait(340);
              await publish(document => document.phase === 'running' ? { ...document, phase:'ready' } : null);
            }
          } catch (error) {
            await publish(document => ({ ...document, phase:'awaiting', verifyError:error?.message || String(error) }));
          }
        };
        const legal = async () => {
          if (!chunks.length) return;
          try {
            const result = await runLegalJob('startLegalSearch', { chunks, completed, completedArticles }, {
              active, update:updates => publish(document => ({
                ...document, legalSources:mergeLegalSearchUpdates(document.legalSources, updates, reusable),
              })),
            });
            if (result) await publish(document => ({ ...document,
              legalStatus:result.state || (result.message ? 'failed' : 'ready'), legalError:result.message ?? null }));
          } catch (error) {
            await publish(document => ({ ...document, legalStatus:'failed', legalError:error?.message || String(error) }));
          }
        };
        const results = await Promise.allSettled(legalOnly ? [legal()] : [evidence(), legal()]);
        const failure = results.find(result => result.status === 'rejected');
        if (failure && active()) throw failure.reason;
      } catch (error) {
        const failure = document => ({ ...document,
          ...(legalOnly ? { legalStatus:'failed', legalError:error?.message || String(error) }
            : { phase:'awaiting', verifyError:error?.message || String(error || '本机核验失败。'),
              legalStatus:document.legalStatus === 'running' ? 'failed' : document.legalStatus }) });
        if (active()) {
          try { await publish(failure); }
          catch { if (active()) patchDocument(caseId, docId, failure); }
        }
      } finally {
        if (active()) patchDocument(caseId, docId, document => ({ ...document, run:null }));
      }
      return;
    }
    const paragraphs = preparedBody ?? (baseline.file ? await readWordBody(baseline) : baseline.paragraphs);
    const body = reviewBody(baseline,paragraphs);
    patchDocument(caseId, docId, document => ({ ...document, phase:'running', step:0 }));
    for (const step of [1,2,3]) {
      await wait(340);
      patchDocument(caseId, docId, document => ({ ...document, step,
        ...(step === 3 ? completeReview(document,checkedBody(document,currentCase()?.materials ?? [],body),paragraphs) : {}) }));
    }
    await wait(340);
    patchDocument(caseId, docId, document => ({ ...document, phase:'ready' }));
  }
  function checkedBody(document, materials, body) {
    if (document.id.startsWith('sample-doc-')) {
      return document.items.filter(issue => !issue.kind)
        .map(issue => issue.box ? verifySelectedPassage(issue,document.title,materials) : issue);
    }
    const items = bodyReviewItems(document,materials,body);
    const ids = new Set(items.map(issue => issue.id));
    const selected = document.items.filter(issue => !issue.kind && !ids.has(issue.id) && (issue.box || keepsEditedReviewBlock(issue)));
    return verifiedReviewItems(document,[...items,...selected.map(issue => verifySelectedPassage(issue,document.title,materials))])
      .items.filter(issue => !issue.kind);
  }
  async function uploadDocuments(rows) {
    const native = usesDocling(caseFile);
    const results = await Promise.allSettled(rows.map(async row => {
      const document = await createDocument(row.file,row.type);
      const preparedBody = document.file ? await readWordBody(document) : document.paragraphs;
      const body = reviewBody(document,preparedBody);
      if (!body.some(unit => !unit.heading)) throw Error('文书没有可读正文。');
      const queued = native ? [] : bodyReviewItems({ ...document,items:[] },[],body,true);
      return { preparedBody, document:{ ...document, ...numberReviewItems({ ...document, items:[] },queued) } };
    }));
    const registered = results.flatMap(result => result.status === 'fulfilled' ? [result.value] : []);
    const failures = results.flatMap((result,index) => result.status === 'rejected' ? [`${rows[index].file.name} · ${result.reason.message}`] : []);
    if (!registered.length) return failures;
    patchCase(caseFile.id, value => ({ ...value, documents:[...value.documents,...registered.map(row => row.document)] }));
    close();
    showWorkspace(registered[0].document.id);
    if (failures.length) notify(failures.join('；'));
    if (native) {
      try { await saveCase(caseFile.id); }
      catch (error) { notify(error?.message || String(error)); }
    }
    registered.forEach(({document,preparedBody}) => void verify(caseFile.id,document.id,{ preparedBody }));
    return failures;
  }
  function completeReview(document, items, paragraphs) {
    const checks = documentChecks(document,items,paragraphs);
    return { ...numberReviewItems(document,checks.items), consistency:checks.consistency };
  }
  function reviewAction(kind,index) {
    if (kind === 'clear-warning') {
      void act({ kind }).catch(error => notify(error?.message || String(error)));
      return;
    }
    setReplaceIndex(index);
    setModal(kind);
  }
  async function act(action) {
    const audit = { actor:user.name, t:new Date().toLocaleString('zh-CN',{ hour12:false }) };
    const awaiting = item.awaitingRecheck || (item.status === 'pending' && doc.phase === 'awaiting');
    if (action.kind !== 'note' && (item.rechecking || (awaiting && action.kind !== 'source') ||
        (action.kind === 'omit' && doc.phase === 'running'))) throw Error('请等待当前核验完成。');
    const update = { ...action, ...audit, verdict:reviewStatus(item),
      sources:action.kind === 'source' ? reviewDetails(item,null,sampleReviewDetails(doc,item)).sources : undefined };
    let updated;
    if (action.kind === 'omit') {
      if (!isDocumentCheck(item) || item.kind !== 'omission') throw Error('此核验项不需要补写。');
      const text = action.reason;
      const lines = splitText(text);
      const workingFile = doc.file ? new File([await exportWord(doc,'source',user.name,lines)],
        doc.name || doc.file.name, { type:'application/vnd.openxmlformats-officedocument.wordprocessingml.document' }) : doc.workingFile;
      const paragraphs = doc.file ? doc.paragraphs : [...doc.paragraphs,...lines];
      const check = omissionFinding(doc,item,text);
      const inserted = { ...item, ...check, inserted:true, text:lines.join('\n'), note:'', reviewNumber:undefined,
        block:doc.file ? undefined : doc.paragraphs.length, audit:reviewAudit(item,audit,`补写缺失要素 · ${reviewStatus(check)}`) };
      const snapshot = { ...doc, paragraphs, workingFile, items:doc.items.map(issue => issue.id === item.id ? inserted : issue) };
      const body = doc.file ? await readWordBody(snapshot).catch(() => null) : undefined;
      updated = { ...snapshot, ...completeReview(snapshot,snapshot.items.filter(issue => !issue.kind),body) };
    } else {
      updated = { ...doc, items:doc.items.map(issue => issue.id === item.id ? reviewItem(issue,update) : issue) };
    }
    await commitDocument(caseFile.id,doc,updated);
    if (routeRef.current.case === caseFile.id && routeRef.current.doc === doc.id) {
      if (action.kind === 'omit') setFilter('');
      close();
      if (workspaceAvailable()) notify('已保存到本机');
    }
  }
  async function retryMaterial(material) {
    const caseId = caseFile.id;
    openMaterials(material);
    const running = { ...material, status:'running' };
    patchCase(caseId, value => ({ ...value,
      materials:value.materials.map(row => row === material ? running : row) }));
    const result = await parseMaterial(material, true);
    patchCase(caseId, value => {
      if (!value.materials.includes(running)) return value;
      return { ...value,
        materials:value.materials.map(row => row === running ? { ...row, ...result } : row),
        documents:value.documents.map(document => ({
          ...document,
          items:result.regions ? document.items.map(issue => refreshMaterialSources(issue,{ ...result, id:material.id })) : document.items,
        })),
      };
    });
  }
  function openMaterials(material, initialEdit = false, target) {
    navigate({ ...route, page:'materials', material:material?.id || caseFile.materials[0]?.id, initialEdit, target });
  }
  function updateMaterial(materialId, regions, readingMarkdown) {
    const affected = new Set();
    patchCase(caseFile.id,value => {
      const material = value.materials.find(row => row.id === materialId);
      if (!material) return value;
      const updated = { ...material, regions, readingMarkdown, readingFromSource:false, status:'ready', error:null,
        parseRevision:(material.parseRevision || 0) + 1, previousRegions:material.regions };
      const documents = value.documents.map(document => ({ ...document, items:document.items.map(issue => {
        const next = refreshMaterialSources(issue,updated);
        if (linkedReviewSources(next).length < linkedReviewSources(issue).length) affected.add(document.id);
        return next;
      }) }));
      return { ...value, documents, materials:value.materials.map(row => row === material ? updated : row) };
    });
    affected.forEach(docId => void verify(caseFile.id,docId));
    if (workspaceAvailable() && !affected.size) void saveCase(caseFile.id).catch(error => notify(error?.message || String(error)));
    notify('已保存原位文本');
  }
  function switchItem(next) { navigate({ ...route, item:next, focus:null }); }
  function report() { setSaveError(''); navigate({ ...route, page:'report' }); }
  async function download(mode) {
    if (!canExport(doc) || savingLock.current) return;
    savingLock.current = true;
    setSaving(true);
    setSaveError('');
    try {
      if (editorErrors[doc.id]) throw Error('当前文书未能载入，请检查原文件后再试。');
      const blob = await exportWord(doc, mode, user.name);
      const file = `${mode === 'annotated' ? '带批注' : '清洁版与核验报告'}-${doc.title}.docx`;
      const result = await saveWord(file,blob);
      notify(result === 'download' ? `已启动下载 · ${file}` : `已保存 · ${result}`);
    } catch (error) { setSaveError(error?.message || String(error)); }
    finally { savingLock.current = false; setSaving(false); }
  }

  if (workspaceState === 'loading') return <main className="workspace-loading">
    <p role="status"><LoadingSpinner />正在恢复本机工作区…</p>
  </main>;
  if (workspaceState === 'error') return <div role="alert"><p>无法读取本机工作区。</p><button onClick={() => location.reload()}>重试读取</button></div>;
  return <>
    {workspaceState === 'partial' && route.page === 'home' && <p role="alert">部分本机案件无法读取，其他案件仍可使用。</p>}
    {route.page === 'home' && <Home cases={cases} newCase={() => setModal('new')} open={openCase} deleteCase={deleteCase} account={() => navigate({page:'account'})} user={user.name} />}
    {route.page === 'account' && (profile
      ? <CloudAccount user={user} profile={profile} back={home} logout={account.logout} notify={notify} />
      : <Account user={user} change={setDemoUser} back={home} notify={notify} signIn={account?.signIn} />)}
    {route.page === 'progress' && <ProgressPage caseFile={caseFile} batch={caseFile.materials.filter(row => route.batch.includes(row.id))} progress={materialProgress} home={home} />}
    {route.page === 'workspace' && <Workspace caseFile={caseFile} doc={doc} home={home} openDoc={showWorkspace} upload={() => setModal('upload')} legalCache={legalDetailCache}
      materials={() => openMaterials()}
      item={item} detail={switchItem} filter={filter} setFilter={setFilter} report={report} action={reviewAction}
      difference={difference} focusRequest={route.focus}
      locate={source => {
        const material = caseFile.materials.find(row => row.id === source.material);
        if (material) openMaterials(material,false,source.region);
        else notify('无法在本案定位该出处。');
      }}
      rerun={() => verify(caseFile.id,doc.id)}
      author={user.name}
      editDocument={async (updated, selected = null) => {
        const committed = await commitDocument(caseFile.id, doc, updated);
        if (!committed) return null;
        if (routeRef.current.doc === updated.id) {
          if (selected) setFilter('');
          navigate({ ...routeRef.current, item:selected, focus:null });
        }
        if (workspaceAvailable()) notify('已保存到本机');
        return committed;
      }}
      editorStatus={ok => setEditorErrors(previous => ({ ...previous, [doc.id]:!ok }))} />}
    {route.page === 'materials' && <Materials caseFile={caseFile} selected={route.material} target={route.target} initialEdit={route.initialEdit} legalCache={legalDetailCache}
      choose={(material,initialEdit) => navigate({ ...route,material,initialEdit,target:null })} supplement={() => setModal('supplement')}
      home={home} back={() => showWorkspace(route.doc,route.item)} commit={updateMaterial} jump={showWorkspace}
      retry={usesDocling(caseFile) ? retryMaterial : undefined} />}
    {route.page === 'report' && <Report caseFile={caseFile} doc={doc}
      back={() => showWorkspace()} detail={id => showWorkspace(route.doc,id)} save={download} saving={saving} issue={saveError} />}
    {(modal === 'new' || modal === 'supplement') && <Ingest supplement={modal === 'supplement'} cases={cases} close={close} submit={importMaterials} />}
    {modal === 'upload' && <Upload close={close} submit={uploadDocuments} />}
    {['source','replace-source'].includes(modal) && item && <SourceSheet key={item.id} doc={doc} item={item} materials={caseFile.materials}
      close={close} submit={act} replaceIndex={replaceIndex} supplement={updateMaterial}
      retryLegal={() => verify(caseFile.id,doc.id,{ legalOnly:true })} />}
    {['note','omit'].includes(modal) && item && <ReviewModal key={item.id} kind={modal} item={item} close={close} submit={act} />}
    <div className={`toast ${toast ? 'show on' : ''}`} role="status">{toast}</div>
  </>;
}
