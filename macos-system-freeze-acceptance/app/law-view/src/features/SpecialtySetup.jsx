import {useState} from 'react';
import {Button} from '../components/ui.jsx';
import {businessLabel,reviewDisplayMessage} from '../lib/harness.js';

export const array=value=>Array.isArray(value)?value:[];
export const templateFor=cause=>cause?.includes('买卖合同')?'sale':/民间借贷|借款合同/.test(cause||'')?'loan':'generic';
const templates=[['generic','通用核验'],['sale','买卖合同'],['loan','借款合同']];
const factLabels={amount:'金额',date:'日期',identifier:'合同或交易编号',currency:'币种',subject:'主体',counterparty:'相对方',matter:'事项',case_number:'案号',rate:'利率'};
const slots={number:'合同或借款编号',buyer:'买方',borrower:'借款人',cutoff:'核算或计息截止日',case_number:'原审案号',appellant:'上诉人',start:'适用起日',end:'适用截止日（可选）'};
const statusLabels={NOT_REQUESTED:'未选择',NEEDS_INPUT:'待补充',NEEDS_APPROVAL:'待批准',BOUND:'已确认',STALE:'待重新确认'};
const valueFields=[['outcome','裁判结果'],['amount','金额'],['party','主体'],['beneficiary','受益方'],['responsibility','责任']];
const opts=values=>values.map(value=>[value,value]);
const lines=value=>array(value).join('\n');
const toLines=value=>value.split(/\n/).map(row=>row.trim()).filter(Boolean);

export function Field({label,value,onChange,type='text',maxLength=500,placeholder, ...props}){
  return <label className="field">{label}<input aria-label={label} value={value??''} type={type} maxLength={maxLength} placeholder={placeholder}
    onChange={event=>onChange(type==='number'?(event.target.value===''?'':Number(event.target.value)):event.target.value)} {...props}/></label>;
}
function Area({label,value,onChange,placeholder,maxLength=4000}){
  return <label className="field">{label}<textarea aria-label={label} value={value||''} onChange={event=>onChange(event.target.value)} rows={3} maxLength={maxLength} placeholder={placeholder}/></label>;
}
function Lines({label,value,onChange}){
  return <label className="field">{label}<textarea key={lines(value)} aria-label={label} defaultValue={lines(value)} onBlur={event=>onChange(toLines(event.target.value))} rows={3} placeholder="每行一项"/></label>;
}
function Select({label,value,onChange,options}){
  return <label className="field">{label}<select aria-label={label} value={value??''} onChange={event=>onChange(event.target.value)}>{options.map(([key,title])=><option key={key} value={key}>{title}</option>)}</select></label>;
}
function Multi({label,value,onChange,options}){
  return <label className="field">{label}<select multiple size={Math.min(5,Math.max(2,options.length))} aria-label={label} value={array(value)}
    onChange={event=>onChange(Array.from(event.target.selectedOptions,option=>option.value))}>{options.map(([key,title])=><option key={key} value={key}>{title}</option>)}</select></label>;
}
function Check({label,value,onChange,disabled=false}){
  return <label className="setup-checkbox"><input type="checkbox" checked={value===true} disabled={disabled} onChange={event=>onChange(event.target.checked)}/>{label}</label>;
}
function CandidateField({label,value,onChange,candidates}){
  return <div><Field label={label} value={value} onChange={onChange} maxLength={160}/>{!!array(candidates).length&&<details className="secondary"><summary>原文候选（{candidates.length}）</summary>
    {candidates.map((row,index)=><div className="specialty-candidate" key={index}><p>{row.quote}</p><small className="muted">{row.materialId?row.materialName||'关联材料':'文书原文'}{row.locator?.page?` · 第 ${row.locator.page} 页`:''}</small><Button onClick={()=>onChange(row.value)}>采用 {row.value}</Button></div>)}</details>}</div>;
}
export function CaseDetails({value,candidates,onChange,stage}){
  const patch=(key,data)=>onChange({...value,[key]:data});
  const keys=[['caseNumber','本案案号'],...(stage==='second_instance'?[['originalNumber','原审案号']]:[]),...(stage==='final_award'?[['arbitrationNumber','仲裁案号']]:[])];
  return <details className="preparation-details"><summary>案号与当事人关系（选填）</summary>
    <p className="muted">案号及当事人身份用于案卷归属和专项匹配，也用于限制公开检索中的本案信息。</p>
    <div className="field-grid">{keys.map(([key,label])=><CandidateField key={key} label={label} value={value[key]} onChange={next=>patch(key,next)} candidates={candidates?.[key]}/>)}</div>
    <Repeat title="当事人及角色" values={value.parties} onChange={next=>patch('parties',next)} create={()=>({role:'',name:'',aliases:[]})} render={(row,update)=><div className="field-grid">
      <Field label="角色" value={row.role} onChange={role=>update({role})} placeholder="如：原告、买方" maxLength={60}/><Field label="当事人名称" value={row.name} onChange={name=>update({name})} maxLength={160}/><Lines label="别名（选填）" value={row.aliases} onChange={aliases=>update({aliases})}/></div>}/>
    {!!array(candidates?.parties).length&&<details className="secondary"><summary>当事人原文候选</summary>{candidates.parties.map((row,index)=><div key={index} className="specialty-candidate"><p>{row.quote}</p><small className="muted">{row.materialName||'文书原文'}{row.locator?.page?` · 第 ${row.locator.page} 页`:''}</small><Button disabled={array(value.parties).some(item=>item.role===row.role&&item.name===row.name)} onClick={()=>patch('parties',[...array(value.parties),{role:row.role,name:row.name,aliases:array(row.aliases)}])}>采用候选</Button></div>)}</details>}
  </details>;
}

