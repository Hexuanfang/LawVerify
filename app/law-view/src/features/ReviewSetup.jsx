import {useEffect,useRef,useState} from 'react';
import {Button} from '../components/ui.jsx';
import {businessLabel,reviewDisplayMessage} from '../lib/harness.js';
import {ClaimPreparation} from './ClaimPreparation.jsx';
import elementProfile from '../data/doc-element-profile.json';
import {CaseDetails, SpecialtySetup, TemplateSelect, templateFor} from './SpecialtySetup.jsx';

const documentTypes=['民事起诉状','答辩状','质证意见','证据清单','代理词','上诉状','二审答辩状','反诉状','仲裁申请书','仲裁答辩书','仲裁反请求申请书','其他文书'];
const kinds=['未分类','民事判决书','民事裁定书','送达回证','借款合同','买卖合同','合同','补充协议','银行回单','银行流水','放款及还款流水','货款分配流水','合同对账单','送货单','交付记录','签收单','验收单','发票','仲裁协议','仲裁通知','法条','案例'];
const filingKinds=['民事起诉状','民事答辩状','民事反诉状','证据清单'];
const sourceFields=[['subject','主体'],['matter','交易事项或编号'],['account','账户'],['channel','渠道']];
const eventOptions=[['','仅核对检查项'],['PAYMENT','付款'],['DELIVERY','交付'],['CONTRACT','合同'],['LOAN_DRAW','放款'],['PRINCIPAL_REPAYMENT','归还本金'],['REFUND','退款'],['REVERSAL','冲正'],['SERVICE','送达'],['DECISION','裁判'],['CLAIM','主张'],['OTHER','其他']];
const caseFields=[['type','案由'],['plaintiff','原告或申请人'],['defendant','被告或被申请人'],['court','法院或仲裁机构'],['document_roles','文书中的当事人角色'],['range','核验说明']];
const stages=[['first_instance','民事一审'],['second_instance','民事二审'],['final_award','商事仲裁']];
const sides=['待确认','原告','被告','第三人','上诉人','被上诉人','申请人','被申请人','身份待核'];
const field=(label,value,onChange,props={})=><label className="field">{label}<input aria-label={label} value={value||''} onChange={event=>onChange(event.target.value)} {...props}/></label>;
const select=(label,value,options,onChange)=><label className="field">{label}<select aria-label={label} value={value} onChange={event=>onChange(event.target.value)}>{options.map(([key,name])=><option key={key} value={key}>{name}</option>)}</select></label>;
const options=values=>values.map(value=>[value,value]);
const setOf=value=>Array.isArray(value)?value:[];
const caseNumber=value=>value.normalize('NFKC').replace(/\s/g,'');
const factLabels={amount:'金额',date:'事实日期',identifier:'交易或合同编号',currency:'币种',subject:'事实主体',counterparty:'相对方',matter:'事实事项',case_number:'事实案号',rate:'利率'};
const uniqueValue=rows=>{const values=[...new Set(setOf(rows).map(row=>row.value).filter(Boolean))];return values.length===1?values[0]:'';};
const elementTypes={'民事起诉状':'qs','答辩状':'db','质证意见':'zz','证据清单':'zj','二审答辩状':'db','反诉状':'qs','代理词':'dlc','上诉状':'ss'};

function ElementChecklist({documentType,counts}){
  const profile=elementProfile.profiles[elementTypes[documentType]];
  if(!profile||!counts)return null;
  const required=Object.entries(profile.elements).filter(([,value])=>value.level==='required');
  return <details className="preparation-details"><summary>{profile.name} · 应核验元素候选（{required.length}）</summary>
    <p className="muted">按文书类型检查原文候选。未识别的项目需要结合全文和适用条件复核。</p>
    {required.map(([key,value])=><div className="preparation-unit" key={key}><div className="between"><b>{elementProfile.elementTypes[key]}</b>
      <span className={counts[key]?'muted':'warn'}>{counts[key]?`识别 ${counts[key]} 处候选`:'待复核'}</span></div><p className="muted">{value.hint}</p></div>)}
  </details>;
}

