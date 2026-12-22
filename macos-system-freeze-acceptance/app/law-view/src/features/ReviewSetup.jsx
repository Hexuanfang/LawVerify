import {useEffect,useRef,useState} from 'react';
import {Button,Icon} from '../components/ui.jsx';
import {businessLabel,reviewDisplayMessage} from '../lib/harness.js';
import {caseSideLabel,caseStageLabel} from '../lib/case-documents.js';
import {defaultServicePermissions} from '../lib/service-permissions.js';
import {approvalIdentity,approvalStorageKey,readApprovalDraft,saveApprovalDraft,approvalEntry,approvalRowIdentity,boundCheckChoice,currentCheckChoice,approvalIssue,finalizeClaimChoices,canApproveClaim,claimApprovalBindings,editedApprovalChoice} from '../lib/claim-approval.js';
import {ClaimPreparation} from './ClaimPreparation.jsx';
import elementProfile from '../data/doc-element-profile.json';
import {CaseDetails, SpecialtySetup, TemplateSelect, templateFor} from './SpecialtySetup.jsx';
import './review-setup-summary.css';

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
  return defaultServicePermissions({sourceKey:upstream.sourceKey,confirmed:false,
    case:{...caseInfo,side:prior.case?.side||[record.side,previous.case?.side,upstream.case?.side].find(value=>value&&value!=='待确认')||'待确认'},
    template:prior.template||templateFor(caseInfo.type),caseDetails,
    documentType:prior.documentType||(documentTypes.includes(document.documentType)?document.documentType:upstream.documentType)||previous.documentType||'',
    stage:prior.stage||stages.find(([,label])=>record.stage===label)?.[0]||upstream.suggestedStage||upstream.stage||'first_instance',scope:prior.scope||previous.scope||'full',eventDate:prior.eventDate||'',
    materials:Object.fromEntries(upstream.materials.map(row=>[row.id,prior.materials?.[row.id]||{kind:row.kind,...row.fields,...Object.fromEntries(sourceFields.map(([key])=>[key,uniqueValue(row.metadataCandidates?.[key])||(!setOf(row.metadataCandidates?.[key]).length?row.fields?.[key]||'':'')])),
      evidenceNo:uniqueValue(row.metadataCandidates?.evidenceNo),proofPurpose:uniqueValue(row.metadataCandidates?.proofPurpose)}])),
    modelTransfer:true,legal:prior.legal||{statutes:true,guidingCases:true,externalCases:[]},
    checks:Object.fromEntries(Object.entries(prior.checks||{}).filter(([id,value])=>{
      const row=upstream.checks.find(candidate=>candidate.candidate_id===id);
      return !row||currentCheckChoice(row,value);
    })),
    specialties:prior.specialties||Object.fromEntries(Object.entries(previous.specialties||{}).map(([id,value])=>[id,{...value,approved:false}]))});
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
  return <details open={expanded||undefined} className="review-setup-row"><summary>专项检查配置{value.approved?' · 已选择':''}</summary>
    {(row.amounts.length>0||row.dates.length>0||row.identifiers.length>0||row.rates?.length>0)&&<p className="muted">识别 {([...row.amounts,...row.dates,...row.identifiers,...(row.rates||[])]).join('、')}</p>}
    {!!row.calculationFields?.length&&<p className="muted">复算字段候选 {row.calculationFields.map(value=>businessLabel(value,'其他字段')).join('、')}</p>}
    {row.claim&&<p className="muted">独立主张 · {businessLabel(row.claim.speaker,'归属待确认')} · {row.claim.polarity==='NEGATE'?'否定陈述':row.claim.modality==='CONDITIONAL'?'附条件陈述':'原文陈述'}</p>}
    <label className="setup-checkbox"><input type="checkbox" checked={value.approved===true} onChange={event=>onChange({approved:event.target.checked,anchors:row.anchors,...(row.claim?{claimBinding:row.claim.binding}:{})})}/>启用专项检查及必要来源要求</label>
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
      <label className="setup-checkbox"><input type="checkbox" checked={value.caseSearch===true} onChange={event=>onChange({caseSearch:event.target.checked,caseSearchAuthorized:event.target.checked})}/>按本争点研究正反类案</label>
      {value.caseSearch&&<p className="muted">类案查询需要已核事实、适用规则及已审定的公开检索词。缺少这些条件时保留待核。</p>}
      </>}
      {missing&&<p className="warn">请补齐批准项的必要信息。</p>}
    </>}
  </details>;
}

