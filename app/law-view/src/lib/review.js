export const statusLabels = { pass:'已通过', retained:'已确认保留', review:'待复核', missing:'待补证', waiting:'等候材料', pending:'待核验', flagged:'存疑' };
export const refKinds = [['evidence','证据'], ['law','法条'], ['case','案例']];
export const verdicts = {
  evidence:['一致','部分一致','矛盾','缺失'],
  law:['适用','存疑','不适用','版本待核'],
  case:['可参考','有限参考','不宜引用'],
};
export const levels = ['充分支持','部分支持','不支持'];

export const closed = item => ['pass','retained'].includes(item?.status);

export function evidenceConflict(result){
  return result?.evidence?.claims?.some(row=>['CONFLICT','CONTRADICTED','OPPOSED'].includes(row.verdict)||
    row.references?.some(ref=>ref.relation==='OPPOSE'))||false;
}

export function documentTaskLabel(item) {
  if(item.status==='pending'&&item.originalText&&item.originalText!==item.text)return '正文已修订 · 待重核';
  if(closed(item)||item.status==='pending')return '';
  if(item.supplement?.pending)return '材料已登记 · 待解析';
  if(item.materialChange||item.materialChanges?.length)return '材料修正 · 关联待复核';
  if(item.id==='due'){
    if(item.status==='waiting'&&item.step==='receipt')return '等待新回执';
    if(item.step==='impact'&&item.receiptDate)return '收票已确认 · 日期待复核';
    if(item.dateChecks)return item.step==='whole'?'日期已复核 · 整句待确认':'日期已复核 · 引用待核';
  }
  if(item.id==='loss'&&item.linkedDate)return '起算日已同步 · 计算依据待核';
  if(item.status==='missing')return item.reason||(item.id==='loss'?'缺少起算依据及损失计算表':'缺少相关依据');
  if(item.status==='waiting'){
    const label=needsSupply(item)?'等候材料':'待复核';
    return item.reason?label+' · '+item.reason:label;
  }
  if(item.status==='review'&&item.originalText&&item.text!==item.originalText)return '已修订，待复核';
  return statusLabels[item.status]||'';
}

export function nextItem(items, from = -1, skipped = []) {
  const candidates = items.map((item,index) => ({ item,index })).filter(({item}) => !closed(item) && item.status !== 'waiting' && !skipped.includes(item.id));
  return candidates.find(({index})=>index>from)?.index ?? candidates[0]?.index ?? -1;
}

// 模型未获授权时，单纯的拆解中断不构成缺证。存在其他缺口时保留补证入口。
export function authorizationOnly(result) {
  const evidence=result?.evidence,issues=evidence?.issues;
  return result?.conclusion?.status==='INCOMPLETE' && !result.error &&
    issues?.length===1 && issues[0].stage==='split' && issues[0].code==='MODEL_TRANSFER_NOT_ALLOWED' &&
    !evidence.claims?.length && !result.legal_references?.issues?.length && !result.legal_references?.items?.length;
}

export function needsSupply(item) {
  const result=item.harnessResult;
  const interrupted=['INCOMPLETE','INVALID_INPUT'].includes(result?.conclusion?.status);
  const missing=item.status==='missing'&&(!interrupted||result.evidence?.claims?.some(claim=>claim.missing?.length));
  return !closed(item) && (missing||item.supplement?.pending||item.status==='waiting'&&!['impact','references','whole'].includes(item.step));
}

export function priorityItem(items) {
  return [...items].filter(item=>!closed(item)).sort((a,b)=>priority(a)-priority(b))[0];
}

function priority(item) {
  if(item.materialChanges?.length||item.materialChange||item.status==='review')return 0;
  if(item.status==='flagged'||item.status==='pending')return 1;
  if(item.status==='waiting'&&!needsSupply(item))return 2;
  return 3;
}

export function referenceMark(item, ref) {
  return item.marks?.[ref.id] || (item.confirmedRefs?.includes(ref.id)||item.status==='pass'?verdicts[ref.kind]?.[0]:'') || '';
}

export function referenceRisk(item,ref) {
  const mark=referenceMark(item,ref);
  if(mark)return mark!==verdicts[ref.kind]?.[0];
  if(ref.source?.relation==='OPPOSE')return true;
  if(ref.risk!==undefined)return Boolean(ref.risk);
  return /不能|缺少|缺失|冲突|矛盾|待核|未核|未完成|区别|不一致|不适用/.test(ref.reason||'');
}

export function markReferences(item, ids, value) {
  const marks={...item.marks};
  const confirmed=new Set(item.confirmedRefs||[]);
  for(const ref of item.refs||[])if(ids.includes(ref.id)){
    const mark=value||verdicts[ref.kind]?.[0];
    marks[ref.id]=mark;
    if(mark===verdicts[ref.kind]?.[0])confirmed.add(ref.id);else confirmed.delete(ref.id);
  }
  return { marks,confirmedRefs:[...confirmed] };
}

