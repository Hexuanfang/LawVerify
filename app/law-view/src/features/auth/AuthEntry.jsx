import { useEffect, useRef, useState } from 'react';
import walnut from './walnut.jpg';
import { BrandWordmark, Icon } from '../../components/ui.jsx';
import './auth-entry.css';

function PasswordField({ registering }) {
  const [visible, setVisible] = useState(false);
  return <div className="lv-field">
    <label htmlFor="lv-password">{registering ? '设置密码' : '密码'}</label>
    <div className="lv-secret">
      <input id="lv-password" name="password" required minLength={6} type={visible ? 'text' : 'password'}
        autoComplete={registering ? 'new-password' : 'current-password'}
        placeholder={registering ? '设置至少 6 位密码' : '输入账号密码'} />
      <button type="button" aria-label={visible ? '隐藏密码' : '显示密码'} onClick={() => setVisible(!visible)}>
        <svg aria-hidden="true" viewBox="0 0 24 24" width="18" fill="none" stroke="currentColor" strokeWidth="1.6">
          <path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12Z" />
          <circle cx="12" cy="12" r="2.5" />{!visible && <path d="m4 4 16 16" />}
        </svg>
      </button>
    </div>
  </div>;
}

export function AuthEntry({ busy, error, savedIdentity, onSwitch, demo = false, currentVersion, updateVersion, onClearError, onSubmit, onSendCode, onWebsite, onUpdate }) {
  const [method, setMethod] = useState('email');
  const [registering, setRegistering] = useState(false);
  const [phone, setPhone] = useState('');
  const [challenges, setChallenges] = useState({});
  const [now, setNow] = useState(Date.now);
  const phoneMode = method === 'phone';
  const purpose = registering ? 'register' : 'login';
  const phoneChallenge = challenges[phone];
  const selected = phoneChallenge?.purpose === purpose ? phoneChallenge : undefined;
  const challenge = selected?.expiresAt > now ? selected : undefined;
  const cooldown = phoneChallenge ? Math.max(0, Math.ceil((phoneChallenge.retryAt - now) / 1000)) : 0;
  const canSend = /^1[3-9]\d{9}$/.test(phone) && cooldown === 0;
  const action = registering ? '注册' : '登录';
  const firstField = useRef(null);

  useEffect(() => { firstField.current?.focus({ preventScroll:true }); }, [method, registering, savedIdentity]);
  useEffect(() => {
    const ends = Math.max(...Object.values(challenges).map(value => Math.max(value.retryAt, value.expiresAt)));
    if (ends <= Date.now()) return;
    const timer = setInterval(() => {
      const time = Date.now();
      setNow(time);
      if (time >= ends) clearInterval(timer);
    }, 1000);
    return () => clearInterval(timer);
  }, [challenges]);

  async function sendCode() {
    if (busy || !canSend) return;
    const payload = await onSendCode({ phone, purpose });
    if (!payload) return;
    const sentAt = Date.now();
    setNow(sentAt);
    setChallenges(previous => ({ ...previous, [phone]:{
      purpose, id:payload.challengeId, retryAt:sentAt + payload.retryAfterSeconds * 1000,
      expiresAt:sentAt + payload.expiresInSeconds * 1000,
    } }));
  }

  function submit(event) {
    event.preventDefault();
    if (busy || (phoneMode && (!challenge || challenge.expiresAt <= Date.now()))) return;
    const form = new FormData(event.currentTarget);
    const credentials = phoneMode
      ? { phone, challengeId:challenge.id, code:form.get('verificationCode') }
      : { email:form.get('email').trim().toLowerCase(), password:form.get('password') };
    if (registering) {
      const organizationName = form.get('organizationName').trim();
      const ownerName = form.get('ownerName').trim();
      Object.assign(credentials, { organizationName, ownerName, inviteCode:form.get('inviteCode').trim() || undefined });
    } else if (form.has('autoLogin')) {
      credentials.autoLogin = true;
    }
    void onSubmit(`${phoneMode ? 'phone/' : ''}${purpose}`, credentials);
  }

  return <div className="lv-entry">
    <div className="lv-page">
      <header className="lv-mast">
        <div className="lv-brand-lockup">
          <BrandWordmark className="lv-brand" />
          {currentVersion && <span className="lv-current-version" title="当前版本">v{currentVersion}</span>}
        </div>
        <button type="button" onClick={() => onWebsite('home')}>产品官网</button>
      </header>
      <main className="lv-layout">
        <section className="lv-intro" aria-labelledby="lv-title">
          <h1 id="lv-title">每一句话，<br /><em>都经得起质证。</em></h1>
          <p className="lv-description">把文书中的事实逐句核对到证据原件，<br />查验引用的法条与案例，按代理立场起草文书。</p>
          <figure className="lv-figure">
            <img src={walnut} alt="围着蓝色对勾围巾的小核桃" />
            <figcaption><strong>小核桃</strong><span>语义核验助手</span></figcaption>
          </figure>
        </section>
        <section className="lv-card" aria-labelledby="lv-form-title">
          <div className="lv-card-heading">
            <h2 id="lv-form-title">{registering ? '创建账号' : '登录工作台'}</h2>
            {updateVersion && <button className="lv-update" type="button" onClick={onUpdate} aria-label={`系统更新 ${updateVersion}`} title="前往官方下载页">
              <Icon name="download" size={18} className="lv-update-icon" />
              <span>系统更新 <small>v{updateVersion}</small></span>
            </button>}
          </div>
          {import.meta.env.DEV && demo && <p className="lv-hint">离线演示 · 请使用示例账号信息</p>}
          {savedIdentity ? <div className="lv-confirm">
            <p>确认使用以下账号登录</p>
            <strong>{savedIdentity}</strong>
            <button className="lv-submit" type="button" disabled={busy}
              onClick={() => void onSubmit('resume', { identity:savedIdentity })}>确认登录</button>
            <button className="lv-switch" type="button" disabled={busy} onClick={onSwitch}>切换账号</button>
          </div> : <>
            <div className="lv-methods" role="group" aria-label={`${action}方式`}>
              {['email', 'phone'].map(value => <button key={value} type="button"
                aria-pressed={method === value} disabled={busy}
                onClick={() => { onClearError(); setMethod(value); }}>
                {value === 'email' ? '邮箱' : '手机号'}{action}
              </button>)}
            </div>
            <form onSubmit={submit} key={`${purpose}-${method}`}>
              <fieldset disabled={busy}>
                {registering && <>
                  <label>机构名称<input ref={firstField} name="organizationName" autoComplete="organization" required minLength={2} maxLength={48} placeholder="输入律所或团队名称" /></label>
                  <label>姓名或昵称<input name="ownerName" autoComplete="name" required minLength={2} maxLength={48} placeholder="请输入姓名或昵称" /></label>
                </>}
                {phoneMode
                  ? <label>手机号<input ref={registering ? undefined : firstField} name="phone" type="tel" autoComplete="tel-national"
                      required pattern="1[3-9][0-9]{9}" maxLength={11} value={phone} onChange={event => setPhone(event.target.value)}
                      placeholder={registering ? '输入注册手机号' : '输入已注册手机号'} /></label>
                  : <label>邮箱<input ref={registering ? undefined : firstField} name="email" type="email"
                      autoComplete={registering ? 'email' : 'username'} required placeholder="输入注册邮箱" /></label>}
                {phoneMode ? <div className="lv-field">
                  <label htmlFor="lv-verification-code">验证码</label>
                  <div className="lv-code">
                    <input key={challenge?.id} id="lv-verification-code" name="verificationCode" inputMode="numeric" autoComplete="one-time-code"
                      required pattern="[0-9]{6}" maxLength={6} placeholder="输入 6 位短信验证码" />
                    <button type="button" disabled={!canSend} onClick={() => void sendCode()}>
                      {cooldown > 0 ? `${cooldown} 秒后重发` : '发送验证码'}
                    </button>
                  </div>
                  {selected && <p className="lv-hint" role="status">{challenge ? '验证码已发送。' : '验证码已过期，请重新获取。'}</p>}
                </div> : <PasswordField registering={registering} />}
                {registering && <label>邀请码（选填）<input name="inviteCode" maxLength={16} pattern="[A-Fa-f0-9]{16}" placeholder="输入 16 位邀请码" /></label>}
                {!registering && <label className="lv-auto-login">
                  <input type="checkbox" name="autoLogin" />
                  自动登录 <span>超过一周未登录需重新验证</span>
                </label>}
                <button className="lv-submit" type="submit" disabled={phoneMode && !challenge}>
                  {registering ? '注册并进入工作台' : '进入工作台'}
                </button>
              </fieldset>
            </form>
          </>}
          {busy && <p className="lv-hint" role="status">正在处理账号请求…</p>}
          {error && <p className="lv-error" role="alert">{error}</p>}
          {!savedIdentity && <div className="lv-register">
            <button type="button" disabled={busy} onClick={() => { onClearError(); setRegistering(!registering); }}>
              {registering ? '返回登录' : '注册账号'}
            </button>
            {registering && <button type="button" onClick={() => onWebsite('register')}>前往官网注册</button>}
          </div>}
        </section>
      </main>
    </div>
  </div>;
}
