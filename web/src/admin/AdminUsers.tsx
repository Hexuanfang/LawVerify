import { useMemo, useRef, useState } from 'react'

import { api, ApiError } from '../api'
import { DetailDialog, Filters, Heading, LoadStatus, Metrics, Pager, SearchField, SectionHead, SelectField, Table, dayKey, formatDate, number, useAdminResource } from './AdminUi'

const balanceOptions = { all: '全部余额', positive: '有可用积分', empty: '零积分' }
const pageSize = 25
const maxPointGrant = 2_147_483_647
type User = Awaited<ReturnType<typeof api.getAdminUsers>>['users'][number]
type PointGrant = Parameters<typeof api.grantAdminUserPoints>[1]
type UserAction = 'grant' | 'delete'

function recipientLabel(user: User) {
  if (user.phone && user.email.endsWith('@phone.lawverify.invalid')) return `手机号 ${user.phone}`
  return `${user.email}邮箱用户`
}

function GrantPointsDialog({ user, onCancel, onSuccess }: {
  user: User
  onCancel: () => void
  onSuccess: (message: string) => void
}) {
  const storageKey = `lawverify-admin-user-points:${user.id}`
  const [request, setRequest] = useState<PointGrant | undefined>(() => {
    try {
      const saved = sessionStorage.getItem(storageKey)
      return saved ? JSON.parse(saved) as PointGrant : undefined
    } catch {
      return undefined
    }
  })
  const [points, setPoints] = useState(() => String(request?.points ?? 50_000))
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const saving = useRef(false)
  const recipient = recipientLabel(user)

  async function submit() {
    if (saving.current) return
    saving.current = true
    setPending(true)
    setError('')
    try {
      const grant = request ?? { points: Number(points), idempotencyKey: crypto.randomUUID() }
      sessionStorage.setItem(storageKey, JSON.stringify(grant))
      setRequest(grant)
      const result = await api.grantAdminUserPoints(user.id, grant)
      sessionStorage.removeItem(storageKey)
      onSuccess(`已向${recipient}发放 ${number.format(result.pointsGranted)} 积分。`)
    } catch (cause) {
      if (cause instanceof ApiError && cause.status >= 400 && cause.status < 500 && cause.status !== 408) {
        sessionStorage.removeItem(storageKey)
        setRequest(undefined)
      }
      setError(cause instanceof Error ? cause.message : '暂时无法发放积分，请稍后重试。')
    } finally {
      saving.current = false
      setPending(false)
    }
  }

  return <DetailDialog title={`向${recipient}发放积分`}
    description={request && !pending ? '上次发放结果待确认，再次提交会重试同一笔发放。' : undefined}
    action="确认发放" pending={pending} error={error} onCancel={onCancel} onSubmit={submit}>
    <label className="adm-field">
      <span>积分数量</span>
      <input name="points" type="number" inputMode="numeric" min={1} max={maxPointGrant} step={1} required
        value={points} readOnly={pending || Boolean(request)} onChange={event => setPoints(event.target.value)} />
    </label>
  </DetailDialog>
}

function DeleteUserDialog({ user, onCancel, onSuccess, onRefresh }: {
  user: User
  onCancel: () => void
  onSuccess: (message: string) => void
  onRefresh: () => void
}) {
  const [email, setEmail] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const saving = useRef(false)
  const matches = email.trim() === user.email
  const accountLabel = user.email.endsWith('@phone.lawverify.invalid') ? '账号标识' : '邮箱'

  async function submit() {
    if (saving.current || !matches) return
    saving.current = true
    setPending(true)
    setError('')
    try {
      await api.deleteAdminUser(user.id, email.trim())
      onSuccess(`已永久删除 ${user.email}。`)
    } catch (cause) {
      if (cause instanceof ApiError && cause.code === 'ADMIN_USER_NOT_FOUND') {
        onSuccess('该用户已不存在，列表已刷新。')
        return
      }
      if (cause instanceof ApiError && cause.code === 'ADMIN_USER_EMAIL_MISMATCH') onRefresh()
      setError(cause instanceof Error ? cause.message : '暂时无法删除用户，请稍后重试。')
    } finally {
      saving.current = false
      setPending(false)
    }
  }

  return <DetailDialog title="永久删除用户"
    description="删除后无法恢复。积分余额、反馈和邀请关系将被删除，历史订单和积分流水会保留。"
    action="确认删除" destructive actionDisabled={!matches} pending={pending} error={error} onCancel={onCancel} onSubmit={submit}>
    <dl>
      <div className="adm-full"><dt>{`目标${accountLabel}`}</dt><dd>{user.email}</dd></div>
    </dl>
    <label className="adm-field">
      <span>{`输入上方的完整${accountLabel}以确认`}</span>
      <input name="confirm-email" type="text" inputMode="email" autoComplete="off" autoCapitalize="none" spellCheck={false}
        required maxLength={254} value={email} readOnly={pending} onChange={event => setEmail(event.target.value)} />
    </label>
  </DetailDialog>
}

