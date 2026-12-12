import { useEffect, useRef, useState } from 'react';
import { AuthEntry } from './AuthEntry.jsx';
import { accountRequest, openAccountWebsite, sessionKey } from './account-api.mjs';

function validProfile(profile) {
  return typeof profile?.user?.email === 'string' && typeof profile?.user?.name === 'string' &&
    typeof profile?.organization?.name === 'string';
}

export function AccountGate({ children }) {
  const [token, setToken] = useState(() => sessionStorage.getItem(sessionKey));
  const [profile, setProfile] = useState(null);
  const [offline, setOffline] = useState(false);
  const [busy, setBusy] = useState(Boolean(token));
  const [error, setError] = useState('');
  const submitting = useRef(false);

  function clearSession() {
    sessionStorage.removeItem(sessionKey);
    setProfile(null);
    setToken(null);
  }

  useEffect(() => {
    if (!token) return;
    let active = true, checking = false, hasProfile = Boolean(profile);
    const isCurrent = () => active && sessionStorage.getItem(sessionKey) === token;
    async function checkProfile() {
      if (checking) return;
      checking = true;
      try {
        const current = await accountRequest('profile', { token });
        if (!validProfile(current)) throw new Error('账号资料回执无效，请重新登录。');
        hasProfile = true;
        if (isCurrent()) setProfile(current);
      } catch (cause) {
        if (!isCurrent()) return;
        if (cause.status === 401 || !hasProfile) {
          setError(cause.status === 401 ? '登录已失效，请重新登录。' : cause.message);
          setBusy(false);
          clearSession();
        }
      } finally {
        checking = false;
        if (isCurrent()) setBusy(false);
      }
    }
    void checkProfile();
    const timer = setInterval(checkProfile, 60000);
    window.addEventListener('focus', checkProfile);
    return () => {
      active = false;
      clearInterval(timer);
      window.removeEventListener('focus', checkProfile);
    };
  }, [token]);

  async function submit(action, body) {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setError('');
    try {
      const result = await accountRequest(action, { body });
      if (action === 'sms/send') {
        if (!result.challengeId || !Number.isFinite(result.retryAfterSeconds) || !Number.isFinite(result.expiresInSeconds)) {
          throw new Error('短信回执无效，请重新获取验证码。');
        }
        return result;
      }
      if (typeof result.token !== 'string' || !result.token || !validProfile(result)) {
        throw new Error('登录回执无效，请稍后重试。');
      }
      sessionStorage.setItem(sessionKey, result.token);
      setProfile({ user:result.user, organization:result.organization });
      setToken(result.token);
    } catch (cause) {
      setError(cause.message);
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  function logout() {
    clearSession();
    setError('');
    void accountRequest('logout', { token }).catch(() => {});
  }

  if (profile) return children({ profile, logout });
  if (offline) return children({ signIn:() => { setError(''); setOffline(false); } });
  return <AuthEntry busy={busy} error={error} onClearError={() => setError('')}
    onSubmit={submit} onSendCode={body => submit('sms/send', body)}
    onOffline={() => setOffline(true)} onWebsite={page => void openAccountWebsite(page).catch(cause => {
      setError(typeof cause === 'string' ? cause : '无法打开系统浏览器。');
    })} />;
}
