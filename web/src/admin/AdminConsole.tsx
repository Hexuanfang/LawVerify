import { useEffect, useRef, useState } from 'react'

import { api, authStorage, consumeDesktopTokenFromUrl, isAuthApiError } from '../api'
import { applyPageMeta } from '../site'
import { AdminCocreatePage } from './AdminCocreate'
import { AdminFeedbackPage } from './AdminFeedback'
import { AdminOverview } from './AdminOverview'
import { Icon } from './AdminUi'
import { AdminUsagePage } from './AdminUsage'
import { AdminUsersPage } from './AdminUsers'
import './admin.css'

const routes = {
  '/admin': { label: '系统概览', icon: 'overview', Page: AdminOverview },
  '/admin/users': { label: '用户管理', icon: 'users', Page: AdminUsersPage },
  '/admin/usage': { label: '使用统计', icon: 'usage', Page: AdminUsagePage },
  '/admin/cocreate': { label: '共创审核', icon: 'cocreate', Page: AdminCocreatePage },
  '/admin/feedback': { label: '用户反馈', icon: 'feedback', Page: AdminFeedbackPage },
} as const

export type AdminRoute = keyof typeof routes

export function isAdminRoute(path: string): path is AdminRoute {
  return Object.hasOwn(routes, path)
}

export function AdminConsole({ route }: { route: AdminRoute }) {
  const [token] = useState(() => consumeDesktopTokenFromUrl() || authStorage.getToken())
  const [account, setAccount] = useState('')
  const [expired, setExpired] = useState(false)
  const [loggingOut, setLoggingOut] = useState(false)
  const main = useRef<HTMLElement>(null)
  const { label, Page } = routes[route]

  useEffect(() => {
    applyPageMeta(route)
    document.title = `${label} · LawVerify 管理后台`
  }, [route, label])

  useEffect(() => {
    if (!token) return
    let active = true
    void api.getProfile().then(
      profile => { if (active) setAccount(profile.user.email) },
      error => {
        if (active && isAuthApiError(error)) {
          authStorage.clear()
          setExpired(true)
        }
      },
    )
    return () => { active = false }
  }, [token])

  async function logout() {
    setLoggingOut(true)
    try {
      await api.logout()
    } catch {
      // 云端不可用时也清除本机登录状态。
    } finally {
      authStorage.clear()
      sessionStorage.removeItem('lawverify-login-account')
      window.location.assign('/')
    }
  }

  if (!token || expired) {
    return <div className="admin-console">
      <main>
        <section className="adm-panel adm-access">
          <img src="/brand/lawverify-wordmark.svg" alt="LawVerify" width={128} height={37} />
          <h1>{expired ? '登录已失效' : '请登录管理后台'}</h1>
          <p>使用平台管理员账号登录后继续。</p>
          <a className="adm-button adm-primary" href="/login">前往登录</a>
        </section>
      </main>
    </div>
  }

  return <div className="admin-console">
    <a className="adm-skip" href="#main-content" onClick={event => { event.preventDefault(); main.current?.focus() }}>跳到主要内容</a>
    <div className="adm-app">
      <aside className="adm-sidebar">
        <div className="adm-brand">
          <img src="/brand/lawverify-wordmark-on-dark.svg" alt="LawVerify" width={134} height={38} />
          <span>平台管理后台</span>
        </div>
        <nav className="adm-navigation" aria-label="管理后台导航">
          {Object.entries(routes).map(([href, item]) => (
            <a key={href} href={href} aria-current={route === href ? 'page' : undefined}><Icon name={item.icon} />{item.label}</a>
          ))}
        </nav>
        {account && <div className="adm-sidebar-foot"><Icon name="shield" /><span>{account}</span></div>}
      </aside>
      <div className="adm-workspace">
        <header className="adm-topbar">
          <div className="adm-crumb"><span>管理后台</span><Icon name="arrow" /><strong>{label}</strong></div>
          <div className="adm-header-actions">
            <a className="adm-text-link" href="/console">账户中心</a>
            <button className="adm-button" type="button" disabled={loggingOut} onClick={() => void logout()}>
              {loggingOut ? '退出中…' : '退出登录'}
            </button>
          </div>
        </header>
        <main id="main-content" ref={main} tabIndex={-1}><Page /></main>
      </div>
    </div>
  </div>
}
