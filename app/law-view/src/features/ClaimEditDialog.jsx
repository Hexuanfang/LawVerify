import {useEffect,useRef,useState} from 'react';
import {Button,Modal} from '../components/ui.jsx';
import {businessLabel,reviewDisplayMessage} from '../lib/harness.js';
import {claimTitle} from '../lib/claim-adjustment.js';

const names={SPLIT:'拆分主张',MERGE:'合并主张',ATTRIBUTION:'纠正主张归属',MODIFY:'修改主张',REMOVE:'删除主张',RESTORE:'恢复主张'};
const roles=['原告','被告','上诉人','被上诉人','申请人','被申请人','答辩人','第三人','证人','法院','仲裁庭'];

export function ClaimEditDialog({action,targets,reviewer,planBinding,document,hasReceipt=false,approveOutputs=false,pendingApproval=false,initialChoice,renderChoiceEditor,validateChoice,onSubmit,onClose}){
  const [reason,setReason]=useState(''),[person,setPerson]=useState(reviewer||'本机操作人');
  const [mode,setMode]=useState(action==='MODIFY'?'RENAME':action),[title,setTitle]=useState(()=>claimTitle(document,targets[0]));
  const [choice,setChoice]=useState(()=>({...initialChoice,approved:initialChoice?.approved===true}));
  const [speaker,setSpeaker]=useState(targets[0]?.claim?.speaker||'');
  const [anchorIndex,setAnchorIndex]=useState(0),[parts,setParts]=useState([]);
  const [preview,setPreview]=useState(null),[pending,setPending]=useState(false),[error,setError]=useState('');
  const sourceRef=useRef(null),contentRef=useRef(null);
  useEffect(()=>{if(preview&&contentRef.current)contentRef.current.scrollTop=0;},[preview]);
  const anchors=targets[0]?.sourceAnchors||[];
  const source=anchors[anchorIndex];
  const explicitApproval=approveOutputs&&['ATTRIBUTION','REMOVE','RESTORE','CONFIGURE'].includes(mode);
  const input={action:mode,planBinding,targets:targets.map(row=>({checkId:row.candidate_id,binding:row.claim.binding})),reason,reviewer:person,
    approveOutputs:explicitApproval,outputs:mode==='SPLIT'?parts:mode==='ATTRIBUTION'?[{speaker}]:mode==='RENAME'?[{title}]:mode==='CONFIGURE'?[{choice:{...choice,anchors:targets[0].anchors,claimBinding:targets[0].claim.binding}}]:[]};
  const update=fn=>{fn();setPreview(null);setError('');};
  const changeChoice=changes=>update(()=>setChoice(previous=>({...previous,...changes})));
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
  const canApprove=explicitApproval&&preview?.outputs.some(row=>row.state==='VERIFIED');
  const commitLabel=mode==='RENAME'?(pendingApproval&&approveOutputs?'保存并批准本项':'保存标题'):mode==='REMOVE'&&canApprove?'移除并批准原文核验':mode==='RESTORE'&&canApprove?'恢复并批准本项':canApprove?'保存并批准本项':mode==='REMOVE'?'移除并保留待核':mode==='RESTORE'?'恢复并保留待核':'保存并核对影响项';
  const configValue=value=>value?.approved===true?JSON.stringify(Object.fromEntries(Object.keys(value).sort().filter(key=>!['anchors','claimBinding'].includes(key)).map(key=>[key,value[key]]))):'ordinary';
  const choiceError=mode==='CONFIGURE'?validateChoice?.(targets[0],choice):'';
  const unchanged=mode==='RENAME'&&title.trim()===claimTitle(document,targets[0])||mode==='ATTRIBUTION'&&speaker.trim()===targets[0]?.claim?.speaker||mode==='CONFIGURE'&&configValue(choice)===configValue(initialChoice);
  return <Modal open onClose={()=>{if(!pending)onClose();}} title={names[action]} className="claim-edit-modal">
    <div className="claim-edit-content" ref={contentRef}>
      <p className="muted">{document?.title||document?.name||'当前工作稿'} · 核对原文与本次调整</p>
      <div className="claim-edit-originals"><h3>原文表述</h3>{targets.map(row=><blockquote key={row.candidate_id}>{row.statement}<small>{businessLabel(row.claim.speaker,'归属待核')}</small></blockquote>)}</div>
      {!preview&&<>
      {action==='MODIFY'&&<div className="claim-edit-mode" role="group" aria-label="修改内容">{[['RENAME','显示标题'],['ATTRIBUTION','纠正归属'],['CONFIGURE','必要来源']].map(([id,label])=><button type="button" key={id} aria-pressed={mode===id} disabled={pending||id==='CONFIGURE'&&!approveOutputs} onClick={()=>update(()=>setMode(id))}>{label}</button>)}</div>}
      {mode==='RENAME'&&<><label className="field">主张显示标题<input aria-label="主张显示标题" value={title} maxLength={160} onChange={e=>update(()=>setTitle(e.target.value))}/></label><p className="muted">标题用于清单检索与识别，原文、来源及现有核验绑定继续有效。</p></>}
      {mode==='REMOVE'&&<div className="claim-edit-note"><b>移除独立主张</b><p>该内容转为原文核验事项，必要来源、全文覆盖及律师复核要求继续有效。可随时恢复独立主张。</p></div>}
      {mode==='RESTORE'&&<div className="claim-edit-note"><b>恢复为独立主张</b><p>按当前原文、来源及依赖重新确认，并继续办理受影响事项。</p></div>}
      {action==='SPLIT'&&<section className="claim-edit-section">
        <h3>选择原文范围</h3><p className="muted">拖选文字，为每个独立陈述添加一项。共同限定语可添加到相应主张。</p>
        {anchors.length>1&&<label className="field">原文位置<select value={anchorIndex} onChange={e=>setAnchorIndex(Number(e.target.value))}>{anchors.map((row,index)=><option key={index} value={index}>第 {index+1} 处 · {row.quote.slice(0,28)}</option>)}</select></label>}
        <textarea className="claim-edit-source" ref={sourceRef} key={anchorIndex} rows={4} readOnly aria-label="选取拆分原文" value={source?.quote||''}/>
        <div className="claim-edit-tools"><Button disabled={pending||!source} onClick={()=>addPart(false)}>添加为新主张</Button><Button disabled={pending||!parts.length} onClick={()=>addPart(true)}>补充到上一项</Button></div>
        <ol className="claim-edit-parts">{parts.map((part,index)=><li key={index}><div>{part.anchors.map(a=>a.quote).join('；')}</div><button type="button" className="link" onClick={()=>update(()=>setParts(rows=>rows.filter((_,i)=>i!==index)))} disabled={pending}>移除</button></li>)}</ol>
      </section>}
      {action==='MERGE'&&<p className="claim-edit-note">合并保留各处原文，并重新检查陈述归属、限定条件及来源要求。</p>}
      {mode==='ATTRIBUTION'&&<label className="field">纠正后的陈述者<input list="claim-speakers" value={speaker} maxLength={80} onChange={e=>update(()=>setSpeaker(e.target.value))}/><datalist id="claim-speakers">{roles.map(role=><option key={role} value={role}/>)}</datalist></label>}
      {mode==='CONFIGURE'&&renderChoiceEditor&&<div className="claim-edit-section">{renderChoiceEditor(targets[0],choice,changeChoice)}{choiceError&&<p className="warn">{choiceError}</p>}</div>}
      <label className="field">复核人<input value={person} maxLength={160} onChange={e=>update(()=>setPerson(e.target.value))}/></label>
      <label className="field">{mode==='REMOVE'?'删除理由':mode==='RESTORE'?'恢复理由':'修改理由'}（必填）<textarea rows={3} value={reason} maxLength={2000} onChange={e=>update(()=>setReason(e.target.value))} placeholder="记录本次调整的具体原因"/></label>
      </>}
      {preview&&<><section className="claim-edit-section claim-edit-preview" aria-live="polite"><h3>影响范围确认</h3>{preview.displayOnly?<div className="claim-edit-note"><b>{preview.title}</b><p>核验范围和现有有效结论保持有效，无需定向重核。</p></div>:<><div className="workflow-risk-banner">影响 {preview.affectedCheckIds.length} 项主张 · 当前关联 {preview.requiredFragmentIds?.length||0} 个片段。</div><p>{hasReceipt?'受影响事项完成批准后，将确认本轮定向重核范围。':'当前调整并入首次智能核验。'}</p>{preview.outputs.map(row=><article key={row.check_id}><div className="between"><b>{mode==='REMOVE'?'原文核验事项':businessLabel(row.speaker,'归属待核')}</b><span className={row.state==='VERIFIED'?'ok':'warn'}>{row.state==='VERIFIED'?'当前独立规则已核对':'仍需独立复核'}</span></div><p>{row.statement}</p></article>)}{preview.affectedClaims?.length>0&&<details className="recheck-affected" open={preview.affectedClaims.length<=5||undefined}><summary>查看实际影响事项（{preview.affectedClaims.length} 项）</summary><ul>{preview.affectedClaims.map(row=><li key={row.checkId}><b>{row.statement}{row.truncated?'…':''}</b><small>{row.originalOnly?'原文核验事项':row.state==='VERIFIED'?'当前主张':'仍待复核'}</small></li>)}</ul></details>}{!canApprove&&<p className="warn">当前输出仍须结合最新准备结果核对批准条件。</p>}</>}</section><section className="claim-edit-section"><h3>编辑记录</h3><p>{reason}</p><small className="muted">复核人 · {person}</small></section></>}
      {error&&<p role="alert" className="error">{reviewDisplayMessage(error)}</p>}
    </div>
    <div className="dialog-actions"><Button disabled={pending} onClick={preview?()=>update(()=>{}):onClose}>{preview?'返回修改':'取消'}</Button><Button primary disabled={pending||!reason.trim()||!person.trim()||unchanged||Boolean(choiceError)||mode==='SPLIT'&&parts.length<2||mode==='ATTRIBUTION'&&!speaker.trim()||mode==='RENAME'&&!title.trim()} onClick={()=>submit(Boolean(preview))}>{pending?'正在校验…':preview?commitLabel:'预览影响'}</Button></div>
  </Modal>;
}
