import { useState } from 'react'

import { api } from '../api'
import { Heading, LoadStatus, Metrics, SectionHead, SelectField, Table, formatDate, number, useAdminResource } from './AdminUi'

const featureLabels: Record<string, string> = {
  'app.open': '打开应用', 'auth.login': '登录', 'document.import': '导入文书',
  'document.generate': '生成文书', 'evidence.link': '证据联动', 'legal.verify': '引用核验',
  'case.search': '案例检索', 'payment.completed': '支付完成',
}
const orderOptions = { descending: '积分从高到低', ascending: '积分从低到高' }

export function AdminUsagePage() {
  const usage = useAdminResource(api.getAdminUsage)
  const activity = useAdminResource(api.getAdminUsageActivity)
  const analytics = useAdminResource(api.getProductAnalytics)
  const [order, setOrder] = useState<keyof typeof orderOptions>('descending')
  const users = usage.data?.users ?? []
  const highest = users.reduce<(typeof users)[number] | undefined>((top, user) =>
    !top || user.totalConsumed > top.totalConsumed ? user : top, undefined)
  const ranked = [...users].sort((left, right) => order === 'ascending'
    ? left.totalConsumed - right.totalConsumed : right.totalConsumed - left.totalConsumed)

  return <>
    <Heading title="使用统计" description="查看活跃用户、积分消耗、近期流水和已获授权的功能使用记录。" />
    <section className="adm-panel adm-usage-activity" aria-label="活跃用户" aria-busy={activity.loading}>
      <SectionHead title="活跃用户" description="按北京时间统计有积分消耗的账号，每个时段去重。" table />
      <LoadStatus loading={activity.loading} error={activity.error} onRetry={activity.refresh} />
      {activity.data && <Metrics items={[
        ['日活', number.format(activity.data.daily), '今天'],
        ['周活', number.format(activity.data.weekly), '近 7 天'],
        ['月活', number.format(activity.data.monthly), '近 30 天'],
        ['半年活跃', number.format(activity.data.halfYear), '近 180 天'],
      ]} />}
    </section>
    {usage.data && <Metrics items={[
      ['累计消耗积分', number.format(users.reduce((sum, user) => sum + user.totalConsumed, 0)), '按积分消耗流水统计'],
      ['扣费记录', number.format(users.reduce((sum, user) => sum + user.actionCount, 0)), '消耗流水条数'],
      ['有消耗记录的账户', number.format(users.length), '用量排行中的账户数'],
      ['最高消耗账户', highest ? (highest.name || highest.email) : '—', highest ? `${number.format(highest.totalConsumed)} 积分` : '暂无用量记录'],
    ]} />}
    <div className="adm-usage-grid">
      <section className="adm-panel" aria-label="账户消耗排行">
        <SectionHead title="账户消耗排行" table action={<SelectField label="排序" value={order} options={orderOptions} onChange={setOrder} />} />
        <LoadStatus loading={usage.loading} error={usage.error} onRetry={usage.refresh} />
        {usage.data && <Table label="账户消耗排行" columns={['账户', '#消耗积分', '#扣费记录', '最近扣费']}
          empty={ranked.length ? undefined : '暂无积分消耗记录。'}>
          {ranked.map(user => <tr key={user.email}>
            <td><strong>{user.name || user.email}</strong>{user.name && user.name !== user.email && <span className="adm-sub">{user.email}</span>}</td>
            <td className="adm-numeric">{number.format(user.totalConsumed)}</td>
            <td className="adm-numeric">{number.format(user.actionCount)}</td>
            <td className="adm-nowrap">{formatDate(user.lastConsumedAt)}</td>
          </tr>)}
        </Table>}
      </section>
      <section className="adm-panel" aria-label="近期积分流水">
        <SectionHead title="近期积分流水" table />
        {usage.data?.logs.length ? <ul className="adm-activity-list">{usage.data.logs.slice(0, 12).map(log => (
          <li key={log.id}>
            <div><strong>{log.note || log.actionType || '积分消耗'}</strong><small>{log.name || log.email} · {formatDate(log.createdAt)}</small></div>
            <span className="adm-numeric">{number.format(log.changePoints)} 积分</span>
          </li>
        ))}</ul> : <p className="adm-message">{usage.loading ? '加载中…' : usage.error ? '积分流水暂不可用。' : '暂无积分流水。'}</p>}
      </section>
    </div>
    <section className="adm-panel" aria-label="功能使用统计">
      <SectionHead title={`近 ${analytics.data?.days ?? 30} 天功能使用`} description="以用户授权收集的事件为统计样本。" table />
      <LoadStatus loading={analytics.loading} error={analytics.error} onRetry={analytics.refresh} />
      {analytics.data && <Table label="功能使用统计" columns={['功能', '来源', '#次数', '#失败', '#平均耗时']}
        empty={analytics.data.items.length ? undefined : '暂无已授权的使用记录。'}>
        {analytics.data.items.map(item => <tr key={`${item.name}:${item.surface}`}>
          <td><strong>{featureLabels[item.name] ?? item.name}</strong></td>
          <td>{item.surface === 'desktop' ? '客户端' : '官网'}</td>
          <td className="adm-numeric">{number.format(item.count)}</td>
          <td className="adm-numeric">{number.format(item.failures)}</td>
          <td className="adm-numeric">{number.format(item.averageDurationMs)} ms</td>
        </tr>)}
      </Table>}
    </section>
  </>
}