export function TemplateSelect({value,onChange,suggested}){
  const suggestedLabel=templates.find(([key])=>key===suggested)?.[1];
  return <div><Select label="案由专项模板" value={value} onChange={onChange} options={templates}/>{suggestedLabel&&suggested!==value&&<small className="muted">原文建议：{suggestedLabel}</small>}</div>;
}

function Repeat({title,values,onChange,create,render,limit=20}){
  const items=array(values);
  return <div className="specialty-repeat"><div className="between"><b>{title}</b><Button icon="plus" disabled={items.length>=limit} onClick={()=>onChange([...items,create()])}>添加</Button></div>
    {items.map((row,index)=><div key={row.id||index} className="specialty-repeat-item"><div className="between"><small className="muted">第 {index+1} 项</small><button type="button" className="link" onClick={()=>onChange(items.filter((_,i)=>i!==index))}>移除</button></div>
      {render(row,changes=>onChange(items.map((value,i)=>i===index?{...value,...changes}:value)),index)}</div>)}</div>;
}
const refValue=ref=>ref?.checkId?JSON.stringify({checkId:ref.checkId,field:ref.field}):'';
const parseRef=value=>value?JSON.parse(value):null;
function FactSelect({label,value,onChange,context}){
  return <Select label={label} value={refValue(value)} onChange={next=>onChange(parseRef(next))} options={[["",'请选择已确认事实'],...context.facts]}/>;
}
function FactMulti({label,value,onChange,context}){
  return <Multi label={label} value={array(value).map(refValue)} onChange={next=>onChange(next.map(parseRef))} options={context.facts}/>;
}
function CheckSelect({label,value,onChange,context}){
  return <Select label={label} value={value} onChange={onChange} options={[["",'请选择已批准检查项'],...context.checks]}/>;
}
function Source({label,value={},onChange,context,kinds=null}){
  const available=context.sources.filter(row=>!kinds||kinds.includes(row.kind));
  return <div className="specialty-source"><Select label={label} value={value.evidenceId} onChange={evidenceId=>{
    const picked=available.find(row=>row.id===evidenceId);onChange({evidenceId,quote:picked?.text||''});
  }} options={[["",'请选择当前版本原件'],...available.map(row=>[row.id,`${row.name} · ${row.text.slice(0,35)}`])]}/>
    {value.evidenceId&&<Area label={`${label}摘录`} value={value.quote} onChange={quote=>onChange({...value,quote})}/>}</div>;
}
function RuleBasics({rule={},onChange,label='确认本案规则及参数',withSource=false}){
  const patch=(key,value)=>onChange({...rule,[key]:value});
  return <>{withSource&&<><div className="field-grid"><Field label="已审规则版本" value={rule.version} onChange={value=>patch('version',value)}/><Field label="规则出处网址" value={rule.sourceUrl} onChange={value=>patch('sourceUrl',value)} maxLength={400} placeholder="https://"/></div>
    <Check label="已核对规则原文、来源及版本" value={rule.sourceReviewed} onChange={value=>patch('sourceReviewed',value)}/></>}
    <Check label={label} value={rule.approved} onChange={value=>patch('approved',value)}/></>;
}

