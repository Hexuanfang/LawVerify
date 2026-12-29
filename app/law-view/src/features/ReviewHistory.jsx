import {displayDateTime} from '../lib/date-input.js';
import {useEffect,useState} from 'react';
import {Button,Modal} from '../components/ui.jsx';
import {LegalSourceLink} from '../components/LegalSourceLink.jsx';
import {businessLabel,reviewDisplayMessage} from '../lib/harness.js';
import {compareReviewHistory,historySources,reviewHistoryDetail,reviewHistoryList} from '../lib/review-history.js';
import './review-history.css';

const status=value=>businessLabel(value,'待核对');
const label=row=>'第 '+row.revision+' 版 · '+status(row.status)+' · '+displayDateTime(row.created_at);

function RoundSummary({record}){
  const {receipt,materials,decisions}=record;
  const checks=receipt.claim_review?.checks||[];
  const diagnostics=receipt.claim_review?.diagnostics||[];
  return <section className="history-summary">
    <h3>{label(record)}</h3>
    <p>{receipt.summary?.total??receipt.items.length} 段原文 · {checks.length} 项核验 · {decisions?.length||0} 条复核记录</p>
    <p>{Object.entries(receipt.summary?.counts||{}).map(([key,count])=>status(key)+' '+count).join(' · ')}</p>
    <details><summary>材料范围与版本</summary>
      {Object.entries(materials||{}).map(([id,row])=><p key={id}>{row.kind||'材料'} · 版本 {row.document_version||'未登记'}</p>)}
      {receipt.reuse&&<p>复用 {receipt.reuse.reused_fragment_ids?.length||0} 段 · 重核 {receipt.reuse.rerun_fragment_ids?.length||0} 段</p>}
    </details>
    {!!diagnostics.length&&<details><summary>未核事项（{diagnostics.length}）</summary>
      {diagnostics.map((row,index)=><p key={index}>{row.field||row.anchor_refs?.map(a=>a.quote).filter(Boolean).join(' · ')||'待核范围'} · {reviewDisplayMessage(row.reason||'待核')}</p>)}
    </details>}
    {record.limitations?.some(x=>x.reason==='EXTERNAL_SOURCE_HISTORY_SUMMARY_ONLY')&&<small>外部法源只保留历史摘要。</small>}
  </section>;
}

function Decisions({rows}){
  return rows.map(row=><p key={row.decision_id}>{row.reviewer} · {({CONFIRMED:'已确认',NOT_APPLICABLE:'不适用',REVOKED:'已撤销'})[row.decision]||status(row.decision)} · {reviewDisplayMessage(row.reason)}
    {row.inheritedFrom&&<small>沿用上一轮复核意见</small>}</p>);
}

function HistoryPage({rows,children}){
  const [page,setPage]=useState(0);
  const size=30;
  const count=Math.ceil(rows.length/size);
  return <>
    {rows.slice(page*size,(page+1)*size).map(children)}
    {count>1&&<div className="between">
      <Button disabled={!page} onClick={()=>setPage(page-1)}>上一页</Button>
      <small>第 {page+1} / {count} 页 · {rows.length} 项</small>
      <Button disabled={page+1>=count} onClick={()=>setPage(page+1)}>下一页</Button>
    </div>}
  </>;
}

function ClaimDetail({record,claim}){
  const {references,legal}=historySources(record,claim);
  const decisions=(record.decisions||[]).filter(row=>row.checkId===claim.check_id&&row.claimBinding===claim.binding);
  return <div className="history-claim">
    <b>{claim.statement}</b>
    <p>{status(claim.status)} · {reviewDisplayMessage(claim.reason||'')}</p>
    {(claim.anchors||[]).map((a,index)=><p key={index}>{a.quote||'原文缺失'}</p>)}
    {(claim.source_results||[]).map((source,index)=><p key={index}>{status(source.source_kind)} · {status(source.status)} · {reviewDisplayMessage(source.reason||'')}</p>)}
    {references.map((ref,index)=><p key={index}>{status(ref.relation)} · {record.materials?.[ref.document_id]?.kind||'材料'} · {ref.locator?.location?.position||'位置待核'} · {ref.quote}</p>)}
    {legal.map((ref,index)=><div key={index}>
      <p>{[ref.identity?.name||ref.identity?.case_number||'法源',ref.identity?.provision,ref.verification?.source?.version,status(ref.status)].filter(Boolean).join(' · ')}</p>
      {ref.verification?.source?.url&&<p><LegalSourceLink url={ref.verification.source.url}/></p>}
    </div>)}
    <Decisions rows={decisions}/>
  </div>;
}

function Paragraphs({record}){
  return <HistoryPage rows={record.receipt.items}>{(item,index)=><p key={index}>
    {item.text||'原文缺失'} · {status(item.result?.conclusion?.status)}
  </p>}</HistoryPage>;
}

