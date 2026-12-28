export const preparationGroups=[
  {id:'index',title:'材料建库',stages:['staging','index_materials','index_material_pages','index_vectors','index_projection','index_projection_vectors','index_reused']},
  {id:'document',title:'文书读取与主张拆解',stages:['document_read','paragraph_screening','decomposition_extract','decomposition_normalize','decomposition_review','decomposition_repair_1','decomposition_repair_2','decomposition_repair_3']},
  {id:'association',title:'证据检索与关联',stages:['recall_candidates','rerank_pairs','rank_features','semantic_support','association']},
  {id:'save',title:'准备产物保存',stages:['prepared']},
];

export function preparationProgressGroups(snapshot,{stopped=false,failed=false,finished=false,reused=false,indexOnly=false}={}){
  const groups=indexOnly?preparationGroups.filter(group=>!['document','association'].includes(group.id)):preparationGroups;
  const current=snapshot?.phase?.stage;
  const events=new Map((snapshot?.phases||[snapshot?.phase].filter(Boolean)).map(row=>[row.stage,row]));
  if(snapshot?.phase)events.set(current,snapshot.phase);
  const currentGroup=groups.findIndex(group=>group.stages.includes(current));
  const activeState=failed?'failed':stopped?'stopped':'active';
  return groups.map((group,index)=>{
    const last=events.get(group.stages.at(-1));
    const completedBeforeFailure=failed&&currentGroup===index&&current===group.stages.at(-1)&&last?.total>0&&last.done===last.total;
    const ended=finished||reused||currentGroup>index||completedBeforeFailure;
    const currentStep=group.stages.indexOf(current);
    const steps=group.stages.map((stage,position)=>{
      const row=events.get(stage);
      const active=!ended&&(stage===current||(stage==='index_materials'&&current==='index_material_pages'));
      let state='waiting';
      if(reused)state='reused';
      else if(row?.total>0&&row.done===row.total)state='done';
      else if(active)state=activeState;
      else if(row)state=row.total>0?'partial':'done';
      else if(ended||(currentGroup===index&&position<currentStep))state='skipped';
      return {stage,row,state};
    });
    const state=reused?'reused':ended?(steps.some(step=>step.state==='partial')?'partial':steps.every(step=>step.state==='skipped')?'skipped':'done'):
      currentGroup===index?activeState:'waiting';
    return {...group,state,steps};
  });
}