export function AdminUsersPage() {
  const [query, setQuery] = useState('')
  const [balance, setBalance] = useState<keyof typeof balanceOptions>('all')
  const [page, setPage] = useState(1)
  const [selection, setSelection] = useState<{ user: User; action: UserAction }>()
  const [notice, setNotice] = useState('')
  const result = useAdminResource(api.getAdminUsers)
  const data = result.data ?? (result.loading ? result.previousData : undefined)
  const users = useMemo(() => {
    const byId = new Map<string, User>()
    for (const user of data?.users ?? []) {
      const existing = byId.get(user.id)
      byId.set(user.id, existing ? { ...existing, pointsBalance: existing.pointsBalance + user.pointsBalance } : user)
    }
    return [...byId.values()].sort((left, right) => right.createdAt.localeCompare(left.createdAt))
  }, [data])
  const keyword = query.trim().toLowerCase()
  const matching = users.filter(user =>
    ([user.name, user.email].some(value => value.toLowerCase().includes(keyword)) || user.phone?.endsWith(keyword))
    && (balance === 'all' || (balance === 'positive' ? user.pointsBalance > 0 : user.pointsBalance === 0)),
  )
  const visiblePage = Math.min(page, Math.max(1, Math.ceil(matching.length / pageSize)))
  const offset = (visiblePage - 1) * pageSize
  const today = dayKey.format(new Date())
  const registeredToday = users.filter(user => {
    const date = new Date(user.createdAt)
    return Number.isFinite(date.getTime()) && dayKey.format(date) === today
  }).length

  function openAction(user: User, action: UserAction) {
    setNotice('')
    setSelection({ user, action })
  }

  function afterAction(message: string) {
    setSelection(undefined)
    setNotice(message)
    result.refresh()
  }

  return <>
    <Heading title="用户管理" description="按账号查找注册信息和积分余额。" />
    {data && <Metrics items={[
      ['注册用户', number.format(users.length), '排除平台管理员'],
      ['有可用积分', number.format(users.filter(user => user.pointsBalance > 0).length), '余额大于 0 的账户'],
      ['账户积分余额', number.format(users.reduce((sum, user) => sum + user.pointsBalance, 0)), '可用积分合计'],
      ['今日注册', number.format(registeredToday), '北京时间'],
    ]} />}
    <section className="adm-panel" aria-label="平台用户" aria-busy={result.loading}>
      <SectionHead title="平台用户" table />
      <Filters onClear={() => { setQuery(''); setBalance('all'); setPage(1) }}>
        <SearchField value={query} placeholder="姓名、邮箱或手机号尾号" onChange={value => { setQuery(value); setPage(1) }} />
        <SelectField label="余额" value={balance} options={balanceOptions} onChange={value => { setBalance(value); setPage(1) }} />
      </Filters>
      {notice && <p className="adm-message adm-success" role="status">{notice}</p>}
      <LoadStatus loading={result.loading} error={result.error} onRetry={result.refresh} />
      {data && <>
        <Table label="平台用户" columns={['用户 / 账号', '手机号', '注册时间', '#积分余额', '操作']}
          empty={matching.length ? undefined : '没有符合条件的用户，可调整关键词或清除筛选。'}>
          {matching.slice(offset, offset + pageSize).map(user => <tr key={user.id}>
            <td><strong>{user.name || '未命名用户'}</strong><span className="adm-sub">{user.email}</span></td>
            <td className="adm-nowrap">{user.phone || '—'}</td>
            <td className="adm-nowrap">{formatDate(user.createdAt)}</td>
            <td className="adm-numeric">{number.format(user.pointsBalance)}</td>
            <td><div className="adm-action-list">
              <button className="adm-text-button" type="button" aria-label={`积分发放给${recipientLabel(user)}`}
                onClick={() => openAction(user, 'grant')}>积分发放</button>
              <button className="adm-text-button adm-danger" type="button" aria-label={`删除用户 ${user.email}`}
                onClick={() => openAction(user, 'delete')}>删除用户</button>
            </div></td>
          </tr>)}
        </Table>
        <Pager page={visiblePage} total={matching.length} size={pageSize} unit="位用户" onChange={setPage} />
      </>}
    </section>
    {selection?.action === 'grant' && <GrantPointsDialog user={selection.user} onCancel={() => setSelection(undefined)} onSuccess={afterAction} />}
    {selection?.action === 'delete' && <DeleteUserDialog user={selection.user} onCancel={() => setSelection(undefined)}
      onSuccess={afterAction} onRefresh={result.refresh} />}
  </>
}
