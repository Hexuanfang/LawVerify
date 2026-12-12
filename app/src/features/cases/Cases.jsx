import { useRef, useState } from 'react';
import { AlertDialog } from 'radix-ui';
import { Button, LoadingSpinner, Modal } from '../../components/ui/primitives.jsx';
import { SelectionArea } from '../file-selection/SelectionArea.jsx';
import { duplicateCaseNameMessage, fileKey, hasCaseName, isRed, uniqueFiles } from '../../services/local-api/mock.mjs';
export function Wordmark() {
  return <img className="lawverify-wordmark" src={`${import.meta.env.BASE_URL}wordmark.svg`} alt="LawVerify" />;
}
export function Home({ cases, newCase, open, deleteCase, account, user }) {
  const [selected, setSelected] = useState(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState('');
  const deleteTrigger = useRef(null);
  const deleteLock = useRef(false);

  async function confirmDelete() {
    if (deleteLock.current) return;
    deleteLock.current = true;
    setDeleting(true);
    setDeleteError('');
    try {
      await deleteCase(selected);
      setSelected(null);
    } catch (failure) {
      setDeleteError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      deleteLock.current = false;
      setDeleting(false);
    }
  }

  return <>
    <div id="pg-home" className="page active"><main className="home"><div className="home-in mvp-home-page">
      <div className="home-masthead"><div className="brand"><Wordmark /></div><span className="home-masthead-tagline">AI 逐项核验，结论有据</span></div>
      <header className="home-intro"><div className="home-intro-copy">
        <h1>案件文书核验</h1><p>选择案件原材料，再按文书类型核验要素和出处。</p><Button kind="primary" onClick={newCase} data-surface-focus>＋ 新建案件</Button>
      </div><section className="home-steps"><h2>如何开始</h2><ol>
        <li><h3>新建案件，选择原材料</h3><p>填写当事人和我方归属，可选择文件或目录。</p></li>
        <li><h3>选择文书并确认类型</h3><p>材料解析完成后进入工作台，逐份选择文书类型，确认后开始核验。</p></li>
        <li><h3>处理红灯并导出 Word</h3><p>核对缺失要素和出处，处理文书红灯后导出带批注的 Word。</p></li>
      </ol></section></header>
      {[false,true].map(sample => {
        const rows = cases.filter(caseFile => Boolean(caseFile.sample) === sample);
        return <section key={String(sample)} className={sample ? 'home-sample-cases' : undefined}>
          <div className="home-case-heading"><h2>{sample ? '示例案件' : '我的案件'}</h2><span>{sample ? '内置演示数据' : `${rows.length} 件`}</span></div>
          {rows.length ? <ul className="mvp-case-list">{rows.map(caseFile => {
            const red = caseFile.documents.flatMap(doc => doc.items).filter(isRed).length;
            return <li key={caseFile.id} className={sample ? undefined : 'home-case-row'}><button type="button" className="case-card" onClick={() => open(caseFile)}>
              <span className="home-case-icon" aria-hidden="true" />
              <span className="home-case-info"><b className="case-name">{caseFile.name}</b><small>{caseFile.materials.length} 份材料 · {caseFile.documents.length} 份文书</small></span>
              {!!red && <span className="home-case-pending">{caseFile.id === 'loan' && red === 7 ? 10 : red} 项待处理</span>}
              <span className="case-open"><span>{sample ? '体验示例' : '进入案件'}</span><span>↗</span></span>
            </button>{!sample && <Button type="button" kind="text" small className="home-case-delete"
              aria-label={`删除案件 ${caseFile.name}`} onClick={event => {
                deleteTrigger.current = event.currentTarget;
                setDeleteError('');
                setSelected(caseFile);
              }}>删除</Button>}</li>;
          })}</ul> : <p className="home-case-empty">暂无案件。点击「新建案件」开始。</p>}
        </section>;
      })}
    </div></main></div>
    <AlertDialog.Root open={!!selected} onOpenChange={next => { if (!next && !deleteLock.current) setSelected(null); }}>
      <AlertDialog.Portal>
        <AlertDialog.Overlay className="ui-overlay" />
        <AlertDialog.Content className="ui-dialog home-case-delete-dialog" onCloseAutoFocus={event => {
          event.preventDefault();
          const trigger = deleteTrigger.current;
          (trigger?.isConnected ? trigger : document.querySelector('[data-surface-focus]'))?.focus();
        }}>
          <AlertDialog.Title>删除案件</AlertDialog.Title>
          <AlertDialog.Description>删除「{selected?.name}」及应用内关联的材料、缓存、工作稿和核验结果？此操作无法撤销。</AlertDialog.Description>
          {deleteError && <p className="ingest-field-error" role="alert">{deleteError}</p>}
          <div className="fm-ft">
            <Button asChild disabled={deleting}><AlertDialog.Cancel>取消</AlertDialog.Cancel></Button>
            <Button type="button" kind="primary" className="case-delete-confirm" disabled={deleting}
              onClick={confirmDelete}>{deleting ? '正在删除…' : '确认删除'}</Button>
          </div>
        </AlertDialog.Content>
      </AlertDialog.Portal>
    </AlertDialog.Root>
    <div className="dock"><button className="dock-ava" onClick={account}><span className="av">{user[0]}</span><span><b>{user}</b><span>账号设置</span></span></button></div>
  </>;
}

export function Topbar({ caseFile, home, children }) {
  return <div className="topbar mvp-topbar">
    <button type="button" className="brand mvp-home" aria-label="返回案件首页" onClick={home}><Wordmark /></button><span className="top-sep" />
    <div className="topbar-case"><small>当前案件</small><strong className="topbar-case-name">{caseFile.name}</strong></div>
    <small className="topbar-parties">
      <span className={`party ${caseFile.side === 'plaintiff' ? 'our' : ''}`}>原告·{caseFile.plaintiff}{caseFile.side === 'plaintiff' && <i className="our-tag">我方</i>}</span><span className="party-sep"> | </span>
      <span className={`party ${caseFile.side === 'defendant' ? 'our' : ''}`}>被告·{caseFile.defendant}{caseFile.side === 'defendant' && <i className="our-tag">我方</i>}</span>
      {caseFile.court && <><span className="topbar-sep-dot"> ｜ </span>{caseFile.court}</>}
    </small>{children}
  </div>;
}

export function Ingest({ supplement = false, cases = [], close, submit }) {
  const [form, setForm] = useState({ name: '', plaintiff: '', defendant: '', court: '', side: '' });
  const [files, setFiles] = useState([]);
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const submitLock = useRef(false);
  const label = supplement ? '补充案件材料' : '新建案件';
  const duplicate = !supplement && hasCaseName(cases, form.name);
  const nameError = duplicate ? duplicateCaseNameMessage : error === duplicateCaseNameMessage ? error : '';
  const valid = files.length && !duplicate && (supplement || ['name', 'plaintiff', 'defendant', 'side'].every(key => form[key].trim()));
  function field(key, text, placeholder, required = true) {
    const invalid = key === 'name' && !!nameError;
    return <label className="fld"><span>{text}<small>{required ? '必填' : '选填'}</small></span>
      <input value={form[key]} placeholder={placeholder} required={required} aria-invalid={invalid || undefined}
        aria-describedby={invalid ? 'case-name-error' : undefined} onChange={event => {
          setForm({ ...form, [key]: event.target.value });
          if (key === 'name') setError('');
        }} />
      {invalid && <span id="case-name-error" className="ingest-field-error" role="alert">{nameError}</span>}
    </label>;
  }
  function add(selection) {
    setFiles(previous => uniqueFiles([...previous, ...selection]));
  }
  const dismiss = () => { if (!submitLock.current) close(); };
  return <Modal open close={dismiss} title={label} className="ui-ingest-dialog">
    <form className="fm-box case-form case-form-compact ingest-case-form" onSubmit={async event => {
      event.preventDefault();
      if (!valid || submitLock.current) return;
      submitLock.current = true;
      setSubmitting(true);
      setError('');
      try { await submit(form, files); }
      catch (failure) { setError(failure instanceof Error ? failure.message : String(failure)); }
      finally { submitLock.current = false; setSubmitting(false); }
    }}>
      <div className="fm-h"><b>{label}</b><Button type="button" kind="text" onClick={dismiss} disabled={submitting}>关闭</Button></div>
      <div className="case-form-body">
        {!supplement && <>
          {field('name', '案件名称', '例如，王某诉李某民间借贷纠纷')}
          <div className="party-line">{field('plaintiff', '原告', '姓名或单位')}{field('defendant', '被告', '姓名或单位')}</div>
          <fieldset className="ingest-side"><legend>我方归属<small>必填</small></legend><div className="seg">
            {[['plaintiff','原告'],['defendant','被告']].map(([value, text]) => <label key={value} className={form.side === value ? 'on' : ''}><input required type="radio" name="side" value={value} checked={form.side === value} onChange={() => setForm({ ...form, side: value })} />{text}</label>)}
          </div></fieldset>
          {field('court', '受诉法院', '例如，北京市朝阳区人民法院', false)}
        </>}
        <SelectionArea title="案件原材料" count={files.length} onChoose={add}>
          {files.length > 0 && <ul className="ingest-files" aria-label="已选择的案件原材料" tabIndex={0}>
            {files.map((file, index) => <li key={fileKey(file)}>
              <span>{file.webkitRelativePath || file.name}</span>
              <Button type="button" kind="text" aria-label={`移除 ${file.name}`} onClick={() => setFiles(previous => previous.filter((_, i) => i !== index))}>移除</Button>
            </li>)}
          </ul>}
        </SelectionArea>
      </div>
      {error && error !== nameError && <p className="material-error" role="alert">{error}</p>}
      <div className="fm-ft"><Button type="button" small onClick={dismiss} disabled={submitting}>取消</Button><Button kind="primary" small disabled={!valid || submitting}>{supplement ? '添加并解析' : '创建案件并解析'}</Button></div>
    </form>
  </Modal>;
}

export function ProgressPage({ caseFile, batch, progress = {}, home }) {
  const done = batch.filter(material => ['ready','error'].includes(material.status)).length;
  return <div id="pg-progress" className="page active"><Topbar caseFile={caseFile} home={home} />
    <main className="progress-page">
      <div className="progress-content">
        {done < batch.length && <LoadingSpinner />}
        <h1>正在解析案件材料</h1><p>解析会在后台继续，完成后可进入工作台核验文书。</p>
        <progress aria-label="材料解析进度" value={done} max={batch.length || 1} /><p role="status">已处理 {done} / {batch.length} 份</p>
        <ul className="p0-case-progress-list">{batch.map(material => {
          const pages = material.status === 'running' && progress[`${caseFile.id}:${material.id}`];
          const total = material.status === 'ready' && material.coverage?.pageCount;
          const status = pages ? `已识别 ${pages.done} / ${pages.total} 页` : total > 1 ? `已解析 · 共 ${total} 页` :
            ({ ready:'已解析',error:'待补充',queued:'等待解析',running:'解析中' })[material.status];
          return <li key={material.id}><b>{material.name}</b><span role={material.status === 'running' ? 'status' : undefined}>{status}</span></li>;
        })}</ul>
        <Button onClick={home}>返回首页</Button>
      </div>
    </main>
  </div>;
}
