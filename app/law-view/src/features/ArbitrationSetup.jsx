import {useState} from 'react';
import {Button} from '../components/ui.jsx';
import {DateInput} from '../components/DateInput.jsx';
import {agreementKinds,arbitrationConfiguration,arbitrationLabels,noticeKinds} from '../lib/arbitration.js';

function originalForm(saved){
  const params=saved?.parameters||{};
  const rule=saved?.rule||{};
  return {...params,...rule,reviewed:!!rule.approved,agreements:params.agreements?.map(item=>({
    ...item,sourceId:item.source.evidenceId,quote:item.source.quote,parties:item.parties.join('、'),matters:item.matters.join('、')
  }))||[{}],parties:params.parties?.join('、')||'',
    ...Object.fromEntries(Object.entries({notice:params.notice,rule:rule.source,submission:params.submission,hearing:params.hearing})
      .flatMap(([key,value])=>[[key+'Id',value?.evidenceId||''],[key+'Quote',value?.quote||'']]))};
}

function Fields({fields,form,patch}){
  return <div className="field-grid">{fields.map(([key,label,type])=>
    <label className="field" key={key}>{label}
      {type==='date'?<DateInput value={form[key]} onChange={value=>patch({[key]:value})}/>:
        <input type={type||'text'} value={form[key]||''} onChange={event=>patch({[key]:event.target.value})}/>}
    </label>)}</div>;
}

function Source({label,sources,selected,quote,change,onSource}){
  const current=sources.find(source=>source.id===selected);
  return <div className="claim-source-card">
    <label className="field">{label}<select aria-label={label} value={selected||''} onChange={event=>{
      const item=sources.find(source=>source.id===event.target.value);
      change(item?.id||'',item?.text||'');
    }}>
      <option value="">选择原件</option>{sources.map(source=><option key={source.id} value={source.id}>
        {source.kind} · {source.name||source.materialId} · {source.locator?.location?.position||'原文'}
      </option>)}
    </select></label>
    {!sources.length&&<p className="warn">缺少{label}来源</p>}
    {current&&<>
      <p>{current.text}</p>
      <button type="button" className="link" onClick={()=>onSource(current)}>并排查看原件</button>
      <label className="field">{label}摘录<textarea maxLength={4000} value={quote||''} onChange={event=>change(selected,event.target.value)}/></label>
    </>}
  </div>;
}

export function ArbitrationSetup({target,rows,materials,procedureSources,arbitrationNumber,draft,locked,pending,onSave,onRemove,onSource}){
  const saved=draft.specialties?.[target.id];
  const [editing,setEditing]=useState(!saved?.approved);
  const [form,setForm]=useState(()=>originalForm(saved));
  const [error,setError]=useState('');
  const patch=update=>{setError('');setForm(previous=>({...previous,...update}));};
  const sources=Array.from(new Map(rows.flatMap(row=>row.sources||[]).map(item=>[item.id,{...item,kind:materials[item.materialId]?.kind,name:materials[item.materialId]?.name}])).values());
  const rules=(procedureSources||[]).filter(item=>item.kind==='机构仲裁规则').map(item=>({...item,isolated:true}));
  const select=(key,label,kinds)=>{
    const options=key==='rule'?rules:sources.filter(item=>kinds.includes(item.kind));
    return <Source label={label} sources={options} selected={form[key+'Id']} quote={form[key+'Quote']} onSource={onSource}
      change={(id,quote)=>patch({[key+'Id']:id,[key+'Quote']:quote,reviewed:false})}/>;
  };
  const apply=async()=>{
    try{
      const config=arbitrationConfiguration(target,form,[...sources,...rules],arbitrationNumber);
      if(await onSave(target,config))setEditing(false);
    }catch(issue){setError(issue.message);}
  };
  const clear=async deferred=>{if(await onRemove(target,deferred)){setEditing(true);setError('');}};
  const label=arbitrationLabels[target.kind];
  return <details className="sale-balance" open>
    <summary>{label} · {saved?.approved?'已确认配置':'待确认'}</summary>
    <p>仲裁案号 {arbitrationNumber||'待确认，请返回核验方案填写'}</p>
    <fieldset disabled={locked||!pending||!editing}>
      {target.kind==='arbitration_claim'&&<>
        <Fields form={form} patch={patch} fields={[[ 'parties','请求当事人（顿号分隔）'],['matter','请求事项'],['institution','请求中的仲裁机构']]}/>
        <label className="checkline"><input type="checkbox" checked={!!form.counterclaim} onChange={event=>patch({counterclaim:event.target.checked})}/>反请求</label>
        {form.agreements.map((entry,index)=>{
          const update=changes=>patch({agreements:form.agreements.map((item,i)=>index===i?{...item,...changes}:item)});
          return <div key={index} className="claim-source-card">
            <Source label="协议原件" sources={sources.filter(item=>agreementKinds.includes(item.kind))} selected={entry.sourceId} quote={entry.quote}
              change={(sourceId,quote)=>update({sourceId,quote})} onSource={onSource}/>
            <Fields form={entry} patch={update} fields={[[ 'id','协议编号'],['institution','协议仲裁机构'],['parties','协议当事人（顿号分隔）'],['matters','协议事项（顿号分隔）']]}/>
            {form.agreements.length>1&&<>
              <label className="field">替代协议<select value={entry.supersedes||''} onChange={event=>update({supersedes:event.target.value})}>
                <option value="">无替代</option>{form.agreements.filter((item,i)=>index!==i&&item.id).map(item=><option key={item.id}>{item.id}</option>)}
              </select></label>
              <button type="button" className="link" onClick={()=>patch({agreements:form.agreements.filter((_,i)=>i!==index)})}>移除协议</button>
            </>}
          </div>;
        })}
        <button type="button" className="link" disabled={form.agreements.length>=20} onClick={()=>patch({agreements:[...form.agreements,{}]})}>添加协议</button>
      </>}
      {target.kind==='arbitration_period'&&<>
        {select('notice','仲裁通知',noticeKinds)}
        <Fields form={form} patch={patch} fields={[[ 'institution','仲裁机构'],['recipient','送达对象'],['period','期限类型'],['assertedDeadline','文书期限','date']]}/>
        {select('rule','机构仲裁规则',[])}
        <Fields form={form} patch={changes=>patch({...changes,reviewed:false})} fields={[[ 'version','规则版本'],['from','规则生效日','date'],['until','规则截止日（不含）','date'],['days','期限天数','number']]}/>
        <label className="checkline"><input type="checkbox" checked={!!form.reviewed} onChange={event=>patch({reviewed:event.target.checked})}/>已核对机构规则和适用期限</label>
      </>}
      {target.kind==='arbitration_objection'&&<>
        {select('submission','仲裁异议提交记录',['仲裁异议提交记录'])}
        {select('hearing','仲裁庭审记录',['仲裁庭审记录'])}
        <p>核对提交日与首次开庭日的先后，交由律师复核。</p>
      </>}
    </fieldset>
    {error&&<p role="alert" className="warn">{error}</p>}
    {pending&&<div className="sale-actions">
      {editing?<Button disabled={locked||!arbitrationNumber} onClick={apply}>批准{label}</Button>:<Button disabled={locked} onClick={()=>setEditing(true)}>调整仲裁配置</Button>}
      {editing&&<Button disabled={locked} onClick={()=>clear(true)}>暂缓对照</Button>}
      {saved&&<Button disabled={locked} onClick={()=>clear(false)}>撤销专项</Button>}
    </div>}
  </details>;
}
