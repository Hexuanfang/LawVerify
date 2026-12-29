import {useEffect,useRef,useState} from 'react';
import {Button,Icon} from '../components/ui.jsx';
import {DateInput} from '../components/DateInput.jsx';
import {displayDate} from '../lib/date-input.js';
import {reviewDisplayMessage} from '../lib/harness.js';
import {defaultServicePermissions} from '../lib/service-permissions.js';
import {evidenceDocumentType,planCaseNumber,planDocumentType} from '../lib/document-plan.js';
import {sourcePosition,approvalIdentity,approvalStorageKey,readApprovalDraft,restoreApprovalDraft,approvalEntry,boundCheckChoice,currentCheckChoice,approvalIssue,approvalDecisionEntry,selectedBatchEntries,approvePendingGroups,effectiveApprovalDraft,finalizeClaimChoices,canApproveClaim,claimApprovalBindings,originalApprovalBindings,editedApprovalChoice,groupClaimRows,approvalGroupMembers,approvalGroupTotals,subjectRegistration} from '../lib/claim-approval.js';
import {nativeAvailable,workspace} from '../lib/native.js';
import {ClaimPreparation} from './ClaimPreparation.jsx';
import {calculationLabels,saleConfigurations,saveSale,removeSale} from '../lib/sale-balance.js';
import {bindComparison} from '../lib/appeal.js';
import {bindArbitration} from '../lib/arbitration.js';
import {bindLegal,draftCitation,legalLabels} from '../lib/legal-specialties.js';
import {PlanMetadata} from './PlanMetadata.jsx';
import './review-setup-summary.css';

const documentTypes=[['民事起诉状','民事起诉状'],['答辩状','民事答辩状'],['代理词','代理意见'],['上诉状','上诉状'],
  ['证据清单','证据清单'],['质证意见','质证意见'],['仲裁申请书','仲裁申请书'],['仲裁答辩书','仲裁答辩书'],['仲裁反请求申请书','仲裁反请求申请书'],['其他文书','其他文书']];
const caseTypes=['买卖合同纠纷','民间借贷纠纷','服务合同纠纷'];
const reviewScopes=[['full','全部事实、证据及法律依据'],['facts_evidence','事实与证据'],['facts_amounts','事实、金额及期限']];
const legacyScopes={facts:'事实、证据及法律依据',requests:'诉讼请求或答辩请求'};
const kinds=['未分类','民事判决书','民事裁定书','送达回证','借款合同','买卖合同','合同','补充协议','银行回单','银行流水','放款及还款流水','货款分配流水','合同对账单','送货单','交付记录','签收单','验收单','发票','仲裁协议','仲裁通知','法条','案例'];
const filingKinds=['民事起诉状','民事答辩状','民事反诉状','证据清单'];
const sourceFields=[['subject','主体'],['matter','交易事项或编号'],['account','账户'],['channel','渠道']];
const caseFields=[['type','案由'],['plaintiff','原告或申请人'],['defendant','被告或被申请人'],['court','法院或仲裁机构'],['document_roles','文书中的当事人角色'],['range','核验说明']];
const stages=[['first_instance','民事一审'],['second_instance','民事二审'],['final_award','商事仲裁']];
const sides=['原告','被告','上诉人','被上诉人','申请人','被申请人'];
const select=(label,value,options,onChange)=><label className="field">{label}<select aria-label={label} value={value} onChange={event=>onChange(event.target.value)}>{options.map(([key,name])=><option key={key} value={key}>{name}</option>)}</select></label>;
const options=values=>values.map(value=>[value,value]);
const setOf=value=>Array.isArray(value)?value:[];
const caseNumber=value=>value.normalize('NFKC').replace(/\s/g,'');
const uniqueValue=rows=>{const values=[...new Set(setOf(rows).map(row=>row.value).filter(Boolean))];return values.length===1?values[0]:'';};
const templateFor=cause=>cause?.includes('买卖合同')?'sale':/民间借贷|借款合同/.test(cause||'')?'loan':'generic';
const planCategories=[['facts','事实与证据'],['amounts','金额与期限'],['legal','法条与案例']];