function Calculation({entry,update,context,option}){
  const {kind}=entry,rule=entry.rule||{},patchRule=changes=>update({rule:{...rule,...changes}});
  return <><div className="field-grid">{option.fields.map(slot=><FactSelect key={slot} label={slots[slot]} context={context} value={entry.factRefs?.[slot]} onChange={value=>update({factRefs:{...entry.factRefs,[slot]:value}})}/>)}</div>
    <Multi label="参与复算的必要检查项" value={entry.requiredCheckIds} onChange={requiredCheckIds=>update({requiredCheckIds})} options={context.checks}/>
    {kind==='sale_balance'?<><p className="muted">现有计算范围：人民币已到期货款减已分配付款。请先确认同合同和买方的货款及完整付款分配流水。</p>
      <Check label="确认该计算方法和人民币币种" value={rule.approved} onChange={approved=>patchRule({approved,template:'due_less_allocated_payments',currency:'CNY'})}/></>:
      kind==='appeal_deadline'?<><p className="muted">期限必须有已审规则、原审裁判、有效送达来源和覆盖期满日的日历；系统不猜测天数。</p><div className="field-grid">
        {['ruleId','sourceUrl','effectiveFrom','effectiveUntil','judgmentDays','rulingDays','calendarVersion','calendarFrom','calendarUntil'].map((key,index)=><Field key={key} label={['已审规则标识及版本','规则出处网址','规则生效日','规则截止日','判决期限天数','裁定期限天数','日历版本','日历起日','日历截止日'][index]} value={rule[key]} onChange={value=>patchRule({[key]:value})} type={key.endsWith('Days')?'number':/From|Until/.test(key)?'date':'text'}/>)}</div>
        <Lines label="日历休假日期（每行 YYYY-MM-DD）" value={rule.closedDates} onChange={closedDates=>patchRule({closedDates})}/>{[['ordinaryDomestic','确认境内普通民事上诉范围'],['sourceReviewed','已评审期限规则及来源'],['calendarReviewed','已核日历及覆盖范围'],['approved','批准按上述规则计算']].map(([key,label])=><Check key={key} label={label} value={rule[key]} onChange={value=>patchRule({[key]:value})}/>)}</>:
      <><p className="muted">现有计算范围：人民币借款，实际天数单利，按交易日期冲减本金。请确认合同约定及完整流水。</p>
        <div className="field-grid"><Select label="日基数" value={String(rule.dayBasis||'')} onChange={value=>patchRule({dayBasis:value?Number(value):''})} options={[["",'请选择'],...opts(['360','365','366'])]}/>
          <Select label="舍入方式" value={rule.rounding} onChange={rounding=>patchRule({rounding})} options={[["",'请选择'],['HALF_UP','四舍五入'],['HALF_EVEN','银行家舍入']]}/></div>
        <Check label="确认该计算规则及参数" value={rule.approved} onChange={approved=>patchRule({approved,template:'simple_interest_actual_days',currency:'CNY'})}/></>}
  </>;
}

