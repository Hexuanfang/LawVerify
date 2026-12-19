import { useEffect, useRef, useState } from 'react';
import { BrandWordmark, Button, Icon, Modal } from '../components/ui.jsx';
import { AuthEntry } from './auth/AuthEntry.jsx';
import { MaterialTaskProgress } from '../components/TaskProgress.jsx';
import { priorityItem, progress, needsSupply, referenceGroups } from '../lib/review.js';
import { accountRequest, checkSystemUpdate, currentAppVersion, nativeAvailable, openAccountWebsite } from '../lib/native.js';
import { documentHint, intakeRole } from '../lib/material-scope.js';
import { isReviewTarget, pendingReviewDocuments, reviewCaseCause } from '../lib/harness.js';
import { caseDocuments, caseReferenceNumbers } from '../lib/case-documents.js';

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
        onEnter({mode:'online',identity:data.user.email||data.user.phone,token:data.token,profile:{name:data.user.name,
          organization:data.organization.name,email:data.user.email,phone:data.user.phone,pointsBalance:data.pointsBalance}});
      }catch(issue){setError(issue.message||String(issue));}finally{setBusy(false);}
      return;
    }
    if(phoneMode&&(credentials.challengeId!=='demo-code'||credentials.code!=='123456')){setError('请输入演示验证码 123456。');return;}
    const identity=phoneMode?credentials.phone.slice(0,3)+'****'+credentials.phone.slice(-4):credentials.email.replace(/^(.).*?@/,'$1***@');
    onEnter({mode:'demo',identity,profile:register?{name:credentials.ownerName,organization:credentials.organizationName}:null});
  }
  function website(page){
    if(native)openAccountWebsite(page).catch(issue=>setError(issue.message||String(issue)));
    else setError(page==='register'?'当前为离线演示工作台，暂未接入官网注册。':'当前为离线演示工作台，可在正式版打开产品官网。');
  }
  return <AuthEntry busy={busy} error={error} demo={!native} currentVersion={currentVersion} updateVersion={updateVersion} onClearError={()=>setError('')} onSubmit={submit}
    onSendCode={sendCode} onWebsite={website} onUpdate={()=>website('download')}/>;
}

