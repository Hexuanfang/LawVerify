import {Icon} from '../components/ui.jsx';
import {filterReviewFindings,findingGroups} from '../lib/review-findings.js';
import './review-findings.css';

const labels=Object.fromEntries(findingGroups);
const tones={conflict:'red',missing:'amber',legal:'purple',incomplete:'amber',review:'blue',supported:'green',confirmed:'green',retained:'green'};

export function FindingBadge({category,label}){
  return <span className={`status ${tones[category]||''}`}>{label||labels[category]}</span>;
}

export function ReviewFindings({findings,onGo,onDocument,title='风险与待办',description='系统发现、当前结论及律师处置分别呈现。',limit}){
  const sorted=filterReviewFindings(findings,'all','risk');
  const visible=limit?sorted.slice(0,limit):sorted;
  return <section className="panel report-findings" aria-label="核验风险与待办">
    <header className="panel-head"><h2>{title}</h2><p>{description}</p></header>
    {visible.length?<div className="report-findings-list" aria-label="核验事项清单">{visible.map(finding=><article className="report-finding" key={finding.id}>
      <div className="report-finding-content"><div className="report-finding-meta"><small>系统</small><FindingBadge label={finding.statusLabel} category={finding.category}/><small>律师</small><span className={`status ${['律师已确认','律师已处理'].includes(finding.reviewState)?'green':''}`}>{finding.reviewState}</span><span>{finding.documentTitle}</span></div><b>{finding.title}</b>{finding.detail&&<p>{finding.detail}</p>}</div>
      <button className="link" type="button" onClick={()=>finding.itemId?onGo(finding.itemId,null,finding.claimId):onDocument(finding.documentId)}>{finding.itemId?'定位原文':'处理文书'} <Icon name="right" size={13}/></button>
    </article>)}</div>:<p className="report-findings-empty">暂无当前有效回执中的核验事项。</p>}
  </section>;
}