function initialContext(record,document,upstream){
  const prior=document.reviewContext?.sourceKey===upstream.sourceKey?document.reviewContext:{};
  const previous=document.reviewContext||{};
  const caseInfo=Object.fromEntries(caseFields.map(([key])=>[key,prior.case?.[key]??[record[key],upstream.case?.[key],upstream.suggestedCase?.[key],previous.case?.[key]].find(value=>value&&value!=='待识别')??'']));
  const details=upstream.caseDetailsCandidates||{};
  const caseDetails=previous.caseDetails||{...Object.fromEntries(['caseNumber','originalNumber','arbitrationNumber'].map(key=>[key,uniqueValue(setOf(details[key]).filter(row=>row.blockId))])),
    parties:setOf(details.parties).filter(row=>row.blockId).filter((row,index,all)=>all.findIndex(value=>value.role===row.role&&value.name===row.name)===index).map(({role,name,aliases})=>({role,name,aliases:setOf(aliases)}))};
  return {sourceKey:upstream.sourceKey,confirmed:false,
    case:{...caseInfo,side:prior.case?.side||[record.side,previous.case?.side,upstream.case?.side].find(value=>value&&value!=='待确认')||'待确认'},
    template:prior.template||templateFor(caseInfo.type),caseDetails,
    documentType:prior.documentType||(documentTypes.includes(document.documentType)?document.documentType:upstream.documentType)||previous.documentType||'',
    stage:prior.stage||stages.find(([,label])=>record.stage===label)?.[0]||upstream.suggestedStage||upstream.stage||'first_instance',scope:prior.scope||previous.scope||'full',eventDate:prior.eventDate||'',
    materials:Object.fromEntries(upstream.materials.map(row=>[row.id,prior.materials?.[row.id]||{kind:row.kind,...row.fields,...Object.fromEntries(sourceFields.map(([key])=>[key,uniqueValue(row.metadataCandidates?.[key])||(!setOf(row.metadataCandidates?.[key]).length?row.fields?.[key]||'':'')])),
      evidenceNo:uniqueValue(row.metadataCandidates?.evidenceNo),proofPurpose:uniqueValue(row.metadataCandidates?.proofPurpose)}])),
    modelTransfer:(prior.modelTransfer??previous.modelTransfer)!==false,legal:prior.legal||{statutes:true,guidingCases:true,externalCases:[]},
    checks:Object.fromEntries(upstream.checks.filter(row=>JSON.stringify(prior.checks?.[row.candidate_id]?.anchors)===JSON.stringify(row.anchors)&&
      (!row.claim||prior.checks[row.candidate_id]?.claimBinding===row.claim.binding)).map(row=>[row.candidate_id,prior.checks[row.candidate_id]])),
    specialties:prior.specialties||Object.fromEntries(Object.entries(previous.specialties||{}).map(([id,value])=>[id,{...value,approved:false}]))};
}

