import { useEffect, useState } from 'react';
import { nativeAvailable, prepareModelAssets } from '../lib/native.js';
import { BrandWordmark, Button, Icon } from './ui.jsx';
import './model-preparation.css';

export function ModelPreparation({ children }) {
  const native = nativeAvailable();
  const [ready, setReady] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [progress, setProgress] = useState(null);
  const [error, setError] = useState('');
  useEffect(() => {
    if (!native) return;
    let live = true;
    const update = event => {
      if (live && Array.isArray(event.detail)) {
        const [done, total] = event.detail;
        if (Number.isSafeInteger(done) && Number.isSafeInteger(total) && done >= 0 && done <= total) {
          setProgress({ done, total });
        }
      }
    };
    window.addEventListener('lawverify:model-progress', update);
    prepareModelAssets().then(() => {
      // 进度达到 100% 时可能仍在校验，原生命令成功返回后才可进入工作台。
      if (live) setReady(true);
    }).catch(issue => {
      if (live) setError(issue?.message || String(issue) || '模型准备失败，请重试。');
    });
    return () => { live = false; window.removeEventListener('lawverify:model-progress', update); };
  }, [native, attempt]);

  if (!native || ready) return children;

  const percent = progress?.total ? Math.floor(100 * progress.done / progress.total) : undefined;
  const stage = percent === undefined ? '正在检查本地模型' :
    percent === 100 ? '正在完成完整性校验' : '正在下载并校验模型';
  const retry = () => {
    setError('');
    setProgress(null);
    setAttempt(value => value + 1);
  };

  return <main className="model-preparation" aria-labelledby="model-preparation-title">
    <section className="model-preparation-panel">
      <BrandWordmark width={148}/>
      <h1 id="model-preparation-title">{error ? '模型准备失败' : '正在准备本地模型'}</h1>
      <p className="model-preparation-description">{error ? '请完成模型准备后进入工作台。' : '请保持应用运行，模型下载并校验完成后将自动进入工作台。'}</p>
      {error ? <>
        <p className="model-preparation-error" role="alert"><Icon name="issue" size={20}/><span>{error}</span></p>
        <Button primary onClick={retry} autoFocus>重试模型准备</Button>
      </> : <div className="model-preparation-progress">
        <div className="model-preparation-label">
          <span role="status" className="model-preparation-stage"><span className="model-preparation-spinner" aria-hidden="true"/>{stage}</span>
          {percent !== undefined && <strong>{percent}%</strong>}
        </div>
        <progress max={100} value={percent} aria-label="模型准备进度"/>
        {progress?.total > 0 && <p className="model-preparation-bytes">{(progress.done / 1e6).toFixed(1)} / {(progress.total / 1e6).toFixed(1)} MB</p>}
      </div>}
    </section>
  </main>;
}
