import {useState} from 'react';
import {Icon} from '../components/ui.jsx';
import {DateInput} from '../components/DateInput.jsx';
import {displayDate} from '../lib/date-input.js';
import {WorkflowSourceDrawer} from '../components/WorkflowSourceDrawer.jsx';

const numbers=[['caseNumber','本案案号'],['originalNumber','原审案号'],['arbitrationNumber','仲裁案号']];
const metadata=[['evidenceNo','证据编号'],['proofPurpose','证明目的'],['subject','主体'],['matter','交易事项或编号'],
  ['account','账户'],['channel','渠道'],['first','覆盖起日'],['last','覆盖截止日']];
const roles=['原告','被告','原审原告','原审被告','上诉人','被上诉人','申请人','被申请人','答辩人','第三人','买方','卖方','借款人','出借人','付款人','收款人'];

function Candidates({items,apply,show}){
  if(!items?.length)return null;
  return <details className="secondary">
    <summary>候选出处 · {items.length} 处</summary>
    {items.map((row,index)=><div className="claim-source-card" key={index}>
      <b>{row.materialName||row.source||row.blockId||'工作稿'} · {row.locator?.position||row.position?.position||row.regionId||'原文'}</b>
      <p>{row.quote}</p>
      <button type="button" className="link" onClick={()=>show(row)}>查看原件</button>
      {apply&&<button type="button" className="link" onClick={()=>apply(row)}>采用 {displayDate(row.value)||row.name}</button>}
    </div>)}
  </details>;
}

function MaterialFields({row,value,types,change,show}){
  return <details className="secondary">
    <summary>{row.name} · {value.kind||'待分类'}</summary>
    <p>{row.quote}</p>
    <label className="field">材料类型<select value={value.kind||'未分类'} onChange={event=>change({kind:event.target.value})}>
      {types.map(kind=><option key={kind}>{kind}</option>)}
    </select></label>
    {['民事判决书','民事裁定书'].includes(value.kind)&&<label className="field">裁判文书归属<select value={value.ownCase===true?'own':value.ownCase===false?'external':''}
      onChange={event=>change({ownCase:event.target.value===''?undefined:event.target.value==='own'})}>
      <option value="">待确认</option><option value="own">本案裁判</option><option value="external">外部案例</option>
    </select></label>}
    <div className="field-grid">{metadata.map(([key,label])=><div key={key}>
      <label className="field">{label}
        {key==='first'||key==='last'?<DateInput value={value[key]} onChange={date=>change({[key]:date})}/>:
          <input maxLength={key==='proofPurpose'?500:160} value={value[key]||''} onChange={event=>change({[key]:event.target.value})}/>}
      </label>
      <Candidates items={row.metadataCandidates?.[key]} show={show} apply={item=>change({[key]:item.value})}/>
    </div>)}</div>
  </details>;
}

export function PlanMetadata({record,document,upstream,state,patch,changeTemplate,serviceDate}){
  const [source,setSource]=useState(null);
  const [materialId,setMaterialId]=useState('');
  const details=state.caseDetails||{};
  const candidates=upstream.caseDetailsCandidates||{};
  const parties=details.parties||[];
  const update=changes=>patch({caseDetails:{...details,...changes}});
  const updateParties=next=>update({parties:next});
  const show=row=>{
    const material=row.materialId?record.materials.find(item=>item.id===row.materialId):
      {...document,file:document.workingFile||document.file,fileId:document.workingFileId||document.fileId,kind:'docx'};
    if(material)setSource({material,quote:row.quote,page:row.locator?.page||row.locator?.location?.pages?.[0]||row.position?.page||null});
  };
  const dates=(upstream.dates||[]).filter(item=>item.blockId||item.materialId);
  const serviceDates=dates.filter(item=>item.purpose==='service');
  const factDates=dates.filter(item=>item.purpose!=='service');
  const material=upstream.materials.find(row=>row.id===materialId);
  return <details className="secondary plan-metadata">
    <summary>案卷信息与材料出处<Icon name="down" size={15}/></summary>
    <div className="field-grid">
      <label className="field">文书用途<select value={details.documentPurpose||''} onChange={event=>update({documentPurpose:event.target.value})}>
        <option value="">当前核验文书</option><option value="historical">历史文书，仅作对照</option><option value="opponent">对方文书，仅作对照</option>
      </select></label>
      <label className="field">核验模板<select value={state.template} onChange={event=>changeTemplate(event.target.value)}>
        <option value="generic">通用</option><option value="sale">买卖合同</option><option value="loan">借款合同</option>
      </select></label>
      {numbers.map(([key,label])=><div key={key}>
        <label className="field">{label}（案卷信息）<input maxLength={160} value={details[key]||''} onChange={event=>update({[key]:event.target.value})}/></label>
        <Candidates items={candidates[key]} apply={row=>update({[key]:row.value})} show={show}/>
      </div>)}
      <div>{serviceDate||<b>签收日出处</b>}
        {state.eventDateSource&&<p>{state.eventDateSource.source} · {state.eventDateSource.quote}</p>}
        <Candidates items={serviceDates} apply={row=>patch({eventDate:row.value,eventDateSource:row})} show={show}/>
      </div>
      {!!factDates.length&&<div><b>其他事实日期</b><Candidates items={factDates} show={show}/></div>}
    </div>
    <h3>当事人与别名</h3>
    <Candidates items={candidates.parties} show={show} apply={row=>{
      const party={name:row.name,role:row.role,aliases:row.aliases||[]};
      const next=parties.filter(item=>item.role!==party.role||item.name!==party.name);
      updateParties([...next,party]);
    }}/>
    {parties.map((party,index)=>{
      const edit=changes=>updateParties(parties.map((item,i)=>i===index?{...item,...changes}:item));
      return <div key={index} className="field-grid">
        <label className="field">角色<select value={party.role} onChange={event=>edit({role:event.target.value})}>
          {roles.map(role=><option key={role}>{role}</option>)}
        </select></label>
        <label className="field">姓名或名称<input maxLength={160} value={party.name} onChange={event=>edit({name:event.target.value})}/></label>
        <label className="field">别名（顿号分隔）<input value={party.aliases?.join('、')||''} onChange={event=>edit({aliases:event.target.value.split('、')})}/></label>
        <button type="button" className="link" onClick={()=>updateParties(parties.filter((_,i)=>i!==index))}>移除当事人</button>
      </div>;
    })}
    <button type="button" className="link" disabled={parties.length>=80} onClick={()=>updateParties([...parties,{role:'原告',name:'',aliases:[]}])}>添加当事人</button>
    <div className="field-grid">{[['plaintiff','原告或申请人'],['defendant','被告或被申请人'],['court','法院或仲裁机构']].map(([key,label])=>
      <label className="field" key={key}>{label}<input value={state.case[key]||''} onChange={event=>patch({case:{...state.case,[key]:event.target.value}})}/></label>)}</div>
    <label className="field">核对材料<select value={materialId} onChange={event=>setMaterialId(event.target.value)}>
      <option value="">选择入卷材料</option>{upstream.materials.map(row=><option key={row.id} value={row.id}>{row.name}</option>)}
    </select></label>
    {material&&<MaterialFields key={material.id} row={material} value={state.materials[material.id]} types={upstream.materialTypes||[]} show={show}
      change={changes=>patch({materials:{...state.materials,[material.id]:{...state.materials[material.id],...changes}}})}/>}
    {source&&<WorkflowSourceDrawer {...source} onClose={()=>setSource(null)}/>}
  </details>;
}
