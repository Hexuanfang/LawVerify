import { useEffect, useRef, useState } from 'react';
import { Button } from '../../components/ui/primitives.jsx';
import { SourceImagePreview } from './SourceImagePreview.jsx';
import { renderPdfPage } from '../../services/local-api/docling.mjs';
import { filePickerBridge } from '../../services/local-api/local-file.mjs';

export function SourcePdfPreview({ file, anchor }) {
  const [index, setIndex] = useState(0);
  const [page, setPage] = useState(null);
  const [error, setError] = useState('');
  const bytes = useRef(null);
  const invoke = filePickerBridge();
  const desktop = Boolean(globalThis.__TAURI__?.core?.invoke);

  useEffect(() => {
    if (anchor && page && anchor.page <= page.count) {
      setError('');
      setIndex(anchor.page - 1);
    }
  }, [anchor, page?.count]);

  useEffect(() => {
    if (!desktop) return;
    let active = true;
    async function load() {
      if (!invoke) {
        const rendered = await renderPdfPage(file, index + 1);
        if (active) setPage({ ...rendered, index });
        return;
      }
      if (bytes.current?.file !== file) bytes.current = { file, data:file.arrayBuffer() };
      const data = await bytes.current.data;
      if (!active) return;
      const output = await invoke('render_material_pdf', data, {
        headers: { 'x-lawverify-page': String(index) },
      });
      if (!active) return;
      const imageBytes = new Uint8Array(output);
      const count = new DataView(imageBytes.buffer, imageBytes.byteOffset).getUint32(0, true);
      const image = new File([imageBytes.subarray(4)], `${file.name} · 第 ${index + 1} 页`, { type: 'image/png' });
      setPage({ count, image, index });
    }
    load().catch(() => { if (active) setError('无法预览此 PDF。'); });
    return () => { active = false; };
  }, [file, index, invoke, desktop]);

  if (!desktop) return <p className="material-original-unavailable">请在桌面端预览 PDF。</p>;
  const loading = page?.index !== index && !error;
  function changePage(next) {
    setError('');
    setIndex(next);
  }

  return <>
    {page?.count > 1 && <nav className="material-pdf-pages" aria-label="PDF 页码">
      <Button type="button" small onClick={() => changePage(index - 1)} disabled={loading || index === 0}>上一页</Button>
      <span aria-live="polite">第 {index + 1} / {page.count} 页</span>
      <Button type="button" small onClick={() => changePage(index + 1)} disabled={loading || index + 1 === page.count}>下一页</Button>
    </nav>}
    {error ? <p className="material-original-unavailable" role="alert">{error}</p> :
      loading ? <p className="material-original-unavailable" role="status">正在读取 PDF 页面…</p> :
      <SourceImagePreview key={index} file={page.image} box={anchor?.page === index + 1 ? anchor.box : null}
        boxes={anchor?.page === index + 1 ? anchor.boxes : null} />}
  </>;
}
