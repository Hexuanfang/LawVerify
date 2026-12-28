import {useState} from 'react';
import {Button} from '../components/ui.jsx';
import {DateInput} from '../components/DateInput.jsx';
import {displayDate} from '../lib/date-input.js';
import {factOptions,legalDraft,newLegalElement} from '../lib/legal-specialties.js';

function Fields({form,fields,change}){
  return <div className="field-grid">{fields.map(([key,label,type])=><label key={key} className="field">{label}
    {type==='area'?<textarea value={form[key]||''} onChange={event=>change({[key]:event.target.value})}/>:
      type==='date'?<DateInput value={form[key]} onChange={value=>change({[key]:value})}/>:
      <input type={type||'text'} value={form[key]||''} onChange={event=>change({[key]:event.target.value})}/>}
  </label>)}</div>;
}

function Select({label,options,value,change}){
  return <label className="field">{label}<select aria-label={label} value={value||''} onChange={event=>change(event.target.value)}>
    <option value="">请选择</option>{options.map(item=><option key={item.id} value={item.id}>{item.text}</option>)}
  </select></label>;
}

function List({items,change,label,create,children,limit=30}){
  return <>
    {items.map((item,index)=><div className="claim-source-card" key={index}>
      {children(item,changes=>change(items.map((value,i)=>i===index?{...value,...changes}:value)))}
      <button type="button" className="link" onClick={()=>change(items.filter((_,i)=>i!==index))}>移除{label}</button>
    </div>)}
    <button type="button" className="link" disabled={items.length>=limit} onClick={()=>change([...items,create()])}>添加{label}</button>
  </>;
}

function Facts({options,values,change}){
  return <details className="secondary" open>
    <summary>关联事实 · 已选 {values.length} 项</summary>
    {options.map(item=><label className="checkline" key={item.id}>
      <input type="checkbox" checked={values.includes(item.id)} onChange={event=>change(event.target.checked?[...values,item.id]:values.filter(id=>id!==item.id))}/>
      {item.text}
    </label>)}
  </details>;
}

const citationFields=[['lawId','法源标识'],['name','法规名称'],['provision','条款'],['version','法条版本'],['text','法条原文','area']];
function RuleForm({form,patch,facts}){
  const dates=facts.filter(item=>item.ref.field==='date');
  return <>
    <Fields form={form} change={patch} fields={[[ 'issue','争点'],['sourceUrl','规则出处','url'],['version','评审版本'],['from','适用起日','date'],['until','适用截止日（不含）','date']]}/>
    <label className="checkline"><input type="checkbox" checked={!!form.versionByDate}
      onChange={event=>patch({versionByDate:event.target.checked,citation:{...form.citation,version:''}})}/>按公布的施行日期核对法条版本</label>
    <Fields form={form.citation} change={changes=>patch({citation:{...form.citation,...changes}})}
      fields={form.versionByDate?citationFields.map(field=>field[0]==='version'?['version','法条施行日期','date']:field):citationFields}/>
    <Select label="起始事实日期" options={dates} value={form.start} change={start=>patch({start})}/>
    <Select label="结束事实日期（选填）" options={dates} value={form.end} change={end=>patch({end})}/>
    {['conditions','exceptions'].map(key=><List key={key} items={form[key]||[]} change={items=>patch({[key]:items})} label={key==='conditions'?'适用条件':'例外'} create={()=>({})} limit={50}>
      {(item,change)=><><Select label="事实字段" options={facts} value={item.fact} change={fact=>change({fact})}/>
        <Fields form={item} change={change} fields={[[ 'equals','条件值']]}/></>}
    </List>)}
    <label className="checkline"><input type="checkbox" checked={!!form.transition?.enabled}
      onChange={event=>patch({transition:{...form.transition,enabled:event.target.checked}})}/>存在过渡规则</label>
    {form.transition?.enabled&&<Fields form={form.transition} change={changes=>patch({transition:{...form.transition,...changes}})}
      fields={[...citationFields,['eventDate','过渡规则适用日','date']]}/>}
    <label className="checkline"><input type="checkbox" checked={!!form.sourceReviewed} onChange={event=>patch({sourceReviewed:event.target.checked})}/>已核对原文、规则来源及版本</label>
  </>;
}

