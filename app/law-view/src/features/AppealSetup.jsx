import {useState} from 'react';
import {Button} from '../components/ui.jsx';
import {DateInput} from '../components/DateInput.jsx';
import {HolidayDates} from './HolidayDates.jsx';
import {appealKinds,appealValues,comparisonParameters,dispositionSuggestion,judgmentKinds} from '../lib/appeal.js';

const deadlineInputs=[
  ['ruleId','适用规则标识'],['sourceUrl','规则出处','url'],['effectiveFrom','规则生效日','date'],['effectiveUntil','规则截止日','date'],
  ['judgmentDays','判决期限天数','number'],['rulingDays','裁定期限天数','number'],['calendarVersion','日历版本'],
  ['calendarFrom','日历起日','date'],['calendarUntil','日历截止日','date']
];

export function DeadlineInputs({form,disabled,onChange}){
  return <fieldset disabled={disabled}>
    <div className="field-grid">{deadlineInputs.map(([key,label,type])=><label key={key} className="field">{label}
      {type==='date'?<DateInput value={form[key]} onChange={value=>onChange({[key]:value})}/>:
        <input type={type||'text'} min={type==='number'?1:undefined} max={type==='number'?365:undefined}
          value={form[key]||''} onChange={event=>onChange({[key]:event.target.value})}/>}
    </label>)}</div>
    <HolidayDates value={form.closedDates||''} from={form.calendarFrom} until={form.calendarUntil}
      disabled={disabled} onChange={closedDates=>onChange({closedDates})}/>
    {[['ordinaryDomestic','确认属于境内普通民事上诉'],['sourceReviewed','已核对规则、期限及适用时点'],['calendarReviewed','已核对期满日、顺延期间及休假日历']].map(([key,label])=>
      <label key={key} className="checkline"><input type="checkbox" checked={!!form[key]} onChange={event=>onChange({[key]:event.target.checked})}/>{label}</label>)}
  </fieldset>;
}

function Values({values,onChange}){
  return <div className="field-grid">{Object.entries(appealValues).map(([key,label])=>
    <label className="field" key={key}>{label}<input maxLength={120} value={values?.[key]||''}
      onChange={event=>onChange({...values,[key]:event.target.value})}/></label>)}</div>;
}

function Dispositions({items,change,correction=false}){
  return items.map((item,index)=>{
    const patch=fields=>change(items.map((value,i)=>index===i?{...value,...fields}:value));
    return <div className="claim-source-card" key={index}>
      {correction?<b>原审判项 {item.id}</b>:<div className="field-grid">
        <label className="field">判项编号<input maxLength={80} value={item.id} onChange={event=>patch({id:event.target.value})}/></label>
        <label className="field">判项事项<input maxLength={120} value={item.matter} onChange={event=>patch({matter:event.target.value})}/></label>
      </div>}
      <label className="field">{correction?'补正原文':'判项原文'}<textarea maxLength={4000} value={item.quote} onChange={event=>patch({quote:event.target.value})}/></label>
      <Values values={item.values} onChange={values=>patch({values})}/>
      {!correction&&items.length>1&&<button type="button" className="link" onClick={()=>change(items.filter((_,i)=>i!==index))}>移除判项</button>}
    </div>;
  });
}