function initialContext(record,document,upstream){
  const prior=document.reviewContext?.sourceKey===upstream.sourceKey?document.reviewContext:{};
  const previous=document.reviewContext||{};
  const caseInfo=Object.fromEntries(caseFields.map(([key])=>[key,prior.case?.[key]??[record[key],upstream.case?.[key],upstream.suggestedCase?.[key],previous.case?.[key]].find(value=>value&&value!=='待识别')??'']));
  const details=upstream.caseDetailsCandidates||{};
  const caseDetails=previous.caseDetails||{...Object.fromEntries(['caseNumber','originalNumber','arbitrationNumber'].map(key=>[key,uniqueValue(setOf(details[key]).filter(row=>row.blockId))])),
    parties:setOf(details.parties).filter(row=>row.blockId).filter((row,index,all)=>all.findIndex(value=>value.role===row.role&&value.name===row.name)===index).map(({role,name,aliases})=>({role,name,aliases:setOf(aliases)}))};
  return defaultServicePermissions({sourceKey:upstream.sourceKey,...(upstream.sourceInputsKey?{sourceInputsKey:upstream.sourceInputsKey}:{}),confirmed:false,
    case:{...caseInfo,side:[prior.case?.side,record.side,previous.case?.side,upstream.case?.side,upstream.suggestedCase?.side].find(value=>value&&value!=='待确认')||'待确认'},
    template:prior.template||templateFor(caseInfo.type),caseDetails:{...caseDetails,caseNumber:planCaseNumber(caseDetails.caseNumber)},
    checkCategories:planCategories.map(([id])=>id).filter(id=>!Array.isArray(previous.checkCategories)||previous.checkCategories.includes(id)),
    documentType:planDocumentType(document,upstream,prior),
    stage:prior.stage||stages.find(([,label])=>record.stage===label)?.[0]||upstream.suggestedStage||upstream.stage||'first_instance',scope:prior.scope||previous.scope||'full',eventDate:prior.eventDate||'',
    ...(prior.eventDateSource?{eventDateSource:prior.eventDateSource}:{}),
    materials:Object.fromEntries(upstream.materials.map(row=>[row.id,prior.materials?.[row.id]||{kind:row.kind,...row.fields,...Object.fromEntries(sourceFields.map(([key])=>[key,uniqueValue(row.metadataCandidates?.[key])||(!setOf(row.metadataCandidates?.[key]).length?row.fields?.[key]||'':'')])),
      evidenceNo:uniqueValue(row.metadataCandidates?.evidenceNo),proofPurpose:uniqueValue(row.metadataCandidates?.proofPurpose)}])),
    modelTransfer:previous.modelTransfer,
    legal:{statutes:previous.legal?.statutes,guidingCases:previous.legal?.guidingCases,externalCases:prior.legal?.externalCases||[],
      relatedCases:previous.legal?.relatedCases??(previous.legal?.guidingCases!==false),automaticResearch:prior.legal?.automaticResearch},
    checks:Object.fromEntries(Object.entries(prior.checks||{}).filter(([id,value])=>{
      const row=upstream.checks.find(candidate=>candidate.candidate_id===id);
      return !row||currentCheckChoice(row,value);
    })),
    specialties:prior.specialties||Object.fromEntries(Object.entries(previous.specialties||{}).map(([id,value])=>[id,{...value,approved:false}]))});
}

function FilingSources({row,value,caseInfo,sources,materials,onChange,onSource}){
  const selected=value.procedureSourceIds||[];
  const active=selected.length>0;
  const changeSelection=ids=>onChange({
    approved:ids.length>0,procedureSourceIds:ids,requiredSources:[],issue:value.issue||row.issue||row.kind,
    matter:ids.length?value.matter||'':'',evidenceId:'',kinds:[],facts:{},eventKind:'',
    completePeriod:false,first:'',last:'',account:'',channel:'',caseSearch:false
  });
  return <section>
    <b>对照一审文书</b>
    <p>想检查这条主张与起诉状、答辩状等文书的说法是否一致时，勾选对应段落。{value.evidenceId&&'勾选后会取消已指定的证据。'}</p>
    {active&&<>
      <p>原告 {caseInfo.plaintiff||'待确认'} · 被告 {caseInfo.defendant||'待确认'} · 己方 {caseInfo.side}</p>
      <label className="field">对照事项<input placeholder="例如，答辩状中的被告姓名与起诉状是否一致" maxLength={160} value={value.matter||''} onChange={event=>onChange({matter:event.target.value})}/></label>
      <label className="field">核验争点<input maxLength={500} value={value.issue||''} onChange={event=>onChange({issue:event.target.value})}/></label>
      <button type="button" className="link" onClick={()=>changeSelection([])}>取消对照，恢复自动匹配</button>
    </>}
    <div className="filing-choices">{sources.map(source=>{
      const checked=selected.includes(source.id);
      const material=materials.find(item=>item.id===source.materialId);
      return <div key={source.id} className="claim-source-card">
        <label className="checkline"><input type="checkbox" checked={checked} disabled={!checked&&selected.length>=10}
          onChange={()=>changeSelection(checked?selected.filter(id=>id!==source.id):[...selected,source.id])}/>
          <span>{source.kind} · {material?.title||material?.name||source.materialId} · {sourcePosition(source)}</span>
        </label>
        <p>{source.text}</p>
        {material&&onSource&&<button type="button" className="link" onClick={()=>onSource(source)}>并排查看原件</button>}
      </div>;
    })}</div>
  </section>;
}

