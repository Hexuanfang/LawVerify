import {useEffect,useState} from 'react';
import {Button} from '../components/ui.jsx';
import {SourceDetails} from '../components/LegalSourceLink.jsx';
import {displayDate,displayMessageDates} from '../lib/date-input.js';
import {calculationLabels,compareSaleRounds,kindFor,loanFormFields,saleFields,saleOptions,specialtyResults} from '../lib/sale-balance.js';
import {nativeAvailable, previousReview} from '../lib/native.js';
import {approvalEntry} from '../lib/claim-approval.js';
import {workingDocumentLabel} from '../lib/case-documents.js';
import {deadlineFields,deadlineRule,deadlineEvidence} from '../lib/appeal.js';
import {DeadlineInputs} from './AppealSetup.jsx';
import './sale-balance.css';

export function SaleBalanceSetup({target, rows, materials, checks, draft, locked, pending, onSave, onRemove, onSource, originalNumber}) {
  const saved=draft.specialties?.[target.id];
  const kind=target.kind||'sale_balance';
  const deadline=kind==='appeal_deadline';
  const loan=kind.startsWith('loan_');
  const label=calculationLabels[kind];
  const fields=[...(deadline?deadlineFields:loan?loanFormFields(kind,rows):saleFields),{key:'target',label:deadline?'上诉期限对应裁判':loan?'复算原文对应借款合同':'余额原文对应合同'}];
  const [calendar,setCalendar]=useState(()=>saved?.rule?{...saved.rule,closedDates:saved.rule.closedDates?.join('\n')}:{} );
  const priorRule=saved?.rule||Object.values(draft.specialties||{}).find(item=>item.approved&&item.kind?.startsWith('loan_'))?.rule;
  const [dayBasis,setDayBasis]=useState(priorRule?.dayBasis||'');
  const [rounding,setRounding]=useState(priorRule?.rounding||'');
  const options=fields.map(field=>({
    ...field,
    options:saleOptions(field.key==='target'?[target.row]:rows,materials,field,kind),
  }));
  const [values,setValues]=useState(()=>Object.fromEntries(options.map(field=>{
    const binding=saved?.factRefs?.[field.key];
    const matches=field.options.filter(({row,source,value})=>{
      const choice=approvalEntry(draft,row)?.choice||checks[row.candidate_id];
      if(!saved||choice?.evidenceId!==source.id)return false;
      const slots=draft.saleBindings?.[target.id]?.[row.candidate_id]?.slots;
      if(slots)return slots.includes(field.key)&&(!binding||choice.facts?.[binding.field]===value);
      if(binding)return binding.checkId===row.candidate_id&&choice.facts?.[binding.field]===value;
      return field.key==='target'||saved.requiredCheckIds?.includes(row.candidate_id)&&
        !Object.values(saved.factRefs||{}).some(ref=>ref.checkId===row.candidate_id);
    });
    const candidate=matches.length===1?matches[0]:field.options.length===1?field.options[0]:null;
    return [field.key,candidate?.id||''];
  })));
  const [agreed,setAgreed]=useState(false);
  const [editing,setEditing]=useState(!saved?.approved);
  const selected=Object.fromEntries(options.map(field=>[field.key,field.options.find(option=>option.id===values[field.key])]));
  const missing=options.filter(field=>!selected[field.key]).map(field=>field.label);
  let ruleIssue='';
  if(deadline)try{
    if(!missing.length)deadlineEvidence(selected,originalNumber);
    const rule=deadlineRule(calendar);
    if(!missing.length)deadlineEvidence(selected,originalNumber,rule);
  }catch(error){ruleIssue=error.message;}
  if(loan&&!dayBasis)missing.push('日基数');
  if(loan&&!rounding)missing.push('舍入方式');
  const changes=Object.values(selected).some(option=>option && approvalEntry(draft,option.row)?.decision==='approved');
  const sourceName=source=>materials[source.materialId]?.name||source.materialId;
  const apply=async()=>{
    if(await onSave(target,selected,deadline?calendar:{dayBasis,rounding})){setEditing(false);setAgreed(false);}
  };
  const clear=async deferred=>{
    if(await onRemove(target,deferred)){setEditing(true);setAgreed(false);}
  };
  return <details className="sale-balance" open>
    <summary>{label} · {saved?.approved?'已确认配置':saved?.requested?'待补充':'待选择'}</summary>
    <p>{deadline?'请核对原审裁判、签收回证和适用规则。':kind==='loan_balance'?'实际放款减去截至余额截止日已归还的本金。请核对合同与完整流水。':loan?'人民币单利，按实际天数分段，归还本金当日调整余额，截止日当天不计息。请核对合同年利率与完整流水。':'人民币已到期货款减去同一合同下已分配的付款。请核对原文和对应凭证。'}</p>
    {loan&&<div className="field-grid">
      <label className="field">日基数<select disabled={locked||!pending||!editing} value={dayBasis} onChange={event=>{setDayBasis(Number(event.target.value));setAgreed(false);}}>
        <option value="">请选择</option>{[360,365,366].map(value=><option key={value} value={value}>{value} 天</option>)}
      </select></label>
      <label className="field">舍入方式<select disabled={locked||!pending||!editing} value={rounding} onChange={event=>{setRounding(event.target.value);setAgreed(false);}}>
        <option value="">请选择</option><option value="HALF_UP">四舍五入</option><option value="HALF_EVEN">四舍六入五成双</option>
      </select></label>
    </div>}
    {options.map(field=>{
      const option=selected[field.key];
      return <div key={field.key} className="sale-field">
        <label>{field.label}
          {pending&&editing?<select aria-label={field.label} disabled={locked} value={values[field.key]} onChange={event=>{
            setValues({...values,[field.key]:event.target.value});setAgreed(false);
          }}>
            <option value="">选择原文及来源</option>
            {field.options.map(({row,source,value,id})=><option key={id} value={id}>{value&&(field.field==='date'?displayDate(value):value)+' · '}{row.statement} · {sourceName(source)}</option>)}
          </select>:<span>{option?.row.statement||'待确认'}</span>}
        </label>
        {option?<button className="link" type="button" onClick={()=>onSource(option.source)}>查看原件 · {sourceName(option.source)}</button>:
          !field.options.length&&<small className="warn">缺少可绑定的{kindFor(field.key,kind)}或对应原文</small>}
        {deadline&&option?.source.text&&['decision','service'].includes(field.key)&&<details>
          <summary>{field.key==='decision'?'核对裁判类型及可上诉性':'核对送达对象、方式及签收日期'}</summary>
          <p style={{whiteSpace:'pre-wrap'}}>{option.source.text}</p>
        </details>}
        {loan&&option?.source.text&&['principal','ledger'].includes(field.key)&&<details>
          <summary>核对{field.key==='ledger'?'放款及逐笔还本明细':'合同本金及利率原文'}</summary>
          <p style={{whiteSpace:'pre-wrap'}}>{option.source.text}</p>
        </details>}
      </div>;
    })}
    {deadline&&<DeadlineInputs form={calendar} disabled={locked||!pending||!editing} onChange={changes=>{setCalendar({...calendar,...changes});setAgreed(false);}}/>}
    {pending&&editing&&<>
      {ruleIssue&&<p className="warn">{ruleIssue}</p>}
      {!!missing.length&&<p className="warn">请补齐{missing.join('、')}。可暂缓本项，继续普通核验。</p>}
      {changes&&<p>确认后将更新所选主张的专项来源及争点。</p>}
      <label className="checkline"><input type="checkbox" checked={agreed} disabled={locked||!!missing.length||!!ruleIssue} onChange={event=>setAgreed(event.target.checked)}/>确认采用上述计算方法及来源</label>
    </>}
    {pending&&<div className="sale-actions">
      {editing?<Button disabled={locked||!agreed||!!missing.length||!!ruleIssue} onClick={apply}>批准{label}</Button>:
        <Button disabled={locked} onClick={()=>setEditing(true)}>调整复算配置</Button>}
      {editing&&<Button disabled={locked} onClick={()=>clear(true)}>暂缓复算</Button>}
      {saved&&<Button disabled={locked} onClick={()=>clear(false)}>撤销专项</Button>}
    </div>}
  </details>;
}

