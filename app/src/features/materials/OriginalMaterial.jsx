import { useEffect, useRef, useState } from 'react';
import { asBrowserFile } from '../../services/local-api/local-file.mjs';
import { SourceDocumentPreview } from '../document-editor/SourceDocumentPreview.jsx';
import { SourceImagePreview } from '../document-editor/SourceImagePreview.jsx';
import { SourcePdfPreview } from '../document-editor/SourcePdfPreview.jsx';
import { MarkdownReading } from './MarkdownReading.jsx';

function previewFormat(file) {
  const extension = file.name.split('.').pop().toLowerCase();
  if (extension === 'pdf' || file.type === 'application/pdf') return 'pdf';
  if (extension === 'docx') return 'docx';
  if (extension === 'md' || extension === 'markdown') return 'markdown';
  if (file.type.startsWith('text/') || ['txt', 'csv', 'tsv', 'log', 'json', 'xml', 'yaml', 'yml'].includes(extension)) return 'text';
  if (file.type.startsWith('image/')) return 'image';
  return '';
}

function SourceText({ source, anchor }) {
  const text = useRef(null);
  const line = anchor?.kind === 'line' ? anchor.index : undefined;
  useEffect(() => {
    if (anchor?.kind === 'line') {
      text.current?.children[anchor.index]?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
  }, [anchor]);

  const lines = source.split(/\r\n|\r|\n/);
  return <pre ref={text} className="material-original-viewport material-text-source" tabIndex={0} aria-label="原始文本">
    {lines.map((value, index) => <span key={index} data-selected={line === index}>{value}{index < lines.length - 1 && '\n'}</span>)}
  </pre>;
}

function PositionedImage({ file, markers, selected, onSelect, onHeight }) {
  const figure = useRef(null);
  const [url, setUrl] = useState('');
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const objectUrl = URL.createObjectURL(file);
    setUrl(objectUrl);
    setFailed(false);
    return () => URL.revokeObjectURL(objectUrl);
  }, [file]);
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => onHeight(entry.contentRect.height));
    observer.observe(figure.current);
    return () => observer.disconnect();
  }, [onHeight]);
  return <figure ref={figure} className="material-positioned-image">
    {failed ? <p role="alert">无法预览此图片。</p> : url && <img src={url} alt={file.name} onError={() => setFailed(true)} />}
    {!failed && markers.map(({id,label,box:[left,top,right,bottom]}) =>
      <button key={id} type="button" className="material-region-marker" aria-label={'定位解析文本 ' + label}
        aria-pressed={id === selected} style={{ left:left*100+'%', top:top*100+'%', width:(right-left)*100+'%', height:(bottom-top)*100+'%' }}
        onClick={() => onSelect(id)} />)}
  </figure>;
}

export function OriginalMaterial({ file, anchor, markers, selected, onSelect, onHeight }) {
  const [original, setOriginal] = useState(null);
  const [errorFile, setErrorFile] = useState(null);

  useEffect(() => {
    let active = true;
    async function load() {
      const blob = await asBrowserFile(file);
      const format = previewFormat(blob);
      const source = format === 'markdown' || format === 'text' ? await blob.text() : null;
      if (active) setOriginal({ file, blob, format, source });
    }
    load().catch(() => { if (active) setErrorFile(file); });
    return () => { active = false; };
  }, [file]);

  if (errorFile === file) return <p role="alert" className="material-original-unavailable">无法读取原文件，请重新选择。</p>;
  if (!original || original.file !== file) {
    return <p role="status" className="material-original-unavailable">正在读取原文件…</p>;
  }
  const { blob, format, source } = original;
  switch (format) {
    case 'pdf': return <SourcePdfPreview file={blob} anchor={anchor?.kind === 'pdf' ? anchor : null} />;
    case 'docx': return <SourceDocumentPreview file={blob} />;
    case 'image': return markers?.length
      ? <PositionedImage file={blob} markers={markers} selected={selected} onSelect={onSelect} onHeight={onHeight} />
      : <SourceImagePreview file={blob} box={anchor?.kind === 'image' ? anchor.box : null} boxes={anchor?.kind === 'image' ? anchor.boxes : null} />;
    case 'markdown': return <MarkdownReading source={source} original anchor={anchor} />;
    case 'text': return <SourceText source={source} anchor={anchor} />;
    default: return <p className="material-original-unavailable">此文件格式暂不支持预览。</p>;
  }
}