export function canPass(item) {
  if(!item||closed(item)||item.status==='missing'||item.status==='waiting'||item.materialChange||item.materialChanges?.length||item.supplement?.pending)return false;
  if(item.id==='due'&&item.step!=='whole')return false;
  if(item.id==='loss'||item.id==='analogy')return false;
  if(item.harnessResult?.conclusion?.status==='INVALID_INPUT'||authorizationOnly(item.harnessResult))return false;
  if(item.harnessResult?.conclusion?.status==='INCOMPLETE'&&!(item.supplement?.detail&&item.level==='充分支持'&&(item.refs||[]).every(ref=>referenceMark(item,ref)===verdicts[ref.kind]?.[0])))return false;
  return item.level!=='部分支持'&&item.level!=='不支持'&&(item.refs||[]).every(ref=>!referenceMark(item,ref)||referenceMark(item,ref)===verdicts[ref.kind]?.[0]);
}

export function progress(items) {
  return { total:items.length, done:items.filter(closed).length, passed:items.filter(item=>item.status==='pass').length,
    retained:items.filter(item=>item.status==='retained').length, pending:items.filter(item=>!closed(item)).length };
}

export function dateLabel(value) {
  if(!value)return '';
  const [year,month,day] = value.split('-').map(Number);
  return `${year} 年 ${month} 月 ${day} 日`;
}

export function dateShift(value, days) {
  const date = new Date(value+'T00:00:00Z');
  if (Number.isNaN(date.getTime())) return '';
  date.setUTCDate(date.getUTCDate()+days);
  return date.toISOString().slice(0,10);
}

export function extractReceiptDate(text='') {
  const matches = [...text.matchAll(/(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日/g)];
  if (matches.length !== 1 || !/(收票|收到.{0,50}发票|签收.{0,50}发票|发票.{0,50}(签收|送达|收到))/.test(text)) return '';
  const [,year,month,day] = matches[0];
  const iso = `${year}-${month.padStart(2,'0')}-${day.padStart(2,'0')}`;
  const date = new Date(iso+'T00:00:00Z');
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0,10)===iso ? iso:'';
}

export function proposeDates(receiptDate) {
  if (!receiptDate) return { due:'', loss:'' };
  const condition = receiptDate > '2025-03-18' ? receiptDate : '2025-03-18';
  const due = dateShift(condition,30);
  return { due, loss: dateShift(due,1), condition };
}

export function dateChangePlan(items,due,loss) {
  const item=items.find(row=>row.id==='due');
  if(!item||!due||!loss||loss<=due) throw new Error('请确认两个有效日期，损失起算日应晚于到期日。');
  const dueOld=item.text.match(/付款期限于 (\d{4} 年 \d{1,2} 月 \d{1,2} 日)届满/)?.[1];
  const lossOld=item.text.match(/故应自 (\d{4} 年 \d{1,2} 月 \d{1,2} 日)起承担/)?.[1];
  if(!dueOld||!lossOld) throw new Error('原文日期锚点已变更，请人工核对。');
  const after=item.text.replace('付款期限于 '+dueOld+'届满','付款期限于 '+dateLabel(due)+'届满')
    .replace('故应自 '+lossOld+'起承担','故应自 '+dateLabel(loss)+'起承担');
  const changes=[{id:item.id,docId:item.docId,before:item.text,after}];
  const linked=items.find(row=>row.id==='loss');
  if(linked?.text.includes('自 '+lossOld+'起计算')){
    changes.push({id:linked.id,docId:linked.docId,before:linked.text,after:linked.text.replace('自 '+lossOld+'起计算','自 '+dateLabel(loss)+'起计算')});
  }
  return changes;
}

export function applyDatePlan(record, plan, due, loss) {
  return { ...record, items:record.items.map(item=>{
    const change=plan.find(row=>row.id===item.id);
    if(!change)return item;
    if(item.id==='due')return {...item,text:change.after,step:'references',status:'review',dateChecks:{due,loss},...markReferences(item,['delivery','shipping','payment','invoice']),reason:''};
    return {...item,text:change.after,status:'missing',linkedDate:loss,reason:''};
  }) };
}

export function updateItem(record,id,patch,message) {
  return { ...record,items:record.items.map(item=>item.id===id?{...item,...patch}:item),
    history:message?[{itemId:id,message,time:new Date().toLocaleString('zh-CN',{hour12:false})},...(record.history||[])]:record.history||[] };
}

export function registerSupplement(record,id,supplement,material) {
  const next = material ? {...record,materials:[...record.materials,material]} : record;
  const item=next.items.find(row=>row.id===id);
  const pending=supplement.pending;
  const extraRef=!next.demo&&!pending?{id:'supplement-evidence',kind:'evidence',material:supplement.material,title:supplement.title,page:supplement.page,quote:supplement.detail,position:'补充材料',reason:'请人工核对新增依据'}:null;
  const refs=extraRef?[...item.refs.filter(ref=>ref.id!==extraRef.id),extraRef]:item.refs;
  const updated=updateItem(next,id,{supplement,refs,status:pending?'waiting':'review',step:id==='due'?(pending?'parse':'receipt'):(pending?'parse':'review'),
    reason:pending?'原件已登记，待解析或补录原文。':'', ...(id==='due'?{receiptDate:'',dateChecks:null,confirmedRefs:['delivery','shipping'],marks:{delivery:'一致',shipping:'一致'}}: {})},
    '登记补充材料 · '+supplement.title+(pending?' · 待解析':''));
  if(id!=='due')return updated;
  return {...updated,items:updated.items.map(row=>row.id==='loss'&&row.linkedDate?{...row,status:'missing',linkedDate:'',reason:'收票材料变更，起算日待复核。'}:row)};
}