function Values({value,onChange}){
  return <div className="field-grid">{valueFields.map(([key,label])=><Field key={key} label={label} value={value?.[key]} onChange={text=>onChange({...value,[key]:text})} maxLength={120}/>)}</div>;
}
function Appeal({params,patch,context}){
  return <><Source label="原审裁判" value={params.original} onChange={original=>patch({original})} context={context} kinds={['民事判决书','民事裁定书']}/>
    <Repeat title="原审判项" values={params.items} onChange={items=>patch({items})} create={()=>({id:crypto.randomUUID(),matter:'',quote:'',values:{}})} render={(row,update)=><>
      <Field label="判项事项" value={row.matter} onChange={matter=>update({matter})}/><Area label="判项原文" value={row.quote} onChange={quote=>update({quote})}/><Values value={row.values} onChange={values=>update({values})}/></>}/>
    <Check label="确认已登记的原审判项范围完整" value={params.complete} onChange={complete=>patch({complete})}/>
    <Check label="存在补正裁定" value={params.correction?.enabled} onChange={enabled=>patch({correction:{...params.correction,enabled}})}/>
    {params.correction?.enabled&&<><Source label="补正裁定原件" value={params.correction.source} onChange={source=>patch({correction:{...params.correction,source}})} context={context} kinds={['补正裁定书']}/>
      <Repeat title="补正判项" values={params.correction.items} onChange={items=>patch({correction:{...params.correction,items}})} create={()=>({id:'',quote:'',values:{}})} render={(row,update)=><><Select label="对应的原审判项" value={row.id} onChange={id=>update({id})} options={[["",'请选择'],...array(params.items).map(item=>[item.id,item.matter||item.quote||'未登记事项'])]}/><Area label="补正判项原文" value={row.quote} onChange={quote=>update({quote})}/><Values value={row.values} onChange={values=>update({values})}/></>}/>
      <Check label="确认已登记的补正范围完整" value={params.correction.complete} onChange={complete=>patch({correction:{...params.correction,complete}})}/></>}
    <Select label="当前文书对照类型" value={params.checkKind||'statement'} onChange={checkKind=>patch({checkKind})} options={[["statement",'原审判项陈述'],['change_request','上诉变更请求'],['opponent_request','对方请求'],['new_request','新增请求'],['new_evidence','新证据']]}/>
    <Multi label="本检查项关联的判项" value={params.targets} onChange={targets=>patch({targets})} options={array(params.items).map(row=>[row.id,row.matter||row.quote||'待补充判项'])}/>
    <Values value={params.values} onChange={values=>patch({values})}/>
    <Repeat title="其他对照来源（选填）" values={params.sources} onChange={sources=>patch({sources})} create={()=>({})} render={(row,update)=><Source label="对照来源" value={row} onChange={update} context={context}/>}/></>;
}
function Arbitration({kind,params,patch,rule,patchRule,context}){
  if(kind==='arbitration_claim')return <><Repeat title="仲裁协议及补充协议" values={params.agreements} onChange={agreements=>patch({agreements})} create={()=>({id:crypto.randomUUID(),parties:[],matters:[]})} render={(row,update)=><>
    <Source label="协议原件" value={row.source} onChange={source=>update({source})} context={context} kinds={['仲裁协议','仲裁补充协议','合同']}/><Field label="协议仲裁机构" value={row.institution} onChange={institution=>update({institution})}/>
    <Lines label="协议当事人" value={row.parties} onChange={parties=>update({parties})}/><Lines label="协议事项" value={row.matters} onChange={matters=>update({matters})}/>
    <Select label="替代的协议（选填）" value={row.supersedes} onChange={supersedes=>update({supersedes})} options={[["",'无'],...array(params.agreements).filter(other=>other.id!==row.id).map(other=>[other.id,other.source?.quote?.slice(0,30)||other.institution||'未登记协议'])]}/></>}/>
    <Check label="当前检查项为仲裁反请求" value={params.counterclaim} onChange={counterclaim=>patch({counterclaim})}/><Lines label="请求中的当事人" value={params.parties} onChange={parties=>patch({parties})}/><div className="field-grid">
      <Field label="请求中的仲裁机构（选填）" value={params.institution} onChange={institution=>patch({institution})}/><Field label="仲裁请求事项" value={params.matter} onChange={matter=>patch({matter})}/></div></>;
  if(kind==='arbitration_objection')return <><Source label="异议提交记录" value={params.submission} onChange={submission=>patch({submission})} context={context} kinds={['仲裁异议提交记录']}/><Source label="首次开庭记录" value={params.hearing} onChange={hearing=>patch({hearing})} context={context} kinds={['仲裁庭审记录']}/></>;
  return <><Source label="仲裁通知原件" value={params.notice} onChange={notice=>patch({notice})} context={context} kinds={['仲裁受理通知书','仲裁答辩通知书','仲裁反请求通知书']}/><div className="field-grid">
    <Field label="仲裁机构" value={params.institution} onChange={institution=>patch({institution})}/><Field label="送达对象" value={params.recipient} onChange={recipient=>patch({recipient})}/><Field label="期限类型" value={params.period} onChange={period=>patch({period})}/><Field type="date" label="文书中的期限（选填）" value={params.assertedDeadline} onChange={assertedDeadline=>patch({assertedDeadline})}/></div>
    <p className="muted">机构规则原件需在材料页排除普通证据检索，作为独立专项来源确认。</p><Source label="机构规则原文" value={rule.source} onChange={source=>patchRule({source})} context={context} kinds={['机构仲裁规则']}/>
    <div className="field-grid"><Field label="规则版本" value={rule.version} onChange={version=>patchRule({version})}/><Field label="生效日期" type="date" value={rule.from} onChange={from=>patchRule({from})}/><Field label="有效截止日" type="date" value={rule.until} onChange={until=>patchRule({until})}/><Field label="适用期限天数" type="number" min={1} value={rule.days} onChange={days=>patchRule({days})}/></div><Check label="确认机构规则、版本和适用期间" value={rule.approved} onChange={approved=>patchRule({approved})}/></>;
}