function ArgumentForm({form,patch,facts,checks,template,sources,checkId}){
  return <>
    <Fields form={form} change={patch} fields={[[ 'allowedEffects','允许的法律效果（顿号分隔）'],...(['sale','loan'].includes(template)?[['matter','合同或借款事项']]:[])]}/>
    <List items={form.elements} change={elements=>patch({elements})} label="要件" create={()=>newLegalElement(form.elements,checkId)} limit={25}>
      {(item,change)=><>
        <Fields form={item} change={change} fields={[[ 'id','要件标识'],['name','要件名称'],['burden','举证责任'],['standard','证明标准']]}/>
        <Select label="分析原文" options={checks} value={item.analysisCheckId} change={analysisCheckId=>change({analysisCheckId})}/>
        <Facts options={facts} values={item.facts} change={facts=>change({facts})}/>
        <label className="checkline"><input type="checkbox" checked={!!item.review?.confirmed} onChange={event=>change({review:{...item.review,confirmed:event.target.checked}})}/>登记证据评审</label>
        {item.review?.confirmed&&<>
          {sources.map(source=><label className="checkline" key={source.id}><input type="checkbox" checked={!!item.review.sources?.some(ref=>ref.evidenceId===source.id)}
            onChange={event=>change({review:{...item.review,sources:event.target.checked?[...(item.review.sources||[]),{evidenceId:source.id,quote:source.text}]:item.review.sources.filter(ref=>ref.evidenceId!==source.id)}})}/>{source.text}</label>)}
          {Object.entries({authenticity:'真实性',legality:'合法性',relevance:'关联性',probative_value:'证明力'}).map(([key,label])=>
            <Select key={key} label={label} value={item.review[key]} change={value=>change({review:{...item.review,[key]:value}})}
              options={[{id:'CONFIRMED',text:'已确认'},{id:'DISPUTED',text:'有争议'},{id:'UNVERIFIED',text:'未核实'}]}/>)}
          <label className="checkline"><input type="checkbox" checked={!!item.review.standardMet} onChange={event=>change({review:{...item.review,standardMet:event.target.checked}})}/>达到证明标准</label>
        </>}
      </>}
    </List>
    {['request','conclusion'].map(key=><details key={key} className="secondary">
      <summary>{key==='request'?'请求':'结论'}范围</summary>
      <Select label="对应原文" value={form[key]?.checkId} options={checks} change={checkId=>patch({[key]:{checkId}})}/>
      {form[key]?.checkId&&<Fields form={form[key]} change={changes=>patch({[key]:{...form[key],...changes}})}
        fields={[[ 'subjects','主体（顿号分隔）'],['effect','法律效果'],['amount','金额'],['currency','币种代码'],['first','期间起日','date'],['last','期间截止日','date']]}/>}
    </details>)}
    <List items={form.responses||[]} change={responses=>patch({responses})} label="抗辩或反驳" create={()=>({kind:'DEFENSE',facts:[]})}>
      {(item,change)=><>
        <Select label="类型" value={item.kind} options={[{id:'DEFENSE',text:'抗辩'},{id:'REJOINDER',text:'反驳'},{id:'EXCEPTION',text:'例外'}]} change={kind=>change({kind})}/>
        <Select label="原文" value={item.checkId} options={checks} change={checkId=>change({checkId})}/>
        <Select label="回应原文" value={item.responseCheckId} options={checks} change={responseCheckId=>change({responseCheckId})}/>
        <Facts options={facts} values={item.facts} change={facts=>change({facts})}/>
      </>}
    </List>
  </>;
}

const caseKinds={GUIDING_CASE:'指导案例',GAZETTE_CASE:'公报案例',TYPICAL_CASE:'典型案例',SUPREME_EFFECTIVE:'最高法院生效裁判',SUPERIOR_OR_OWN:'上级或本院案例',PEER:'同级法院案例',LOWER:'下级法院案例',OTHER:'其他'};
function ComparisonForm({form,patch,facts,policy}){
  return <>
    <Fields form={form} change={patch} fields={[[ 'scope','公开检索范围'],['question','比较法律问题'],['supporting','支持检索词'],['adverse','反向检索词']]}/>
    <Facts options={facts} values={form.facts} change={facts=>patch({facts})}/>
    <List items={form.annotations||[]} change={annotations=>patch({annotations})} label="外部案例" create={()=>({kind:'OTHER',direction:'supporting',facts:{}})}>
      {(item,change)=><>
        <Fields form={item} change={change} fields={[[ 'number','外部案号'],['court','裁判法院'],['version','公开裁判版本'],['decisionQuote','裁判理由摘录','area'],['limitations','比较限制（顿号分隔）']]}/>
        <Select label="案例类型" options={Object.entries(caseKinds).map(([id,text])=>({id,text}))} value={item.kind} change={kind=>change({kind,guidingCurrent:false})}/>
        <Select label="比较方向" options={[{id:'supporting',text:'支持'},{id:'adverse',text:'反向'}]} value={item.direction} change={direction=>change({direction})}/>
        {item.kind==='GUIDING_CASE'&&<label className="checkline"><input type="checkbox" checked={!!item.guidingCurrent} onChange={event=>change({guidingCurrent:event.target.checked})}/>已核对现行指导状态</label>}
        {facts.filter(option=>form.facts.includes(option.id)).map(option=><label className="field" key={option.id}>类案对应事实 · {option.ref.field==='date'?displayDate(option.value):option.value}
          <input value={item.facts?.[option.id]||''} onChange={event=>change({facts:{...item.facts,[option.id]:event.target.value}})}/>
        </label>)}
      </>}
    </List>
    <label className="checkline"><input type="checkbox" disabled={!policy.online} checked={policy.online&&!!form.authorized} onChange={event=>patch({authorized:event.target.checked,reviewDetails:false})}/>授权本争点公开检索</label>
    <label className="checkline"><input type="checkbox" disabled={!policy.online||!form.authorized} checked={policy.online&&!!form.authorized&&!!form.reviewDetails}
      onChange={event=>patch({reviewDetails:event.target.checked,authorized:true})}/>同步查询两方向各首件公开候选的裁判理由</label>
    {!policy.online&&<p className="muted">本机模式下仅保存研究配置，联网授权待确认。</p>}
  </>;
}

