import {useEffect,useRef,useState} from 'react';
import {Button,Modal} from '../components/ui.jsx';
import {businessLabel,reviewDisplayMessage} from '../lib/harness.js';
import {claimTitle} from '../lib/claim-adjustment.js';

const names={ATTRIBUTION:'纠正主张归属',MODIFY:'修改主张',REMOVE:'删除主张',RESTORE:'恢复主张'};
const roles=['原告','被告','上诉人','被上诉人','申请人','被申请人','答辩人','第三人','证人','法院','仲裁庭'];

export function ClaimEditDialog({action,targets,reviewer,planBinding,document,hasReceipt=false,approveOutputs=false,pendingApproval=false,initialChoice,renderChoiceEditor,validateChoice,onSubmit,onClose}){
  const [reason,setReason]=useState('');
  const person=reviewer||'本机操作人';
  const [title,setTitle]=useState(()=>claimTitle(document,targets[0]));
  const [choice,setChoice]=useState(()=>({...initialChoice,approved:initialChoice?.approved===true}));
  const [speaker,setSpeaker]=useState(targets[0]?.claim?.speaker||'');
  const [preview,setPreview]=useState(null),[pending,setPending]=useState(false),[error,setError]=useState('');
  const contentRef=useRef(null);
  useEffect(()=>{if(preview&&contentRef.current)contentRef.current.scrollTop=0;},[preview]);
  const configValue=value=>value?.approved===true?JSON.stringify(Object.fromEntries(Object.keys(value).sort().filter(key=>!['anchors','claimBinding'].includes(key)).map(key=>[key,value[key]]))):'ordinary';
  const changedModes=[title.trim()!==claimTitle(document,targets[0])?'RENAME':null,
    speaker.trim()!==(targets[0]?.claim?.speaker||'')?'ATTRIBUTION':null,
    configValue(choice)!==configValue(initialChoice)?'CONFIGURE':null].filter(Boolean);
  const mode=action==='MODIFY'?(changedModes[0]||'RENAME'):action;
  const explicitApproval=approveOutputs&&['ATTRIBUTION','REMOVE','RESTORE','CONFIGURE'].includes(mode);
  const input={action:mode,planBinding,targets:targets.map(row=>({checkId:row.candidate_id,binding:row.claim.binding})),reason,reviewer:person,
    approveOutputs:explicitApproval,outputs:mode==='ATTRIBUTION'?[{speaker}]:mode==='RENAME'?[{title}]:mode==='CONFIGURE'?[{choice:{...choice,anchors:targets[0].anchors,claimBinding:targets[0].claim.binding}}]:[]};
  const update=fn=>{fn();setPreview(null);setError('');};
  const changeChoice=changes=>update(()=>setChoice(previous=>({...previous,...changes})));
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
  const choiceError=mode==='CONFIGURE'?validateChoice?.(targets[0],choice):'';
  const unchanged=action==='MODIFY'&&changedModes.length===0||action==='ATTRIBUTION'&&speaker.trim()===targets[0]?.claim?.speaker;
  const conflictingChanges=action==='MODIFY'&&changedModes.length>1;
  return <Modal open onClose={()=>{if(!pending)onClose();}} title={names[action]} className="claim-edit-modal">
    <div className="claim-edit-content" ref={contentRef}>
      <p className="muted">{document?.title||document?.name||'当前工作稿'} · 核对原文与本次调整</p>
      <div className="claim-edit-originals"><h3>原文表述</h3>{targets.map(row=><blockquote key={row.candidate_id}>{row.statement}<small>{businessLabel(row.claim.speaker,'归属待核')}</small></blockquote>)}</div>
      {!preview&&<>
      {action==='MODIFY'&&<><div className="field-grid form-grid dense"><label className="field">显示标题（选填）<input aria-label="显示标题（选填）" value={title} maxLength={80} onChange={e=>update(()=>setTitle(e.target.value))}/></label><label className="field">陈述归属<select aria-label="陈述归属" value={speaker} onChange={e=>update(()=>setSpeaker(e.target.value))}>{[...new Set([speaker,...roles])].map(role=><option key={role}>{role}</option>)}</select></label></div><label className="field">核验主张<textarea rows={2} readOnly value={targets[0].statement}/></label>{renderChoiceEditor&&renderChoiceEditor(targets[0],choice,changeChoice)}<p className="small-text">工作稿原文保持对应定位，正文修订可在律师复核中处理。</p>{choiceError&&<p className="warn">{choiceError}</p>}{conflictingChanges&&<p className="warn">请先保存一项修改，再调整其余内容。</p>}</>}
      {mode==='REMOVE'&&<div className="claim-edit-note"><b>移除独立主张</b><p>该内容转为原文核验事项，必要来源、全文覆盖及律师复核要求继续有效。可随时恢复独立主张。</p></div>}
      {mode==='RESTORE'&&<div className="claim-edit-note"><b>恢复为独立主张</b><p>按当前原文、来源及依赖重新确认，并继续办理受影响事项。</p></div>}
      {action!=='MODIFY'&&mode==='ATTRIBUTION'&&<label className="field">纠正后的陈述者<input list="claim-speakers" value={speaker} maxLength={80} onChange={e=>update(()=>setSpeaker(e.target.value))}/><datalist id="claim-speakers">{roles.map(role=><option key={role} value={role}/>)}</datalist></label>}
      <label className="field">{mode==='REMOVE'?'删除理由':mode==='RESTORE'?'恢复理由':'修改理由'}（必填）<textarea rows={3} value={reason} maxLength={2000} onChange={e=>update(()=>setReason(e.target.value))} placeholder="记录本次调整的具体原因"/></label>
      </>}
      {preview&&<><section className="claim-edit-section claim-edit-preview" aria-live="polite"><h3>影响范围确认</h3>{preview.displayOnly?<div className="claim-edit-note"><b>{preview.title}</b><p>核验范围和现有有效结论保持有效，无需定向重核。</p></div>:<><div className="workflow-risk-banner">影响 {preview.affectedCheckIds.length} 项主张 · 当前关联 {preview.requiredFragmentIds?.length||0} 个片段。</div><p>{hasReceipt?'受影响事项完成批准后，将确认本轮定向重核范围。':'当前调整并入首次智能核验。'}</p>{preview.outputs.map(row=><article key={row.check_id}><div className="between"><b>{mode==='REMOVE'?'原文核验事项':businessLabel(row.speaker,'归属待核')}</b><span className={row.state==='VERIFIED'?'ok':'warn'}>{row.state==='VERIFIED'?'当前独立规则已核对':'仍需独立复核'}</span></div><p>{row.statement}</p></article>)}{preview.affectedClaims?.length>0&&<div className="recheck-affected"><b>实际影响事项（{preview.affectedClaims.length} 项）</b><ul>{preview.affectedClaims.map(row=><li key={row.checkId}><b>{row.statement}{row.truncated?'…':''}</b><small>{row.originalOnly?'原文核验事项':row.state==='VERIFIED'?'当前主张':'仍待复核'}</small></li>)}</ul></div>}{!canApprove&&<p className="warn">当前输出仍须结合最新准备结果核对批准条件。</p>}</>}</section><section className="claim-edit-section"><h3>编辑记录</h3><p>{reason}</p><small className="muted">复核人 · {person}</small></section></>}
      {error&&<p role="alert" className="error">{reviewDisplayMessage(error)}</p>}
    </div>
    <div className="dialog-actions"><Button disabled={pending} onClick={preview?()=>update(()=>{}):onClose}>{preview?'返回修改':'取消'}</Button><Button primary disabled={pending||!reason.trim()||!person.trim()||unchanged||conflictingChanges||Boolean(choiceError)||mode==='ATTRIBUTION'&&!speaker.trim()||mode==='RENAME'&&!title.trim()} onClick={()=>submit(Boolean(preview))}>{pending?'正在校验…':preview?commitLabel:'预览影响'}</Button></div>
  </Modal>;
}
