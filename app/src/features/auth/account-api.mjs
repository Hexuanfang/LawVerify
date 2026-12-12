export const sessionKey = 'lawverify-account-session';

const website = 'https://lawverify.zhijing.fun';
const websitePaths = { home:'/', register:'/register', account:'/console' };

export function desktopInvoke() {
  return window.__TAURI__?.core?.invoke;
}

export async function openAccountWebsite(page) {
  if (desktopInvoke()) await desktopInvoke()('open_account_website', { page });
  else window.open(website + websitePaths[page], '_blank', 'noopener,noreferrer');
}

export async function accountRequest(action, { body, token } = {}) {
  let status, envelope;
  try {
    const invoke = desktopInvoke();
    if (invoke) {
      ({ status, envelope } = JSON.parse(await invoke('account_request', {
        payload:JSON.stringify({ action, body, token }),
      })));
    } else {
      const headers = {};
      if (body) headers['Content-Type'] = 'application/json';
      if (token) headers.Authorization = `Bearer ${token}`;
      const reply = await fetch(`/api/account/${action}`, {
        method:action === 'profile' ? 'GET' : 'POST', headers,
        body:JSON.stringify(body), cache:'no-store', redirect:'error', signal:AbortSignal.timeout(12500),
      });
      status = reply.status;
      envelope = await reply.json();
    }
  } catch (cause) {
    throw new Error(typeof cause === 'string' && cause ? cause : '暂时无法连接平台账号服务，请稍后重试。');
  }
  if (status >= 200 && status < 300 && envelope?.success === true && envelope.data != null) return envelope.data;
  throw Object.assign(new Error(envelope?.error?.message || '平台账号服务请求失败，请稍后重试。'), { status });
}
