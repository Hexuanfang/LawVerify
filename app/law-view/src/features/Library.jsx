import { useEffect, useState } from 'react';
import { Button, Icon, Modal } from '../components/ui.jsx';
import { AuthEntry } from './auth/AuthEntry.jsx';
import { BatchIntakeDialog } from './BatchIntake.jsx';
import { WorkflowBrandBar } from '../components/WorkflowShell.jsx';
import { priorityItem, progress, needsSupply } from '../lib/review.js';
import { accountRequest, checkSystemUpdate, currentAppVersion, nativeAvailable, openAccountWebsite } from '../lib/native.js';
import { pendingReviewDocuments, reviewCaseCause } from '../lib/harness.js';
import { caseDocuments, caseProcedureLabel, caseReferenceNumbers, caseStageLabel } from '../lib/case-documents.js';
import { supplementTaskState } from '../lib/supplement-tasks.js';

export function Auth({onEnter}){
  const native=nativeAvailable();
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const [currentVersion,setCurrentVersion]=useState(null);
  const [updateVersion,setUpdateVersion]=useState(null);
  useEffect(()=>{
    if(!native)return;
    let live=true;
    currentAppVersion().then(version=>{if(live)setCurrentVersion(version);}).catch(()=>{});
    checkSystemUpdate().then(version=>{if(live)setUpdateVersion(version);}).catch(()=>{});
    return ()=>{live=false;};
  },[native]);
  async function sendCode({phone,purpose}){
    if(!native){setError('演示验证码为 123456（未发送短信）。');return {challengeId:'demo-code',retryAfterSeconds:10,expiresInSeconds:300};}
    setBusy(true);setError('');
    try{return await accountRequest('sms/send',{phone,purpose});}
    catch(issue){setError(issue.message||String(issue));}finally{setBusy(false);}
  }
  async function submit(action,credentials){
    const register=action.endsWith('register'),phoneMode=action.startsWith('phone/');
    if(register&&(credentials.ownerName.length<2||credentials.organizationName.length<2)){setError('请填写有效的机构名称及姓名。');return;}
    if(native){
      setBusy(true);setError('');
      try{
        const data=await accountRequest(action,credentials);
        await onEnter({mode:'online',identity:data.user.email||data.user.phone,token:data.token,profile:{name:data.user.name,
          organization:data.organization.name,email:data.user.email,phone:data.user.phone,pointsBalance:data.pointsBalance}});
      }catch(issue){setError(issue.message||String(issue));}finally{setBusy(false);}
      return;
    }
    if(phoneMode&&(credentials.challengeId!=='demo-code'||credentials.code!=='123456')){setError('请输入演示验证码 123456。');return;}
    const identity=phoneMode?credentials.phone.slice(0,3)+'****'+credentials.phone.slice(-4):credentials.email.replace(/^(.).*?@/,'$1***@');
    await onEnter({mode:'demo',identity,profile:register?{name:credentials.ownerName,organization:credentials.organizationName}:null});
  }
  function website(page){
    if(native)openAccountWebsite(page).catch(issue=>setError(issue.message||String(issue)));
    else setError(page==='register'?'当前为离线演示工作台，暂未接入官网注册。':'当前为离线演示工作台，可在正式版打开产品官网。');
  }
  return <AuthEntry busy={busy} error={error} demo={!native} currentVersion={currentVersion} updateVersion={updateVersion} onClearError={()=>setError('')} onSubmit={submit}
    onSendCode={sendCode} onWebsite={website} onUpdate={()=>website('download')}/>;
}