function Applicability({entry,update,context}){
  const rule=entry.rule||{},patch=changes=>update({rule:{...rule,...changes}}),citation=rule.citation||{};
  return <><div className="field-grid">{['start','end'].map(slot=><FactSelect key={slot} label={slots[slot]} context={context} value={entry.factRefs?.[slot]} onChange={value=>update({factRefs:{...entry.factRefs,[slot]:value}})}/>)}
    <Field label="适用规则起日" type="date" value={rule.from} onChange={from=>patch({from})}/><Field label="适用规则截止日（不含）" type="date" value={rule.until} onChange={until=>patch({until})}/>
    {['lawId','name','provision','version'].map((key,index)=><Field key={key} label={['权威法源标识','法规名称','条款','法条版本'][index]} value={citation[key]} onChange={value=>patch({citation:{...citation,[key]:value}})}/>)}</div>
    <Area label="法条原文" value={citation.text} onChange={text=>patch({citation:{...citation,text}})}/>
    <Check label="涉及已评审的过渡适用规则" value={rule.transition?.enabled} onChange={enabled=>patch({transition:{...rule.transition,enabled}})}/>
    {rule.transition?.enabled&&<><div className="field-grid">{[['lawId','过渡法源标识'],['name','过渡法规名称'],['provision','过渡条款'],['version','过渡法条版本'],['eventDate','过渡规则适用日期']].map(([key,label])=><Field key={key} label={label} type={key==='eventDate'?'date':'text'} value={rule.transition[key]} onChange={value=>patch({transition:{...rule.transition,[key]:value}})}/>)}</div><Area label="过渡条款原文" value={rule.transition.text} onChange={text=>patch({transition:{...rule.transition,text}})}/></>}
    {['conditions','exceptions'].map((key,index)=><Repeat key={key} title={index?'例外条件':'适用条件'} values={rule[key]} onChange={value=>patch({[key]:value})} create={()=>({})} render={(row,onChange)=><div className="field-grid"><FactSelect label="对应事实" value={row.factRef} onChange={factRef=>onChange({factRef})} context={context}/><Field label="符合该条件的原文值" value={row.equals} onChange={equals=>onChange({equals})}/></div>}/>)}
    <RuleBasics rule={rule} onChange={rule=>update({rule})} withSource label="批准该规则及适用条件，实际来源和时效由核验复查"/></>;
}
function Boundary({title,value={},onChange,context}){
  return <details className="secondary"><summary>{title}</summary><CheckSelect label={`${title}原文`} context={context} value={value.checkId} onChange={checkId=>onChange({...value,checkId})}/><Lines label={`${title}主体`} value={value.subjects} onChange={subjects=>onChange({...value,subjects})}/><Field label={`${title}效果`} value={value.effect} onChange={effect=>onChange({...value,effect})}/><div className="field-grid">{[['amount','金额'],['currency','币种代码'],['first','期间起日'],['last','期间截止日']].map(([key,label])=><Field key={key} label={`${title}${label}（选填）`} type={['first','last'].includes(key)?'date':'text'} value={value[key]} onChange={next=>onChange({...value,[key]:next})}/>)}</div></details>;
}
const dimensions=[['authenticity','真实性'],['legality','合法性'],['relevance','关联性'],['probative_value','证明力']];
const contractElements={sale:[['agreement','买卖关系'],['delivery','同一合同标的交付'],['payment_due','付款条件与到期'],['settlement','货款结算及已付范围']],loan:[['agreement','借款关系'],['disbursement','实际放款'],['repayment_due','还款义务到期'],['principal_balance','本金变动及余额']]};
function Argument({params,patch,context,template}){
  return <><Select label="本争点已评审规则" value={params.ruleSpecialtyId} onChange={ruleSpecialtyId=>patch({ruleSpecialtyId})} options={[["",'请选择法条适用专项'],...context.rules]}/>
    {template!=='generic'&&<><Field label="对应合同或借款事项" value={params.matter} onChange={matter=>patch({matter})}/>{!array(params.elements).length&&<Button onClick={()=>patch({elements:array(contractElements[template]).map(([id,name])=>({id,name}))})}>加载现有要件候选</Button>}</>}
    <Repeat title="法律要件与必要事实" values={params.elements} onChange={elements=>patch({elements})} create={()=>({id:crypto.randomUUID(),name:''})} limit={25} render={(row,update)=><><div className="field-grid">
      <Field label="要件名称" value={row.name} onChange={name=>update({name})}/><Field label="举证责任" value={row.burden} onChange={burden=>update({burden})}/><Field label="证明标准" value={row.standard} onChange={standard=>update({standard})}/><CheckSelect label="要件分析原文" value={row.analysisCheckId} onChange={analysisCheckId=>update({analysisCheckId})} context={context}/></div><FactMulti label="要件所需事实" value={row.factRefs} onChange={factRefs=>update({factRefs})} context={context}/>
      <Check label="登记律师已评审的证据判断" value={row.review?.confirmed} onChange={confirmed=>update({review:{...row.review,confirmed}})}/>{row.review?.confirmed&&<><Repeat title="已评审证据" values={row.review.sources} onChange={sources=>update({review:{...row.review,sources}})} create={()=>({})} render={(source,onChange)=><Source label="证据出处" value={source} onChange={onChange} context={context}/>}/>
        <div className="field-grid">{dimensions.map(([key,label])=><Select key={key} label={label} value={row.review[key]} onChange={value=>update({review:{...row.review,[key]:value}})} options={[["",'请选择'],['CONFIRMED','已确认'],['DISPUTED','有争议'],['UNVERIFIED','未核实']]}/>)}</div><Check label="确认该证据组合满足证明标准" value={row.review.standardMet} onChange={standardMet=>update({review:{...row.review,standardMet}})}/></>}</>}/>
    <Lines label="已评审规则允许的法律效果" value={params.allowedEffects} onChange={allowedEffects=>patch({allowedEffects})}/><Boundary title="诉请或答辩请求" value={params.request} onChange={request=>patch({request})} context={context}/><Boundary title="论证结论" value={params.conclusion} onChange={conclusion=>patch({conclusion})} context={context}/>
    <Repeat title="抗辩与回应（选填）" values={params.responses} onChange={responses=>patch({responses})} create={()=>({})} render={(row,update)=><><Select label="攻防类型" value={row.kind} onChange={kind=>update({kind})} options={[["",'请选择'],['DEFENSE','抗辩'],['REJOINDER','反驳'],['EXCEPTION','例外']]}/><CheckSelect label="主张原文" value={row.checkId} onChange={checkId=>update({checkId})} context={context}/><CheckSelect label="回应原文（选填）" value={row.responseCheckId} onChange={responseCheckId=>update({responseCheckId})} context={context}/><FactMulti label="关联事实" value={row.factRefs} onChange={factRefs=>update({factRefs})} context={context}/></>}/></>;
}
function Comparison({value,patch,context}){
  return <><Select label="本争点已评审规则" value={value.ruleSpecialtyId} onChange={ruleSpecialtyId=>patch({ruleSpecialtyId})} options={[["",'请选择法条适用专项'],...context.rules]}/><FactMulti label="用于类案比较的事实" value={value.factRefs} onChange={factRefs=>patch({factRefs})} context={context}/><Field label="公开检索范围" value={value.scope} onChange={scope=>patch({scope})}/><Field label="比较法律问题" value={value.question} onChange={question=>patch({question})}/>
    <Field label="支持方向公开检索词" value={value.supporting} onChange={supporting=>patch({supporting})} maxLength={300}/><Field label="不利方向公开检索词" value={value.adverse} onChange={adverse=>patch({adverse})} maxLength={300}/><p className="muted">检索词仅使用公开案由、法律争点等信息。未满足已核事实及规则条件时，专项保留待核。</p><Check label="允许本争点正反类案公开查询" value={value.authorized} onChange={authorized=>patch({authorized})}/>
    {!!context.caseLeads.length&&<details className="secondary"><summary>已返回的类案线索（{context.caseLeads.length}）</summary>{context.caseLeads.map(row=><div className="specialty-candidate" key={row.case_number}><b>{row.case_number} · {row.court||'法院待核'}</b><small>{row.direction==='supporting'?'支持方向':'不利方向'}</small><Button disabled={array(value.annotations).some(item=>item.number===row.case_number)} onClick={()=>patch({annotations:[...array(value.annotations),{number:row.case_number,court:row.court||'',direction:row.direction,facts:{}}]})}>登记比较信息</Button></div>)}</details>}
    <Repeat title="已回查案例的比较信息（选填）" values={value.annotations} onChange={annotations=>patch({annotations})} create={()=>({facts:{}})} render={(row,update)=><><div className="field-grid">{[['number','外部案例案号'],['court','裁判法院'],['version','公开裁判版本']].map(([key,label])=><Field key={key} label={label} value={row[key]} onChange={value=>update({[key]:value})}/>)}<Select label="案例类型" value={row.kind} onChange={kind=>update({kind})} options={[["",'请选择'],['GUIDING_CASE','指导案例'],['GAZETTE_CASE','公报案例'],['TYPICAL_CASE','典型案例'],['SUPREME_EFFECTIVE','最高法院生效裁判'],['SUPERIOR_OR_OWN','上级或本院'],['PEER','同级'],['LOWER','下级'],['OTHER','其他']]}/><Select label="比较方向" value={row.direction} onChange={direction=>update({direction})} options={[["",'请选择'],['supporting','支持'],['adverse','不利']]}/></div><Area label="裁判理由原文摘录" value={row.decisionQuote} onChange={decisionQuote=>update({decisionQuote})}/>{row.kind==='GUIDING_CASE'&&<Check label="确认指导案例现行有效" value={row.guidingCurrent} onChange={guidingCurrent=>update({guidingCurrent})}/>}<Lines label="比较限制（选填）" value={row.limitations} onChange={limitations=>update({limitations})}/>{array(value.factRefs).map(ref=><Field key={refValue(ref)} label={`${context.facts.find(([key])=>key===refValue(ref))?.[1]||ref.field} · 类案事实`} value={row.facts?.[refValue(ref)]} onChange={value=>update({facts:{...row.facts,[refValue(ref)]:value}})}/>)}</>}/></>;
}