function MaterialConfirmation({row,value,onChange,materialTypes}){
  const transaction=/合同|协议|流水|回单|付款|还款|凭证|对账|交付|送货|签收|验收|发票|收据/.test(value.kind);
  const payment=/流水|回单|付款|还款|凭证|对账|收据/.test(value.kind);
  const metadataFields=[['evidenceNo','证据编号（选填）'],['proofPurpose','证明目的（选填）'],...sourceFields.filter(([key])=>value[key]||setOf(row.metadataCandidates?.[key]).length||(['subject','matter'].includes(key)?transaction||/裁判|仲裁|送达/.test(value.kind):payment))];
  return <details className="review-setup-row"><summary>{row.name} · {value.kind}{value.kind==='未分类'?' · 待确认':''}</summary>
    {row.quote&&<p className="muted setup-excerpt">{row.quote}</p>}
    {!!row.calculationFields?.length&&<p className="muted setup-excerpt">复算字段候选 {row.calculationFields.map(value=>businessLabel(value,'其他字段')).join('、')}</p>}
    {select('材料类型',value.kind,options(materialTypes.filter(kind=>!['法条','案例'].includes(kind)||row.kind===kind||value.kind===kind)),kind=>onChange({kind}))}
    <div className="field-grid">{metadataFields.map(([key,label])=><div key={key}>{field(label,value[key],text=>onChange({[key]:text}),{maxLength:key==='evidenceNo'?160:500})}
      {!!setOf(row.metadataCandidates?.[key]).length&&<details className="secondary"><summary>原件候选</summary>{row.metadataCandidates[key].map((candidate,index)=><div className="specialty-candidate" key={index}><p>{candidate.quote}{candidate.locator?.page?` · 第 ${candidate.locator.page} 页`:''}</p><Button onClick={()=>onChange({[key]:candidate.value})}>采用候选</Button></div>)}</details>}</div>)}</div>
    {!!row.numbers.length&&select('裁判身份',value.ownCase===true?'own':value.ownCase===false?'external':'unknown',
      [['unknown','待确认'],['own','本案裁判'],['external','外部案例']],flag=>onChange({ownCase:flag==='unknown'?null:flag==='own'}))}
    {!!row.numbers.length&&<p className="muted">识别案号 {row.numbers.join('、')}</p>}
  </details>;
}

