import { useEffect, useId, useState } from 'react';
import { Icon } from './ui.jsx';
import { preparationProgressGroups } from '../lib/preparation-progress.js';

const parseLabels={local:'本地解析',regions:'区域检查及补充识别',cache:'读取已有解析结果',finalize:'整理解析分段'};

export function MaterialTaskProgress({task}){
  if(!task)return null;
  const {done,total,name,phase,page}=task;
  const label=phase==='store'?'保存原件':phase==='save'?'保存案卷':parseLabels[page?.phase]||'本地解析';
  return <section className="task-progress" aria-label="材料解析进度">
    <div className="between" role="status"><b>{label}</b>{total>0&&<span>{done} / {total} 份已处理</span>}</div>
    {total>0&&<progress aria-label="材料文件进度" value={done} max={total}/>}
    {name&&<p className="task-progress-name" title={name}>{name}</p>}
    {phase==='parse'&&<div className="page-progress">
      {page?.total>0?<><span>{page.done} / {page.total} 页已处理</span><progress aria-label="当前材料页进度" value={page.done} max={page.total}/></>:<progress aria-label="当前材料解析进行中"/>}
    </div>}
  </section>;
}

const phases={staging:'准备案卷',index_materials:'材料建库',index_material_pages:'材料建库 · 逐页解析',index_vectors:'建立证据检索索引',index_projection:'整理原文检索范围',index_projection_vectors:'建立原文检索索引',document_read:'读取待核文书',
  decomposition_extract:'主张抽取',decomposition_normalize:'整理与合并主张',decomposition_review:'独立复核主张',
  decomposition_repair_1:'补充核对（第 1 轮）',decomposition_repair_2:'补充核对（第 2 轮）',
  decomposition_repair_3:'复核已批准原文',claim_completion:'自动比对主张与证据',
  paragraph_screening:'筛选可核验段落',recall_candidates:'逐段查找相关证据',rerank_pairs:'重排候选证据',
  rank_features:'核对候选证据相关性',semantic_support:'核对证据支持情况',association:'生成文书关联',
  index_reused:'复用已保存的材料索引',prepared:'核验准备结果已保存',load_prepared:'读取已保存的核验信息',harness_start:'启动智能深度核验',verification:'逐段核验',history_save:'保存核验回执'};
const units={index_materials:'份材料',index_material_pages:'页',index_vectors:'个证据片段',index_projection_vectors:'个原文片段',paragraph_screening:'段',
  decomposition_extract:'批',decomposition_review:'批',decomposition_repair_1:'批',decomposition_repair_2:'批',
  decomposition_repair_3:'批',claim_completion:'项',
  recall_candidates:'段',rerank_pairs:'对候选',rank_features:'段',semantic_support:'段'};
const details={staging:'整理本轮文件与版本清单',index_materials:'解析或复用原始材料',index_material_pages:'逐页处理当前材料',index_vectors:'建立证据片段的检索索引',
  index_projection:'整理原文片段与检索结构',index_projection_vectors:'建立原文片段的检索索引',document_read:'提取正文、表格与原文位置',
  decomposition_extract:'从文书提取独立主张',decomposition_normalize:'整理主张归属、重复项与关系',decomposition_review:'从原文独立复核主张',
  decomposition_repair_1:'重新拆解尚未闭合的主张范围',decomposition_repair_2:'复核第一轮修复后仍待处理的范围',
  decomposition_repair_3:'只复读已批准且尚未核实的原文范围',claim_completion:'优先复用已核对的结果，按段落比对其余主张',
  paragraph_screening:'识别需要核验的原文段落',recall_candidates:'按原文检索相关证据',rerank_pairs:'按相关性调整候选顺序',
  rank_features:'计算检索与原文匹配特征',semantic_support:'评估候选证据的语义支持',association:'整理文书、候选证据与定位关系',
  index_reused:'读取已有材料索引',prepared:'保存本轮材料索引与文书关联结果',load_prepared:'读取当前版本的核验准备结果',
  harness_start:'初始化核验服务',verification:'核验待检查的文书片段',history_save:'核对案卷版本并保存核验记录'};
export function preparationPhaseName(stage){return phases[stage]||'准备案卷';}
export function preparationPhaseAmount(row){
  if(!row||!(row.total>0)||(row.total===1&&!units[row.stage]))return null;
  return {done:row.done,total:row.total,label:units[row.stage]||'项'};
}
export function preparationPhaseDetail(stage){return details[stage]||'处理当前阶段任务';}
const stepLabels={waiting:'待执行',active:'进行中',done:'已完成',partial:'有待核',skipped:'本轮未执行',reused:'沿用保存结果',stopped:'已暂停',failed:'执行失败'};
const groupLabels={...stepLabels,partial:'本环节结束 · 有待核',skipped:'本轮未执行',reused:'已复用'};
const finishedStates=new Set(['done','partial','skipped','reused','failed']);

export function ProgressGroup({title,state,count,children}){
  const id=useId();
  const [open,setOpen]=useState(()=>state==='active'||state==='stopped');
  useEffect(()=>{if(state==='active'||state==='stopped')setOpen(true);else if(finishedStates.has(state))setOpen(false);},[state]);
  return <section className={'progress-group '+state}>
    <button type="button" className="progress-group-toggle" aria-expanded={open} aria-controls={id} onClick={()=>setOpen(value=>!value)}>
      <span className="progress-group-icon"><Icon name={state==='done'||state==='reused'?'check':state==='partial'||state==='failed'?'issue':'pending'} size={16}/></span>
      <b>{title}</b><span className="progress-group-count">{count||''}</span>
      <span className="progress-group-state">{groupLabels[state]}</span><Icon name={open?'down':'right'} size={16}/>
    </button>
    <div id={id} className="progress-group-body" hidden={!open}>{children}</div>
  </section>;
}

export function ProgressStep({name,state,amount,detail}){
  const bounded=amount?.total>0;
  const determinate=bounded&&(amount.total>1||state!=='active');
  return <div className={'preparation-phase '+state}>
    <span className={state==='done'||state==='reused'?'ok':state==='active'?'progress-active':state==='partial'||state==='stopped'||state==='failed'?'warn':'muted'}>{stepLabels[state]}</span>
    <div><b>{name}</b><small>{bounded?`${amount.done} / ${amount.total} ${amount.label}`:detail}</small>
      {state==='active'&&(determinate?<progress value={amount.done} max={amount.total} aria-label={name}/>:<progress aria-label={name}/>)}
      {(state==='partial'||state==='stopped')&&determinate&&<progress value={amount.done} max={amount.total} aria-label={name}/>}</div>
  </div>;
}

export function PreparationPhaseProgress({snapshot,stopped=false,failed=false,finished=false,reused=false,indexOnly=false}){
  const groups=preparationProgressGroups(snapshot,{stopped,failed,finished,reused,indexOnly});
  return <div className="preparation-phases" aria-label="准备阶段输出">{groups.map(group=>{
    const settled=group.steps.filter(step=>finishedStates.has(step.state)).length;
    return <ProgressGroup key={group.id} title={group.title} state={group.state} count={`${settled} / ${group.steps.length} 步`}>
      {group.steps.map(({stage,row,state})=><ProgressStep key={stage} state={state}
        name={stage==='index_material_pages'&&row&&state!=='active'?'最近一份材料的逐页解析':preparationPhaseName(stage)}
        amount={preparationPhaseAmount(row)} detail={preparationPhaseDetail(stage)}/>)}
    </ProgressGroup>;
  })}</div>;
}

