import { useState } from 'react';
import { Button } from '../../components/ui/primitives.jsx';
import { openAccountWebsite } from '../auth/account-api.mjs';
import './account-1207.css';

const demoEmail = 'shenlawyer@lawverify.cn';
const demoCredits = 2860;

function AccountPage({ name, login, credits, back, children }) {
  return <div id="pg-account" className="page active">
    <header className="topbar">
      <Button kind="text" onClick={back}>← 返回首页</Button>
      <b>账号设置</b>
    </header>
    <main className="account-scroll" aria-label="账号设置">
      <div className="account-1207">
        <header className="account-summary">
          <span className="account-avatar" aria-hidden="true">{Array.from(name)[0]}</span>
          <div className="account-identity"><h1>{name}</h1><small>{login}</small></div>
          {credits != null && <div className="account-credit">
            <small>可用积分</small><strong>{credits.toLocaleString('zh-CN')}</strong>
          </div>}
        </header>
        {children}
      </div>
    </main>
  </div>;
}

function AccountLogin({ email, phone }) {
  return <section className="account-section">
    <h2>{email ? '登录邮箱' : '登录手机号'}</h2>
    <label className="account-row">
      <span>{email ? '邮箱' : '手机号'}</span>
      <span className="account-readonly">
        <input readOnly tabIndex={-1} value={email || phone} />
        <small aria-hidden="true">不可修改</small>
      </span>
    </label>
    {email && <p className="account-hint">邮箱为登录凭证，如需变更请联系管理员。</p>}
  </section>;
}

export function CloudAccount({ user, profile, back, logout, notify }) {
  const { email, maskedPhone } = profile.user;
  const loginEmail = email.endsWith('@phone.lawverify.invalid') ? '' : email;
  return <AccountPage name={user.name} login={loginEmail || maskedPhone || '手机号账号'} back={back}>
    <section className="account-section">
      <h2>基本资料</h2>
      <label className="account-row"><span>显示名称</span><input readOnly value={user.name} /></label>
      <label className="account-row"><span>律所 / 单位</span><input readOnly value={user.organization} /></label>
      {maskedPhone && loginEmail && <label className="account-row">
        <span>绑定手机号</span><input readOnly value={maskedPhone} />
      </label>}
      <div className="account-actions">
        <Button kind="primary" small onClick={() => void openAccountWebsite('account').catch(() => notify('无法打开系统浏览器。'))}>
          前往账户中心
        </Button>
      </div>
    </section>
    {(loginEmail || maskedPhone) && <AccountLogin email={loginEmail} phone={maskedPhone} />}
    <section className="account-section" aria-label="登录状态"><Button onClick={logout}>退出登录</Button></section>
  </AccountPage>;
}

export function Account({ user, change, back, notify, signIn }) {
  const [name, setName] = useState(user.name);
  const [organization, setOrganization] = useState(user.organization);
  const [passwords, setPasswords] = useState(['', '', '']);
  const [error, setError] = useState('');
  const changed = name.trim() !== user.name || organization.trim() !== user.organization;

  function saveProfile(event) {
    event.preventDefault();
    if (!name.trim() || !changed) return;
    change({ name: name.trim(), organization: organization.trim() });
    notify('账号资料已保存');
  }

  function savePassword(event) {
    event.preventDefault();
    const [current, next, confirmation] = passwords;
    if (!current) return setError('请输入当前密码');
    if (next.length < 8) return setError('新密码至少 8 位');
    if (next !== confirmation) return setError('两次输入的新密码不一致');
    if (next === current) return setError('新密码不能与当前密码相同');
    setPasswords(['', '', '']);
    setError('');
    notify('密码已更新（演示环境，未接入真实认证）');
  }

  return <AccountPage name={user.name} login={demoEmail} credits={demoCredits} back={back}>
    <section className="account-section">
      <h2>基本资料</h2>
      <form onSubmit={saveProfile}>
        <label className="account-row">
          <span>显示名称</span>
          <input required maxLength={24} value={name} onChange={event => setName(event.target.value)} />
        </label>
        <label className="account-row">
          <span>律所 / 单位</span>
          <input maxLength={48} value={organization} placeholder="如：北京某某律师事务所"
            onChange={event => setOrganization(event.target.value)} />
        </label>
        <div className="account-actions">
          <Button type="submit" kind="primary" small disabled={!name.trim() || !changed}>保存资料</Button>
          {changed && <small role="status">有未保存的修改</small>}
        </div>
      </form>
    </section>
    <AccountLogin email={demoEmail} />
    <section className="account-section">
      <h2>修改密码</h2>
      <form onSubmit={savePassword}>
        {['当前密码', '新密码', '确认新密码'].map((label, index) => <label className="account-row" key={label}>
          <span>{label}</span>
          <input type="password" value={passwords[index]} autoComplete={index ? 'new-password' : 'current-password'}
            placeholder={index === 1 ? '至少 8 位' : undefined}
            onChange={event => setPasswords(previous => previous.map((value, i) => i === index ? event.target.value : value))} />
        </label>)}
        {error && <p className="account-error" role="alert">{error}</p>}
        <div className="account-actions">
          <Button type="submit" kind="primary" small disabled={passwords.some(value => !value)}>修改密码</Button>
        </div>
      </form>
    </section>
    {signIn && <section className="account-section" aria-label="登录状态"><Button onClick={signIn}>登录 LawVerify 账号</Button></section>}
  </AccountPage>;
}