function SourcePreference({row,value,materials,materialRows,caseInfo,filings,record,onChange,onSource,readOnly,legalOptions=[],statuteLookup,researchLabel}){
  const [adjusting,setAdjusting]=useState(false);
  const choices=setOf(row.sources).filter(source=>{
    const kind=materials[source.materialId]?.kind;
    return kind&&kind!=='未分类';
  });
  const selected=choices.find(item=>item.id===value.evidenceId);
  const material=materials[selected?.materialId];
  const group=value.requiredSources||[];
  const name=source=>materialRows.find(item=>item.id===source.materialId)?.name||'关联材料';
  const events={PAYMENT:'付款',DELIVERY:'交付',CONTRACT:'合同',LOAN_DRAW:'放款',PRINCIPAL_REPAYMENT:'归还本金',REFUND:'退款',REVERSAL:'冲正',SERVICE:'送达',DECISION:'裁判',CLAIM:'请求',OTHER:'其他'};
  const facts={date:'日期',amount:'金额',identifier:'编号',currency:'币种',subject:'主体',counterparty:'相对方',matter:'事项',case_number:'案号',rate:'利率'};
  const comparing=Boolean(value.procedureSourceIds?.length);
  const automatic=!comparing&&!value.evidenceId&&!value.approved;
  const citation=automatic&&statuteLookup!==undefined?draftCitation(row.statement):{};
  const title=comparing?'对照一审文书':automatic?'自动匹配证据':value.evidenceId?'已指定核验证据':'已设置专项核验';
  const description=comparing?`已选 ${value.procedureSourceIds.length} 处原文，核对文书中的说法是否一致。`:
    selected?`${name(selected)} · ${sourcePosition(selected)}`:
    automatic&&researchLabel&&legalOptions.length?`${citation.name?'已识别《'+citation.name+'》'+citation.provision+'。':''}智能核验时按争点检索${researchLabel}，无需手填。`:
    citation.name?`已识别《${citation.name}》${citation.provision}。${statuteLookup?'核验时自动查询法条。':'本次未开启在线法条查询。'}`:
    automatic?'系统会从本案材料中查找证据，无需手动选择。':
    value.evidenceId?'原指定证据已不可用，请重新选择。':'将按已确认的核验条件检查。';
  const summary=<><Icon name={automatic?'search':comparing?'book':'file'} size={17}/><span><b>{title}</b><small>{description}</small></span></>;
  if(!choices.length&&!filings.length&&!comparing&&!value.evidenceId)return <div className="source-mode"><div>{summary}</div></div>;
  return <details className="source-mode" onToggle={event=>{if(event.currentTarget.open)setAdjusting(true);}}>
    <summary>{summary}<span className="source-mode-action">{readOnly?'查看':'调整'}<Icon name="down" size={14}/></span></summary>
    {(choices.length>0||value.evidenceId)&&<section>
      <b>指定核验证据</b>
      <p>明确要用哪份材料核对这条主张时，选择材料和段落。{comparing&&'选定后会取消文书对照。'}</p>
      <select aria-label="指定核验证据" value={value.evidenceId||''} disabled={group.length>0&&!!selected} onChange={event=>{
        const evidenceId=event.target.value;
        const source=choices.find(item=>item.id===evidenceId);
        onChange({evidenceId,approved:Boolean(source),kinds:source?[materials[source.materialId].kind]:[],procedureSourceIds:[],requiredSources:[],
          completePeriod:false,eventKind:'',caseSearch:false,first:'',last:'',account:'',channel:'',matter:'',purpose:''});
      }}>
        <option value="">{comparing?'未指定（正在对照文书）':'自动匹配证据'}</option>
        {value.evidenceId&&!selected&&<option value={value.evidenceId} disabled>原指定证据已不可用</option>}
        {choices.map(source=><option value={source.id} key={source.id}>{name(source)} · {sourcePosition(source)}</option>)}
      </select>
      {selected&&group.length>0&&<small>更换证据前，请先取消勾选下方的其他证据。</small>}
      {selected&&<details className="secondary">
        <summary>补充其他证据和核验细节{group.length>0&&' · '+(group.length+1)+' 处来源'}</summary>
        <p>{name(selected)} · {selected.locator?.location?.position||'位置待核'} · {selected.text}</p>
        <label className="field">这份证据要证明什么<input maxLength={500} value={value.purpose||''} onChange={event=>onChange({purpose:event.target.value})}/></label>
        {choices.filter(item=>item.id!==selected.id).map(source=>{
          const entry=group.find(item=>item.evidenceId===source.id);
          return <div className="claim-source-card" key={source.id}>
            <label className="checkline"><input type="checkbox" checked={!!entry} disabled={!entry&&group.length>=10}
              onChange={event=>onChange({requiredSources:event.target.checked?[...group,{evidenceId:source.id,purpose:''}]:group.filter(item=>item!==entry)})}/>
              {name(source)} · {sourcePosition(source)} · {source.text}</label>
            {entry&&<label className="field">证明目的<input maxLength={500} value={entry.purpose} onChange={event=>onChange({
              requiredSources:group.map(item=>item===entry?{...item,purpose:event.target.value}:item)})}/></label>}
          </div>;
        })}
        <div className="field-grid">
          <label className="field">核验争点<input value={value.issue||''} onChange={event=>onChange({issue:event.target.value})}/></label>
          <label className="field">交易事项或编号<input value={value.matter||''} onChange={event=>onChange({matter:event.target.value})}/></label>
          <label className="field">事件类型<select value={value.eventKind||''} onChange={event=>onChange({eventKind:event.target.value})}>
            <option value="">不登记事件</option>{Object.entries(events).map(([key,label])=><option key={key} value={key}>{label}</option>)}
          </select></label>
          {Object.entries(facts).filter(([key])=>row.factCandidates?.[key]?.length||value.facts?.[key]).map(([key,label])=>
            <label className="field" key={key}>{label}<select value={value.facts?.[key]||''} onChange={event=>onChange({facts:{...value.facts,[key]:event.target.value}})}>
              <option value="">待确认</option>{setOf(row.factCandidates?.[key]).filter(item=>row.statement.includes(item)).map(item=><option key={item} value={item}>{key==='date'?displayDate(item):item}</option>)}
            </select></label>)}
        </div>
        <label className="checkline"><input type="checkbox" checked={!!value.completePeriod} onChange={event=>onChange(event.target.checked?
          {completePeriod:true,first:material.first||'',last:material.last||'',account:material.account||'',channel:material.channel||''}:
          {completePeriod:false,first:'',last:'',account:'',channel:''})}/>核对完整期间</label>
        {value.completePeriod&&<div className="field-grid">
          {[[ 'account','账户'],['channel','渠道'],['first','起日'],['last','截止日']].map(([key,label])=>
            <label key={key} className="field">{label}
              {['first','last'].includes(key)?<DateInput value={value[key]} onChange={date=>onChange({[key]:date})}/>:
                <input value={value[key]||''} onChange={event=>onChange({[key]:event.target.value})}/>}
            </label>)}
        </div>}
      </details>}
    </section>}
    {(filings.length>0||comparing)&&<FilingSources row={row} value={value} caseInfo={caseInfo} sources={filings} materials={record.materials} onChange={onChange} onSource={onSource}/>}
    {adjusting&&!researchLabel&&choices.length>0&&legalOptions.length>0&&<section className="legal-options">
      <p>专项核验（可选）</p>{legalOptions}
    </section>}
  </details>;
}