export function AccountPage({profile,session,onSave,onBack,onLogout,backLabel='返回案件库'}){
  const native=nativeAvailable();
  const online=native&&session?.mode==='online';
  const [cloudProfile,setCloudProfile]=useState(null);
  const [name,setName]=useState(profile.name);
  const [organization,setOrganization]=useState(profile.organization);
  const [profileMessage,setProfileMessage]=useState('');
  const [passwords,setPasswords]=useState({current:'',next:'',confirmation:''});
  const [passwordError,setPasswordError]=useState(''),[passwordMessage,setPasswordMessage]=useState('');
  const changed=name.trim()!==profile.name||organization.trim()!==profile.organization;
  const signedIn=session?.mode==='demo';
  const identity=(signedIn&&session.identity)||'shenlawyer@example.test';
  const isEmail=identity.includes('@');
  const loginLabel=isEmail?'邮箱':'手机号';

  useEffect(()=>{
    if(!online||!session.token)return;
    let live=true;
    accountRequest('profile',undefined,session.token).then(data=>{if(live)setCloudProfile(data);}).catch(()=>{});
    return ()=>{live=false;};
  },[online,session?.token]);

  const displayName=(online?cloudProfile?.user?.name||profile.name:profile.name)||'律师';
  const displayOrganization=cloudProfile?.organization?.name||profile.organization||'';
  const accountEmail=cloudProfile?.user?.email||profile.email||session?.identity||'';
  const loginEmail=accountEmail.includes('@')&&!accountEmail.toLowerCase().endsWith('@phone.lawverify.invalid')?accountEmail:'';
  const accountPhone=cloudProfile?.user?.maskedPhone||profile.phone||(!accountEmail.includes('@')?accountEmail:'');
  const loginPhone=accountPhone.replace(/^(\d{3})\d{4}(\d{4})$/,'$1****$2');
  const summaryIdentity=native?(online?loginEmail||loginPhone||'手机号账号':'离线工作台'):`${identity} · ${signedIn?'演示账号':'离线演示'}`;
  const balance=native?(online?profile.pointsBalance:null):2860;

  function loginSection(label,value,hint){
    return <section className="account-section account-security">
      <h2>账号安全</h2>
      <label className="account-row"><span>登录{label}</span><span className="account-readonly"><input aria-label={label} readOnly tabIndex={-1} value={value}/><small>不可修改</small></span></label>
      {hint&&<p className="account-hint">{hint}</p>}
    </section>;
  }

  function saveProfile(event){
    event.preventDefault();
    if(!name.trim()||!changed)return;
    const updated={name:name.trim(),organization:organization.trim()};
    onSave(updated);setName(updated.name);setOrganization(updated.organization);
    setProfileMessage('账号资料已保存');
  }

  function changePassword(field,value){
    setPasswords(previous=>({...previous,[field]:value}));
    setPasswordError('');setPasswordMessage('');
  }

  function savePassword(event){
    event.preventDefault();
    const {current,next,confirmation}=passwords;
    if(!current){setPasswordError('请输入当前密码。');return;}
    if(next.length<8){setPasswordError('新密码至少 8 位。');return;}
    if(next!==confirmation){setPasswordError('两次输入的新密码不一致。');return;}
    if(next===current){setPasswordError('新密码不能与当前密码相同。');return;}
    setPasswords({current:'',next:'',confirmation:''});
    setPasswordError('');setPasswordMessage('密码修改演示成功，正式账号密码需通过账号服务更新。');
  }

  return <div className="account-screen">
    <WorkflowBrandBar/>
    <main className="account-scroll" aria-label="账号设置"><div className="account-content">
      <header className="account-page-heading"><div><h1>账号设置</h1><p className="muted">查看账号资料、登录状态和积分。</p></div><Button className="account-back" icon="left" autoFocus onClick={onBack}>{backLabel}</Button></header>
      <header className="account-summary">
        <span className="profile-avatar" aria-hidden="true">{Array.from(displayName)[0]}</span>
        <div className="account-identity"><h2>{displayName}</h2>{displayOrganization&&<small>{displayOrganization}</small>}<div className="account-identity-status"><small title={summaryIdentity}>{summaryIdentity}</small><span className={'workflow-tag '+(online||signedIn?'success':'')}>{online||signedIn?'已登录':'离线使用'}</span></div></div>
        {balance!=null&&<div className="account-credit"><small>可用积分{native?'':' · 示例'}</small><strong>{balance.toLocaleString('zh-CN')}</strong></div>}
      </header>
      {native?<>
        <section className="account-section account-primary">
          <h2>{online?'基本资料':'账号管理'}</h2>
          {online?<>
            <label className="account-row"><span>显示名称</span><input readOnly value={displayName}/></label>
            <label className="account-row"><span>律所 / 单位</span><input readOnly value={displayOrganization}/></label>
            {loginEmail&&loginPhone&&<label className="account-row"><span>绑定手机号</span><input readOnly value={loginPhone}/></label>}
          </>:<p className="account-hint">登录后可使用云端核验。</p>}
          <div className="account-actions"><Button primary onClick={()=>{setProfileMessage('');openAccountWebsite('account').catch(issue=>setProfileMessage(issue.message||String(issue)));}}>前往账户中心</Button></div>
          {profileMessage&&<p className="account-error" role="alert">{profileMessage}</p>}
        </section>
        {online&&(loginEmail||loginPhone)&&loginSection(loginEmail?'邮箱':'手机号',loginEmail||loginPhone,loginEmail?'邮箱为登录凭证，如需变更请联系管理员。':'')}
        <section className="account-section account-session" aria-label="登录状态"><div><h2>登录状态</h2><p className="muted">{online?'已登录，当前案卷保存在本机。':'当前使用离线工作台。'}</p></div><Button onClick={onLogout}>{online?'退出登录':'登录账号'}</Button></section>
      </>:<>
      <section className="account-section account-primary">
        <h2>基本资料</h2>
        <form onSubmit={saveProfile}>
          <label className="account-row"><span>显示名称</span><input required maxLength={24} value={name} onChange={event=>{setName(event.target.value);setProfileMessage('');}}/></label>
          <label className="account-row"><span>律所 / 单位</span><input maxLength={48} value={organization} onChange={event=>{setOrganization(event.target.value);setProfileMessage('');}} placeholder="如：北京某某律师事务所"/></label>
          <div className="account-actions"><Button primary type="submit" disabled={!changed||!name.trim()}>保存资料</Button>{(changed||profileMessage)&&<small role="status" className={changed?'warn':'ok'}>{changed?'有未保存的修改':profileMessage}</small>}</div>
        </form>
      </section>
      <div className="account-security-column">{loginSection(loginLabel,identity,`${loginLabel}为账号登录凭证，如需变更请联系管理员。${!signedIn?'当前显示示例账号。':''}`)}
      <details className="account-section account-password">
        <summary>修改密码 <Icon name="down" size={15}/></summary>
        <p className="account-hint">当前为演示环境，请使用示例密码进行操作。</p>
        <form onSubmit={savePassword} autoComplete="off">
          {[
            ['current','当前密码'],
            ['next','新密码','至少 8 位'],
            ['confirmation','确认新密码'],
          ].map(([field,label,placeholder])=><label className="account-row" key={field}><span>{label}</span><input type="password" autoComplete="off" value={passwords[field]} placeholder={placeholder} onChange={event=>changePassword(field,event.target.value)}/></label>)}
          {passwordError&&<p className="account-error" role="alert">{passwordError}</p>}
          <div className="account-actions"><Button primary type="submit" disabled={Object.values(passwords).some(value=>!value)}>修改密码</Button>{passwordMessage&&<small className="ok" role="status">{passwordMessage}</small>}</div>
        </form>
      </details></div>
      <section className="account-section account-session" aria-label="登录状态">
        <div><h2>登录状态</h2><p className="muted">{signedIn?'演示账号已登录。':'当前使用离线演示。'}</p></div><Button onClick={onLogout}>{signedIn?'退出登录':'登录 LawVerify 账号'}</Button>
      </section>
      </>}
    </div></main>
  </div>;
}