function contextFor(entry,state,upstream,reviewItems){
  const approved=upstream.checks.filter(row=>state.checks[row.candidate_id]?.approved),issue=state.checks[entry.checkId]?.issue;
  const same=approved.filter(row=>issue&&state.checks[row.candidate_id].issue===issue);
  const checks=same.map(row=>[row.candidate_id,row.statement.slice(0,80)]);
  const facts=same.flatMap(row=>Object.entries(state.checks[row.candidate_id].facts||{}).filter(([,value])=>value).map(([field,value])=>[refValue({checkId:row.candidate_id,field}),`${factLabels[field]||field}：${value} · ${row.statement.slice(0,32)}`]));
  const sourceRows=new Map();
  for(const row of upstream.checks)for(const source of array(row.sources)){
    const material=upstream.materials.find(item=>item.id===source.materialId);
    const details=state.materials[source.materialId]||{};
    sourceRows.set(source.id,{...source,kind:details.kind||material?.kind,name:[details.evidenceNo,material?.name||'关联材料'].filter(Boolean).join(' · ')});
  }
  for(const source of array(upstream.procedureSources))sourceRows.set(source.id,{...source,name:`专项来源 · ${source.kind}`});
  const rules=Object.entries(state.specialties).filter(([,row])=>row.kind==='rule_applicability'&&row.approved&&state.checks[row.checkId]?.issue===issue).map(([id,row])=>[id,row.rule?.citation?.name||'法条适用专项']);
  const caseLeads=new Map();
  for(const row of reviewItems)for(const result of array(row.harnessResult?.review?.issues))if(result.check_ids?.includes(entry.checkId)){
    for(const [direction,value] of Object.entries(result.case_comparison?.directions||{}))for(const lead of array(value.candidates))caseLeads.set(lead.case_number,{...lead,direction});
  }
  return {checks,facts,sources:[...sourceRows.values()],rules,caseLeads:[...caseLeads.values()],targets:approved.map(row=>[row.candidate_id,row.statement.slice(0,80)])};
}

