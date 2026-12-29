import { useEffect, useRef, useState } from 'react';
import { Button, Icon, Modal } from '../components/ui.jsx';
import { levels, materialText, originalMaterialText, refKinds, referenceMark, referenceRisk, verdicts } from '../lib/review.js';
import { displayDate, displayMessageDates } from '../lib/date-input.js';
import {LegalSourceLink} from '../components/LegalSourceLink.jsx';

import { evidenceLabel, isLegalKind, referenceScope } from '../lib/review-references.js';

const points=[
  ['交付与验收',['delivery','shipping']],
  ['付款到期日',['payment','invoice','duty','receiptCase']],
  ['损失起算日',['payment','invoice','rule','precedent','receiptCase']],
];
const typeIcons={evidence:'file',law:'book',case:'court'};
const typeLabel=kind=>refKinds.find(([key])=>key===kind)?.[1]||'引用';
const sourceName=(record,ref)=>record.materials.find(row=>row.id===ref.material)?.title||ref.title||'未匹配原件';
const isDemo=record=>record.demo&&record.id==='2025-018';

function referencesInScope(refs,type,point){
  return refs.filter(ref=>(type==='all'||ref.kind===type)&&(point<0||points[point]?.[1].includes(ref.id)));
}

function reviewPriority(item,ref){
  if(referenceRisk(item,ref))return 0;
  return referenceMark(item,ref)?2:1;
}

function firstUnresolved(item,refs){
  return refs.find(ref=>reviewPriority(item,ref)===0)?.id||refs.find(ref=>reviewPriority(item,ref)===1)?.id||'';
}

function documentQuote(record,item,ref,point=-1){
  const anchor=ref.source?.anchor?.quote;
  if(anchor&&item.text.includes(anchor))return anchor;
  if(!isDemo(record))return item.text;
  const samplePhrases={
    signed:/采购工业循环泵[^。]+/,accepted:/被告实收[^。]+/,
    notice:/\d{4} 年.*?元(?=。|$)/,loss:/主张自[^。]+/,analogy:/结合合同付款条件[^。]+/,
  };
  if(item.id==='due'){
    const target=point>=0?point:points.findIndex(([,ids])=>ids.includes(ref.id));
    const patterns=[/^被告[^，]+/,/付款期限于[^，]+/,/故应自[^。]+/];
    return item.text.match(patterns[target])?.[0]||item.text;
  }
  return item.text.match(samplePhrases[item.id]||/$^/)?.[0]||item.text;
}

const emphasis=/(\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|\d[\d,，]*(?:\.\d+)?\s*元|验收合格并收到等额发票后\s*30\s*日内|应核实条件是否成就|计算基数、计算期间及计算依据|合同约定的付款条件与验收时间|验收单与发票签收回执|\d+\s*台)/g;

function Highlight({text}){
  const chunks=String(text||'').split(emphasis);
  return chunks.map((chunk,index)=>index%2?<mark key={index}>{chunk}</mark>:chunk);
}

function sourcePage(material,ref){
  if(!ref.page)return material?.parsedText||'';
  return originalMaterialText(material,ref.page)||materialText(material,ref.page)||'';
}

function sourceIdentity(ref,material){
  const detail=sourcePage(material,ref).split('\n');
  const caseNumber=ref.kind==='case'?detail.find(line=>/^[（(].*[）)].*号\s*$/.test(line)&&line.length<45):'';
  const effectiveDate=ref.kind==='law'?detail.find(line=>/自\s*\d{4}\s*年.*起施行/.test(line))?.match(/\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*起施行(?:[（(].*[）)])?/u)?.[0]:'';
  return [typeLabel(ref.kind),ref.kind!=='evidence'?ref.position:material?.kind?.toUpperCase(),caseNumber||effectiveDate].filter(Boolean).join(' · ');
}

function sourceContext(text,quotation,extra=[]){
  const rows=text.split('\n').filter(Boolean),normal=value=>String(value||'').replace(/\s+/g,'');
  const quote=normal(quotation),hit=rows.findIndex(row=>quote&&normal(row).includes(quote));
  if(hit<0)return {before:[],after:[],full:rows.filter(row=>!extra.includes(row))};
  return {before:rows.slice(0,hit).filter(row=>!extra.includes(row)),after:rows.slice(hit+1).filter(row=>!extra.includes(row)),paragraph:normal(rows[hit])!==quote&&!extra.includes(rows[hit])?rows[hit]:'',full:[]};
}