export function AccountPage({profile,session,onSave,onBack,onLogout}){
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

  if(nativeAvailable())return <div className="account-screen">
    <header className="surface-top"><div className="surface-title"><Button icon="left" onClick={onBack}>返回案件库</Button><h2>账号设置</h2></div></header>
    <main className="account-content" aria-label="账号设置">
      <header className="account-summary"><span className="profile-avatar">{Array.from(profile.name||'律')[0]}</span>
        <div className="account-identity"><h1>{profile.name||'律师'}</h1><p className="muted">{session?.mode==='online'?(profile.email||profile.phone||session.identity):'离线工作台'}</p><p>{session?.mode==='online'?profile.organization:''}</p></div>
        {session?.mode==='online'&&profile.pointsBalance!=null&&<div className="account-credit"><small>可用积分</small><strong>{profile.pointsBalance}</strong></div>}
      </header>
      <section className="account-section"><h2>账号管理</h2><div className="account-actions">
        <span className="muted">{session?.mode==='online'?'账户资料与密码可在官网账户中心管理。':'登录后可使用云端核验。'}</span>
        <Button onClick={()=>openAccountWebsite('account').catch(issue=>setProfileMessage(String(issue)))}>打开账户中心</Button>
        <Button onClick={onLogout}>{session?.mode==='online'?'退出登录':'登录账号'}</Button>
      </div>{profileMessage&&<p role="status">{profileMessage}</p>}</section>
    </main>
  </div>;

  return <div className="account-screen">
    <header className="surface-top"><div className="surface-title"><Button icon="left" onClick={onBack}>返回案件库</Button><h2>账号设置</h2></div></header>
    <main className="account-content" aria-label="账号设置">
      <header className="account-summary">
        <span className="profile-avatar" aria-hidden="true">{Array.from(profile.name||'律')[0]}</span>
        <div className="account-identity"><h1>{profile.name||'律师'}</h1><p className="muted">{identity} · {signedIn?'演示账号':'离线演示'}</p></div>
        <div className="account-credit"><small>可用积分 · 示例</small><strong>2,860</strong></div>
      </header>
      <section className="account-section">
        <h2>基本资料</h2>
        <form onSubmit={saveProfile}>
          <label className="account-row"><span>显示名称</span><input required maxLength={24} value={name} onChange={event=>{setName(event.target.value);setProfileMessage('');}}/></label>
          <label className="account-row"><span>律所 / 单位</span><input maxLength={48} value={organization} onChange={event=>{setOrganization(event.target.value);setProfileMessage('');}} placeholder="如：北京某某律师事务所"/></label>
          <div className="account-actions"><span role="status" className={changed?'warn':'ok'}>{changed?'有未保存的修改':profileMessage}</span><Button primary type="submit" disabled={!changed||!name.trim()}>保存资料</Button></div>
        </form>
      </section>
      <section className="account-section">
        <h2>登录{loginLabel}</h2>
        <label className="account-row"><span>{loginLabel}</span><span className="account-readonly"><input aria-label={loginLabel} readOnly tabIndex={-1} value={identity}/><small>不可修改</small></span></label>
        <p className="account-hint">{loginLabel}为账号登录凭证，如需变更请联系管理员。{!signedIn?'当前显示示例账号。':''}</p>
      </section>
      <section className="account-section">
        <h2>修改密码</h2>
        <p className="account-hint">当前为演示环境，请使用示例密码进行操作。</p>
        <form onSubmit={savePassword} autoComplete="off">
          {[
            ['current','当前密码','输入当前密码'],
            ['next','新密码','至少 8 位'],
            ['confirmation','确认新密码','再次输入新密码'],
          ].map(([field,label,placeholder])=><label className="account-row" key={field}><span>{label}</span><input type="password" autoComplete="off" value={passwords[field]} placeholder={placeholder} onChange={event=>changePassword(field,event.target.value)}/></label>)}
          {passwordError&&<p className="account-error" role="alert">{passwordError}</p>}
          <div className="account-actions"><span className="ok" role="status">{passwordMessage}</span><Button primary type="submit" disabled={Object.values(passwords).some(value=>!value)}>修改密码</Button></div>
        </form>
      </section>
      <section className="account-section" aria-label="登录状态">
        <h2>登录状态</h2><div className="account-actions"><span className="muted">{signedIn?'当前为演示登录，案卷保存在本地。':'正在使用离线工作台。'}</span><Button onClick={onLogout}>{signedIn?'退出登录':'登录 LawVerify 账号'}</Button></div>
      </section>
    </main>
  </div>;
}

const fileRoles=[['document','待核文书'],['evidence','证据材料']];
const documentTypes=['待识别','民事起诉状','答辩状','质证意见','证据清单','代理词','上诉状','二审答辩状','反诉状','仲裁申请书','仲裁答辩书','仲裁反请求申请书','其他文书'];
const emptyCase={title:'',type:'',plaintiff:'',defendant:'',court:'',side:'待确认',stage:'民事一审',range:'全文核验'};

async function droppedFiles(transfer){
  const entries=[...transfer.items].map(item=>item.webkitGetAsEntry?.()).filter(Boolean);
  if(!entries.length)return [...transfer.files].map(file=>({file,path:file.name}));
  async function visit(entry){
    if(entry.isFile){const file=await new Promise((resolve,reject)=>entry.file(resolve,reject));return [{file,path:entry.fullPath.slice(1)}];}
    if(!entry.isDirectory)return [];
    const reader=entry.createReader(),all=[];
    while(true){const batch=await new Promise((resolve,reject)=>reader.readEntries(resolve,reject));if(!batch.length)break;all.push(...batch);}
    return (await Promise.all(all.map(visit))).flat();
  }
  return (await Promise.all(entries.map(visit))).flat();
}

