import { useEffect, useRef, useState } from 'react';

export function SourceImagePreview({ file, box, boxes }) {
  const frame = useRef(null);
  const [url, setUrl] = useState('');
  const [dimensions, setDimensions] = useState(null);
  const [error, setError] = useState(false);
  const [area, setArea] = useState(null);
  const bounds = boxes?.length ? boxes : box ? [box] : [];
  const positioned = bounds.length > 0;

  useEffect(() => {
    const objectUrl = URL.createObjectURL(file);
    setUrl(objectUrl);
    setDimensions(null);
    setError(false);
    return () => URL.revokeObjectURL(objectUrl);
  }, [file]);

  useEffect(() => {
    if (!positioned) return;
    const observer = new ResizeObserver(([entry]) => setArea(entry.contentRect));
    observer.observe(frame.current);
    return () => observer.disconnect();
  }, [positioned]);

  let highlights = [];
  if (positioned && area && dimensions) {
    const scale = Math.min(1, area.width / dimensions.width, area.height / dimensions.height);
    const width = dimensions.width * scale;
    const height = dimensions.height * scale;
    highlights = bounds.map(([left, top, right, bottom]) => ({
      left: (area.width - width) / 2 + width * left,
      top: (area.height - height) / 2 + height * top,
      width: width * (right - left),
      height: height * (bottom - top),
    }));
  }

  return <div className="material-image-preview" ref={frame}>
    {error ? <p className="material-original-unavailable" role="alert">无法预览此图片。</p>
      : url && <img src={url} alt={file.name} onError={() => setError(true)}
        onLoad={event => setDimensions({ width: event.target.naturalWidth, height: event.target.naturalHeight })} />}
    {!error && highlights.map((highlight, index) => <div key={index} className="material-image-highlight" style={highlight} aria-hidden="true" />)}
  </div>;
}