function OriginalExcerpt({record,ref,material,onSource,onLinkSource,locked}){
  const [expanded,setExpanded]=useState(false);
  const text=sourcePage(material,ref),lines=text.split('\n').filter(Boolean);
  const delivery=isDemo(record)&&ref.material==='delivery'&&ref.page===2;
  const tableRows=delivery?lines.filter(line=>/^(签收日期|实收数量|验收结论)[：:]/.test(line)):[];
  const signature=ref.position?.includes('落款')?lines.find(line=>/^(签订日期[：:]\s*|)\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日$/.test(line)):null;
  const additional=[...tableRows,signature].filter(Boolean);
  const context=sourceContext(text,ref.quote,additional);
  const hasContext=Boolean(context.before.length||context.after.length||context.full.length||context.paragraph);
  const location=[ref.page?`第 ${ref.page} 页`:'页码未提供',ref.position].filter(Boolean).join(' · ');
  const url=ref.source?.verification?.source?.url||ref.source?.url;

  return <div className="original-excerpt" data-reference-original>
    <div className="original-excerpt-header"><span>{location||'回执出处'}</span>{material&&<button className="link" onClick={()=>onSource(ref)} title={material.title}>定位原件 <Icon name="right" size={13}/></button>}</div>
    <div className="original-excerpt-body">
      {url&&<p><LegalSourceLink url={url}/></p>}
      {expanded&&context.before.map((line,index)=><p className="source-context-line" key={'before'+index}>{line}</p>)}
      {tableRows.length>0?<table className="excerpt-table"><tbody>{tableRows.map(row=>{const [label,...value]=row.split(/[：:]/);return <tr key={row}><th>{label}</th><td><mark>{value.join('：')}</mark></td></tr>;})}</tbody></table>:ref.quote?<p className="original-quotation"><Highlight text={ref.quote}/></p>:<p className="muted">回执未提供原文摘录{material?'，可打开对应原文件核实。':'，请补充或关联出处。'}</p>}
      {signature&&<div className="excerpt-signature"><small>落款</small><span><Highlight text={signature}/></span></div>}
      {expanded&&context.paragraph&&<p className="source-context-line">{context.paragraph}</p>}
      {expanded&&context.after.map((line,index)=><p className="source-context-line" key={'after'+index}>{line}</p>)}
      {expanded&&context.full.length>0&&<div className="source-context-full"><span>本页解析内容</span>{context.full.map((line,index)=><p key={index}>{line}</p>)}</div>}
    </div>
    {hasContext&&<button className="excerpt-expand" aria-expanded={expanded} onClick={()=>setExpanded(value=>!value)}>{expanded?'收起上下文':'展开上下文'}<Icon name="down" size={13}/></button>}
    {!material&&record.materials.length>0&&<label className="link-source-field">关联已入卷原件<select value="" disabled={locked} onChange={event=>onLinkSource(ref.id,event.target.value)}><option value="">选择材料</option>{record.materials.map(row=><option key={row.id} value={row.id}>{row.title}</option>)}</select></label>}
  </div>;
}

function CaseFacts({record,refs}){
  if(!isDemo(record)||!refs.some(ref=>['precedent','receiptCase'].includes(ref.material)))return null;
  const comparable=refs.filter(ref=>['precedent','receiptCase'].includes(ref.material));
  const receipt=record.items.find(row=>row.id==='due');
  const rows=[
    ['起算条件','验收合格且收到等额发票',ref=>ref.material==='precedent'?'仅验收合格':'验收合格且收到发票'],
    ['付款期限','条件满足后 30 日内',ref=>ref.material==='precedent'?'验收后 30 日内':'两项条件满足后 30 日内'],
    ['收票凭证',receipt?.receiptDate?'已确认 '+displayDate(receipt.receiptDate):receipt?.supplement?'已补录，待复核':'尚缺',ref=>ref.material==='precedent'?'无此条件':'签收回执'],
    ['交易','设备买卖',()=> '设备买卖'],
  ];
  return <section className="case-facts"><h3>{comparable.length>1?'类案对照 · 关键差异':'类案事实对照'}</h3><div className="table-scroll"><table className="facts-table"><thead><tr><th>核验项</th><th>本案</th>{comparable.map(ref=><th key={ref.id}>{comparable.length>1?ref.material==='precedent'?'东汀机电案':'泊川机电案':'引用案例'}</th>)}</tr></thead><tbody>{rows.map(([name,current,compare],index)=><tr key={name} className={index===0?'key-difference':''}><th>{name}</th><td>{current}</td>{comparable.map(ref=><td key={ref.id}>{compare(ref)}</td>)}</tr>)}</tbody></table></div></section>;
}