export function SaleComparison({caseId,document,receipt,items}){
  const [history,setHistory]=useState(null);
  const runId=receipt?.historyRunId;
  const hasFiling=Object.values(document.reviewContext?.checks||{}).some(choice=>choice.approved&&choice.procedureSourceIds?.length);
  const enabled=nativeAvailable()&&runId&&(hasFiling||receipt.specialtyConfiguration?.some(row=>row.state==='BOUND'));
  useEffect(()=>{
    if(!enabled)return;
    let active=true;
    previousReview(caseId,document.id,receipt).then(previous=>{
      if(active)setHistory({runId,previous});
    }).catch(error=>{
      if(active)setHistory({runId,error:error.message});
    });
    return ()=>{active=false;};
  },[enabled,caseId,document.id,runId,receipt]);
  if(!enabled||history?.runId!==runId||history.previous===null)return null;
  const rows=compareSaleRounds(receipt,history.previous,items,document.reviewContext);
  return <section className="sale-balance sale-comparison">
    <h3>{rows.length&&rows.every(row=>row.after.kind===rows[0].after.kind)?calculationLabels[rows[0].after.kind]||rows[0].after.label:'专项核验'} · 两轮对照</h3>
    {rows.length===0&&<p className="warn">{history.error||'上一轮没有可唯一对应的专项原文。'}</p>}
    {rows.map(({before,after,change})=><div key={after.id}>
      <p>{after.kind!=='sale_balance'&&(calculationLabels[after.kind]||after.label)+' · '}{after.target?.statement||after.calculation?.anchor?.quote}</p>
      <div className="sale-rounds">{[before,after].map((row,index)=><div key={index}>
        <b>{index?'本轮':'上一轮'} · {row.status}</b>
        {row.details.length?<SourceDetails row={row}/>:<p>{displayMessageDates(row.reason)}</p>}
        {row.gaps.map(line=><p key={line} className="warn">{line}</p>)}
        {row.fragment&&<p>片段复算（全案仍待核） · {displayMessageDates(row.fragment.reason)}</p>}
        {(row.calculation?.references||row.fragment?.references)?.map(ref=><p key={ref.evidence_id+':'+ref.start}>{ref.quote}</p>)}
      </div>)}</div>
      {change&&<p><b>{change}</b></p>}
    </div>)}
  </section>;
}