export function SpecialtySetup({state,upstream,reviewItems=[],onChange}){
  const options=array(upstream.specialtyOptions).filter(row=>(!row.template||row.template===state.template)&&(!row.stage||row.stage===state.stage));
  const [adding,setAdding]=useState('');
  const specialties=state.specialties;
  function add(){
    const candidates=array(upstream.specialtyCandidates).filter(row=>row.kind===adding&&state.checks[row.checkId]?.approved);
    const id=crypto.randomUUID();
    onChange({...specialties,[id]:{kind:adding,checkId:candidates.length===1?candidates[0].checkId:'',requested:true,approved:false}});setAdding('');
  }
  if(!options.length)return null;
  return <section className="specialty-setup" aria-label="动态专项核验"><div className="between"><h3>专项核验配置</h3><small className="muted">按案由及办理阶段推荐</small></div>
    <p className="muted">先在上方批准需关联的原文检查项。专项可逐项补充，缺项时仍可进行其他核验。</p>
    {upstream.managedPolicy?<p className="notice">本案使用受管审批配置，专项以已批准配置为准。</p>:<div className="specialty-add"><Select label="选择专项" value={adding} onChange={setAdding} options={[["",'请选择需要核验的专项'],...options.map(row=>[row.kind,`${row.label}${array(upstream.specialtyCandidates).some(value=>value.kind===row.kind)?'（原文已识别）':''}`])]}/><Button icon="plus" disabled={!adding} onClick={add}>添加专项</Button></div>}
    {Object.entries(specialties).map(([id,entry])=>{
      const option=options.find(row=>row.kind===entry.kind),status=array(upstream.specialtyStatus).find(row=>row.id===id);
      const context=contextFor(entry,state,upstream,reviewItems),update=changes=>onChange({...specialties,[id]:{...entry,...changes}});
      const params=entry.parameters||{},patch=changes=>update({parameters:{...params,...changes}}),rule=entry.rule||{},patchRule=changes=>update({rule:{...rule,...changes}});
      return <details key={id} className="specialty-card" open={!entry.approved}><summary><b>{option?.label||array(upstream.specialtyOptions).find(row=>row.kind===entry.kind)?.label||businessLabel(entry.kind,'专项核验')}</b><span className={status?.state==='BOUND'?'ok':'muted'}>{statusLabels[status?.state]||(entry.approved?'待核验确认':'待确认')}</span></summary>
        {status?.reason&&<p className="warn" role="status">{reviewDisplayMessage(status.reason)}</p>}
        {!option||upstream.managedPolicy?<p className="muted">当前模板、程序阶段或受管规则不允许页面配置该专项。</p>:<>
          <Select label="专项目标检查项" value={entry.checkId} onChange={checkId=>update({checkId,approved:false,factRefs:{},requiredCheckIds:[]})} options={[["",'请选择已批准检查项'],...context.targets]}/>
          {entry.checkId&&<>{option.fields?<Calculation entry={entry} update={update} context={context} option={option}/>:entry.kind==='appeal_comparison'?<Appeal params={params} patch={patch} context={context}/>:entry.kind.startsWith('arbitration_')?<Arbitration kind={entry.kind} params={params} patch={patch} rule={rule} patchRule={patchRule} context={context}/>:entry.kind==='rule_applicability'?<Applicability entry={entry} update={update} context={context}/>:entry.kind==='structured_argument'?<Argument params={params} patch={patch} context={context} template={state.template}/>:<Comparison value={entry.comparison||{}} patch={changes=>update({comparison:{...entry.comparison,...changes}})} context={context}/>}</>}
          <Check label="确认提交该专项，缺失条件仍待补充" value={entry.approved} disabled={!entry.checkId} onChange={approved=>update({approved})}/></>}
        <button type="button" className="link" onClick={()=>onChange(Object.fromEntries(Object.entries(specialties).filter(([key])=>key!==id)))}>移除该专项</button></details>;
    })}
  </section>;
}