function recentTaskDescription(record,next,total){
  if(nativeAvailable()&&!record.demo&&pendingReviewDocuments(record).length)return '按已保存的材料与核验回执继续处理。';
  if(record.documents.some(doc=>doc.phase==='awaiting'))return '文书或材料已更新，请重新核验当前保存版本。';
  if(!next)return total.total?'核验事项已完成，可以查看报告并导出 Word。':record.documents.length?(nativeAvailable()?'打开案件并启动智能深度核验，随后逐句复核。':'导入核验回执后，即可开始逐句核验。'):'先导入待核文书，再关联案卷中的原始材料。';
  if(next.materialChange||next.materialChanges?.length)return '原材料解析已修正，复核受影响的正文和已有结论。';
  if(next.supplement?.pending)return '补充已核实的材料原文，继续复核受影响的事项。';
  if(record.demo&&next.id==='due'){
    if(next.status==='waiting'&&next.step==='receipt')return '补齐可核实的收票回执，再继续核对付款期限。';
    return {receipt:'核实收票日，关联复核付款期限和损失起算日。',impact:'核对两项日期候选，采纳后同步关联正文。',references:'集中核对尚未确认的引用用途，沿用已有结论。',whole:'日期和引用用途已核对，最后确认整句。'}[next.step]||'确认本句的付款条件与日期依据。';
  }
  if(needsSupply(next))return next.reason?.trim()||'补齐当前主张所需的材料，继续核验有关依据。';
  return next.reason?.trim()||'核对本句引用的事实与依据，沿用已完成的独立结论。';
}