function ReferenceExplanation({record,item,ref,onSource}){
  if(ref.kind==='law'){
    const due=isDemo(record)&&item.id==='due',receipt=record.items.find(row=>row.id==='due');
    const conditionRows=due?(ref.id==='duty'?
      [['合同条件','验收且收到等额发票','payment'],['验收日期','2025/03/18','delivery'],['收票日期',receipt?.receiptDate?displayDate(receipt.receiptDate):'补充材料待核','invoice']]:
      [['计算基数','合同总价与欠款需区分','payment'],['计算起点',receipt?.dateChecks?displayDate(receipt.dateChecks.loss):'先核实实际收票日','invoice']]):[];
    return <div className="reference-explanation"><dl><dt>适用条件</dt><dd>{isDemo(record)&&ref.id==='rule'?'条文要求明确计算基数、计算期间及依据，具体起算日由本案付款条件确定。':ref.reason||'请核对法条适用的事实和版本。'}</dd></dl>{conditionRows.length>0&&<section className="law-conditions"><h3>适用条件对照</h3>{conditionRows.map(([label,value,refId])=>{const target=item.refs.find(row=>row.id===refId);return <div key={label}><span>{label}</span><strong>{value}</strong>{target?.material&&<button className="link" onClick={()=>onSource(target)}>查阅依据 <Icon name="right" size={12}/></button>}</div>;})}</section>}</div>;
  }
  if(ref.kind==='case'){
    const sample=isDemo(record)&&['precedent','receiptCase'].includes(ref.material);
    return <div className="reference-explanation"><dl>{sample&&<><dt>相似之处</dt><dd>均涉及设备验收及合同付款条件，应结合各案事实确定起算日。</dd></>}
      <dt>关键差异</dt><dd>{sample&&ref.material==='precedent'?'引用案例仅以验收为付款条件，本案另有收票要求，起算日需单独核实。':ref.reason||'回执尚未提供进一步的类案差异说明，请核对裁判原文。'}</dd></dl></div>;
  }
  return ref.reason?<div className="reference-explanation evidence-explanation"><dl><dt>核验提示</dt><dd>{displayMessageDates(ref.reason)}</dd></dl></div>:null;
}

function ReferencePair({record,item,ref,point,locked,onSource,onMark,onLinkSource,compact=false}){
  const material=record.materials.find(row=>row.id===ref.material),mark=referenceMark(item,ref);
  return <div className={'reference-pair '+(compact?'pair-compact':'')}>
    <section className="reference-match" data-reference-match>
      <h3 className="pair-heading"><Icon name="book" size={16}/>引用对照</h3>
      {!compact&&<div className="pair-identity"><span className={'source-icon '+ref.kind}><Icon name={typeIcons[ref.kind]||'file'} size={20}/></span><div><h4>{sourceName(record,ref)}</h4><p>{ref.kind==='evidence'&&evidenceLabel(ref)+' · '}{sourceIdentity(ref,material)}</p></div></div>}
      <blockquote className="document-quotation">“{documentQuote(record,item,ref,point)}”</blockquote>
      <div className="pair-verdicts" role="group" aria-label={sourceName(record,ref)+'核验判断'}>{(verdicts[ref.kind]||[]).map(value=><button key={value} disabled={locked} aria-pressed={mark===value} className={mark===value?(value===verdicts[ref.kind][0]?'chosen positive':'chosen caution'):''} onClick={()=>onMark([ref.id],value)}>{value}</button>)}</div>
    </section>
    <section className="reference-location"><h3 className="pair-heading"><Icon name="file" size={16}/>原文定位</h3><OriginalExcerpt record={record} ref={ref} material={material} onSource={onSource} onLinkSource={onLinkSource} locked={locked}/></section>
    <ReferenceExplanation record={record} item={item} ref={ref} onSource={onSource}/>
  </div>;
}

function Compare({record,refs,initial,onClose}){
  const first=refs.some(ref=>ref.id===initial)?initial:refs[0]?.id;
  const [picks,setPicks]=useState([first,refs.find(ref=>ref.id!==first)?.id]);
  return <Modal title="并排对照原文" open onClose={onClose} className="compare-modal"><div className="compare-columns">{picks.map((id,index)=>{
    const ref=refs.find(row=>row.id===id),material=record.materials.find(row=>row.id===ref?.material);
    return <section key={index}><select aria-label={`第 ${index+1} 份材料`} value={id} onChange={event=>setPicks(value=>value.map((selected,i)=>i===index?event.target.value:selected))}>{refs.map(row=><option key={row.id} value={row.id} disabled={row.id===picks[1-index]}>{sourceName(record,row)} · {row.position}</option>)}</select>{ref&&<><p className="muted">{ref.page?'第 '+ref.page+' 页':'页码未提供'} · {ref.position}</p><blockquote className="original-quotation"><Highlight text={ref.quote||'暂无摘录'}/></blockquote><p>{displayMessageDates(ref.reason)}</p>{material&&<pre className="reference-context">{sourcePage(material,ref)}</pre>}</>}</section>;
  })}</div></Modal>;
}