function CheckConfirmation({row,value,materials,materialRows,procedureSources,onChange,materialTypes,expanded=false}){
  const kindsSelected=setOf(value.kinds);
  const procedureSelected=setOf(value.procedureSourceIds);
  const source=row.sources.find(item=>item.id===value.evidenceId);
  const sourceName=id=>materialRows.find(item=>item.id===id)?.name||'关联材料';
  const availableFacts=row.factCandidates||{amount:row.amounts,date:row.dates,identifier:row.identifiers,currency:row.currencies||[],rate:row.rates||[]};
  const factOptions=Object.entries(factLabels).map(([key,label])=>[key,label,setOf(availableFacts[key])]);
  const factInput=([key,label,values])=><div key={key}><label className="field">{label}<input aria-label={label} value={value.facts?.[key]||''} maxLength={500} list={`fact-${row.candidate_id}-${key}`} onChange={event=>onChange({facts:{...value.facts,[key]:event.target.value}})}/></label><datalist id={`fact-${row.candidate_id}-${key}`}>{[...new Set(values)].map(candidate=><option key={candidate} value={candidate}/>)}</datalist></div>;
  const missing=value.approved&&(!value.issue?.trim()||(procedureSelected.length?!value.matter?.trim():!kindsSelected.length||value.completePeriod&&(!value.evidenceId||!value.account||!value.channel||!value.first||!value.last||value.first>value.last)));
  return <details open={expanded||undefined} className="review-setup-row"><summary>{businessLabel(row.kind,'文书内容')} · {value.approved?'已选择批准':'待评审'}</summary>
    <blockquote className="setup-excerpt">{row.statement}</blockquote>
    {(row.amounts.length>0||row.dates.length>0||row.identifiers.length>0||row.rates?.length>0)&&<p className="muted">识别 {([...row.amounts,...row.dates,...row.identifiers,...(row.rates||[])]).join('、')}</p>}
    {!!row.calculationFields?.length&&<p className="muted">复算字段候选 {row.calculationFields.map(value=>businessLabel(value,'其他字段')).join('、')}</p>}
    {row.claim&&<p className="muted">独立主张 · {businessLabel(row.claim.speaker,'归属待确认')} · {row.claim.polarity==='NEGATE'?'否定陈述':row.claim.modality==='CONDITIONAL'?'附条件陈述':'原文陈述'}</p>}
    <label className="setup-checkbox"><input type="checkbox" checked={value.approved===true} onChange={event=>onChange({approved:event.target.checked,anchors:row.anchors,...(row.claim?{claimBinding:row.claim.binding}:{})})}/>批准此检查项及必要来源要求</label>
    {value.approved&&<>
      {field('核验事项或争点',value.issue,text=>onChange({issue:text}),{maxLength:500,required:true})}
      {!!procedureSources.length&&<><label className="field">一审专项文书对照来源（可多选）<select aria-label="一审专项文书对照来源" multiple size={4} value={procedureSelected} onChange={event=>onChange({procedureSourceIds:Array.from(event.target.selectedOptions,option=>option.value)})}>{procedureSources.map(item=><option key={item.id} value={item.id}>{item.kind} · {item.locator?.location?.position} · {item.text.slice(0,45)}</option>)}</select></label>
        {!!procedureSelected.length&&<><p className="muted">仅执行专项文书原文对照，普通事实证据应另行核验。</p>{field('对照事项',value.matter,text=>onChange({matter:text}),{maxLength:160,required:true})}{procedureSources.filter(item=>procedureSelected.includes(item.id)).map(item=><p key={item.id} className="muted setup-excerpt">{item.text}</p>)}</>}</>}
      {!procedureSelected.length&&<>
      <label className="field">可接受的证据类型<select aria-label="可接受的证据类型" multiple size={4} value={kindsSelected} onChange={event=>onChange({kinds:Array.from(event.target.selectedOptions,option=>option.value)})}>{materialTypes.filter(kind=>kind!=='未分类'&&(!['法条','案例'].includes(kind)||kindsSelected.includes(kind))).map(kind=><option key={kind}>{kind}</option>)}</select></label>
      {field('必要来源证明目的（选填）',value.purpose,text=>onChange({purpose:text}),{maxLength:500})}
      {select('指定证据（可选）',value.evidenceId||'',[['','自动关联及补检'],...row.sources.map(item=>[item.id,sourceName(item.materialId)])],evidenceId=>{
        const picked=row.sources.find(item=>item.id===evidenceId);
        const details=materials[picked?.materialId]||{};
        const period=materialRows.find(item=>item.id===picked?.materialId)?.period;
        onChange({evidenceId,completePeriod:false,first:period?.first||'',last:period?.last||'',purpose:details.proofPurpose||value.purpose||'',...Object.fromEntries(sourceFields.map(([key])=>[key,details[key]||'']))});
      })}
      {source&&<p className="muted setup-excerpt">{source.text}</p>}
      <div className="field-grid">{sourceFields.map(([key,label])=><div key={key}>{field(label,value[key],text=>onChange({[key]:text}),{maxLength:500})}</div>)}</div>
      <div className="field-grid">{field('期间起日',value.first,text=>onChange({first:text}),{type:'date'})}{field('期间截止日',value.last,text=>onChange({last:text}),{type:'date',min:value.first||undefined})}</div>
      <label className="setup-checkbox"><input type="checkbox" checked={value.completePeriod===true} onChange={event=>onChange({completePeriod:event.target.checked})}/>确认指定证据完整覆盖该账户、渠道及期间</label>
      {select('全案事件（可选）',value.eventKind||'',eventOptions,eventKind=>onChange({eventKind}))}
      {value.eventKind&&<p className="muted">事件须有同一交易事项及经证据核对的具体字段。{row.eventKind&&`候选类型 ${eventOptions.find(([kind])=>kind===row.eventKind)?.[1]||'其他事项'}。`}</p>}
      <p className="muted">核对事实值须能在当前检查项原文中找到，可选择候选或补录原文已有的值。</p>
      <div className="field-grid">{factOptions.filter(([, ,values])=>values.length).map(factInput)}</div>
      <details className="secondary"><summary>补充其他原文事实</summary><div className="field-grid">{factOptions.filter(([, ,values])=>!values.length).map(factInput)}</div></details>
      <label className="setup-checkbox"><input type="checkbox" checked={value.caseSearch===true} onChange={event=>onChange({caseSearch:event.target.checked,caseSearchAuthorized:false})}/>按本争点研究正反类案</label>
      {value.caseSearch&&<><label className="setup-checkbox"><input type="checkbox" checked={value.caseSearchAuthorized===true} onChange={event=>onChange({caseSearchAuthorized:event.target.checked})}/>允许在已评审搜索条件齐备后发起公开查询</label><p className="muted">类案查询需要已核事实、适用规则及已审定的公开检索词。缺少这些条件时保留待核。</p></>}
      </>}
      {missing&&<p className="warn">请补齐批准项的必要信息。</p>}
    </>}
  </details>;
}