function CaseForm({onCreate,onClose,onBusy}){
  const [data,setData]=useState(emptyCase),[role,setRole]=useState('document'),[batch,setBatch]=useState([]),[busy,setBusy]=useState(false),[message,setMessage]=useState('');
  const [taskProgress,setTaskProgress]=useState(null);
  const documentCount=batch.filter(row=>row.role==='document').length;
  const files=useRef(null),folder=useRef(null);
  const field=(key,label,required=true,max=100)=><label className="field">{label}<input required={required} value={data[key]} maxLength={max} onChange={event=>setData(value=>({...value,[key]:event.target.value}))}/></label>;
  const choice=(key,label,options)=><label className="field">{label}<select value={data[key]} onChange={event=>setData(value=>({...value,[key]:event.target.value}))}>{options.map(value=><option key={value}>{value}</option>)}</select></label>;
  function add(entries){
    const rejected=entries.filter(({file,path})=>!file.size||intakeRole(file,role,path)==='document'&&(!/\.docx$/i.test(file.name)||file.size>64*1024*1024));
    const valid=entries.filter(entry=>!rejected.includes(entry));
    setBatch(previous=>{
      const next=[...previous];
      for(const {file,path} of valid){
        if(!next.some(row=>row.path===path&&row.file.size===file.size&&row.file.lastModified===file.lastModified))next.push({id:crypto.randomUUID(),file,path,role:intakeRole(file,role,path),type:documentTypes[0]});
      }
      return next;
    });
    setMessage(rejected.length?'以下材料为空或超出当前分类支持范围（待核文书须为不超过 64 MiB 的 DOCX）：'+rejected.map(row=>row.file.name).join('、'):'');
  }
  function pick(event){add([...event.target.files].map(file=>({file,path:file.webkitRelativePath||file.name})));event.target.value='';}
  async function drop(event){event.preventDefault();if(busy)return;try{add(await droppedFiles(event.dataTransfer));}catch{setMessage('读取拖入的材料失败，请使用文件选择器。');}}
  function patch(id,changes){setBatch(value=>value.map(row=>row.id===id?{...row,...changes}:row));}
  async function submit(event){event.preventDefault();if(busy)return;const start=event.nativeEvent.submitter?.value!=='save';setBusy(true);onBusy(true);setMessage('');setTaskProgress({done:0,total:batch.length,phase:'save'});try{const values=Object.fromEntries(Object.entries(data).map(([key,value])=>[key,value.trim()]));await onCreate({...values,type:values.type||'待识别'},batch,setTaskProgress,start);onClose();}catch(error){setMessage(error.message);}finally{setBusy(false);onBusy(false);setTaskProgress(null);}}
  return <form onSubmit={submit} className="case-form form-stack"><div className="case-form-scroll"><fieldset disabled={busy} className="case-form-fields">
    <div className="field-grid">{field('title','案件名称',true,48)}
      <label className="field">案由（选填）<input value={data.type} maxLength={100} list="case-cause-options" placeholder="如：买卖合同纠纷" onChange={event=>setData(value=>({...value,type:event.target.value}))}/></label></div>
    <datalist id="case-cause-options">{['买卖合同纠纷','服务合同纠纷','民间借贷纠纷','其他民商事案件'].map(value=><option key={value} value={value}/>)}</datalist>
    <div className="field-grid">{field('plaintiff','原告或申请人（选填）',false)}{field('defendant','被告或被申请人（选填）',false)}{field('court','法院或仲裁机构（选填）',false)}{choice('side','我方归属',['待确认','原告','被告','第三人','上诉人','被上诉人','申请人','被申请人'])}{choice('stage','办理阶段',['民事一审','民事二审','商事仲裁'])}{field('range','核验说明（选填）',false,120)}</div>
    <h3>导入材料（可稍后导入）</h3><p className="muted">可在同一案件导入多份 DOCX 待核文书，完成信息确认后逐份核验。暂未添加文书时，创建后进入文书管理，可稍后开始核验。</p>
    {nativeAvailable()&&<p className="muted">原件在本机解析。已登录时，需要补充识别的区域通过账户云网关处理。</p>}
    <div className="file-role-tabs" role="group" aria-label="材料分类">{fileRoles.map(([value,label])=><button type="button" key={value} className={role===value?'active':''} aria-pressed={role===value} onClick={()=>setRole(value)}>{label}</button>)}</div>
    <div className="intake-drop" onDragOver={event=>event.preventDefault()} onDrop={drop}><Icon name="upload" size={26}/><div className="intake-drop-copy"><b>拖入文件或文件夹</b><p>{role==='document'?'支持多选 DOCX 文件，可分批添加':'保留原目录层级，可分批添加证据材料'}</p></div><div className="top-actions"><Button onClick={()=>files.current.click()}>选择文件</Button><Button onClick={()=>folder.current.click()}>选择文件夹</Button></div></div>
    <input className="sr-only" ref={files} type="file" multiple accept={role==='document'?'.docx':undefined} aria-label="选择待入卷文件" onChange={pick}/><input className="sr-only" ref={folder} type="file" webkitdirectory="" multiple aria-label="选择待入卷文件夹" onChange={pick}/>
    {!!batch.length&&<div className="intake-summary" role="status">待入卷 {batch.length} 份 · 待核文书 {documentCount} 份 · 证据材料 {batch.length-documentCount} 份</div>}
    <ul className="intake-list">{batch.map(row=><li key={row.id}><div><b>{row.file.name}</b><small>{row.path!==row.file.name?row.path:''}</small>{documentHint(row.file.name)&&<small>疑似诉讼文书，请核对用途</small>}</div><select aria-label={row.file.name+' 分类'} value={row.role} onChange={event=>patch(row.id,{role:event.target.value,confirmedEvidence:event.target.value==='evidence'})}>{fileRoles.map(([value,label])=><option key={value} value={value} disabled={value==='document'&&(!/\.docx$/i.test(row.file.name)||row.file.size>64*1024*1024)}>{label}</option>)}</select>{row.role==='document'&&<select aria-label={row.file.name+' 文书类型'} value={row.type} onChange={event=>patch(row.id,{type:event.target.value})}>{documentTypes.map(type=><option key={type}>{type}</option>)}</select>}<button type="button" className="icon-btn" aria-label={'移除 '+row.file.name} onClick={()=>setBatch(value=>value.filter(item=>item.id!==row.id))}><Icon name="close"/></button></li>)}</ul>
    </fieldset></div><MaterialTaskProgress task={taskProgress}/>{message&&<p role="status" className="muted">{message}</p>}
    <div className="dialog-actions"><Button onClick={onClose} disabled={busy}>取消</Button>{!!batch.length&&<Button type="submit" value="save" disabled={busy||!data.title.trim()}>仅创建并入卷</Button>}<Button type="submit" primary disabled={busy||!data.title.trim()}>{busy?'正在入卷…':batch.some(row=>row.role==='document')?'创建案件并核验':batch.length?`创建案件并解析（${batch.length} 份）`:'创建案件'}</Button></div>
  </form>;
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

const recentReferenceIcons={evidence:'file',law:'book',case:'court'};

export function CaseLibrary({cases,active,onOpen,onCreate,onAccount,profile,notice}){
  const [query,setQuery]=useState(''),[filter,setFilter]=useState('all'),[modal,setModal]=useState(false);
  const [creating,setCreating]=useState(false);
  const entries=cases.map(record=>{const count=progress(record.items.filter(item=>isReviewTarget(record.documents.find(doc=>doc.id===item.docId))));const docs=caseDocuments(record,nativeAvailable());return {record:{...record,type:reviewCaseCause(record)},count,state:docs.some(row=>row.state==='machine'||row.state==='review')?'pending':docs.some(row=>row.state==='complete')?'complete':'intake'};});
  const filters=[['all','全部'],['pending','待处理'],['complete','已完成'],['intake','待导入']];
  const shown=entries.filter(({record,state})=>(filter==='all'||state===filter)&&(record.title+' '+record.id+' '+record.type+' '+caseReferenceNumbers(record)).includes(query.trim())),total=progress(active.items),next=priorityItem(active.items);
  const intakeState=active.documents.length?(nativeAvailable()?'待核验':'待导入核验回执'):'待导入文书';
  const machinePending=nativeAvailable()&&!active.demo&&pendingReviewDocuments(active).length>0;
  const activeReviewPending=caseDocuments(active,nativeAvailable()).some(row=>row.state==='review');
  const nextDescription=!next&&activeReviewPending?'继续查看独立主张和待核范围，完成律师复核。':recentTaskDescription(active,next,total),nextReferences=next?referenceGroups(next):[];
  return <div className="library-screen"><header className="surface-top library-top"><div className="surface-title"><BrandWordmark width={119}/><span className="library-current">案件库</span></div><div className="top-actions"><span className="local-label"><Icon name="shield" size={15}/>本地案卷</span><Button icon="user" onClick={onAccount}>账号设置</Button></div></header>
    <main className="library-content"><div className="between library-heading"><div><h1>案件库</h1><p>{profile.name||'律师'}</p></div><Button primary icon="plus" onClick={()=>setModal(true)}>新建案件</Button></div>
    {notice&&<p className="notice" role="status">{notice.message}</p>}
    {active.id&&<section className="recent-case" aria-label="最近打开的案件">
      <div className="recent-copy">
        <p className="recent-label"><Icon name="archive" size={16}/>最近打开{caseReferenceNumbers(active)&&<span>{caseReferenceNumbers(active)}</span>}</p>
        <h2>{active.title}</h2>
        <p className="recent-meta">{active.type} · {active.stage} · {active.documents.length} 份文书</p>
        <div className="recent-progress">
          <div className="between"><b>核验进度</b>{total.total>0&&<strong>{total.done}<small> / {total.total} 项</small></strong>}</div>
          {total.total>0&&<progress aria-label="人工核验进度" value={total.done} max={total.total}/>}
          <span className={'case-status '+(machinePending||activeReviewPending||total.pending?'is-pending':total.total?'is-complete':'is-idle')}>{machinePending?'有文书待核验':total.pending?`${total.pending} 项待处理`:activeReviewPending?'独立主张待复核':total.total?'全部复核完成':intakeState}</span>
        </div>
      </div>
      <div className="recent-work">
        <div className="recent-next">
          <span className="recent-next-label"><Icon name="clipboard" size={16}/>{next?'下一步':'当前状态'}</span>
          <h3>{next?next.title:total.total?'查看核验结论':active.documents.length?(nativeAvailable()?'启动智能深度核验':'导入核验回执'):'导入待核文书'}</h3>
          <p className="recent-next-description">{nextDescription}</p>
        </div>
        <div className="recent-next-footer">
          {nextReferences.length>0&&<div className="recent-refs" aria-label="当前事项引用"><small>当前句引用</small><div>{nextReferences.map(group=><span key={group.kind} data-kind={group.kind}><Icon name={recentReferenceIcons[group.kind]} size={15}/>{group.label} {group.refs.length}</span>)}</div></div>}
          <Button className="recent-open" primary onClick={()=>onOpen(active.id,next?.id,machinePending)}>{machinePending?'继续核验':next?needsSupply(next)?'查看补证待办':'继续复核':'打开案件'}<Icon name="right"/></Button>
        </div>
      </div>
    </section>}
    <section className="case-directory"><div className="between"><h2>案件列表 <small>{query.trim()||filter!=='all'?`${shown.length} / ${cases.length}`:cases.length}</small></h2><label className="search-box"><Icon name="search"/><input aria-label="搜索案件" placeholder="搜索案件名称或案号" value={query} onChange={event=>setQuery(event.target.value)}/>{query&&<button type="button" className="icon-btn" aria-label="清空搜索" onClick={()=>setQuery('')}><Icon name="close" size={15}/></button>}</label></div>
      <div className="case-table"><div className="case-filters" role="group" aria-label="案件状态筛选">{filters.map(([value,label])=><button key={value} data-case-filter={value} aria-pressed={filter===value} onClick={()=>setFilter(value)}>{label}<strong>{value==='all'?entries.length:entries.filter(row=>row.state===value).length}</strong></button>)}</div><div className="case-columns"><span>案件名称</span><span>案号</span><span>文书</span><span>核验状态</span><span/></div>
      {shown.map(({record,count,state})=><button className={'case-row '+(record.id===active.id?'recent-row':'')} key={record.id} onClick={()=>onOpen(record.id)}><span className="case-name"><span className="case-icon"><Icon name="archive" size={21}/></span><span><b>{record.title}</b><small>{record.type} · {record.stage}</small><small className="case-mobile-meta">{caseReferenceNumbers(record)?`${caseReferenceNumbers(record)} · `:''}{record.documents.length} 份文书</small></span></span><span className="case-number">{caseReferenceNumbers(record)||'未填写'}</span><span className="case-doc-count">{record.documents.length} 份</span><span className="case-review-progress"><span className={'case-status '+(state==='pending'?'is-pending':state==='complete'?'is-complete':'is-idle')}>{state==='complete'?'复核完成':state==='pending'?(count.pending?`${count.pending} 项待处理`:'有文书待处理'):record.documents.length?'专项对照':'待导入文书'}</span>{count.total>0&&<span className="case-mini-progress"><progress value={count.done} max={count.total}/><small>{count.done}/{count.total}</small></span>}</span><Icon name="right"/></button>)}{!shown.length&&<p className="empty">没有找到匹配的案件。</p>}</div></section></main>
    <Modal open={modal} onClose={()=>{if(!creating)setModal(false);}} title="新建案件" className="wide-modal case-create-modal">{modal&&<CaseForm onCreate={onCreate} onClose={()=>setModal(false)} onBusy={setCreating}/>}</Modal></div>;
}