const emptyItem=()=>({id:'',matter:'',quote:'',values:{}});
export function AppealSetup({target,rows,materials,originalNumber,draft,locked,pending,onSave,onRemove,onSource}){
  const saved=draft.specialties?.[target.id];
  const prior=saved?.parameters||Object.values(draft.specialties||{}).find(item=>item.approved&&item.kind==='appeal_comparison')?.parameters;
  const sources=Array.from(new Map(rows.flatMap(row=>row.sources||[]).map(source=>[source.id,{...source,kind:materials[source.materialId]?.kind}])).values());
  const originals=sources.filter(source=>judgmentKinds.includes(source.kind)&&target.row.sources?.some(item=>item.id===source.id));
  const suggestion=originals.length===1?dispositionSuggestion(target.row,originals[0],originalNumber):{};
  const [editing,setEditing]=useState(!saved?.approved);
  const [error,setError]=useState('');
  const [form,setForm]=useState(()=>({
    originalId:prior?.original.evidenceId||suggestion.originalId||'',items:prior?.items||suggestion.items||[emptyItem()],complete:!!prior?.complete,
    checkKind:saved?.parameters?.checkKind||suggestion.checkKind||'statement',targets:saved?.parameters?.targets||[],values:saved?.parameters?.values||suggestion.values||{},
    sources:(saved?.parameters?.sources||[]).map(item=>({id:item.evidenceId,quote:item.quote,kind:sources.find(source=>source.id===item.evidenceId)?.kind})),
    correction:prior?.correction?{...prior.correction,id:prior.correction.source.evidenceId}:{enabled:false,id:'',items:[]}
  }));
  const patch=fields=>{setError('');setForm(previous=>({...previous,...fields}));};
  const correction=fields=>patch({correction:{...form.correction,...fields}});
  const select=(label,options,id,change)=>{
    const current=options.find(source=>source.id===id);
    return <div className="claim-source-card">
      <label className="field">{label}<select value={id} onChange={event=>change(event.target.value)}>
        <option value="">选择原件</option>{options.map(source=><option value={source.id} key={source.id}>
          {materials[source.materialId]?.name||source.kind} · {source.locator?.location?.position||'原文'}
        </option>)}
      </select></label>
      {current&&<><p>{current.text}</p><button type="button" className="link" onClick={()=>onSource(current)}>并排查看原件</button></>}
    </div>;
  };
  const apply=async()=>{
    try{
      const params=comparisonParameters(target.row,form,sources,originalNumber);
      if(await onSave(target,params,originals.find(item=>item.id===form.originalId).kind))setEditing(false);
    }catch(issue){setError(issue.message);}
  };
  const clear=async deferred=>{if(await onRemove(target,deferred)){setEditing(true);setError('');}};
  return <details open className="sale-balance">
    <summary>原审判项对照 · {saved?.approved?'已确认配置':'待确认'}</summary>
    <p>原审案号 {originalNumber||'待确认，请返回核验方案填写'}</p>
    <fieldset disabled={locked||!pending||!editing}>
      {select('原审裁判',originals,form.originalId,originalId=>patch({originalId,items:[emptyItem()],targets:[],complete:false,correction:{enabled:false,id:'',items:[]}}))}
      {!originals.length&&<p className="warn">当前主张缺少可核对的原审裁判来源。</p>}
      <Dispositions items={form.items} change={items=>patch({items,complete:false,targets:[],correction:{enabled:false,id:'',items:[]}})}/>
      <button type="button" className="link" disabled={form.items.length>=30} onClick={()=>patch({items:[...form.items,emptyItem()],complete:false})}>添加判项</button>
      <label className="checkline"><input type="checkbox" checked={form.complete} onChange={event=>patch({complete:event.target.checked})}/>已核对全部原审判项</label>
      <label className="checkline"><input type="checkbox" checked={form.correction.enabled} onChange={event=>correction({enabled:event.target.checked})}/>存在补正裁定</label>
      {form.correction.enabled&&<>
        {select('补正裁定书',sources.filter(item=>item.kind==='补正裁定书'),form.correction.id,id=>correction({id,items:form.items.map(item=>({...emptyItem(),id:item.id})),complete:false}))}
        <Dispositions correction items={form.correction.items} change={items=>correction({items,complete:false})}/>
        <label className="checkline"><input type="checkbox" checked={!!form.correction.complete} onChange={event=>correction({complete:event.target.checked})}/>已核对全部补正事项</label>
      </>}
      <label className="field">对照类型<select value={form.checkKind} onChange={event=>patch({checkKind:event.target.value,targets:[],sources:[]})}>
        {Object.entries(appealKinds).map(([key,label])=><option key={key} value={key}>{label}</option>)}
      </select></label>
      {form.checkKind!=='new_request'&&form.items.filter(item=>item.id).map((item,index)=>
        <label className="checkline" key={index}><input type="checkbox" checked={form.targets.includes(item.id)}
          onChange={event=>patch({targets:event.target.checked?[...form.targets,item.id]:form.targets.filter(id=>id!==item.id)})}/>对照判项 {item.id}</label>)}
      <p>当前文书中的判项值</p><Values values={form.values} onChange={values=>patch({values})}/>
      {['new_evidence','new_request'].includes(form.checkKind)&&sources.filter(source=>source.kind&&!judgmentKinds.includes(source.kind)&&source.kind!=='补正裁定书').map(source=>
        <label className="checkline" key={source.id}><input type="checkbox" checked={form.sources.some(item=>item.id===source.id)}
          onChange={event=>patch({sources:event.target.checked?[...form.sources,{id:source.id,kind:source.kind,quote:source.text}]:form.sources.filter(item=>item.id!==source.id)})}/>
          {source.kind} · {source.text}</label>)}
    </fieldset>
    {error&&<p role="alert" className="warn">{error}</p>}
    {pending&&<div className="sale-actions">
      {editing?<Button disabled={locked||!originalNumber} onClick={apply}>批准原审判项对照</Button>:<Button disabled={locked} onClick={()=>setEditing(true)}>调整判项配置</Button>}
      {editing&&<Button disabled={locked} onClick={()=>clear(true)}>暂缓对照</Button>}
      {saved&&<Button disabled={locked} onClick={()=>clear(false)}>撤销专项</Button>}
    </div>}
  </details>;
}