export function ReviewSetup({record,document,selectedClaimId,upstream,onSave,onApplySettings,online,busy,stage=2,onStage,onContinue,onDraftChange,onClaimPage,onClaimEdit,reviewer}){
  const [state,setState]=useState(()=>initialContext(record,document,upstream));
  const [budget,setBudget]=useState('');
  const baseline=useRef(JSON.stringify(state));
  const draftIdentity=approvalIdentity(record,document,upstream),draftKey=approvalStorageKey(record.id,document.id);
  const pending=document.reviewContext?.claimConfirmationPending===true&&document.reviewContext.sourceKey===upstream.sourceKey;
  const [draft,setDraft]=useState(()=>pending?readApprovalDraft(localStorage,draftKey,draftIdentity,document):{identity:draftIdentity,entries:{},lastSelected:null});
  const nativeDraft=nativeAvailable()&&!record.demo;
  const draftRef=useRef(draft),draftWrite=useRef(Promise.resolve());
  const [draftLoading,setDraftLoading]=useState(pending&&nativeDraft),[draftSaving,setDraftSaving]=useState(false);
  useEffect(()=>{onDraftChange?.(document.id,JSON.stringify(state)!==baseline.current||budget!=='');},[state,budget,document.id,onDraftChange]);
  useEffect(()=>()=>onDraftChange?.(document.id,false),[document.id]);
  const [error,setError]=useState(''),[saving,setSaving]=useState(false),[selectedCandidate,setSelectedCandidate]=useState(()=>pending?draft.lastSelected||selectedClaimId:selectedClaimId||null);
  useEffect(()=>{
    if(!pending||!nativeDraft){setDraftLoading(false);return;}
    let active=true;setDraftLoading(true);
    async function restore(){
      try{
        const stored=await workspace('loadClaimApprovalDraft',{caseId:record.id,documentId:document.id});
        const next=stored?restoreApprovalDraft(stored,draftIdentity,document):readApprovalDraft(localStorage,draftKey,draftIdentity,document);
        if(!stored&&Object.keys(next.entries).length)await workspace('saveClaimApprovalDraft',{caseId:record.id,documentId:document.id,draft:next});
        if(active){draftRef.current=next;setDraft(next);setSelectedCandidate(['approved','deferred'].includes(next.entries[next.lastSelected]?.decision)?null:next.lastSelected||selectedClaimId||null);setDraftLoading(false);}
      }catch(issue){if(active)setError('读取主张批准记录失败，请重新打开当前文书。'+(issue.message||''));}
    }
    restore();return()=>{active=false;};
  },[pending,nativeDraft,draftIdentity]);
  const patch=changes=>setState(value=>({...value,...changes}));
  const patchCase=(key,value)=>setState(previous=>({...previous,case:{...previous.case,[key]:value}}));
  const checkValue=row=>approvalEntry(draft,row)?.choice||editedApprovalChoice(document,upstream,row)||currentCheckChoice(row,state.checks[row.candidate_id])||currentCheckChoice(row,document.reviewContext?.sourceKey===upstream.sourceKey?document.reviewContext?.checks?.[row.candidate_id]:null)||{issue:row.issue||row.kind,kinds:setOf(row.suggested_kinds).filter(kind=>(upstream.materialTypes||kinds).includes(kind)),
    ...subjectRegistration(row,state.materials),
    facts:Object.fromEntries(Object.entries(row.factCandidates||{}).filter(([,values])=>setOf(values).length===1).map(([key,values])=>[key,values[0]]))};
  function persistDraft(update){
    if(draftLoading)return Promise.resolve(false);
    setDraftSaving(true);
    const write=draftWrite.current.then(async()=>{
      try{
        const previous=draftRef.current,next=update(previous);
        if(next===previous){setError('');return true;}
        if(nativeDraft)await workspace('saveClaimApprovalDraft',{caseId:record.id,documentId:document.id,draft:next});
        else localStorage.setItem(draftKey,JSON.stringify(next));
        draftRef.current=next;setDraft(next);setError('');return true;
      }catch(issue){setError('主张批准记录保存失败，请重试。'+(issue.message||''));return false;}
    });
    draftWrite.current=write;write.finally(()=>{if(draftWrite.current===write)setDraftSaving(false);});return write;
  }
  const materialTypes=upstream.materialTypes||kinds;
  const compatibleSpecialties=(specialties,template,stage)=>Object.fromEntries(Object.entries(specialties).map(([id,value])=>{
    const option=setOf(upstream.specialtyOptions).find(row=>row.kind===value.kind);
    return [id,option&&(!option.template||option.template===template)&&(!option.stage||option.stage===stage)?value:{...value,approved:false,requested:false}];
  }));
  const changeTemplate=template=>patch({template,specialties:compatibleSpecialties(state.specialties,template,state.stage)});
  const changeStage=stage=>patch({stage,specialties:compatibleSpecialties(state.specialties,state.template,stage),...(stage==='first_instance'?{}:{checks:Object.fromEntries(Object.entries(state.checks).map(([id,value])=>[id,{...value,procedureSourceIds:[]}]))})});
  const blockedNumbers=new Set([...upstream.materials.filter(row=>state.materials[row.id]?.ownCase!==false).flatMap(row=>row.numbers),
    ...['caseNumber','originalNumber','arbitrationNumber'].flatMap(key=>[state.caseDetails?.[key],...setOf(upstream.caseDetailsCandidates?.[key]).filter(row=>row.blockId).map(row=>row.value)])].filter(Boolean).map(caseNumber));
  const externalNumbers=[...new Set(setOf(upstream.caseNumbers).filter(number=>typeof number==='string'&&!blockedNumbers.has(caseNumber(number))))];
  const mappedFragments=new Set(upstream.checks.filter(row=>row.claim).map(row=>row.fragment_id));
  const visibleChecks=upstream.checks.filter(row=>row.claim||!mappedFragments.has(row.fragment_id)||state.checks[row.candidate_id]?.approved);
  const procedureSources=state.stage==='first_instance'?setOf(upstream.procedureSources).filter(row=>filingKinds.includes(row.kind)):[];
  const validation={materialTypes,caseInfo:state.case,procedureSources,materials:state.materials};
  const finalizing=useRef(false);
  const invalidFact=upstream.checks.some(row=>state.checks[row.candidate_id]?.approved&&Object.values(state.checks[row.candidate_id].facts||{}).some(value=>typeof value==='string'&&value.trim()&&!row.statement.includes(value.trim())));
  const referenceOnly=['historical','opponent'].includes(state.caseDetails?.documentPurpose);
  const settingsDirty=JSON.stringify(state)!==baseline.current;
  const choiceIssue=row=>approvalIssue(row,boundCheckChoice(row,checkValue(row)),validation);
  function remember(id){setSelectedCandidate(id);if(pending)persistDraft(previous=>({...previous,lastSelected:id}));}
  function configureSale(target,selected,parameters){
    return persistDraft(previous=>{
      const current={...previous,specialties:previous.specialties||state.specialties};
      const number=state.caseDetails?.originalNumber;
      const next=legalLabels[target.kind]
        ?bindLegal(removeSale(current,target),target,selected,parameters,legal)
        :target.kind?.startsWith('arbitration_')
        ?bindArbitration(removeSale(current,target),target,selected,state.materials)
        :target.kind==='appeal_comparison'
        ?bindComparison(removeSale(current,target),target,selected,parameters,number)
        :saveSale(current,target,selected,checkValue,{...parameters,originalNumber:number});
      return {...next,lastSelected:target.row.candidate_id};
    });
  }
  function clearSale(target,deferred){
    return persistDraft(previous=>removeSale({...previous,specialties:previous.specialties||state.specialties},target,deferred));
  }
  function changeSource(row,values){
    return persistDraft(previous=>({...previous,entries:{...previous.entries,
      [row.candidate_id]:approvalDecisionEntry(row,'editing',{...checkValue(row),...values})}}));
  }
  function decide(row,decision){
    if(!pending||busy||saving||draftLoading||draftSaving||settingsDirty)return false;
    const members=approvalGroupMembers(row).filter(canApproveClaim);
    if(!members.length)return false;
    const updates={};
    for(const member of members){
      if(decision!=='editing'&&['approved','deferred'].includes(approvalEntry(draftRef.current,member)?.decision))continue;
      const entry=approvalDecisionEntry(member,decision,checkValue(member));
      if(decision==='approved'){
        const issue=approvalIssue(member,entry.choice,validation);
        if(issue){setError(issue);return false;}
      }
      updates[member.candidate_id]=entry;
    }
    return persistDraft(previous=>({...previous,lastSelected:row.candidate_id,entries:{...previous.entries,...updates}}));
  }
  function approveBatch(rows,selected){
    if(!pending||referenceOnly||busy||saving||draftLoading||draftSaving||settingsDirty||finalizing.current)return false;
    return persistDraft(previous=>{
      if(previous.identity!==draftIdentity)throw new Error('主张清单已变化，请重新读取。');
      const current=effectiveApprovalDraft(rows,previous,document,upstream,checkValue,choiceIssue);
      const entries=selectedBatchEntries(rows,selected,current,checkValue,validation,upstream);
      return {...previous,entries:{...previous.entries,...entries}};
    });
  }
  // 全部定位和校验完成后只写一次草稿，仍由用户单独启动智能核验。
  async function approveAll(rows,groups,activeId,locate,signal){
    if(!pending||referenceOnly||busy||saving||draftLoading||draftSaving||settingsDirty||finalizing.current)return;
    finalizing.current=true;
    setSaving(true);
    try{
      const current=effectiveApprovalDraft(rows,draft,document,upstream,checkValue,choiceIssue);
      const {entries,approved,remaining}=await approvePendingGroups(groups,current,checkValue,validation,locate);
      if(signal.aborted)return;
      const next=remaining[0]||activeId;
      const saved=await persistDraft(previous=>{
        if(previous!==draft||previous.identity!==draftIdentity)throw new Error('主张清单已变化，请重新核对。');
        return {...previous,lastSelected:next,entries:{...previous.entries,...entries}};
      });
      if(!saved)return;
      setSelectedCandidate(next);
      return {approved,remaining:remaining.length};
    }catch(issue){
      if(!signal.aborted)setError('未能批量批准，请重试。'+(issue.message||''));
    }finally{finalizing.current=false;setSaving(false);}
  }
  async function finalize(rows,effectiveDraft=draft){
    if(!pending||saving||busy||draftLoading||draftSaving||settingsDirty||finalizing.current)return false;
    finalizing.current=true;
    setSaving(true);setError('');
    try{
      const latest=nativeDraft?draftRef.current:readApprovalDraft(localStorage,draftKey,draftIdentity,document);
      if(JSON.stringify(latest.entries)!==JSON.stringify(draft.entries)||JSON.stringify(latest.specialties)!==JSON.stringify(draft.specialties)){setDraft(latest);throw new Error('当前批准草稿已更新，请核对后再次提交。');}
      const checks=referenceOnly?Object.fromEntries(Object.entries(state.checks).map(([id,value])=>[id,{...value,approved:false}])):finalizeClaimChoices(rows,effectiveDraft,validation);
      const specialties=referenceOnly?Object.fromEntries(Object.entries(state.specialties).map(([id,value])=>[id,{...value,requested:false,approved:false}])):saleConfigurations(draft.specialties||state.specialties,draft.saleBindings,checks,rows);
      const configured=defaultServicePermissions({...state,checks,specialties,claimApproval:claimApprovalBindings(rows,effectiveDraft),originalApproval:originalApprovalBindings(rows,effectiveDraft),claimApprovalSummary:approvalGroupTotals(groupClaimRows(rows),effectiveDraft),claimEditApprovalRevision:document.claimEdits?.revision||0,legal:{...state.legal,externalCases:setOf(state.legal.externalCases).filter(number=>!blockedNumbers.has(caseNumber(number)))}});
      await onSave(document.id,{...configured,confirmed:true});
      try{if(JSON.parse(localStorage.getItem(draftKey)||'null')?.identity===draftIdentity)localStorage.removeItem(draftKey);}catch{/* 正式配置已保存，旧草稿绑定不再适用。 */}
      onDraftChange?.(document.id,false);return true;
    }catch(issue){setError(issue.message||String(issue));return false;}finally{finalizing.current=false;setSaving(false);}
  }
  async function save(event,force=false){
    event?.preventDefault();if(busy||saving||!state.documentType||!state.checkCategories.length)return;setError('');setSaving(true);
    try{
      if(setOf(state.caseDetails?.parties).some(party=>!party.name?.trim()||party.aliases?.length>10))
        throw new Error('请补齐当事人名称，每人最多登记十个别名。');
      if(Object.values(state.materials).some(row=>row.first&&row.last&&row.first>row.last))
        throw new Error('请核对材料覆盖起止日期。');
      const prior=document.reviewContext;
      const permissionsCurrent=defaultServicePermissions(prior)===prior;
      if(!force&&!budget&&confirmed&&permissionsCurrent&&!correctedNumber){onStage(3);return;}
      const configured=defaultServicePermissions(state);
      const selected=referenceOnly?{...configured,checks:Object.fromEntries(Object.entries(state.checks).map(([key,value])=>[key,{...value,approved:false}])),
      specialties:Object.fromEntries(Object.entries(state.specialties).map(([key,value])=>[key,{...value,requested:false,approved:false}]))}:configured;
      const savedState={...selected,legal:{...selected.legal,automaticResearch:researchEnabled?'public-topics-v1':undefined,
        externalCases:setOf(selected.legal.externalCases).filter(number=>!blockedNumbers.has(caseNumber(number)))}};
      const limit=budget===''?record.maxPoints:Number(budget);
      if((budget&&!/^[0-9]+$/.test(budget))||limit!==undefined&&(!Number.isInteger(limit)||limit<0||limit>2147483648)){
        throw new Error('全案积分上限须为 0 至 2147483648 的整数。');
      }
      await onApplySettings(document.id,{...savedState,confirmed:true},limit);
      setBudget('');
      baseline.current=JSON.stringify(savedState);setState(savedState);onDraftChange?.(document.id,false);}
    catch(issue){setError(issue.message||String(issue));}
    finally{setSaving(false);}
  }
  if(stage===3&&settingsDirty)return <section className="workflow-empty"><h2>方案有待保存的调整</h2><p>先确认当前方案，使用新的准备结果继续批准主张。</p><Button primary onClick={()=>onStage(2)}>返回核验方案</Button></section>;
  const setup={materials:Object.fromEntries(upstream.materials.map(row=>[row.id,{...state.materials[row.id],name:row.name}])),
    onSave:configureSale,onRemove:clearSale,specialties:draft.specialties||state.specialties};
  const amounts=state.scope!=='facts_evidence'&&state.checkCategories.includes('amounts');
  const sale=['sale','loan'].includes(state.template)&&amounts&&!referenceOnly?{...setup,template:state.template}:null;
  const appeal=state.stage==='second_instance'&&state.documentType==='上诉状'&&!referenceOnly
    ?{...setup,originalNumber:state.caseDetails?.originalNumber,deadline:amounts,comparison:state.checkCategories.includes('facts')}:null;
  const arbitration=state.stage==='final_award'&&!referenceOnly
    ?{...setup,arbitrationNumber:state.caseDetails?.arbitrationNumber,amounts,claims:state.checkCategories.includes('facts')}:null;
  const legal=state.scope==='full'&&state.checkCategories.includes('legal')&&!referenceOnly
    ?{...setup,template:state.template,online,privateValues:[...blockedNumbers,state.case.plaintiff,state.case.defendant,
      ...Object.values(state.materials).map(row=>row.account),...upstream.materials.flatMap(row=>row.numbers||[]),
      ...[...setOf(state.caseDetails?.parties),...setOf(upstream.caseDetailsCandidates?.parties)].flatMap(row=>[row.name,...setOf(row.aliases)])]}:null;
  const researchEnabled=Boolean(online&&legal&&!upstream.managedPolicy&&state.modelTransfer&&(state.legal.statutes||state.legal.relatedCases));
  const researchLabel=[state.legal.statutes&&'相关法条',state.legal.relatedCases&&'正反类案'].filter(Boolean).join('和');
  const researchConfirmed=researchEnabled&&state.legal.automaticResearch==='public-topics-v1';
  const showServiceDate=Boolean(state.stage==='second_instance'||state.stage==='final_award'||document.reviewContext?.eventDate||setOf(upstream.dates).some(row=>row.purpose==='service'));
  const serviceDate=<label className="field">签收日候选<DateInput aria-label="签收日候选" value={state.eventDate} onChange={eventDate=>patch({eventDate,eventDateSource:null})}/><span className="muted">请对照文书和送达凭证核实</span></label>;
  const savedNumber=document.reviewContext?.caseDetails?.caseNumber;
  const correctedNumber=savedNumber!==planCaseNumber(savedNumber);
  const suggestedEvidenceType=evidenceDocumentType(document);
  const confirmed=document.reviewContext?.confirmed===true&&document.reviewContext.sourceKey===upstream.sourceKey
    &&!settingsDirty&&(!researchEnabled||researchConfirmed);
  const settings=stage===2?<aside className="claim-preparation-inspector plan-settings inline-plan">
    <header className="settings-actions">
      <h2>核验方案</h2><span className={'status '+(confirmed?'green':'blue')}>{confirmed?'已确认':'待确认'}</span>
      <Button type="submit" primary disabled={busy||saving||!state.documentType||!state.checkCategories.length} icon="arrow">{saving?'正在应用核验方案…':confirmed?'继续核对主张':'确认方案，核对主张'}</Button>
      {!referenceOnly&&invalidFact&&<p className="warn" role="status">已填写的事实未能在对应检查项原文中找到，请更正或清空该字段。</p>}{error&&<p role="alert" className="warn">{reviewDisplayMessage(error)}</p>}
    </header>
    <div className="settings-body"><div className="settings-main">
      <section className="plan-card panel"><div className="pad">
        {!!upstream.unmappedApprovals?.length&&<p className="warn">{upstream.unmappedApprovals.length} 项已选检查因原文、范围或条件变化未能绑定当前文书，请重新确认。</p>}
        {sale&&state.template==='sale'&&setOf(upstream.specialtyCandidates).some(row=>row.kind==='sale_balance')&&<p className="notice">已识别货款余额，校对主张时可确认复算依据。</p>}
        {sale&&state.template==='loan'&&setOf(upstream.specialtyCandidates).filter(row=>['loan_balance','loan_interest'].includes(row.kind)).map(row=>
          <p className="notice" key={row.id}>{calculationLabels[row.kind]} · {row.quote}。确认方案后，在对应主张中核对合同、流水及规则。</p>)}
        {setOf(upstream.specialtyStatus).filter(row=>['sale_balance','loan_balance','loan_interest'].includes(row.kind)&&row.reason).map(row=><p className="warn" key={row.id}>{calculationLabels[row.kind]} · {row.reason}</p>)}
        {state.stage!=='final_award'&&state.documentType?.startsWith('仲裁')&&
          <p className="warn" role="status">当前为民事诉讼，已选仲裁文书。{suggestedEvidenceType?'请核对是否为《'+suggestedEvidenceType+'》。':'请核对文书类型和程序阶段。'}</p>}
        {correctedNumber&&<p className="notice">案号已去除相邻字段，确认方案后保存。请核对{state.caseDetails.caseNumber}。</p>}
        <div className="field-grid plan-fields form-grid dense">
          {select('案由',state.case.type,options([...new Set([state.case.type,...caseTypes,...(upstream.suggestedCase?.type?[upstream.suggestedCase.type]:[])])]),value=>{patchCase('type',value);changeTemplate(templateFor(value));})}
          {select('文书类型',state.documentType,[...(documentTypes.some(([id])=>id===state.documentType)?[]:[[state.documentType,state.documentType||'请选择']]),...documentTypes],documentType=>patch({documentType}))}
          {select('程序阶段',state.stage,stages,changeStage)}
          {select('己方诉讼地位',state.case.side,options(sides.includes(state.case.side)?sides:[state.case.side,...sides]),side=>patchCase('side',side))}
          {appeal&&<label className="field">原审案号<input maxLength={160} value={appeal.originalNumber||''} onChange={event=>patch({caseDetails:{...state.caseDetails,originalNumber:event.target.value}})}/></label>}
          {arbitration&&<label className="field">仲裁案号<input maxLength={160} value={arbitration.arbitrationNumber||''} onChange={event=>patch({caseDetails:{...state.caseDetails,arbitrationNumber:event.target.value}})}/></label>}
          {showServiceDate&&serviceDate}
        </div>
        <PlanMetadata record={record} document={document} upstream={upstream} state={state} patch={patch} changeTemplate={changeTemplate} serviceDate={!showServiceDate&&serviceDate}/>
        <section className="plan-scope">
          {select('核验范围',state.scope,[...reviewScopes,...(legacyScopes[state.scope]?[[state.scope,legacyScopes[state.scope]]]:[])],scope=>patch({scope}))}
          <div className="plan-categories" role="group" aria-label="核验检查项">
          {planCategories.map(([id,label])=><label className="checkline" key={id}><input type="checkbox" checked={state.checkCategories.includes(id)} onChange={event=>patch({checkCategories:planCategories.map(([key])=>key).filter(key=>key===id?event.target.checked:state.checkCategories.includes(key))})}/><span>{label}</span></label>)}
          </div>
          {!state.checkCategories.length&&<small role="status" className="warn">请至少选择一项检查内容。</small>}
        </section></div>
      </section>
    </div>{online&&<aside className="settings-aside stack"><section className="panel"><header className="panel-head between"><h3>在线核验设置</h3><small>按实际用量计费</small></header><div className="pad">
        <div className="plan-permissions">
        <label className="checkline"><input type="checkbox" checked={state.modelTransfer===true}
          onChange={event=>patch({modelTransfer:event.target.checked})} disabled={saving||busy}/>允许模型核验</label>
        <label className="checkline"><input type="checkbox" checked={state.legal.statutes===true}
          onChange={event=>patch({legal:{...state.legal,statutes:event.target.checked}})} disabled={saving||busy}/>允许法条查询</label>
        <label className="checkline"><input type="checkbox" checked={state.legal.guidingCases===true}
          onChange={event=>patch({legal:{...state.legal,guidingCases:event.target.checked}})} disabled={saving||busy}/>允许指导案例查询</label>
        {legal&&!upstream.managedPolicy&&state.modelTransfer&&<label className="checkline"><input type="checkbox" checked={state.legal.relatedCases===true}
          onChange={event=>patch({legal:{...state.legal,relatedCases:event.target.checked}})} disabled={saving||busy}/>允许自动检索正反类案</label>}
        </div>
        {researchEnabled&&<p className="research-hint">文书未引用也会按通用法律词检索{researchLabel}{state.legal.statutes?'，分析要件':''}。每份最多 4 个争点。</p>}
        {legal&&externalNumbers.length>0&&<details className="secondary">
          <summary>外部案号查询授权</summary>
          {externalNumbers.map(number=><label className="checkline" key={number}>
            <input type="checkbox" checked={state.legal.externalCases.includes(number)} disabled={saving||busy} onChange={event=>patch({legal:{...state.legal,
              externalCases:event.target.checked?[...state.legal.externalCases,number]:state.legal.externalCases.filter(value=>value!==number)}})}/>
            {number}
          </label>)}
        </details>}
        <div className="case-budget">
          <label htmlFor="case-max-points">{record.maxPoints===undefined?'全案积分上限':'初始积分上限'}</label>
          {record.maxPoints===undefined?
            <input id="case-max-points" type="text" inputMode="numeric" pattern="[0-9]+" maxLength={10} value={budget}
              onChange={event=>setBudget(event.target.value)} placeholder="留空不限额" disabled={saving||busy}/>:
            <output id="case-max-points">{record.maxPoints} 积分</output>}
          <small>{record.maxPoints===undefined?'上限涵盖准备、核验和重核，首次设定后固定。有未核价请求时暂不可设。':'在案件工作台的「案卷积分」中查看累计上限和追加记录。'}</small>
        </div>
    </div></section></aside>}</div>
  </aside>:null;
  return <form className="claim-preparation-form" onSubmit={stage===2?save:event=>event.preventDefault()}><ClaimPreparation online={online} settings={settings} legal={legal} arbitration={arbitration} appeal={appeal} sale={sale} record={record} document={document} upstream={upstream} checks={referenceOnly?[]:visibleChecks} selected={selectedCandidate} setSelected={remember} checkValue={checkValue} draft={draft} pending={pending} referenceOnly={referenceOnly} onDecide={decide} onSourceChange={changeSource} onApproveBatch={approveBatch} onApproveAll={approveAll} onFinalize={finalize} onReopen={()=>save(null,true)} choiceIssue={choiceIssue} renderChoiceEditor={(row,value,onChange,onSource,readOnly=false,legalOptions)=>
    <SourcePreference key={row.candidate_id} readOnly={readOnly} legalOptions={legalOptions} row={row} value={value} materials={state.materials} materialRows={upstream.materials}
      statuteLookup={legal?Boolean(online&&state.legal.statutes):undefined} researchLabel={researchConfirmed?researchLabel:''}
      caseInfo={state.case} filings={procedureSources} record={record} onChange={onChange} onSource={onSource}/>} validateChoice={(row,value)=>approvalIssue(row,boundCheckChoice(row,value),validation)} busy={busy||draftLoading} saving={saving||draftSaving} error={error} onContinue={onContinue} onSettings={()=>onStage(2)} onClaimPage={referenceOnly?null:onClaimPage} onClaimEdit={referenceOnly?null:onClaimEdit} reviewer={reviewer}/></form>;
}
