import { useEffect, useState } from 'react';
import { Button, Icon, Modal } from '../components/ui.jsx';
import { AuthEntry } from './auth/AuthEntry.jsx';
import { BatchIntakeDialog } from './BatchIntake.jsx';
import { WorkflowBrandBar } from '../components/WorkflowShell.jsx';
import { priorityItem, progress, needsSupply } from '../lib/review.js';
import { accountRequest, checkSystemUpdate, currentAppVersion, nativeAvailable, openAccountWebsite } from '../lib/native.js';
import { pendingReviewDocuments, reviewCaseCause } from '../lib/harness.js';
import { caseDocuments, caseProcedureLabel, caseReferenceNumbers, caseStageLabel } from '../lib/case-documents.js';
import { taskOverview } from '../lib/audit-tasks.js';

const demoLoginKey='lawverify.demo-login.v1';
const week=7*24*60*60*1000;

function demoLogin(){
  const saved=JSON.parse(localStorage.getItem(demoLoginKey));
  if(!saved)return {};
  if(saved.identity && saved.until>Date.now())return saved;
  localStorage.removeItem(demoLoginKey);
  return {expired:true};
}

export function Auth({onEnter,initialError}){
  const native=nativeAvailable();
  const [busy,setBusy]=useState(true),[error,setError]=useState(initialError);
  const [savedIdentity,setSavedIdentity]=useState('');
  const [currentVersion,setCurrentVersion]=useState(null);
  const [updateVersion,setUpdateVersion]=useState(null);
  useEffect(()=>{
    let live=true;
    if(native){
      currentAppVersion().then(version=>{if(live)setCurrentVersion(version);}).catch(()=>{});
      checkSystemUpdate().then(version=>{if(live)setUpdateVersion(version);}).catch(()=>{});
    }
    async function loadSavedLogin(){
      try{
        const saved=native?await accountRequest('saved-login'):demoLogin();
        if(!live)return;
        setSavedIdentity(saved.identity||'');
        if(saved.identity)setError('');
        if(saved.expired)setError('超过一周未登录，请重新登录。');
      }catch(issue){if(live)setError(issue.message);}
      finally{if(live)setBusy(false);}
    }
    loadSavedLogin();
    return ()=>{live=false;};
  },[native]);
  async function switchAccount(){
    setBusy(true);setError('');
    try{
      if(native)await accountRequest('forget-login');
      else localStorage.removeItem(demoLoginKey);
      setSavedIdentity('');
    }catch(issue){setError(issue.message);}
    finally{setBusy(false);}
  }
  async function sendCode({phone,purpose}){
    if(import.meta.env.DEV&&!native){setError('演示验证码为 123456（未发送短信）。');return {challengeId:'demo-code',retryAfterSeconds:10,expiresInSeconds:300};}
    if(!native){setError('请使用 LawVerify 桌面端登录。');return;}
    setBusy(true);setError('');
    try{return await accountRequest('sms/send',{phone,purpose});}
    catch(issue){setError(issue.message||String(issue));}finally{setBusy(false);}
  }
  async function submit(action,credentials){
    const register=action.endsWith('register'),phoneMode=action.startsWith('phone/');
    const resume=action==='resume';
    if(register&&(credentials.ownerName.length<2||credentials.organizationName.length<2)){setError('请填写有效的机构名称及姓名。');return;}
    if(native){
      setBusy(true);setError('');
      try{
        const data=await accountRequest(action,credentials);
        await onEnter({mode:'online',identity:credentials.identity||credentials.phone||data.user.email,token:data.token,
          autoLoginUnavailable:data.autoLoginUnavailable,profile:{name:data.user.name,organization:data.organization.name,
          email:data.user.email,phone:data.user.maskedPhone||data.user.phone,pointsBalance:data.pointsBalance}});
      }catch(issue){
        if(resume && issue.status===401)setSavedIdentity('');
        setError(issue.message||String(issue));
      }finally{setBusy(false);}
      return;
    }
    if(!import.meta.env.DEV){setError('请使用 LawVerify 桌面端登录。');return;}
    if(phoneMode&&(credentials.challengeId!=='demo-code'||credentials.code!=='123456')){setError('请输入演示验证码 123456。');return;}
    const identity=resume?credentials.identity:phoneMode?credentials.phone.slice(0,3)+'****'+credentials.phone.slice(-4):credentials.email.replace(/^(.).*?@/,'$1***@');
    if(resume && demoLogin().identity!==identity){
      setSavedIdentity('');setError('自动登录已失效，请重新登录。');return;
    }
    if(resume||credentials.autoLogin)localStorage.setItem(demoLoginKey,JSON.stringify({identity,until:Date.now()+week}));
    await onEnter({mode:'demo',identity,profile:register?{name:credentials.ownerName,organization:credentials.organizationName}:null});
  }
  function website(page){
    if(native)openAccountWebsite(page).catch(issue=>setError(issue.message||String(issue)));
    else setError(page==='register'?'当前为离线演示工作台，暂未接入官网注册。':'当前为离线演示工作台，可在正式版打开产品官网。');
  }
  return <AuthEntry savedIdentity={savedIdentity} onSwitch={switchAccount} busy={busy} error={error} demo={import.meta.env.DEV&&!native} currentVersion={currentVersion} updateVersion={updateVersion} onClearError={()=>setError('')} onSubmit={submit}
    onSendCode={sendCode} onWebsite={website} onUpdate={()=>website('download')}/>;
}

