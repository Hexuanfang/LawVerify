import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react'

import { ApiError } from '../api'

const icons = {
  overview: 'M3 3h8v8H3zM13 3h8v5h-8zM13 10h8v11h-8zM3 13h8v8H3z',
  users: 'M13 8a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM4 20v-2a5 5 0 0 1 5-5h2a5 5 0 0 1 5 5v2M17 5a3 3 0 0 1 0 6m2 3a4 4 0 0 1 2 4v2',
  usage: 'M4 4v16h16M8 15l4-4 3 2 5-6',
  cocreate: 'M7 4h10a2 2 0 0 1 2 2v13a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM9 4V2m6 2V2M9 13l2 2 4-4',
  feedback: 'M21 11a7 7 0 0 1-7 7H9l-5 3 1-5a7 7 0 0 1-2-5 7 7 0 0 1 7-7h4a7 7 0 0 1 7 7ZM8 11h8',
  arrow: 'm9 5 7 7-7 7',
  calendar: 'M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM8 3v4m8-4v4M3 10h18',
  search: 'M16 10.5a5.5 5.5 0 1 1-11 0 5.5 5.5 0 0 1 11 0Zm-1 4.5 5 5',
  points: 'M20 12a8 8 0 1 1-16 0 8 8 0 0 1 16 0ZM12 7v10m-3-3h4a2 2 0 0 0 0-4h-2a2 2 0 0 1 0 4',
  shield: 'M12 3 5 6v5c0 4 3 8 7 10 4-2 7-6 7-10V6l-7-3Z M9 12l2 2 4-4',
}

export function Icon({ name }: { name: keyof typeof icons }) {
  return <svg className="adm-icon" viewBox="0 0 24 24" aria-hidden="true"><path d={icons[name]} /></svg>
}

export const number = new Intl.NumberFormat('zh-CN')
export const dateTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
})
export const dayKey = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', dateStyle: 'short' })

export function formatDate(value?: string | null) {
  // PostgreSQL 的日期文本含空格和小时级偏移，先转为浏览器通用的 ISO 格式。
  const normalized = value?.includes(' ') ? value.replace(' ', 'T').replace(/([+-]\d{2})$/, '$1:00') : value
  const date = normalized ? new Date(normalized) : null
  return date && Number.isFinite(date.getTime()) ? dateTime.format(date) : '—'
}

type AdminLoad<T> = (signal: AbortSignal) => Promise<T>

export function useAdminResource<T>(load: AdminLoad<T>, delay = 0) {
  const [revision, setRevision] = useState(0)
  const [result, setResult] = useState<{ load: AdminLoad<T>; revision: number; data?: T; error?: unknown }>()
  useEffect(() => {
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      void load(controller.signal).then(
        data => { if (!controller.signal.aborted) setResult({ load, revision, data }) },
        error => { if (!controller.signal.aborted) setResult({ load, revision, error }) },
      )
    }, delay)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [load, delay, revision])
  const current = result?.load === load && result.revision === revision ? result : undefined
  return { data: current?.data, previousData: result?.data, error: current?.error, loading: !current, refresh: () => setRevision(value => value + 1) }
}

export function LoadStatus({ error, loading, onRetry }: { error?: unknown; loading?: boolean; onRetry: () => void }) {
  if (loading) return <p className="adm-message" role="status">加载中…</p>
  if (!error) return null
  if (error instanceof ApiError && error.status === 401) {
    return <p className="adm-message" role="alert">登录已失效。<a className="adm-text-link" href="/login">重新登录</a></p>
  }
  if (error instanceof ApiError && error.status === 403) {
    return <p className="adm-message" role="alert">当前账号没有平台管理员权限。<a className="adm-text-link" href="/console">返回账户中心</a></p>
  }
  return <div className="adm-message" role="alert">
    <span>{error instanceof Error ? error.message : '数据加载失败。'}</span>
    <button className="adm-button" type="button" onClick={onRetry}>重试</button>
  </div>
}

export function Heading({ title, description, action }: { title: string; description: string; action?: ReactNode }) {
  return <header className="adm-page-head"><div><h1>{title}</h1><p>{description}</p></div>{action}</header>
}

export function Metrics({ items }: { items: Array<[string, ReactNode, string]> }) {
  return <dl className="adm-metrics">
    {items.map(([label, value, caption], index) => (
      <div className={index === 0 ? 'adm-metric adm-emphasis' : 'adm-metric'} key={label}>
        <dt>{label}</dt><dd>{value}<small>{caption}</small></dd>
      </div>
    ))}
  </dl>
}