export function ReviewSetup({record,document,upstream,reviewItems=[],onSave,onApplySettings,online,busy,stage=2,onStage,onContinue,documents=[],onDocumentPick,onDraftChange,screening,onClaimPage,onClaimEdit,onClaimRecheck,reviewer,hasNextDocument=false,activity}){
  const [state,setState]=useState(()=>initialContext(record,document,upstream));
  const baseline=useRef(JSON.stringify(state));
  useEffect(()=>{onDraftChange?.(document.id,JSON.stringify(state)!==baseline.current);},[state,document.id,onDraftChange]);
  useEffect(()=>()=>onDraftChange?.(document.id,false),[document.id]);
  const [error,setError]=useState(''),[saving,setSaving]=useState(false),[selectedCandidate,setSelectedCandidate]=useState(null);
  const [editing,setEditing]=useState(()=>!(document.reviewContext?.confirmed&&document.reviewContext.claimConfirmationPending!==true&&document.reviewContext.sourceKey===upstream.sourceKey));
  const patch=changes=>setState(value=>({...value,...changes}));
  const patchCase=(key,value)=>setState(previous=>({...previous,case:{...previous.case,[key]:value}}));
  const patchMaterial=(id,changes)=>setState(previous=>({...previous,materials:{...previous.materials,[id]:{...previous.materials[id],...changes}}}));
  const checkValue=row=>state.checks[row.candidate_id]||{issue:row.issue||row.kind,kinds:row.suggested_kinds.filter(kind=>(upstream.materialTypes||kinds).includes(kind)),
    facts:Object.fromEntries(Object.entries(row.factCandidates||{}).filter(([,values])=>setOf(values).length===1).map(([key,values])=>[key,values[0]]))};
  const patchCheck=(row,changes)=>{setEditing(true);setState(previous=>({...previous,checks:{...previous.checks,[row.candidate_id]:{...checkValue(row),...changes}}}));};
  const patchLegal=changes=>setState(previous=>({...previous,legal:{...previous.legal,...changes}}));
  const materialTypes=upstream.materialTypes||kinds;
  const compatibleSpecialties=(specialties,template,stage)=>Object.fromEntries(Object.entries(specialties).map(([id,value])=>{
    const option=setOf(upstream.specialtyOptions).find(row=>row.kind===value.kind);
    return [id,option&&(!option.template||option.template===template)&&(!option.stage||option.stage===stage)?value:{...value,approved:false,requested:false}];
  }));
  const changeTemplate=template=>patch({template,specialties:compatibleSpecialties(state.specialties,template,state.stage)});
  const changeStage=stage=>patch({stage,specialties:compatibleSpecialties(state.specialties,state.template,stage),...(stage==='first_instance'?{}:{checks:Object.fromEntries(Object.entries(state.checks).map(([id,value])=>[id,{...value,procedureSourceIds:[]}]))})});
  const blockedNumbers=new Set([...upstream.materials.filter(row=>state.materials[row.id]?.ownCase!==false).flatMap(row=>row.numbers),
    ...['caseNumber','originalNumber','arbitrationNumber'].flatMap(key=>[state.caseDetails?.[key],...setOf(upstream.caseDetailsCandidates?.[key]).filter(row=>row.blockId).map(row=>row.value)])].filter(Boolean).map(caseNumber));
  const externalNumbers=upstream.caseNumbers.filter(number=>!blockedNumbers.has(caseNumber(number)));
  const approved=Object.values(state.checks).filter(row=>row.approved);
  const mappedFragments=new Set(upstream.checks.filter(row=>row.claim).map(row=>row.fragment_id));
  const visibleChecks=upstream.checks.filter(row=>row.claim||!mappedFragments.has(row.fragment_id)||state.checks[row.candidate_id]?.approved);
  const procedureSources=state.stage==='first_instance'?setOf(upstream.procedureSources).filter(row=>filingKinds.includes(row.kind)):[];
  const invalid=approved.some(row=>!row.issue?.trim()||(setOf(row.procedureSourceIds).length?
    !row.matter?.trim()||!state.case.plaintiff?.trim()||!state.case.defendant?.trim()||!['原告','被告'].includes(state.case.side)||row.procedureSourceIds.length>10||row.procedureSourceIds.some(id=>!procedureSources.some(source=>source.id===id)):
    !row.kinds?.length||(row.first||row.last)&&(!row.first||!row.last||row.first>row.last)||row.completePeriod&&(!row.evidenceId||!row.account||!row.channel||!row.first||!row.last)||row.eventKind&&(!row.matter||!Object.values(row.facts||{}).some(Boolean))));
  const invalidFact=upstream.checks.some(row=>state.checks[row.candidate_id]?.approved&&Object.values(state.checks[row.candidate_id].facts||{}).some(value=>value.trim()&&!row.statement.includes(value.trim())));
  const referenceOnly=['historical','opponent'].includes(state.caseDetails?.documentPurpose);
  async function save(event,settingsOnly=false){
    event.preventDefault();if(saving)return;setError('');setSaving(true);
    try{
      const prior=document.reviewContext;
      const permissionsCurrent=prior?.modelTransfer!==false&&prior?.legal?.statutes===true&&prior?.legal?.guidingCases===true;
      if(settingsOnly&&prior?.confirmed&&prior.sourceKey===upstream.sourceKey&&permissionsCurrent&&JSON.stringify(state)===baseline.current){setEditing(prior.claimConfirmationPending===true);onStage(3);return;}
      // 用户确认核验设置时启用三项默认许可，已生成主张的最终批准继续使用其现有许可。
      const configured=settingsOnly?{...state,modelTransfer:true,legal:{...state.legal,statutes:true,guidingCases:true}}:state;
      const selected=referenceOnly?{...configured,checks:Object.fromEntries(Object.entries(state.checks).map(([key,value])=>[key,{...value,approved:false}])),
      specialties:Object.fromEntries(Object.entries(state.specialties).map(([key,value])=>[key,{...value,requested:false,approved:false}]))}:configured;
      const savedState={...selected,legal:{...selected.legal,externalCases:setOf(selected.legal.externalCases).filter(number=>!blockedNumbers.has(caseNumber(number)))}};
      await (settingsOnly?onApplySettings:onSave)(document.id,{...savedState,confirmed:true});
      baseline.current=JSON.stringify(savedState);setState(savedState);onDraftChange?.(document.id,false);setEditing(false);}
    catch(issue){setError(issue.message||String(issue));}
    finally{setSaving(false);}
  }
  if(stage===3)return <form className="claim-preparation-form" onSubmit={save}><ClaimPreparation record={record} document={document} upstream={upstream} checks={referenceOnly?[]:visibleChecks} selected={selectedCandidate} setSelected={setSelectedCandidate} checkValue={checkValue} renderCheck={row=><CheckConfirmation key={row.candidate_id} expanded row={row} value={checkValue(row)} materials={state.materials} materialRows={upstream.materials} materialTypes={materialTypes} procedureSources={procedureSources} onChange={changes=>patchCheck(row,changes)}/>} documents={documents} onDocumentPick={onDocumentPick} busy={busy} saving={saving} error={error} invalid={!state.documentType||!referenceOnly&&(state.case.side==='待确认'||invalid||invalidFact)} editing={editing} onContinue={onContinue} onSettings={()=>onStage(2)} screening={screening} onClaimPage={referenceOnly?null:onClaimPage} onClaimEdit={referenceOnly?null:onClaimEdit} onClaimRecheck={referenceOnly?null:onClaimRecheck} reviewer={reviewer} hasNextDocument={hasNextDocument}/></form>;
  if(!editing)return <section className="review-setup settings-saved"><div className="settings-saved-content"><h3>核验信息已确认</h3>
    <p>{state.documentType} · {state.case.side} · {state.case.type||'案由待核'}</p>
    {referenceOnly&&<p className="muted">该文书仅作为本案专项对照来源。</p>}
    <p className="muted">{state.scope==='full'?'全文核验':state.scope==='facts'?'事实、证据及法律依据':'诉讼请求或答辩请求'} · {state.eventDate||'未指定事实日期'} · {upstream.approvedChecks?.length||0} 项已绑定检查</p>
    {!!upstream.unmappedApprovals?.length&&<p className="warn">{upstream.unmappedApprovals.length} 项检查仍待重新确认。</p>}
    {setOf(upstream.specialtyStatus).filter(row=>row.state!=='NOT_REQUESTED').map(row=><p key={row.id} className={row.state==='BOUND'?'ok':'warn'}>{setOf(upstream.specialtyOptions).find(option=>option.kind===row.kind)?.label||'专项核验'} · {row.state==='BOUND'?'已确认，等待实际核验':reviewDisplayMessage(row.reason)||'待确认'}</p>)}
    {activity}</div><div className="settings-actions"><Button type="button" onClick={()=>setEditing(true)}>调整核验信息</Button><Button primary onClick={()=>onStage(3)}>查看拆解结果与主张确认</Button></div>
  </section>;
  return <form className="review-setup settings-form" onSubmit={event=>save(event,true)}>
    <div className="settings-body"><div className="settings-columns"><div className="settings-main">
    {!!upstream.unmappedApprovals?.length&&<p className="warn">{upstream.unmappedApprovals.length} 项已选检查因原文、范围或条件变化未能绑定当前文书，请重新确认。</p>}
    <h3>本文书核验设置</h3>
    <div className="field-grid">{select('文书类型',state.documentType,[['','请选择'],...options(documentTypes)],documentType=>patch({documentType}))}
      {select('当前文件用途',state.caseDetails.documentPurpose||'review',[['review','本次待核文书'],['historical','历史文书（仅供对照）'],['opponent','对方文书（仅供对照）']],documentPurpose=>patch({caseDetails:{...state.caseDetails,documentPurpose}}))}
      <TemplateSelect value={state.template} suggested={upstream.suggestedTemplate} onChange={changeTemplate}/>
      {select('核验范围',state.scope,[['full','全文核验'],['facts','事实、证据及法律依据'],['requests','诉讼请求或答辩请求']],scope=>patch({scope}))}
      {(!record.side||record.side==='待确认'||state.case.side==='待确认')&&!referenceOnly&&select('确认我方归属',state.case.side,options(sides),side=>patchCase('side',side))}
      {field('法条适用的事实日期（选填）',state.eventDate,eventDate=>patch({eventDate}),{type:'date'})}
    </div>
    <CaseDetails value={state.caseDetails} candidates={upstream.caseDetailsCandidates} stage={state.stage} onChange={caseDetails=>patch({caseDetails})}/>
    {upstream.sections&&<details className="preparation-details"><summary>文书结构识别结果</summary><p className="muted">当事人 {upstream.sections.metadata} · 请求 {upstream.sections.request} · 事实 {upstream.sections.fact} · 法律 {upstream.sections.legal} · 证据 {upstream.sections.exhibit} · 未归类 {upstream.sections.general}</p></details>}
    {upstream.decomposition?.stages?.D3!=='UNAVAILABLE'&&<ElementChecklist documentType={state.documentType} counts={upstream.elementCounts}/>}
    {!!upstream.dates.length&&<details className="preparation-details"><summary>查看日期候选（{upstream.dates.length}）</summary>{upstream.dates.map((row,index)=><div className="preparation-unit" key={index}><b>{row.value} · {businessLabel(row.source,'原文候选')}</b><p>{row.quote}</p><Button type="button" onClick={()=>patch({eventDate:row.value})}>选为事实日期</Button></div>)}</details>}
    {!!upstream.materials.length&&<details className="preparation-details"><summary>确认材料类型及来源范围（{upstream.materials.length}）</summary>
      {upstream.materials.map(row=><MaterialConfirmation key={row.id} row={row} value={state.materials[row.id]} materialTypes={materialTypes} onChange={changes=>patchMaterial(row.id,changes)}/>)}</details>}
    {!!externalNumbers.length&&<details className="preparation-details"><summary>引用案例查询（{externalNumbers.length}）</summary>
      {externalNumbers.map(number=><label className="setup-checkbox" key={number}><input type="checkbox" checked={setOf(state.legal.externalCases).includes(number)} onChange={event=>patchLegal({externalCases:event.target.checked?[...setOf(state.legal.externalCases),number]:setOf(state.legal.externalCases).filter(item=>item!==number)})}/>{number}</label>)}
    </details>}
    {!referenceOnly&&<SpecialtySetup state={state} upstream={upstream} reviewItems={reviewItems} onChange={specialties=>patch({specialties})}/>}
    </div><aside className="settings-aside"><div className="setup-inherited"><div className="between"><h3>案件背景</h3><span className="muted">已带入建案信息</span></div>
      <dl><div><dt>案由</dt><dd>{state.case.type||'待识别'}</dd></div><div><dt>办理阶段</dt><dd>{stages.find(([key])=>key===state.stage)?.[1]||'待确认'}</dd></div><div><dt>我方归属</dt><dd>{state.case.side}</dd></div>{state.case.plaintiff&&<div><dt>原告或申请人</dt><dd>{state.case.plaintiff}</dd></div>}{state.case.defendant&&<div><dt>被告或被申请人</dt><dd>{state.case.defendant}</dd></div>}{state.case.court&&<div><dt>法院或仲裁机构</dt><dd>{state.case.court}</dd></div>}</dl>
      <details className="setup-context-edit"><summary>按本文书调整案件背景（选填）</summary><div className="field-grid">
        {record.side&&record.side!=='待确认'&&state.case.side!=='待确认'&&select('我方归属',state.case.side,options(sides),side=>patchCase('side',side))}
        {select('核验阶段',state.stage,stages,changeStage)}
        {caseFields.map(([key,label])=><div key={key}>{field(label,state.case[key],value=>{patchCase(key,value);if(key==='type')changeTemplate(templateFor(value));},{maxLength:500})}</div>)}
      </div></details>
    </div>
    {activity}</aside></div></div><footer className="settings-actions">
    {!referenceOnly&&invalidFact&&<p className="warn" role="status">已填写的事实未能在对应检查项原文中找到，请更正或清空该字段。</p>}
    {error&&<p role="alert" className="warn">{reviewDisplayMessage(error)}</p>}
    <Button type="submit" primary disabled={busy||saving||!state.documentType||!referenceOnly&&state.case.side==='待确认'}>{saving?'正在应用核验设置…':'确认设置，生成主张'}</Button></footer>
  </form>;
}