export function AccountPage({profile,session,onSave,onBack,onLogout,backLabel='返回案件库'}){
  const native=nativeAvailable();
  const online=native&&session?.mode==='online';
  const [cloudProfile,setCloudProfile]=useState(null);
  const [name,setName]=useState(profile.name);
  const [organization,setOrganization]=useState(profile.organization);
  const [profileMessage,setProfileMessage]=useState('');
  async function logout(){
    try{
      if(native)await accountRequest('forget-login');
      else localStorage.removeItem(demoLoginKey);
      await onLogout();
    }catch(issue){setProfileMessage(issue.message);}
  }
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
  const summaryIdentity=native?(online?loginEmail||loginPhone||'手机号账号':'离线工作台'):signedIn?identity:`${identity} · 离线演示`;
  const balance=native?(online?profile.pointsBalance:null):2860;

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

  const contactLabel=native?(loginEmail?'邮箱':'手机号'):loginLabel;
  const contact=native?(loginEmail||loginPhone):identity;
  return <div className="account-screen"><WorkflowBrandBar demo={!native&&signedIn}/>
    <main className="page account-page" aria-label="账号设置">
      <header className="heading"><div><h1>账号设置</h1><p>管理当前账号及服务状态。</p></div><div className="actions"><Button className="light" icon="left" autoFocus onClick={onBack}>{backLabel}</Button></div></header>
      <section className="panel account-profile-summary"><span className="profile-avatar" aria-hidden="true">{Array.from(displayName)[0]}</span><div className="profile-identity"><h2>{displayName}</h2><p>{displayOrganization||'未设置律所 / 单位'}</p><p>{summaryIdentity} · <span className={'status '+(online||signedIn?'green':'amber')}>{online||signedIn?'已登录':'离线使用'}</span></p></div>{balance!=null&&<div className="account-points"><small>可用积分{native?'':' · 示例'}</small><strong>{balance.toLocaleString('zh-CN')}</strong></div>}</section>
      <div className="account-grid">
        <section className="panel"><header className="panel-head"><h2>基本资料</h2></header><div className="pad">
          {native?<><form><label className="field">显示名称<input readOnly value={displayName}/></label><label className="field">律所 / 单位<input readOnly value={displayOrganization}/></label>{loginEmail&&loginPhone&&<label className="field">绑定手机号<input readOnly value={loginPhone}/></label>}<div className="actions"><Button primary onClick={()=>{setProfileMessage('');openAccountWebsite('account').catch(issue=>setProfileMessage(issue.message||String(issue)));}}>前往账户中心</Button></div>{profileMessage&&<p className="account-message error" role="alert">{profileMessage}</p>}</form></>:<form onSubmit={saveProfile}><label className="field">显示名称<input required maxLength={24} value={name} onChange={event=>setName(event.target.value)}/></label><label className="field">律所 / 单位<input maxLength={48} value={organization} onChange={event=>setOrganization(event.target.value)} placeholder="请输入律所或单位名称"/></label><div className="actions"><Button primary type="submit" disabled={!changed||!name.trim()}>保存资料</Button>{(changed||profileMessage)&&<small role="status" className={changed?'warn':'ok'}>{changed?'有未保存的修改':profileMessage}</small>}</div></form>}
        </div></section>
        <div className="stack"><section className="panel"><header className="panel-head"><h2>账号安全</h2></header><div className="pad"><div className="account-identity-row"><span>登录{contactLabel}</span><div><b>{contact||'未登录'}</b><small>登录凭证 · 不可修改</small></div></div>
          {native?<details className="options account-password"><summary><span>修改密码</span><Icon name="down" size={15}/></summary><div className="stack"><p className="small-text">正式账号密码由账户中心管理。</p><Button className="light" onClick={()=>openAccountWebsite('account').catch(issue=>setProfileMessage(issue.message||String(issue)))}>前往账户中心</Button></div></details>:<details className="options account-password"><summary><span>修改密码</span><Icon name="down" size={15}/></summary><div><form onSubmit={savePassword} autoComplete="off"><p className="small-text">当前为示例密码修改流程，请使用虚构数据。</p>{[['current','当前密码'],['next','新密码','至少 8 位'],['confirmation','确认新密码']].map(([field,label,placeholder])=><label className="field" key={field}>{label}<input type="password" autoComplete="off" value={passwords[field]} placeholder={placeholder} onChange={event=>changePassword(field,event.target.value)}/></label>)}<Button type="submit" primary disabled={Object.values(passwords).some(value=>!value)}>修改密码</Button>{passwordError&&<p className="account-message error" role="alert">{passwordError}</p>}{passwordMessage&&<p className="account-message ok" role="status">{passwordMessage}</p>}</form></div></details>}
        </div></section><section className="panel"><header className="panel-head"><h2>本地资源与积分</h2></header><div className="pad"><div className="service-row"><span>本地检索资源</span><span className="status green">已准备</span></div><div className="service-row"><span>{native?'账户积分':'本示例实际扣费'}</span><b>{native?(balance==null?'待查询':balance.toLocaleString('zh-CN')):0}</b></div></div></section></div>
      </div>
      <section className="panel account-footer"><div><b>登录状态</b><p>{online?'已登录，退出后可重新登录并继续已有案件。':native?'当前使用离线工作台。':signedIn?'示例账号已登录。':'当前使用离线演示。'}</p></div><Button className="light" icon="left" onClick={logout}>{online||signedIn?'退出登录':'登录账号'}</Button></section>
    </main></div>;

}