export function ReviewSetup({record,document,selectedClaimId,upstream,reviewItems=[],onSave,onApplySettings,online,busy,stage=2,onStage,onContinue,onDraftChange,screening,onClaimPage,onClaimEdit,onClaimRecheck,reviewer,activity}){
  const [state,setState]=useState(()=>initialContext(record,document,upstream));
  const baseline=useRef(JSON.stringify(state));
  const draftIdentity=approvalIdentity(record,document,upstream),draftKey=approvalStorageKey(record.id,document.id);
  const pending=document.reviewContext?.claimConfirmationPending===true&&document.reviewContext.sourceKey===upstream.sourceKey;
  const [draft,setDraft]=useState(()=>pending?readApprovalDraft(localStorage,draftKey,draftIdentity,document):{identity:draftIdentity,entries:{},lastSelected:null});
  const materialDetails=useRef(null);
  useEffect(()=>{onDraftChange?.(document.id,JSON.stringify(state)!==baseline.current);},[state,document.id,onDraftChange]);
  useEffect(()=>()=>onDraftChange?.(document.id,false),[document.id]);
  const [error,setError]=useState(''),[saving,setSaving]=useState(false),[selectedCandidate,setSelectedCandidate]=useState(()=>pending?draft.lastSelected||selectedClaimId:selectedClaimId||null);
  const [editing,setEditing]=useState(()=>!(document.reviewContext?.confirmed&&document.reviewContext.claimConfirmationPending!==true&&document.reviewContext.sourceKey===upstream.sourceKey));
  const patch=changes=>setState(value=>({...value,...changes}));
  const patchCase=(key,value)=>setState(previous=>({...previous,case:{...previous.case,[key]:value}}));
  const patchMaterial=(id,changes)=>setState(previous=>({...previous,materials:{...previous.materials,[id]:{...previous.materials[id],...changes}}}));
  const checkValue=row=>approvalEntry(draft,row)?.choice||editedApprovalChoice(document,upstream,row)||currentCheckChoice(row,state.checks[row.candidate_id])||currentCheckChoice(row,document.reviewContext?.sourceKey===upstream.sourceKey?document.reviewContext?.checks?.[row.candidate_id]:null)||{issue:row.issue||row.kind,kinds:setOf(row.suggested_kinds).filter(kind=>(upstream.materialTypes||kinds).includes(kind)),
    facts:Object.fromEntries(Object.entries(row.factCandidates||{}).filter(([,values])=>setOf(values).length===1).map(([key,values])=>[key,values[0]]))};
  function persistDraft(update){
    try{const next=saveApprovalDraft(localStorage,draftKey,draftIdentity,update,document);setDraft(next);setError('');return true;}
    catch(issue){setError('办理草稿保存失败，请重试。'+(issue.message||''));return false;}
  }
  function persistEntry(row,decision,choice){
    return persistDraft(previous=>({...previous,lastSelected:row.candidate_id,entries:{...previous.entries,[row.candidate_id]:{binding:approvalRowIdentity(row),decision,choice}}}));
  }
  const patchCheck=(row,changes)=>{if(!pending)return;setSelectedCandidate(row.candidate_id);persistEntry(row,'editing',boundCheckChoice(row,{...checkValue(row),...changes}));};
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
  const validation={materialTypes,caseInfo:state.case,procedureSources};
  const finalizing=useRef(false);
  const invalidFact=upstream.checks.some(row=>state.checks[row.candidate_id]?.approved&&Object.values(state.checks[row.candidate_id].facts||{}).some(value=>typeof value==='string'&&value.trim()&&!row.statement.includes(value.trim())));
  const referenceOnly=['historical','opponent'].includes(state.caseDetails?.documentPurpose);
  const pendingMaterials=upstream.materials.filter(row=>state.materials[row.id]?.kind==='未分类').length;
  const settingsDirty=JSON.stringify(state)!==baseline.current;
  function remember(id){setSelectedCandidate(id);if(pending)persistDraft(previous=>({...previous,lastSelected:id}));}
  function decide(row,decision){
    if(!pending||busy||saving||settingsDirty||!canApproveClaim(row))return false;
    const choice=boundCheckChoice(row,{...checkValue(row),...(decision==='deferred'?{approved:false}:{})});
    if(decision==='approved'){
      const issue=approvalIssue(row,choice,validation);
      if(issue){setError(issue);return false;}
    }
    return persistEntry(row,decision,choice);
  }
  async function finalize(rows,effectiveDraft=draft){
    if(!pending||saving||busy||settingsDirty||finalizing.current)return false;
    finalizing.current=true;
    setSaving(true);setError('');
    try{
      const latest=readApprovalDraft(localStorage,draftKey,draftIdentity,document);
      if(JSON.stringify(latest.entries)!==JSON.stringify(draft.entries)||JSON.stringify(latest.specialties)!==JSON.stringify(draft.specialties)){setDraft(latest);throw new Error('当前批准草稿已更新，请核对后再次提交。');}
      const checks=referenceOnly?Object.fromEntries(Object.entries(state.checks).map(([id,value])=>[id,{...value,approved:false}])):finalizeClaimChoices(rows,effectiveDraft,validation);
      const specialties=referenceOnly?Object.fromEntries(Object.entries(state.specialties).map(([id,value])=>[id,{...value,requested:false,approved:false}])):draft.specialties||state.specialties;
      const configured=defaultServicePermissions({...state,checks,specialties,claimApproval:claimApprovalBindings(rows,effectiveDraft),claimEditApprovalRevision:document.claimEdits?.revision||0,legal:{...state.legal,externalCases:setOf(state.legal.externalCases).filter(number=>!blockedNumbers.has(caseNumber(number)))}});
      await onSave(document.id,{...configured,confirmed:true});
      try{if(JSON.parse(localStorage.getItem(draftKey)||'null')?.identity===draftIdentity)localStorage.removeItem(draftKey);}catch{/* 正式配置已保存，旧草稿绑定不再适用。 */}
      onDraftChange?.(document.id,false);return true;
    }catch(issue){setError(issue.message||String(issue));return false;}finally{finalizing.current=false;setSaving(false);}
  }
  function openMaterialSettings(){
    if(materialDetails.current){const advanced=materialDetails.current.closest('.plan-advanced');if(advanced)advanced.open=true;materialDetails.current.open=true;materialDetails.current.scrollIntoView({block:'nearest'});materialDetails.current.querySelector('summary')?.focus();}
  }
  async function save(event,force=false){
    event?.preventDefault();if(saving)return;setError('');setSaving(true);
    try{
      const prior=document.reviewContext;
      const permissionsCurrent=defaultServicePermissions(prior)===prior;
      if(!force&&prior?.confirmed&&prior.sourceKey===upstream.sourceKey&&permissionsCurrent&&JSON.stringify(state)===baseline.current){setEditing(prior.claimConfirmationPending===true);onStage(3);return;}
      const configured=defaultServicePermissions(state);
      const selected=referenceOnly?{...configured,checks:Object.fromEntries(Object.entries(state.checks).map(([key,value])=>[key,{...value,approved:false}])),
      specialties:Object.fromEntries(Object.entries(state.specialties).map(([key,value])=>[key,{...value,requested:false,approved:false}]))}:configured;
      const savedState={...selected,legal:{...selected.legal,externalCases:setOf(selected.legal.externalCases).filter(number=>!blockedNumbers.has(caseNumber(number)))}};
      await onApplySettings(document.id,{...savedState,confirmed:true});
      baseline.current=JSON.stringify(savedState);setState(savedState);onDraftChange?.(document.id,false);setEditing(false);}
    catch(issue){setError(issue.message||String(issue));}
    finally{setSaving(false);}
  }
  if(stage===3&&settingsDirty)return <section className="workflow-empty"><h2>方案有待保存的调整</h2><p>先确认当前方案，使用新的准备结果继续批准主张。</p><Button primary onClick={()=>onStage(2)}>返回核验方案</Button></section>;
  if(stage===3)return <form className="claim-preparation-form" onSubmit={event=>event.preventDefault()}><ClaimPreparation record={record} document={document} upstream={upstream} checks={referenceOnly?[]:visibleChecks} selected={selectedCandidate} setSelected={remember} checkValue={checkValue} draft={draft} pending={pending} referenceOnly={referenceOnly} onDecide={decide} onFinalize={finalize} onReopen={()=>save(null,true)} choiceIssue={row=>approvalIssue(row,boundCheckChoice(row,checkValue(row)),validation)} renderCheck={row=><CheckConfirmation key={row.candidate_id} row={row} value={checkValue(row)} materials={state.materials} materialRows={upstream.materials} materialTypes={materialTypes} procedureSources={procedureSources} onChange={changes=>patchCheck(row,changes)}/>} renderChoiceEditor={(row,value,onChange)=><CheckConfirmation row={row} value={value} materials={state.materials} materialRows={upstream.materials} materialTypes={materialTypes} procedureSources={procedureSources} onChange={onChange} expanded/>} validateChoice={(row,value)=>approvalIssue(row,boundCheckChoice(row,value),validation)} renderSpecialties={setOf(upstream.specialtyOptions).some(option=>(!option.template||option.template===state.template)&&(!option.stage||option.stage===state.stage))?(rows,effectiveDraft)=><SpecialtySetup state={{...state,checks:Object.fromEntries(rows.filter(row=>approvalEntry(effectiveDraft,row)?.decision==='approved'&&approvalEntry(effectiveDraft,row)?.choice?.approved).map(row=>[row.candidate_id,approvalEntry(effectiveDraft,row).choice])),specialties:draft.specialties||state.specialties}} upstream={{...upstream,checks:rows}} reviewItems={reviewItems} onChange={specialties=>persistDraft(previous=>({...previous,specialties}))}/>:null} busy={busy} saving={saving} error={error} onContinue={onContinue} onSettings={()=>onStage(2)} screening={screening} onClaimPage={referenceOnly?null:onClaimPage} onClaimEdit={referenceOnly?null:onClaimEdit} onClaimRecheck={referenceOnly?null:onClaimRecheck} reviewer={reviewer}/></form>;
  const previewRows=referenceOnly?[]:visibleChecks.slice(0,6);
  const scopeLabel=state.scope==='full'?'全文核验':state.scope==='facts'?'事实、证据及法律依据':'诉讼请求或答辩请求';
  const preview=<section className="plan-claim-preview"><header className="between"><div><h3>待核主张</h3><p>{referenceOnly?'当前仅作专项对照。':upstream.decomposition?`${upstream.decomposition.mappedCount??0} 项已关联原文 · ${upstream.decomposition.unresolvedCount??0} 处待解析`:`当前准备预览 ${visibleChecks.length} 项候选`}</p></div></header>
    {previewRows.length>0?<div className="plan-preview-list">{previewRows.map(row=><article key={row.candidate_id}><small>{businessLabel(row.kind,'文书内容')}</small><b title={row.statement}>{row.statement}</b></article>)}</div>:<p className="empty">{referenceOnly?'无需批准本份文书的核验主张。':'当前准备结果暂无可显示的主张，确认方案后读取实际拆解结果。'}</p>}
  </section>;
  if(!editing)return <section className="review-setup settings-saved"><div className="settings-saved-content"><div className="plan-card"><div className="between"><h3>当前核验方案</h3><span className="workflow-tag success">已确认</span></div><div className="plan-saved-grid"><div><small>案由</small><b>{state.case.type||'待识别'}</b></div><div><small>文书类型</small><b>{state.documentType}</b></div><div><small>程序阶段</small><b>{caseStageLabel(state.stage)}</b></div><div><small>我方归属</small><b>{caseSideLabel(state.case.side)}</b></div><div><small>事实日期</small><b>{state.eventDate||'未指定'}</b></div><div><small>核验范围</small><b>{scopeLabel}</b></div></div>{referenceOnly&&<p className="muted">该文书仅作为本案专项对照来源。</p>}{!!upstream.unmappedApprovals?.length&&<p className="warn">{upstream.unmappedApprovals.length} 项检查仍待重新确认。</p>}{setOf(upstream.specialtyStatus).filter(row=>row.state!=='NOT_REQUESTED').map(row=><p key={row.id} className={row.state==='BOUND'?'ok':'warn'}>{setOf(upstream.specialtyOptions).find(option=>option.kind===row.kind)?.label||'专项核验'} · {row.state==='BOUND'?'已确认，等待实际核验':reviewDisplayMessage(row.reason)||'待确认'}</p>)}</div>{preview}{activity}</div><div className="settings-actions"><Button type="button" onClick={()=>setEditing(true)}>调整核验方案</Button><Button primary onClick={()=>onStage(3)}>查看主张批准</Button></div></section>;
  return <form className="review-setup settings-form plan-settings" onSubmit={save}>
    <div className="settings-body"><div className="settings-columns"><div className="settings-main">
      <section className="plan-card"><header className="between"><div><h3>系统推荐方案</h3><p className="muted">确认本文书的关键设置，专项要求可按需调整。</p></div><span className="workflow-tag">待确认</span></header>
        {!online&&<p className="muted">当前可使用本机资料和已保存结果。在线服务需有效登录。</p>}
        {!!upstream.unmappedApprovals?.length&&<p className="warn">{upstream.unmappedApprovals.length} 项已选检查因原文、范围或条件变化未能绑定当前文书，请重新确认。</p>}
        <div className="field-grid plan-fields">
          {field('案由',state.case.type,value=>{patchCase('type',value);changeTemplate(templateFor(value));},{maxLength:500})}
          {select('文书类型',state.documentType,[['','请选择'],...options(documentTypes)],documentType=>patch({documentType}))}
          {select('核验阶段',state.stage,stages,changeStage)}
          {select('确认我方归属',state.case.side,options(sides),side=>patchCase('side',side))}
          {field('法条适用的事实日期（选填）',state.eventDate,eventDate=>patch({eventDate}),{type:'date'})}
          {select('核验范围',state.scope,[['full','全文核验'],['facts','事实、证据及法律依据'],['requests','诉讼请求或答辩请求']],scope=>patch({scope}))}
        </div>
        <details className="plan-advanced"><summary>检查项与专项设置 <span>{approved.length} 项已选检查</span><Icon name="down" size={15}/></summary><div className="plan-advanced-body">
          <TemplateSelect value={state.template} suggested={upstream.suggestedTemplate} onChange={changeTemplate}/>
          <CaseDetails value={state.caseDetails} candidates={upstream.caseDetailsCandidates} stage={state.stage} onChange={caseDetails=>patch({caseDetails})}/>
          {upstream.sections&&<details className="preparation-details"><summary>文书结构识别结果</summary><p className="muted">当事人 {upstream.sections.metadata} · 请求 {upstream.sections.request} · 事实 {upstream.sections.fact} · 法律 {upstream.sections.legal} · 证据 {upstream.sections.exhibit} · 未归类 {upstream.sections.general}</p></details>}
          {upstream.decomposition?.stages?.D3!=='UNAVAILABLE'&&<ElementChecklist documentType={state.documentType} counts={upstream.elementCounts}/>}
          {!!upstream.dates.length&&<details className="preparation-details"><summary>查看日期候选（{upstream.dates.length}）</summary>{upstream.dates.map((row,index)=><div className="preparation-unit" key={index}><b>{row.value} · {businessLabel(row.source,'原文候选')}</b><p>{row.quote}</p><Button type="button" onClick={()=>patch({eventDate:row.value})}>选为事实日期</Button></div>)}</details>}
          {!!upstream.materials.length&&<details ref={materialDetails} className="preparation-details"><summary>确认材料类型及来源范围（{upstream.materials.length}）</summary>{upstream.materials.map(row=><MaterialConfirmation key={row.id} row={row} value={state.materials[row.id]} materialTypes={materialTypes} onChange={changes=>patchMaterial(row.id,changes)}/>)}</details>}
          {!!externalNumbers.length&&<details className="preparation-details"><summary>引用案例核验范围（{externalNumbers.length}）</summary>{externalNumbers.map(number=><label className="setup-checkbox" key={number}><input type="checkbox" checked={setOf(state.legal.externalCases).includes(number)} onChange={event=>patchLegal({externalCases:event.target.checked?[...setOf(state.legal.externalCases),number]:setOf(state.legal.externalCases).filter(item=>item!==number)})}/>{number}</label>)}</details>}
          {!referenceOnly&&<SpecialtySetup state={state} upstream={upstream} reviewItems={reviewItems} onChange={specialties=>patch({specialties})}/>}
        </div></details>
      </section>
    </div><aside className="settings-aside"><section className="plan-card plan-summary"><h3>方案摘要</h3><dl><div><dt>当前工作稿</dt><dd>{document.name||document.title}</dd></div><div><dt>证据范围</dt><dd>{upstream.materials.length} 份候选来源{pendingMaterials>0&&<button type="button" className="link" onClick={openMaterialSettings}> · {pendingMaterials} 份待分类</button>}</dd></div><div><dt>核验范围</dt><dd>{scopeLabel}</dd></div><div><dt>主张准备</dt><dd>{upstream.decomposition?`${upstream.decomposition.mappedCount??0} 项已映射`: `${visibleChecks.length} 项候选`}</dd></div></dl>
      {select('当前文件用途',state.caseDetails.documentPurpose||'review',[['review','本次待核文书'],['historical','历史文书（仅供对照）'],['opponent','对方文书（仅供对照）']],documentPurpose=>patch({caseDetails:{...state.caseDetails,documentPurpose}}))}
      <details className="setup-context-edit"><summary>案件背景及例外信息</summary><div className="field-grid">{caseFields.filter(([key])=>key!=='type').map(([key,label])=><div key={key}>{field(label,state.case[key],value=>patchCase(key,value),{maxLength:500})}</div>)}</div></details>
      {state.case.plaintiff&&<p className="muted">{state.case.plaintiff}{state.case.defendant?` · ${state.case.defendant}`:''}</p>}
    </section></aside>{preview}{activity&&<div className="plan-activity">{activity}</div>}</div></div><footer className="settings-actions"><div className="plan-footer-label"><b>{document.reviewContext?.confirmed&&document.reviewContext.sourceKey===upstream.sourceKey?'当前方案已生成候选':'当前方案待确认'}</b><small>下一步为同屏逐项批准主张</small></div><div className="plan-footer-action">{!referenceOnly&&invalidFact&&<p className="warn" role="status">已填写的事实未能在对应检查项原文中找到，请更正或清空该字段。</p>}{error&&<p role="alert" className="warn">{reviewDisplayMessage(error)}</p>}<Button type="submit" primary disabled={busy||saving||!state.documentType||!referenceOnly&&state.case.side==='待确认'}>{saving?'正在应用核验方案…':'确认方案，核对主张'} <Icon name="right"/></Button></div></footer>
  </form>;
}
