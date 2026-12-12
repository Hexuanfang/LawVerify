import { useRef, useState } from 'react';
import { droppedFiles, hasFiles } from './dropped-files.mjs';
import { filePickerBridge, localFile } from '../../services/local-api/local-file.mjs';
import './selection-area.css';

export function SelectionArea({ title, count, accept, disabled = false, onChoose, children }) {
  const fileInput = useRef(null);
  const invoke = filePickerBridge();
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const unavailable = disabled || busy;
  const instruction = busy ? '正在读取文件…' : dragging ? '松开即可选择文件或目录' :
    (invoke ? '点击选择文件或目录' : '点击选择文件');

  function choose(event) {
    const files = Array.from(event.currentTarget.files);
    event.currentTarget.value = '';
    if (!files.length) return;
    setError('');
    onChoose(files);
  }

  async function openPicker() {
    if (!invoke) {
      fileInput.current.click();
      return;
    }
    setError('');
    setBusy(true);
    try {
      const [entries, directoryChosen] = await invoke('pick_import_files', { documentsOnly: Boolean(accept) });
      if (entries.length) onChoose(entries.map(entry => localFile(invoke, entry)));
      else if (directoryChosen) setError('所选目录中没有文件。');
    } catch (reason) {
      setError(String(reason));
    } finally {
      setBusy(false);
    }
  }

  async function drop(event) {
    event.preventDefault();
    setDragging(false);
    if (unavailable || !hasFiles(event.dataTransfer)) return;
    setBusy(true);
    setError('');
    try {
      const files = await droppedFiles(event.dataTransfer);
      if (files.length) onChoose(files);
      else setError('所选目录中没有文件。');
    } catch {
      setError('无法读取所选文件或目录，请重新选择。');
    } finally {
      setBusy(false);
    }
  }

  return <section className="ingest-picker selection-area">
    <div className="selection-surface" data-dragging={dragging || undefined}
      onDragOver={event => {
        event.preventDefault();
        event.dataTransfer.dropEffect = unavailable || !hasFiles(event.dataTransfer) ? 'none' : 'copy';
        if (event.dataTransfer.dropEffect === 'copy') setDragging(true);
      }}
      onDragLeave={event => { if (!event.currentTarget.contains(event.relatedTarget)) setDragging(false); }}
      onDrop={drop}>
      <button type="button" className="selection-target" disabled={unavailable} onClick={openPicker}>
        <span className="selection-header"><strong>{title}</strong><span>{count} 份</span></span>
        <span className="selection-mark" aria-hidden="true">+</span>
        <strong className="selection-instruction">{instruction}</strong>
        <span className="selection-hint">{accept ? '也可直接拖入，支持 DOCX、TXT、MD' : '也可直接拖入，保留原目录层级'}</span>
      </button>
    </div>
    {!invoke && <input type="file" ref={fileInput} aria-label="选择文件" accept={accept} multiple hidden disabled={unavailable} onChange={choose} />}
    {error && <p className="selection-error" role="alert">{error}</p>}
    {children}
  </section>;
}
