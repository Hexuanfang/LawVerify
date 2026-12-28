import {useEffect,useRef,useState} from 'react';
import {Button} from '../components/ui.jsx';
import {APPROVAL_BATCH_SIZE,approvalGroupMembers} from '../lib/claim-approval.js';
import {businessLabel} from '../lib/harness.js';
import {locateAnchors} from '../lib/word.js';

// 与逐项核对共用工作稿的唯一定位规则，仅查询本批原文，不滚动或重载文书。
async function locateGroup(api,group){
  const quotes=new Set(approvalGroupMembers(group).flatMap(row=>row.anchors.map(anchor=>anchor.quote)));
  for(const quote of quotes)if(!(await locateAnchors(api,quote)).length)return false;
  return true;
}

export function ApprovalBatch({batch,api,activeId,location,locked,changingBatch,error,onFocus,onSubmit,onExit}){
  const {groups,offset,individual}=batch;
  const [lookup,setLookup]=useState(null);
  const list=useRef(null);
  const [endVisible,setEndVisible]=useState(false);
  const [failed,setFailed]=useState(new Set());
  useEffect(()=>{
    if(location===false)setFailed(previous=>new Set([...previous,activeId]));
  },[activeId,location]);
  useEffect(()=>{
    // 内容放得下时直接核对。长主张须先滚动到最后一行，避免批准屏幕以外的内容。
    const root=list.current;
    const observer=new IntersectionObserver(([entry])=>{
      if(entry.isIntersecting&&root.clientHeight>0){setEndVisible(true);observer.disconnect();}
    },{root});
    observer.observe(root.querySelector('.batch-end'));
    return ()=>observer.disconnect();
  },[]);
  const [skipped,setSkipped]=useState(new Set());
  useEffect(()=>{
    if(!api)return;
    let alive=true;
    Promise.all(groups.map(async group=>await locateGroup(api,group)?group.candidate_id:null))
      .then(ids=>{if(alive)setLookup({api,ids:new Set(ids)});});
    return ()=>{alive=false;};
  },[api,groups]);
  const ready=Boolean(api&&lookup?.api===api);
  const available=id=>ready&&lookup.ids.has(id)&&!failed.has(id)&&!(id===activeId&&location===false);
  const selected=groups.filter(row=>available(row.candidate_id)&&!skipped.has(row.candidate_id));
  const remaining=batch.total-offset-groups.length;
  function toggle(id){
    const next=new Set(skipped);
    if(next.has(id))next.delete(id);else next.add(id);
    setSkipped(next);
  }
  return <aside className="claim-preparation-inspector evidence-side approval-batch">
    <header className="side-head claim-approval-heading">
      <div className="between"><h2>分批核对</h2><button className="link" type="button" disabled={locked} onClick={onExit}>返回逐项</button></div>
      <small aria-live="polite">{batch.filtered?'筛选结果 · ':''}第 {offset/APPROVAL_BATCH_SIZE+1} / {Math.ceil(batch.total/APPROVAL_BATCH_SIZE)} 批 · {batch.total} 组普通主张{individual>0&&` · 另 ${individual} 组逐项核对`}</small>
    </header>
    <div ref={list} className="claim-preparation-detail finding-body batch-list">
      {groups.map((group,index)=>{
        const id=group.candidate_id,members=approvalGroupMembers(group),enabled=available(id);
        const statements=[...new Set(members.map(member=>member.statement))];
        const quotes=[...new Set(members.flatMap(member=>member.anchors.map(anchor=>anchor.quote)))].filter(quote=>!statements.includes(quote));
        return <div key={id} className={'batch-item'+(id===activeId?' current':'')}>
          <label><input type="checkbox" aria-label={`选入本批 ${group.statement}`} checked={enabled&&!skipped.has(id)} disabled={locked||!enabled} onChange={()=>toggle(id)}/></label>
          <button type="button" disabled={locked} onClick={()=>onFocus(group)} title="在工作稿中定位" aria-current={id===activeId}>
            <small>{businessLabel(group.kind,'文书内容')}{members.length>1&&` · ${members.length} 项核验`}{group.sources?.length>0&&` · ${group.sources.length} 处候选来源`}
              {ready&&!enabled?<em>原文定位受限</em>:skipped.has(id)&&<em>留待逐项</em>}</small>
            {statements.map(text=><span key={text}>{text}</span>)}
            {quotes.map(text=><small key={text}>原文 · {text}</small>)}
            {index===groups.length-1&&<i className="batch-end" aria-hidden="true"/>}
          </button>
        </div>;
      })}
    </div>
    <footer className="approval-footer approval-decision decision">
      {error&&<p role="alert" className="error">{error}</p>}
      <small className="approval-footer-note" role="status">{ready&&!endVisible?'向下滚动，核对本批剩余主张。':ready?'点击主张定位原文，未勾选的留待逐项核对。':'正在核对工作稿中的原文位置…'}</small>
      <Button primary={selected.length>0} disabled={locked||!ready||!endVisible||changingBatch} onClick={()=>onSubmit(selected)}>
        {selected.length?`批准所选 ${selected.length} 组 · ${selected.flatMap(approvalGroupMembers).length} 项核验`:remaining?'跳过本批':'返回逐项核对'}
      </Button>
    </footer>
  </aside>;
}
