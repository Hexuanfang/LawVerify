import {useState} from 'react';
import {Icon} from '../components/ui.jsx';
import {countReviewFindings,filterReviewFindings,findingGroups} from '../lib/review-findings.js';
import './review-findings.css';

const labels=Object.fromEntries(findingGroups);

export function ReviewFindings({findings,onGo,onDocument}){
  const [category,setCategory]=useState('all'),[sort,setSort]=useState('risk');
  const counts=countReviewFindings(findings);
  const visible=filterReviewFindings(findings,category,sort);
  return <section className="prototype-report-card report-findings" aria-label="核验风险与待办">
    <div className="report-findings-heading"><h2>核验风险与待办</h2><label className="report-findings-order">排序<select aria-label="核验事项排序" value={sort} onChange={event=>setSort(event.target.value)}><option value="risk">风险优先</option><option value="document">文书顺序</option></select></label></div>
    <div className="report-findings-filters" role="group" aria-label="核验事项筛选">
      {[['all','全部'],...findingGroups].map(([key,label])=><button type="button" key={key} aria-pressed={category===key} onClick={()=>setCategory(key)}><span>{label}</span><b>{key==='all'?findings.length:counts[key]}</b></button>)}
    </div>
    <p className="report-findings-note">按当前文书回执列出主张、未核范围及法源查询问题。</p>
    {visible.length?<div className="report-findings-list" aria-label="核验事项清单">{visible.map(finding=><article className="report-finding" key={finding.id}>
      <div className="report-finding-content"><div className="report-finding-meta"><span className={`report-finding-state ${finding.category}`}>{labels[finding.category]}</span><span className={`report-lawyer-state ${['律师已确认','律师已处理'].includes(finding.reviewState)?'complete':'pending'}`}>{finding.reviewState}</span><span>{finding.documentTitle}</span></div><b>{finding.title}</b>{finding.detail&&<p>{finding.detail}</p>}</div>
      <button className="link" type="button" onClick={()=>finding.itemId?onGo(finding.itemId,null,finding.claimId):onDocument(finding.documentId)}>{finding.itemId?'查看原文':'处理文书'} <Icon name="right" size={13}/></button>
    </article>)}</div>:<p className="report-findings-empty">当前筛选范围没有核验事项。</p>}
  </section>;
}
