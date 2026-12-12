import { useEffect, useRef, useState } from 'react';
import { DOCX, SuperDoc } from 'superdoc';
import 'superdoc/style.css';

export function SourceDocumentPreview({ file }) {
  const host = useRef(null);
  const viewport = useRef(null);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    let resize;
    let viewer;
    const fail = () => {
      if (active) setError('无法预览此文件。');
    };
    try {
      viewer = new SuperDoc({
        selector: host.current,
        document: { data: file, type: DOCX },
        documentMode: 'viewing',
        role: 'viewer',
        user: { name: 'LawVerify', email: 'review@example.invalid' },
        ui: { toolbar: false, ruler: false, comments: false, loading: false },
        onReady: async ({ superdoc }) => {
          if (!active) return;
          try {
            const { items } = await superdoc.activeEditor.doc.sections.list();
            if (!active) return;
            const pageWidth = Math.max(...items.map(section => (section.pageSetup?.width ?? 8.5) * 96));
            const pageHeight = Math.max(...items.map(section => (section.pageSetup?.height ?? 11) * 96));
            const area = viewport.current;
            let currentZoom;
            function fitPage() {
              const width = area.clientWidth - 8;
              const height = area.clientHeight - 8;
              if (width <= 0 || height <= 0) return;
              const zoom = Math.floor(Math.min(400, 100 * width / pageWidth, 100 * height / pageHeight) * 100) / 100;
              if (zoom > 0 && currentZoom !== zoom) {
                currentZoom = zoom;
                superdoc.setZoom(zoom);
              }
            }
            fitPage();
            resize = new ResizeObserver(fitPage);
            resize.observe(area);
            if (host.current?.contains(document.activeElement)) document.activeElement.blur();
            setReady(true);
          } catch { fail(); }
        },
        onContentError: fail,
        onException: fail,
      });
    } catch { fail(); }
    return () => {
      active = false;
      resize?.disconnect();
      viewer?.destroy();
    };
  }, [file]);

  return <>
    {error ? <p role="alert" className="material-original-unavailable">{error}</p>
      : !ready && <p role="status" className="material-original-unavailable">正在加载原件预览…</p>}
    <div ref={viewport} className="material-original-viewport" data-paginated="true"
      tabIndex={ready ? 0 : undefined} aria-label="原件页面">
      <div ref={host} className="material-original-document" data-ready={ready} aria-hidden={!ready} inert={!ready} />
    </div>
  </>;
}