export function SaleResults({document, receipt, item, items, claim, onGo, onSource, materials, legalOnly=false, evidenceOnly=false}) {
  const rows=specialtyResults(receipt,items,document?.reviewContext).filter(row=>{
    const legal=['rule_applicability','structured_argument','case_comparison','automatic_research'].includes(row.kind);
    return (!legalOnly||legal)&&(!evidenceOnly||!legal);
  }).filter(row=>!item || (claim ? row.checkId===claim.check_id||row.checkIds?.includes(claim.check_id) :
    row.target?.fragment_id===item.fragmentId));
  return rows.map(row=>row.kind==='automatic_research'?<details className="sale-balance" key={row.id}>
    <summary>{row.label} · {row.status}</summary>
    {document&&!item&&<small>{workingDocumentLabel(document)}</small>}
    {row.target&&<p>{row.target.statement}</p>}
    {row.gaps.map(line=><p key={line} className="warn">{line}</p>)}
    <SourceDetails row={row}/>
    {onGo&&row.target?.fragment_id&&<button type="button" className="link" onClick={()=>onGo(row.target)}>查看复核</button>}
  </details>:<section className="sale-balance" key={row.id}>
    <h3>{calculationLabels[row.kind]||row.label} · {row.status}</h3>
    {document&&!item&&<small>{workingDocumentLabel(document)}</small>}
    <p>{row.target?.statement||row.calculation?.anchor?.quote}</p>
    <SourceDetails row={row}/>
    {!row.details.length&&row.reason&&<p className="warn">{displayMessageDates(row.reason)}</p>}
    {row.gaps.map(line=><p key={line} className="warn">{line}</p>)}
    {row.fragment&&<p><b>片段复算（全案仍待核）</b> · {displayMessageDates(row.fragment.reason)}</p>}
    {(row.calculation?.references||row.fragment?.references)?.map((ref,index)=>{
      const material=materials.find(entry=>entry.id===ref.document_id);
      return <div key={index}><b>{material?.title||material?.name||ref.path||ref.evidence_id}</b> {ref.quote}
        {material&&onSource&&<button type="button" className="link" onClick={()=>onSource({...ref,material:material.id,
          page:ref.locator?.location?.pages?.[0]||ref.locator?.page})}>查看原件</button>}</div>;
    })}
    {onGo&&row.target?.fragment_id&&<button type="button" className="link" onClick={()=>onGo(row.target)}>查看复核</button>}
  </section>);
}
