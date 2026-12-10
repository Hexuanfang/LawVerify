import { useMemo, useState } from 'react'

import { api } from '../api'
import { Filters, Heading, LoadStatus, Metrics, Pager, SearchField, SectionHead, SelectField, Table, dayKey, formatDate, number, useAdminResource } from './AdminUi'

const balanceOptions = { all: '全部余额', positive: '有可用积分', empty: '零积分' }
const pageSize = 25

export function AdminUsersPage() {
  const [query, setQuery] = useState('')
  const [balance, setBalance] = useState<keyof typeof balanceOptions>('all')
  const [page, setPage] = useState(1)
  const result = useAdminResource(api.getAdminUsers)
  const users = useMemo(() => {
    const byId = new Map<string, NonNullable<typeof result.data>['users'][number]>()
    for (const user of result.data?.users ?? []) {
      const existing = byId.get(user.id)
      byId.set(user.id, existing ? { ...existing, pointsBalance: existing.pointsBalance + user.pointsBalance } : user)
    }
    return [...byId.values()].sort((left, right) => right.createdAt.localeCompare(left.createdAt))
  }, [result.data])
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

  return <>
    <Heading title="用户管理" description="按账号查找注册信息和积分余额。" />
    {result.data && <Metrics items={[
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
      <LoadStatus loading={result.loading} error={result.error} onRetry={result.refresh} />
      {result.data && <>
        <Table label="平台用户" columns={['用户 / 账号', '手机号', '注册时间', '#积分余额']}
          empty={matching.length ? undefined : '没有符合条件的用户，可调整关键词或清除筛选。'}>
          {matching.slice(offset, offset + pageSize).map(user => <tr key={user.id}>
            <td><strong>{user.name || '未命名用户'}</strong><span className="adm-sub">{user.email}</span></td>
            <td className="adm-nowrap">{user.phone ? `${user.phone.slice(0, 3)}••••${user.phone.slice(-4)}` : '—'}</td>
            <td className="adm-nowrap">{formatDate(user.createdAt)}</td>
            <td className="adm-numeric">{number.format(user.pointsBalance)}</td>
          </tr>)}
        </Table>
        <Pager page={visiblePage} total={matching.length} size={pageSize} unit="位用户" onChange={setPage} />
      </>}
    </section>
  </>
}