export function SectionHead({ title, description, action, table = false }: {
  title: string; description?: string; action?: ReactNode; table?: boolean
}) {
  return <header className={table ? 'adm-section-head adm-table-head' : 'adm-section-head'}>
    <div><h2>{title}</h2>{description && <p>{description}</p>}</div>{action}
  </header>
}

export function Table({ label, columns, empty, children }: {
  label: string; columns: string[]; empty?: string; children: ReactNode
}) {
  return <div className="adm-table-scroll" role="region" aria-label={label} tabIndex={0}>
    <table>
      <thead><tr>{columns.map(column => (
        <th key={column} scope="col" className={column.startsWith('#') ? 'adm-numeric' : undefined}>{column.replace(/^#/, '')}</th>
      ))}</tr></thead>
      <tbody>{empty ? <tr><td className="adm-empty" colSpan={columns.length}>{empty}</td></tr> : children}</tbody>
    </table>
  </div>
}

export function SearchField({ value, placeholder, onChange }: {
  value: string; placeholder: string; onChange: (value: string) => void
}) {
  return <label className="adm-field adm-search">
    <span>搜索</span><Icon name="search" />
    <input type="search" value={value} maxLength={254} placeholder={placeholder} onChange={event => onChange(event.target.value)} />
  </label>
}

export function SelectField<T extends string>({ label, value, options, onChange, disabled }: {
  label: string; value: T; options: Record<T, string>; onChange: (value: T) => void; disabled?: boolean
}) {
  return <label className="adm-field">
    <span>{label}</span>
    <select value={value} disabled={disabled} onChange={event => onChange(event.target.value as T)}>
      {Object.entries<string>(options).map(([key, text]) => <option value={key} key={key}>{text}</option>)}
    </select>
  </label>
}

export function Filters({ children, onClear }: { children: ReactNode; onClear: () => void }) {
  return <div className="adm-toolbar">
    <div className="adm-filters">{children}</div>
    <button className="adm-button" type="button" onClick={onClear}>清除筛选</button>
  </div>
}

export function Pager({ page, total, size, unit, onChange }: {
  page: number; total: number; size: number; unit: string; onChange: (page: number) => void
}) {
  const pages = Math.max(1, Math.ceil(total / size))
  return <footer className="adm-pager">
    <span role="status">共 {number.format(total)} {unit}</span>
    <div className="adm-pager-controls">
      <button className="adm-button" type="button" disabled={page <= 1} onClick={() => onChange(page - 1)}>上一页</button>
      <span>{page} / {pages}</span>
      <button className="adm-button" type="button" disabled={page >= pages} onClick={() => onChange(page + 1)}>下一页</button>
    </div>
  </footer>
}

export function Badge({ status, children }: { status: string; children: ReactNode }) {
  return <span className={`adm-badge adm-${status}`}>{children}</span>
}

export function DetailDialog({ title, description, children, action, destructive, actionDisabled, pending, error, onCancel, onSubmit }: {
  title: string; description?: string; children: ReactNode; action?: string; destructive?: boolean
  actionDisabled?: boolean; pending?: boolean; error?: string
  onCancel: () => void; onSubmit?: (event: FormEvent<HTMLFormElement>) => void
}) {
  const id = useId()
  const ref = useRef<HTMLDialogElement>(null)
  const cancelRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    dialog.showModal()
    cancelRef.current?.focus()
    return () => { if (dialog.open) dialog.close() }
  }, [])

  return <dialog className="adm-dialog" ref={ref} aria-labelledby={id} onCancel={event => {
    event.preventDefault()
    if (!pending) onCancel()
  }}>
    <form onSubmit={event => {
      event.preventDefault()
      if (!pending && !actionDisabled) onSubmit?.(event)
    }} aria-busy={pending}>
      <header className="adm-dialog-head">
        <div><h2 id={id}>{title}</h2>{description && <p>{description}</p>}</div>
      </header>
      <div className="adm-dialog-body">
        {children}
        {error && <p className="adm-action-error" role="alert">{error}</p>}
      </div>
      <footer className="adm-dialog-footer">
        <button className="adm-button" type="button" ref={cancelRef} disabled={pending} onClick={onCancel}>{action ? '取消' : '关闭'}</button>
        {action && <button className={`adm-button ${destructive ? 'adm-danger' : 'adm-primary'}`}
          type="submit" disabled={pending || actionDisabled}>{pending ? '提交中…' : action}</button>}
      </footer>
    </form>
  </dialog>
}