function recentTaskDescription(record,next,total){
  if(nativeAvailable()&&!record.demo&&pendingReviewDocuments(record).length)return '按已保存的材料与核验回执继续处理。';
  if(record.documents.some(doc=>doc.phase==='awaiting'))return '文书或材料已更新，请重新核验当前保存版本。';
  if(!next)return total.total?'核验事项已完成，可以查看报告并导出 Word。':record.documents.length?(nativeAvailable()?'打开案件并启动智能深度核验，随后逐句复核。':'打开案件并查看待核文书。'):'先导入待核文书，再关联案卷中的原始材料。';
  if(next.materialChange||next.materialChanges?.length)return '原材料解析已修正，复核受影响的正文和已有结论。';
  if(next.supplement?.pending)return '补充已核实的材料原文，继续复核受影响的事项。';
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

export function CaseLibrary({cases,active,onOpen,onCreate,onDelete,busy=false,onAccount,onTasks,taskCount=0,notice,caseLoadError,pointsWarning,onDismissPointsWarning}){
  const [query,setQuery]=useState(''),[filter,setFilter]=useState('all'),[modal,setModal]=useState(false),[example,setExample]=useState(false);
  const [target,setTarget]=useState(null),[deleting,setDeleting]=useState(false),[deleteError,setDeleteError]=useState('');
  async function confirmDelete(){
    if(deleting||busy||!target)return;
    setDeleting(true);
    setDeleteError('');
    try{
      await onDelete(target.id);
      setTarget(null);
    }catch(error){
      setDeleteError(error.message||'删除失败，请稍后重试。');
    }finally{setDeleting(false);}
  }
  const entries=cases.map(record=>{const docs=caseDocuments(record,nativeAvailable());const count=progress(docs.filter(row=>!row.stale&&row.state!=='reference').flatMap(row=>row.items));const machine=docs.some(row=>row.state==='machine'),review=docs.some(row=>row.state==='review');return {record:{...record,type:reviewCaseCause(record)},count,state:machine||review?'pending':docs.some(row=>row.state==='complete')?'complete':'intake',label:machine?'待核验':review?'待复核':docs.some(row=>row.state==='complete')?'复核完成':record.documents.length?'专项对照':'待入卷'};});
  const filters=[['all','全部'],['pending','待处理'],['complete','已完成'],['intake','待入卷']];
  const shown=entries.filter(({record,state})=>(filter==='all'||state===filter)&&(record.title+' '+record.id+' '+record.type+' '+caseReferenceNumbers(record)).includes(query.trim())),activeItems=caseDocuments(active,nativeAvailable()).filter(row=>!row.stale&&row.state!=='reference').flatMap(row=>row.items),total=progress(activeItems),next=priorityItem(activeItems);
  const intakeState=active.documents.length?(nativeAvailable()?'待核验':'待核验'):'待导入文书';
  const machinePending=nativeAvailable()&&!active.demo&&pendingReviewDocuments(active).length>0;
  const activeReviewPending=caseDocuments(active,nativeAvailable()).some(row=>row.state==='review');
  const nextDescription=!next&&activeReviewPending?'继续查看独立主张和待核范围，完成律师复核。':recentTaskDescription(active,next,total);
  const activeDocs=caseDocuments(active,nativeAvailable()).filter(row=>row.state!=='reference');
  const completedDocs=activeDocs.filter(row=>row.state==='complete').length;
  const supplementCount=cases.reduce((sum,record)=>sum+taskOverview(record).count,0);
  return <div className="library-screen"><WorkflowBrandBar onAccount={onAccount} onTasks={onTasks} taskCount={taskCount} demo={active.demo===true}/>
    <main className="page library-page">
      <header className="heading"><div><h1>案件库</h1><p>按最近办理和待办状态恢复工作。</p></div><Button primary icon="plus" disabled={busy} onClick={()=>{setExample(false);setModal(true);}}>新建案件</Button></header>
      {caseLoadError&&<p className="notice" role="alert">{caseLoadError}</p>}
      {notice&&<p className="notice" role="status">{notice.message}</p>}
      {active.id&&<section className="recent-strip" aria-label="最近打开的案件">
        <div className="recent-main"><small>最近办理 · {caseReferenceNumbers(active)||active.id}</small><h2>{active.title}</h2><p>{active.type} · {active.documents.length} 份待核文书 · {active.materials.length} 份证据</p></div>
        <div className="recent-progress"><span><span className={'status '+(machinePending?'amber':activeReviewPending||total.pending?'blue':total.total?'green':'amber')}>{machinePending?'待核验':activeReviewPending||total.pending?'待复核':total.total?'复核完成':intakeState}</span></span><b>{completedDocs} / {activeDocs.length} 份文书完成</b><progress className="prototype-native-progress" aria-label="文书复核进度" value={completedDocs} max={activeDocs.length||1}/></div>
        <div className="actions"><Button primary icon="arrow" disabled={busy} onClick={()=>onOpen(active.id,next?.id,true)} title={nextDescription}>继续办理</Button>{import.meta.env.DEV&&!nativeAvailable()&&<Button className="light" icon="plus" disabled={busy} onClick={()=>{setExample(true);setModal(true);}}>从头体验</Button>}</div>
      </section>}
      <div className="library-summary"><span><b>{entries.filter(row=>row.state==='pending').length}</b> 宗待办理</span><span><b>{supplementCount}</b> 项待补证</span><span><b>{entries.filter(row=>row.state==='complete').length}</b> 宗复核完成</span></div>
      <section className="panel prototype-case-table"><header className="panel-head between"><h2>全部案件 <small>{query.trim()||filter!=='all'?`${shown.length} / ${cases.length}`:cases.length} 宗</small></h2><label className="search" aria-label="搜索案件"><Icon name="search"/><input aria-label="搜索案件" placeholder="搜索案件、案号或案由" value={query} onChange={event=>setQuery(event.target.value)}/>{query&&<button type="button" className="icon-btn" aria-label="清空搜索" onClick={()=>setQuery('')}><Icon name="close" size={15}/></button>}</label></header>
        <div className="tabs" role="group" aria-label="案件状态筛选">{filters.map(([value,label])=><button type="button" key={value} className={filter===value?'active':''} data-case-filter={value} aria-pressed={filter===value} onClick={()=>setFilter(value)}>{value==='pending'?'待办理':label}</button>)}</div>
        <div className="table-wrap"><table><thead><tr><th>案件名称 / 案号</th><th>程序与立场</th><th>文书 / 材料</th><th>办理状态</th><th>待办</th><th>操作</th></tr></thead><tbody>{shown.map(({record,count,state,label})=><tr className="prototype-case-row" key={record.id}>
          <td><div className="file"><span className="file-icon"><Icon name="folder" size={17}/></span><span><button className="link case-open" disabled={busy} onClick={()=>onOpen(record.id)}><b>{record.title}</b></button><small>{caseReferenceNumbers(record)||record.id} · {record.type}</small></span></div></td>
          <td>{caseProcedureLabel(record)}</td><td>{record.documents.length} / {record.materials.length} 份</td><td><span className={'status '+(state==='complete'?'green':state==='pending'?'blue':'amber')}>{label}</span></td>
          <td>{count.pending>0?`${count.pending} 项`:state==='intake'?'待入卷':state==='pending'?'待核验':'—'}</td>
          <td><div className="actions prototype-case-actions">
            <Button className="light case-resume" icon="arrow" disabled={busy} onClick={()=>onOpen(record.id,undefined,true)}>{state==='complete'?'报告':'继续'}</Button>
            {!record.demo&&!record.sample&&<Button className="link case-delete" disabled={busy} aria-label={`删除案件 ${record.title}`}
              onClick={()=>{setDeleteError('');setTarget(record);}}>删除</Button>}
          </div></td>
        </tr>)}{!shown.length&&<tr><td className="empty" colSpan={6}>{cases.length?'没有找到匹配的案件。':'暂无案件，可新建案件开始办理。'}</td></tr>}</tbody></table></div></section>
      <p className="footer-note">案件原件及核验回执保存在本机，办理进度可随时恢复。</p>
    </main>
    <BatchIntakeDialog open={modal} create example={example} onSubmit={onCreate} onClose={()=>setModal(false)}/>
    {target&&<Modal open title="确认删除案件" className="case-delete-modal" descriptionId="case-delete-description"
      onClose={()=>{if(!deleting)setTarget(null);}}>
      <div className="body">
        <p id="case-delete-description">确定删除「{target.title}」？该案件的文书、材料和核验记录将一并删除，无法恢复。</p>
        {deleteError&&<p role="alert" className="error">{deleteError}</p>}
      </div>
      <footer>
        <Button disabled={deleting} onClick={()=>setTarget(null)}>取消</Button>
        <Button className="confirm-case-delete" disabled={busy||deleting} onClick={confirmDelete}>{deleting?'正在删除…':'确认删除'}</Button>
      </footer>
    </Modal>}
    {pointsWarning!=null&&<PointsBalanceWarning balance={pointsWarning} onClose={onDismissPointsWarning}/>}</div>;
}