export function originalMaterialText(source,page=1) {
  return source?.originalByPage?.[page]??source?.pages?.[page-1]?.join('\n')??(page===1?source?.parsedText:'')??'';
}

export function materialText(source,page=1) {
  return source?.parsedByPage?.[page]??originalMaterialText(source,page);
}

// 每个材料页独立挂起关联结论，直到该页原件被确认。
export function changeMaterial(record,id,page,text,originalFallback='') {
  const source=record.materials.find(row=>row.id===id);
  if(!source)throw new Error('未找到材料。');
  const prior=materialText(source,page);
  if(prior===text)return record;
  const original=originalMaterialText(source,page)||originalFallback;
  const change={material:id,page,title:source.title,before:prior,text};
  const items=record.items.map(item=>{
    if(item.supplement?.material===id&&item.supplement.pending){
      const ref={id:'supplement-evidence',kind:'evidence',material:id,title:source.title,page,quote:text,position:'补充材料',reason:'请人工核对新增依据'};
      const refs=record.demo?item.refs:[...item.refs.filter(row=>row.id!==ref.id),ref];
      return {...item,refs,status:'review',step:item.id==='due'?'receipt':'review',reason:'',supplement:{...item.supplement,detail:text,pending:false}};
    }
    if(!item.refs?.some(ref=>ref.material===id&&(ref.page==null||Number(ref.page)===Number(page)))&&!(item.supplement?.material===id&&Number(item.supplement.page||1)===Number(page)))return item;
    const existing=item.materialChanges||[item.materialChange].filter(Boolean);
    const pending=existing.filter(row=>row.material!==id||row.page!==page);
    if(text!==original)pending.push(change);
    const priorStatus=item.materialPriorStatus||item.materialChange?.priorStatus||item.status;
    return {...item,status:pending.length?'review':priorStatus,materialChange:null,materialChanges:pending,materialPriorStatus:pending.length?priorStatus:null};
  });
  const parsedByPage={...source.parsedByPage};
  if(text===original)delete parsedByPage[page];else parsedByPage[page]=text;
  const next={...record,items,materials:record.materials.map(row=>row.id===id?{...row,originalByPage:{...row.originalByPage,[page]:original},parsedByPage}:row)};
  return updateItem(next,'',{},`解析内容修正 · ${source.title} 第 ${page} 页`);
}

export function confirmMaterialChange(record,id,page) {
  const items=record.items.map(item=>{
    const prior=item.materialChanges||[item.materialChange].filter(Boolean);
    const rest=prior.filter(row=>row.material!==id||Number(row.page)!==Number(page));
    if(rest.length===prior.length)return item;
    return {...item,status:rest.length?'review':item.materialPriorStatus||item.materialChange?.priorStatus||'review',materialChanges:rest,materialChange:null,materialPriorStatus:rest.length?item.materialPriorStatus:null};
  });
  return updateItem({...record,items},'',{},'已按原件一次复核关联事项 · '+(record.materials.find(row=>row.id===id)?.title||id)+' 第 '+page+' 页');
}

export function referenceGroups(item) {
  return refKinds.map(([kind,label])=>({kind,label,refs:(item.refs||[]).filter(ref=>ref.kind===kind)})).filter(group=>group.refs.length);
}

export function capabilityRows(record,item) {
  if(!record.demo)return item?.coverage||record.harnessCoverage||[];
  const done=item?.status==='pass', due=item?.id==='due', loss=item?.id==='loss', analogy=item?.id==='analogy';
  return [
    ['事实与证据',done||due&&item.dateChecks?'已核对':'待复核',due?'收票、验收及关联日期':loss?'付款情况仍需来源':'对应主张与案卷证据'],
    ['跨材料一致性',due&&item.dateChecks||loss&&item.linkedDate?'已核对':'未执行专项','同一事实关联正文及其他材料'],
    ['期限复算','未执行专项','合同日期为人工确认候选；上诉、仲裁专项按授权运行'],
    ['金额复算',loss?'待复核':'未执行专项','必要输入完整后复算，保留缺口'],
    ['法条引证与适用',due||loss?'未完成':'未执行专项','权威法源、适用版本与事实时点未核验'],
    ['要件涵摄与攻防',due?'待复核':'未执行专项','付款条件、证明标准及规则前提'],
    ['明确案例引证',analogy?'未完成':'未执行专项','案例身份及权威出处'],
    ['争点类案比较','未执行专项','已展示卷内对照，独立正反查询未执行']
  ];
}
