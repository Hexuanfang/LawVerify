import {useEffect,useRef,useState} from 'react';
import {Button,Modal} from '../components/ui.jsx';
import {businessLabel,reviewDisplayMessage} from '../lib/harness.js';

const names={SPLIT:'拆分主张',MERGE:'合并主张',ATTRIBUTION:'纠正主张归属'};
const roles=['原告','被告','上诉人','被上诉人','申请人','被申请人','答辩人','第三人','证人','法院','仲裁庭'];

export function ClaimEditDialog({action,targets,reviewer,planBinding,onSubmit,onClose}){
  const [reason,setReason]=useState(''),[person,setPerson]=useState(reviewer||'本机操作人');
  const [speaker,setSpeaker]=useState(targets[0]?.claim?.speaker||'');
  const [anchorIndex,setAnchorIndex]=useState(0),[parts,setParts]=useState([]);
  const [preview,setPreview]=useState(null),[pending,setPending]=useState(false),[error,setError]=useState('');
  const sourceRef=useRef(null),contentRef=useRef(null);
  useEffect(()=>{if(preview&&contentRef.current)contentRef.current.scrollTop=0;},[preview]);
  const anchors=targets[0]?.sourceAnchors||[];
  const source=anchors[anchorIndex];
  const input={action,planBinding,targets:targets.map(row=>({checkId:row.candidate_id,binding:row.claim.binding})),reason,reviewer:person,
    outputs:action==='SPLIT'?parts:action==='ATTRIBUTION'?[{speaker}]:[]};
  const update=fn=>{fn();setPreview(null);setError('');};
  function addPart(append){
    const box=sourceRef.current;
    if(!source||!box||box.selectionStart===box.selectionEnd){setError('请在原文中选中连续文字后再添加。');return;}
    const left=box.selectionStart,right=box.selectionEnd;
    const anchor={...source,start:source.start+left,end:source.start+right,quote:source.quote.slice(left,right)};
    update(()=>setParts(previous=>append&&previous.length?[...previous.slice(0,-1),{anchors:[...previous.at(-1).anchors,anchor]}]:[...previous,{anchors:[anchor]}]));
  }
  async function submit(commit){
    setPending(true);setError('');
    try{
      const value=await onSubmit({...input,...(commit?{previewDigest:preview.previewDigest}:{})},commit);
      if(commit)onClose();else setPreview(value);
    }catch(issue){setError(issue.message||String(issue));}
    finally{setPending(false);}
  }
  return <Modal open onClose={()=>{if(!pending)onClose();}} title={names[action]} className="claim-edit-modal">
    <div className="claim-edit-content" ref={contentRef}>
      <p className="muted">当前工作稿 · 编辑结构并记录理由，后续将独立复核，确认是否可以核验。</p>
      <div className="claim-edit-originals">{targets.map(row=><blockquote key={row.candidate_id}>{row.statement}<small>{businessLabel(row.claim.speaker,'归属待核')}</small></blockquote>)}</div>
      {!preview&&<>
      {action==='SPLIT'&&<section className="claim-edit-section">
        <h3>选择原文范围</h3><p className="muted">拖选文字，为每个独立陈述添加一项。共同限定语可添加到相应主张。</p>
        {anchors.length>1&&<label className="field">原文位置<select value={anchorIndex} onChange={e=>setAnchorIndex(Number(e.target.value))}>{anchors.map((row,index)=><option key={index} value={index}>第 {index+1} 处 · {row.quote.slice(0,28)}</option>)}</select></label>}
        <textarea className="claim-edit-source" ref={sourceRef} key={anchorIndex} rows={4} readOnly aria-label="选取拆分原文" value={source?.quote||''}/>
        <div className="claim-edit-tools"><Button disabled={pending||!source} onClick={()=>addPart(false)}>添加为新主张</Button><Button disabled={pending||!parts.length} onClick={()=>addPart(true)}>补充到上一项</Button></div>
        <ol className="claim-edit-parts">{parts.map((part,index)=><li key={index}><div>{part.anchors.map(a=>a.quote).join('；')}</div><button type="button" className="link" onClick={()=>update(()=>setParts(rows=>rows.filter((_,i)=>i!==index)))} disabled={pending}>移除</button></li>)}</ol>
      </section>}
      {action==='MERGE'&&<p className="claim-edit-note">合并保留各处原文，并重新检查陈述归属、限定条件及来源要求。</p>}
      {action==='ATTRIBUTION'&&<label className="field">纠正后的陈述者<input list="claim-speakers" value={speaker} maxLength={80} onChange={e=>update(()=>setSpeaker(e.target.value))}/><datalist id="claim-speakers">{roles.map(role=><option key={role} value={role}/>)}</datalist></label>}
      <label className="field">复核人<input value={person} maxLength={160} onChange={e=>update(()=>setPerson(e.target.value))}/></label>
      <label className="field">编辑理由（必填）<textarea rows={3} value={reason} maxLength={2000} onChange={e=>update(()=>setReason(e.target.value))} placeholder="说明拆分边界、合并依据或归属纠正理由…"/></label>
      </>}
      {preview&&<><section className="claim-edit-section claim-edit-preview" aria-live="polite"><h3>提交预览</h3><div className="workflow-risk-banner">影响 {preview.affectedCheckIds.length} 项主张及其现有确认。</div>{preview.outputs.map(row=><article key={row.check_id}><div className="between"><b>{businessLabel(row.speaker,'归属待核')}</b><span className={row.state==='VERIFIED'?'ok':'warn'}>{row.state==='VERIFIED'?'独立规则已核对':'仍需独立复核'}</span></div><p>{row.statement}</p></article>)}</section><section className="claim-edit-section"><h3>编辑记录</h3><p>{reason}</p><small className="muted">复核人 · {person}</small></section></>}
      {error&&<p role="alert" className="error">{reviewDisplayMessage(error)}</p>}
    </div>
    <div className="dialog-actions"><Button disabled={pending} onClick={preview?()=>update(()=>{}):onClose}>{preview?'返回修改':'取消'}</Button><Button primary disabled={pending||!reason.trim()||!person.trim()||action==='SPLIT'&&parts.length<2||action==='ATTRIBUTION'&&!speaker.trim()} onClick={()=>submit(Boolean(preview))}>{pending?'正在校验…':preview?'确认提交并复核修改':'预览修改及影响'}</Button></div>
  </Modal>;
}