export function ReferenceMatrix({record,item,citation,onSource,onClose,onMark,onLevel,onNoteOpen,onLinkSource,onEdit,embedded=false,hideTitle=false}){
  const kind=typeof citation==='string'?citation:citation?.kind,initialRef=citation?.refId,initialPoint=citation?.point??-1;
  const legal=isLegalKind(kind),initialType=legal&&initialRef?kind:'all';
  const refs=referenceScope(item.refs||[],kind),multiple=refs.length>1;
  const filters=refKinds.filter(([value])=>refs.some(ref=>ref.kind===value));
  const [type,setType]=useState(initialType),[point,setPoint]=useState(initialPoint),[risk,setRisk]=useState(false);
  const [open,setOpen]=useState(()=>initialRef||firstUnresolved(item,referencesInScope(refs,initialType,initialPoint))),[selected,setSelected]=useState([]);
  const [compare,setCompare]=useState(false),[support,setSupport]=useState(false);
  const activeRow=useRef(null);
  useEffect(()=>{if(initialRef)activeRow.current?.scrollIntoView({block:'nearest'});},[initialRef]);
  const subset=point<0?refs:refs.filter(ref=>points[point]?.[1].includes(ref.id));
  const typeRows=referencesInScope(refs,type,point),visible=typeRows.filter(ref=>!risk||referenceRisk(item,ref));
  const sorted=[...visible].sort((a,b)=>reviewPriority(item,a)-reviewPriority(item,b));
  const riskCount=typeRows.filter(ref=>reviewPriority(item,ref)===0).length;
  const pendingCount=typeRows.filter(ref=>reviewPriority(item,ref)===1).length;
  const confirmedCount=typeRows.length-riskCount-pendingCount;
  const eligible=sorted.filter(ref=>ref.kind==='evidence'&&!referenceMark(item,ref)&&!referenceRisk(item,ref));
  const marked=refs.filter(ref=>referenceMark(item,ref)).length,locked=['pass','retained'].includes(item.status);
  function filter(nextType,nextPoint=point){setType(nextType);setPoint(nextPoint);setRisk(false);setSelected([]);setOpen(firstUnresolved(item,referencesInScope(refs,nextType,nextPoint)));}
  function filterRisk(nextRisk){setRisk(nextRisk);setSelected([]);setOpen(firstUnresolved(item,typeRows.filter(ref=>!nextRisk||referenceRisk(item,ref))));}
  function markAndContinue(ids,value){
    onMark(ids,value);
    const current=visible.find(ref=>ref.id===open&&ids.includes(ref.id));
    if(multiple&&current&&value===verdicts[current.kind]?.[0])setOpen(firstUnresolved(item,visible.filter(ref=>!ids.includes(ref.id))));
  }
  const pair=ref=><ReferencePair key={ref.id} record={record} item={item} ref={ref} point={point} locked={locked} onSource={onSource} onMark={markAndContinue} onLinkSource={onLinkSource} compact={multiple}/>;
  const caseRefs=sorted.filter(ref=>ref.kind==='case');

  return <div className={'reference-matrix '+(embedded?'embedded-reference':'')}>
    {!hideTitle&&(!embedded||multiple)&&<div className="workflow-title reference-title"><h2>{legal?'法条与案例':'证据与反证'} <small>{marked} / {refs.length} 已判断</small></h2>{onClose&&<button className="link" onClick={onClose}>返回当前核验</button>}</div>}
    {multiple&&!legal&&item.id==='due'&&<div className="point-filters"><button className={point<0?'active':''} onClick={()=>filter('all',-1)}>整句材料</button>{points.map(([label],index)=><button key={label} className={point===index?'active':''} onClick={()=>filter('all',index)}>{label}</button>)}</div>}
    {multiple&&<div className="matrix-toolbar">{filters.length>1&&<div className="type-filters">{[['all','全部'],...filters].map(([value,label])=>{const count=value==='all'?subset.length:subset.filter(ref=>ref.kind===value).length;return <button key={value} data-kind={value} disabled={!count} aria-pressed={type===value} className={type===value?'active':''} onClick={()=>filter(value)}>{label} <span>{count}</span></button>;})}</div>}<button className="link" aria-pressed={risk} onClick={()=>filterRisk(!risk)}>{risk?'显示全部':'只看异常'} {riskCount}</button></div>}
    {multiple&&<div className="matrix-review-summary"><span className={riskCount?'matrix-risk-count':''}><Icon name={riskCount?'issue':pendingCount?'pending':'check'} size={15}/>{riskCount?`${riskCount} 份有疑点`:pendingCount?'暂无已识别疑点':typeRows.length?'当前范围均已确认':'当前范围没有引用'}</span>{pendingCount>0&&<span>{pendingCount} 份待核对</span>}{confirmedCount>0&&<span>{confirmedCount} 份已确认</span>}</div>}
    {multiple&&<div className="matrix-column-labels"><span>{legal?'法源':'材料'}</span><span>原文要点</span><span>核验提示</span><span/></div>}
    {sorted.map(ref=>{
      const mark=referenceMark(item,ref),expanded=multiple?open===ref.id:true,abnormal=referenceRisk(item,ref);
      if(!multiple)return <article key={ref.id} ref={ref.id===initialRef?activeRow:null} className="standalone-reference">{pair(ref)}</article>;
      return <article className={'matrix-row '+(expanded?'matrix-row-open':'')} key={ref.id} ref={ref.id===initialRef?activeRow:null}>
        <button className="matrix-row-title" aria-expanded={expanded} onClick={()=>setOpen(expanded?'':ref.id)}>
          <span className="matrix-material-name"><span className={'citation '+ref.kind}>{legal?typeLabel(ref.kind):evidenceLabel(ref)}</span><b>{sourceName(record,ref)}</b></span><span className="matrix-summary-quote">{ref.quote||ref.position||'待补充原文'}</span>
          <span className={'matrix-row-state '+(mark===verdicts[ref.kind]?.[0]?'ok':abnormal?'warn':'muted')}>{(mark||abnormal)&&<Icon name={mark===verdicts[ref.kind]?.[0]?'check':'issue'} size={13}/>} {mark||(abnormal?'有疑点':'待核对')}</span><Icon name="down" size={13}/>
        </button>
        {expanded&&<div className="matrix-detail">{pair(ref)}</div>}
        {!locked&&eligible.some(row=>row.id===ref.id)&&<label className="batch-check matrix-batch"><input type="checkbox" checked={selected.includes(ref.id)} onChange={event=>setSelected(value=>event.target.checked?[...value,ref.id]:value.filter(id=>id!==ref.id))}/> 纳入集中确认</label>}
      </article>;
    })}
    {!sorted.length&&<p className="empty">当前范围没有{risk?'异常':''}引用材料。{risk&&<button className="link" onClick={()=>filterRisk(false)}>显示全部材料</button>}</p>}
    {multiple&&eligible.length>0&&!locked&&<div className="batch-tools"><label className="batch-check"><input type="checkbox" checked={selected.length===eligible.length} onChange={event=>setSelected(event.target.checked?eligible.map(ref=>ref.id):[])}/> 选择当前可确认的证据</label><Button disabled={!selected.length} onClick={()=>{markAndContinue(selected,'一致');setSelected([]);}}>确认所选 {selected.length||''} 份证据</Button></div>}
    {caseRefs.length>0&&(type==='case'||!multiple)&&(!multiple||caseRefs.some(ref=>ref.id===open))&&<CaseFacts record={record} refs={caseRefs}/>}
    <div className="matrix-bottom">{multiple&&<button className="link" onClick={()=>setCompare(true)}>并排对照</button>}<button className="link" onClick={()=>setSupport(value=>!value)}>{item.level||((item.status==='pass')?'整句 · 充分支持':'整句支持程度')} <Icon name="down" size={12}/></button><button className="link" onClick={onNoteOpen}><Icon name="edit" size={13}/>{item.note?.trim()?'核验备注':'添加备注'}</button>{!locked&&<button className="link" onClick={onEdit}>修订正文</button>}</div>
    {support&&<div className="verdict-choices">{levels.map(level=><button key={level} disabled={locked} className={item.level===level?'active':''} onClick={()=>onLevel(level)}>{level}</button>)}</div>}
    {compare&&<Compare record={record} refs={refs} initial={open} onClose={()=>setCompare(false)}/>}
  </div>;
}
