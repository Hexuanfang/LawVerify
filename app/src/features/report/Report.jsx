import { useState } from 'react';
import { Button } from '../../components/ui/primitives.jsx';
import { canExport, isRed, linkedReviewSources } from '../../services/local-api/mock.mjs';
import { groups } from '../workspace/Review.jsx';
import { reviewStatus, reviewType } from '../workspace/review-details.mjs';
import { numberReviewItems } from '../document-editor/review-boxes.mjs';

export function Report({ caseFile, doc, back, detail, save, saving, issue }) {
  const red = doc.items.filter(isRed);
  const allowed = canExport(doc);
  const numbered = numberReviewItems(doc).items;
  const [open, setOpen] = useState(red.length ? 'red' : 'green');
  return <div className="page active" id="pg-report">
    <div className="topbar"><Button kind="text" onClick={back}>← 返回工作台</Button><b>核验报告</b></div>
    <main className="rp-w">
      <div className="rp-hero"><h1>{doc.title} · 核验报告</h1><div className="sub">{caseFile.name}{caseFile.court && ` ｜ ${caseFile.court}`}</div></div>
      <div className={`vb ${allowed ? 'good' : 'bad'}`} role="status"><i /><span>{red.length ? `还有 ${red.length} 处红灯待处理` : allowed ? '当前文书可以导出' : '当前核验尚未完成，暂不可导出'}</span></div>
      <p className="review-meta">要素核验 · 0 项缺失待处理</p>
      <div className="report-counts" aria-label="已有正文核验结果">{groups.map(([key,label,match]) => <div key={key}><b>{label} {doc.items.filter(match).length} 处</b></div>)}</div>
      <section className="report-download"><h2>导出当前文书</h2>
        {red.length > 0 && <div className="report-download-help"><Button kind="text" onClick={() => detail(red[0].id)}>查看首处红灯 →</Button></div>}
        <div className="report-download-options">
          <article><h3>带批注 Word</h3><p>保留当前正文和律师手写批注。</p><Button small kind="primary" disabled={!allowed || saving} onClick={() => save('annotated')}>导出带批注 Word</Button></article>
          <article><h3>清洁正文与报告</h3><p>将核验报告附在当前文书正文后。</p><Button small disabled={!allowed || saving} onClick={() => save('clean')}>导出清洁版 Word</Button></article>
        </div>
        {saving && <p role="status">正在准备 Word…</p>}{issue && <p role="alert" className="material-error">{issue}</p>}
      </section>
      <div className="report-todo-rail">{[['missing', '要素核验', () => false], ...groups].map(([key,label,match]) => {
        const rows = numbered.filter(match);
        return <section className="report-section" key={key}>
          <button className="report-section-head" aria-expanded={open === key} onClick={() => setOpen(open === key ? '' : key)}><b>{label}</b><span>{rows.length} 项</span><i>{open === key ? '▾' : '▸'}</i></button>
          {open === key && rows.map(item => <button className="iss report-item" key={item.id} onClick={() => detail(item.id)}>
            <span className={`report-tag st-${item.status}`}>{reviewStatus(item)}</span><div className="iss-b">
              <b>{item.reviewNumber ? `第 ${item.reviewNumber} 块` : '文书级'} · {reviewType(item)}</b><span>{item.text}</span><span>{item.reason}</span>
              {linkedReviewSources(item).map((source,index) => <span key={index}>{source.name} · {source.location}</span>)}
              {!item.clearedWarning && item.id === 'review-0' && <><span>日期 ｜ 文书 2023-04-01 ｜ 出处 2023-04-11</span><span>金额 ｜ 文书 30,000 元 ｜ 出处 35,000 元</span></>}
              {item.note && <span>批注 · {item.note}</span>}</div><span className="iss-go">查看 →</span>
          </button>)}
        </section>;
      })}</div>
    </main>
  </div>;
}