const legalActions={
  rule_applicability:'核对法条版本和适用条件',
  structured_argument:'核对诉请和抗辩的事实依据',
  case_comparison:'比较支持和反对的类案',
};

export function LegalSetup({target,rows,draft,policy,locked,pending,onSave,onRemove,children}){
  const saved=draft.specialties?.[target.id];
  const [opened,setOpened]=useState(false);
  return <details className="sale-balance legal-option" onToggle={event=>{if(event.currentTarget.open)setOpened(true);}}>
    <summary>{legalActions[target.kind]}{saved?.approved?' · 已确认':saved?.requested?' · 需复核':''}</summary>
    {opened&&<LegalEditor {...{target,rows,draft,policy,locked,pending,onSave,onRemove,saved}}/>}
    {opened&&children}
  </details>;
}

function LegalEditor({target,rows,draft,policy,locked,pending,onSave,onRemove,saved}){
  const facts=factOptions(rows).map(item=>({...item,text:(item.ref.field==='date'?displayDate(item.value):item.value)+' · '+item.row.statement}));
  const checks=rows.filter(row=>!row.originalScope).map(row=>({id:row.candidate_id,text:row.statement}));
  const sources=[...new Map(rows.flatMap(row=>row.sources||[]).filter(item=>item.text).map(item=>[item.id,item])).values()];
  const rules=Object.entries(draft.specialties||{}).filter(([,item])=>item.kind==='rule_applicability'&&item.approved)
    .map(([id,item])=>({id,text:item.rule.citation.name+' · '+item.rule.citation.provision}));
  const [editing,setEditing]=useState(!saved?.approved);
  const [form,setForm]=useState(()=>legalDraft(target,draft));
  const isRule=target.kind==='rule_applicability';
  const missing=!isRule&&!rules.length?'先确认同一争点适用的法条，才能办理此项。':
    isRule&&!facts.some(item=>item.ref.field==='date')?'原文中还没有可选的事实日期，暂时无法核对法条适用时间。':
    !facts.length?'没有可关联的事实，暂时无法办理此项。':
    !target.row.sources?.some(item=>{
      const kind=policy.materials[item.materialId]?.kind;
      return kind&&kind!=='未分类';
    })?'当前主张缺少已分类的证据，暂时无法办理此项。':'';
  if(missing&&!saved?.form)return <><p className="muted">{missing}普通核验可直接继续。</p>
    {saved&&pending&&<Button disabled={locked} onClick={()=>onRemove(target,false)}>撤销专项</Button>}</>;
  const patch=changes=>setForm(previous=>({...previous,...changes,...(target.kind==='rule_applicability'&&!('sourceReviewed' in changes)?{sourceReviewed:false}:{}),
    ...(target.kind==='case_comparison'&&!('authorized' in changes)?{authorized:false,reviewDetails:false}:{})}));
  const props={form,patch,facts,checks,sources,checkId:target.row.candidate_id,template:policy.template,policy};
  const Form=target.kind==='rule_applicability'?RuleForm:target.kind==='structured_argument'?ArgumentForm:ComparisonForm;
  return <>
    {missing&&<p className="warn">{missing}</p>}
    <fieldset disabled={!editing||locked||!pending}>
      {target.kind!=='rule_applicability'&&<Select label="同争点法条" options={rules} value={form.ruleSpecialtyId} change={ruleSpecialtyId=>patch({ruleSpecialtyId})}/>}
      <Form {...props}/>
      {rows.some(row=>row.sources?.length>1)&&<details className="secondary"><summary>指定关联主张的证据</summary>
        {rows.filter(row=>row.sources?.length>1).map(row=><Select key={row.candidate_id} label={row.statement} value={form.sources[row.candidate_id]}
          options={row.sources.map(item=>({id:item.id,text:policy.materials[item.materialId]?.name+' · '+item.text}))}
          change={id=>patch({sources:{...form.sources,[row.candidate_id]:id}})}/>)}
      </details>}
    </fieldset>
    {pending&&<div className="sale-actions">
      {editing?<Button disabled={locked||Boolean(missing)} onClick={async()=>{if(await onSave(target,form,rows))setEditing(false);}}>批准此专项</Button>:
        <Button disabled={locked} onClick={()=>setEditing(true)}>调整配置</Button>}
      {saved&&<Button disabled={locked} onClick={async()=>{if(await onRemove(target,false))setEditing(true);}}>撤销专项</Button>}
    </div>}
  </>;
}