function PointsBalanceWarning({balance,onClose}){
  const [opening,setOpening]=useState(false),[error,setError]=useState('');
  async function openAccount(){
    setOpening(true);setError('');
    try{await openAccountWebsite('account');onClose();}
    catch{setError('无法打开账户中心，请稍后重试。');setOpening(false);}
  }
  return <Modal open title="当前积分不足" onClose={onClose} className="points-warning-modal" descriptionId="points-warning-balance points-warning-description">
    <p id="points-warning-balance" className="points-warning-balance"><span>剩余积分</span><strong>{balance.toLocaleString('zh-CN')}</strong><span>分</span></p>
    <p id="points-warning-description">在线核验等积分功能暂不可用，请充值后继续。</p>
    {error&&<p role="alert" className="error">{error}</p>}
    <div className="dialog-actions"><Button onClick={onClose}>稍后处理</Button><Button primary disabled={opening} onClick={openAccount}>{opening?'正在打开…':'前往账户中心'}</Button></div>
  </Modal>;
}

export function CaseLibrary({cases,active,onOpen,onCreate,onDelete,busy=false,onAccount,onTasks,notice,pointsWarning,onDismissPointsWarning}){
  const [query,setQuery]=useState(''),[filter,setFilter]=useState('all'),[modal,setModal]=useState(false);
  const [deleteId,setDeleteId]=useState(null),[deleting,setDeleting]=useState(false),[deleteError,setDeleteError]=useState('');
  const deleteTarget=cases.find(row=>row.id===deleteId);
  function requestDelete(record){setDeleteId(record.id);setDeleteError('');}
  function closeDelete(){if(!deleting){setDeleteId(null);setDeleteError('');}}
  async function confirmDelete(){
    if(deleting||!deleteTarget)return;
    setDeleting(true);setDeleteError('');
    try{await onDelete(deleteTarget.id);setDeleteId(null);}
    catch(issue){setDeleteError(issue.message||String(issue));}
    finally{setDeleting(false);}
  }
  const entries=cases.map(record=>{const docs=caseDocuments(record,nativeAvailable());const count=progress(docs.filter(row=>!row.stale&&row.state!=='reference').flatMap(row=>row.items));const machine=docs.some(row=>row.state==='machine'),review=docs.some(row=>row.state==='review');return {record:{...record,type:reviewCaseCause(record)},count,state:machine||review?'pending':docs.some(row=>row.state==='complete')?'complete':'intake',label:machine?'待核验':review?'待律师复核':docs.some(row=>row.state==='complete')?'复核完成':record.documents.length?'专项对照':'待入卷'};});
  const filters=[['all','全部'],['pending','待处理'],['complete','已完成'],['intake','待入卷']];
  const shown=entries.filter(({record,state})=>(filter==='all'||state===filter)&&(record.title+' '+record.id+' '+record.type+' '+caseReferenceNumbers(record)).includes(query.trim())),activeItems=caseDocuments(active,nativeAvailable()).filter(row=>!row.stale&&row.state!=='reference').flatMap(row=>row.items),total=progress(activeItems),next=priorityItem(activeItems);
  const intakeState=active.documents.length?(nativeAvailable()?'待核验':'待导入核验回执'):'待导入文书';
  const machinePending=nativeAvailable()&&!active.demo&&pendingReviewDocuments(active).length>0;
  const activeReviewPending=caseDocuments(active,nativeAvailable()).some(row=>row.state==='review');
  const nextDescription=!next&&activeReviewPending?'继续查看独立主张和待核范围，完成律师复核。':recentTaskDescription(active,next,total);
  const activeDocs=caseDocuments(active,nativeAvailable()).filter(row=>row.state!=='reference');
  const completedDocs=activeDocs.filter(row=>row.state==='complete').length;
  const supplementCount=cases.reduce((sum,record)=>sum+(record.supplementTasks||[]).filter(task=>supplementTaskState(record,task)!=='done').length+record.items.filter(item=>needsSupply(item)&&!(record.supplementTasks||[]).some(task=>task.documentId===item.docId&&task.fragmentId===item.fragmentId)).length,0);
  return <div className="library-screen"><WorkflowBrandBar onAccount={onAccount} onTasks={onTasks}/>
    <main className="library-content"><div className="between library-heading"><div><h1>案件库</h1><p>按最近办理和待办状态恢复工作。</p></div><Button primary icon="plus" disabled={busy} onClick={()=>setModal(true)}>新建案件</Button></div>
    {notice&&<p className="notice" role="status">{notice.message}</p>}
    {active.id&&<section className="recent-case" aria-label="最近打开的案件">
      <div className="recent-copy">
        <p className="recent-label">最近办理 · <span>{caseReferenceNumbers(active)||active.id}</span></p>
        <h2>{active.title}</h2>
        <p className="recent-meta">{active.type} · {caseStageLabel(active.stage)} · {active.documents.length} 份文书 · {active.materials.length} 份材料</p>
      </div>
      <div className="recent-work">
        <div className="recent-progress">
          <span className={'case-status '+(machinePending||activeReviewPending||total.pending?'is-pending':total.total?'is-complete':'is-idle')}>{machinePending?'待核验':activeReviewPending||total.pending?'待律师复核':total.total?'复核完成':intakeState}</span>
          <b>{completedDocs} / {activeDocs.length} 份文书完成</b>
          <progress aria-label="文书复核进度" value={completedDocs} max={activeDocs.length||1}/>
          <p className="recent-next-description" title={nextDescription}>{next?.title||nextDescription}</p>
        </div>
        <div className="recent-next-footer">
          <Button className="recent-open" primary disabled={busy} onClick={()=>onOpen(active.id,next?.id,true)}>{machinePending?'继续核验':activeReviewPending?'继续复核':caseDocuments(active,nativeAvailable()).some(row=>row.state==='complete')?'查看报告':'案件工作台'}<Icon name="right"/></Button>
        </div>
      </div>
    </section>}
    <div className="library-metrics"><span><b>{entries.filter(row=>row.state==='pending').length}</b> 宗待办理</span><span><b>{supplementCount}</b> 项待补证</span><span><b>{entries.filter(row=>row.state==='complete').length}</b> 宗复核完成</span></div>
    <section className="case-directory"><div className="between"><h2>全部案件 <small>{query.trim()||filter!=='all'?`${shown.length} / ${cases.length}`:cases.length} 宗</small></h2><label className="search-box"><Icon name="search"/><input aria-label="搜索案件" placeholder="搜索案件、案号或案由" value={query} onChange={event=>setQuery(event.target.value)}/>{query&&<button type="button" className="icon-btn" aria-label="清空搜索" onClick={()=>setQuery('')}><Icon name="close" size={15}/></button>}</label></div>
      <div className="case-table"><div className="case-filters" role="group" aria-label="案件状态筛选">{filters.map(([value,label])=><button key={value} data-case-filter={value} aria-pressed={filter===value} onClick={()=>setFilter(value)}>{label}<strong>{value==='all'?entries.length:entries.filter(row=>row.state===value).length}</strong></button>)}</div><div className="case-columns"><span>案件名称 / 案号</span><span>程序与立场</span><span>文书 / 材料</span><span>办理状态</span><span>待办</span><span>操作</span></div>
       {shown.map(({record,count,state,label})=><div className={'case-row '+(record.id===active.id?'recent-row':'')} key={record.id}><button type="button" className="case-name case-open" disabled={busy} onClick={()=>onOpen(record.id)}><span className="case-icon"><Icon name="archive" size={21}/></span><span><b>{record.title}</b><small>{caseReferenceNumbers(record)||record.id} · {record.type}</small><small className="case-mobile-meta">{caseProcedureLabel(record)} · {record.documents.length} 份文书</small></span></button><span className="case-number">{caseProcedureLabel(record)}</span><span className="case-doc-count">{record.documents.length} / {record.materials.length} 份</span><span className="case-review-progress"><span className={'case-status '+(state==='pending'?'is-pending':state==='complete'?'is-complete':'is-idle')}>{label}</span>{count.total>0&&<span className="case-mini-progress"><progress value={count.done} max={count.total}/><small>{count.done}/{count.total}</small></span>}</span><span className="case-todo-count">{count.pending?count.pending+' 项':state==='intake'?'待入卷':state==='pending'?'待核验':'—'}</span><div className="case-actions">{state!=='intake'&&<Button className="case-resume" disabled={busy} onClick={()=>onOpen(record.id,undefined,true)}>{state==='complete'?'报告':'继续'}<Icon name="right" size={13}/></Button>}{onDelete&&!record.demo&&!record.sample&&<Button className="case-delete" disabled={busy} aria-label={`删除案件 ${record.title}`} onClick={()=>requestDelete(record)}>删除</Button>}</div></div>)}{!shown.length&&<p className="empty">{cases.length?'没有找到匹配的案件。':'暂无案件，可新建案件开始办理。'}</p>}</div></section></main>
    <BatchIntakeDialog open={modal} create onSubmit={onCreate} onClose={()=>setModal(false)}/>
    {deleteTarget&&<Modal open title="删除案件" className="case-delete-modal" descriptionId="case-delete-description" onClose={closeDelete}>
      <div className="case-delete-info"><b>{deleteTarget.title}</b><p>{caseReferenceNumbers(deleteTarget)||deleteTarget.id} · {deleteTarget.documents.length} 份文书 · {deleteTarget.materials.length} 份材料</p></div>
      <p id="case-delete-description">此操作将永久删除这个案件的文书、核验记录及独占的案卷材料。导入前的原始文件和已导出的文件继续保留。</p>
      {deleteError&&<p className="error" role="alert">{deleteError}</p>}
      <div className="dialog-actions"><Button autoFocus disabled={deleting} onClick={closeDelete}>取消</Button><Button className="case-delete-confirm" disabled={busy||deleting} onClick={confirmDelete}>{deleting?'正在删除…':'确认删除'}</Button></div>
    </Modal>}
    {pointsWarning!=null&&<PointsBalanceWarning balance={pointsWarning} onClose={onDismissPointsWarning}/>}</div>;
}