function ReviewRound({record}){
  const claims=record.receipt.claim_review?.checks||[];
  return <>
    <RoundSummary record={record}/>
    {claims.length?<HistoryPage rows={claims}>{(claim,index)=><details key={index}><summary>{status(claim.status)} · {claim.statement}</summary>
      <ClaimDetail record={record} claim={claim}/>
    </details>}</HistoryPage>:<Paragraphs record={record}/>}
    <details><summary>历次人工决定（{record.decisions?.length||0}）</summary><Decisions rows={record.decisions||[]}/></details>
  </>;
}

function Comparison({previous,current}){
  const {matched,unmatched}=compareReviewHistory(previous,current);
  return <>
    <div className="history-pair"><RoundSummary record={previous}/><RoundSummary record={current}/></div>
    {[[previous,'对照轮'],[current,'所选轮']].map(([record,side])=><section key={side}>
      {!record.receipt.claim_review?.checks?.length&&<details open>
        <summary>{side} · 未登记主张，按原文段落查看（{record.receipt.items.length} 段）</summary>
        <Paragraphs record={record}/>
      </details>}
      {!!record.decisions?.length&&<details>
        <summary>{side} · 人工决定（{record.decisions.length} 条）</summary>
        <Decisions rows={record.decisions}/>
      </details>}
    </section>)}
    <h3>对应主张 {matched.length} 项 · 待重新核对 {unmatched.length} 项</h3>
    <HistoryPage rows={matched}>{({previous:left,current:right},index)=><details key={index}>
      <summary>{status(left.status)} → {status(right.status)} · {right.statement}</summary>
      <div className="history-pair"><ClaimDetail record={previous} claim={left}/><ClaimDetail record={current} claim={right}/></div>
    </details>}</HistoryPage>
    <HistoryPage rows={unmatched}>{(row,index)=><details key={index}><summary>待重新核对 · {row.previous?'对照轮':'所选轮'} · {(row.previous||row.current).statement}</summary>
      <ClaimDetail record={row.previous?previous:current} claim={row.previous||row.current}/>
    </details>}</HistoryPage>
  </>;
}

function HistoryContent({caseId,documentId}){
  const [rows,setRows]=useState(null);
  const [selected,setSelected]=useState('');
  const [compare,setCompare]=useState('');
  const [state,setState]=useState({});
  useEffect(()=>{
    let active=true;
    reviewHistoryList(caseId,documentId).then(list=>{if(active)setRows(list);})
      .catch(error=>{if(active)setState({error:error.message});});
    return ()=>{active=false;};
  },[caseId,documentId]);
  useEffect(()=>{
    if(!selected||!rows)return;
    let active=true;
    setState({loading:true});
    const read=id=>reviewHistoryDetail(caseId,documentId,rows.find(row=>row.run_id===id));
    Promise.all([read(selected),compare?read(compare):null]).then(([current,previous])=>{
      if(active)setState({current,previous});
    }).catch(error=>{if(active)setState({error:error.message});});
    return ()=>{active=false;};
  },[caseId,documentId,rows,selected,compare]);
  const options=rows?.filter(row=>row.status!=='INVALID')||[];
  return <div className="body history-content">
    {!rows&&!state.error&&<p role="status">正在读取历次核验…</p>}
    {rows?.length===0&&<p>这份文书暂无历史回执。</p>}
    {rows?.some(row=>row.status==='INVALID')&&<p role="status">本案有损坏的回执，无法核对所属文书或查看详情。</p>}
    {!!options.length&&<div className="history-options">
      <label>查看轮次<select value={selected} onChange={e=>{setSelected(e.target.value);setCompare('');setState({});}}>
        <option value="">选择核验记录</option>
        {options.map(row=><option key={row.run_id} value={row.run_id}>{label(row)}</option>)}
      </select></label>
      {selected&&options.length>1&&<label>对照轮次<select value={compare} onChange={e=>{setCompare(e.target.value);setState({});}}>
        <option value="">仅查看所选轮次</option>
        {options.filter(row=>row.run_id!==selected).map(row=><option key={row.run_id} value={row.run_id}>{label(row)}</option>)}
      </select></label>}
    </div>}
    {state.loading&&<p role="status">正在读取回执…</p>}
    {state.error&&<p role="alert">{state.error}</p>}
    {state.current&&(state.previous?<Comparison key={selected+':'+compare} {...state}/>:<ReviewRound key={selected} record={state.current}/>)}
  </div>;
}

export function ReviewHistory({caseId,document}){
  const [open,setOpen]=useState(false);
  return <>
    <Button icon="clock" onClick={()=>setOpen(true)}>历次核验</Button>
    <Modal open={open} onClose={()=>setOpen(false)} title={'历次核验 · '+(document.title||document.name)} className="history-dialog">
      {open&&<HistoryContent key={caseId+':'+document.id} caseId={caseId} documentId={document.id}/>}
    </Modal>
  </>;
}
