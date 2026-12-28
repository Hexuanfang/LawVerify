import { useEffect, useRef, useState } from 'react'

import { api, type AdminFeedbackItem } from '../api'
import { formatDay } from '../dates'
import { FeedbackDialog, FeedbackTable } from './AdminFeedback'
import { Heading, Icon, LoadStatus, Metrics, SectionHead, number, useAdminResource } from './AdminUi'

const recentFeedback = (signal: AbortSignal) => api.getAdminFeedback({ query: '', status: 'all', type: 'all', page: 1 }, signal)
const cocreateSummary = (signal: AbortSignal) => api.searchCocreateApplications({ query: '', status: 'pending', page: 1, includeSummary: true }, signal)

type Dashboard = Awaited<ReturnType<typeof api.getAdminDashboard>>
type Trend = Dashboard['userGrowthTrend']
type Series = 'users' | 'points'

function TrendChart({ trend, label, unit }: { trend: Trend; label: string; unit: string }) {
  const chartRef = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(680)
  const hasPoints = trend.length > 0
  useEffect(() => {
    const chart = chartRef.current
    if (!chart) return
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width))
    observer.observe(chart)
    return () => observer.disconnect()
  }, [hasPoints])

  if (!hasPoints) return <p className="adm-message">暂无趋势数据。</p>
  const height = 184
  const left = 65
  const right = width - 18
  const top = 12
  const bottom = height - 25
  const max = Math.max(0, ...trend.map(point => point.value))
  const magnitude = 10 ** Math.floor(Math.log10(Math.max(1, max / 3)))
  const step = Math.max(1, Math.ceil(max / (magnitude * 3)) * magnitude)
  const ceiling = step * 3
  const lastIndex = trend.length - 1
  const x = (index: number) => left + (right - left) * index / Math.max(lastIndex, 1)
  const y = (value: number) => bottom - (bottom - top) * value / ceiling
  const path = trend.map((point, index) => `${x(index)},${y(point.value)}`).join(' ')
  const tickIntervals = width < 320 ? 1 : width < 490 ? 2 : 4
  const ticks = [...new Set(Array.from({ length: tickIntervals + 1 }, (_, index) => Math.round(lastIndex * index / tickIntervals)))]
  const hasTotal = unit !== '累计用户'
  return <>
    <p className="adm-chart-summary">{hasTotal ? '窗口合计' : '截至窗口末日'}
      <strong>{number.format(hasTotal ? trend.reduce((sum, point) => sum + point.value, 0) : trend[lastIndex].value)}</strong>{unit === '累计用户' ? '人' : unit}
    </p>
    <div className="adm-chart-wrap" ref={chartRef} role="region" aria-label={label}>
      <svg className="adm-chart-svg" viewBox={`0 0 ${width} ${height}`} height={height} role="img"
        aria-label={`${label}，${formatDay(trend[0].date)}至${formatDay(trend[lastIndex].date)}，最高 ${number.format(max)}`}>
        {[0, step, step * 2, ceiling].map(value => <g key={value}>
          <line x1={left} x2={right} y1={y(value)} y2={y(value)} className="adm-chart-grid" />
          <text x={left - 8} y={y(value) + 4} textAnchor="end" className="adm-chart-tick">{number.format(value)}</text>
        </g>)}
        <polygon points={`${left},${bottom} ${path} ${x(lastIndex)},${bottom}`} className="adm-chart-area" />
        <polyline points={path} className="adm-chart-line" />
        <circle cx={x(lastIndex)} cy={y(trend[lastIndex].value)} r={4} className="adm-chart-dot" />
        {ticks.map((index, position) => <text key={index} x={x(index)} y={height - 5}
          textAnchor={position === 0 ? 'start' : index === lastIndex ? 'end' : 'middle'} className="adm-chart-tick">{formatDay(trend[index].date)}</text>)}
      </svg>
    </div>
  </>
}

function Task({ href, icon, title, caption, count, tone }: {
  href: string; icon: 'feedback' | 'cocreate' | 'points'; title: string; caption: string; count?: number; tone?: string
}) {
  return <a className="adm-task-link" href={href}>
    <span className={`adm-task-icon${tone ? ` adm-${tone}` : ''}`}><Icon name={icon} /></span>
    <span><strong>{title}</strong><small>{caption}</small></span>
    <span className="adm-task-count">{count == null ? '—' : number.format(count)}<Icon name="arrow" /></span>
  </a>
}

export function AdminOverview() {
  const dashboard = useAdminResource(api.getAdminDashboard)
  const feedback = useAdminResource(recentFeedback)
  const cocreate = useAdminResource(cocreateSummary)
  const [series, setSeries] = useState<Series>('users')
  const [selected, setSelected] = useState<AdminFeedbackItem | null>(null)
  const [notice, setNotice] = useState('')
  const data = dashboard.data
  const baseline = data?.userGrowthBaseline
  const trend = data?.userGrowthTrend ?? []
  const first = trend[0]
  const last = trend.at(-1)
  const dailyUsers = baseline == null ? trend : trend.map((point, index) => ({
    ...point, value: point.value - (trend[index - 1]?.value ?? baseline),
  }))
  const consumed = data?.tokenConsumptionTrend.reduce((sum, point) => sum + point.value, 0)
  const interval = first && last ? `${formatDay(first.date)} 至 ${formatDay(last.date)}` : '按北京时间统计'
  const pendingCocreate = cocreate.data?.summary?.pending ?? cocreate.data?.counts.pending

  return <>
    <Heading title="系统概览" description="查看平台增长、积分消耗和今天需要处理的事项。" action={
      <span className="adm-date-pill"><Icon name="calendar" />{formatDay(new Date())}</span>
    } />
    {data && <Metrics items={[
      ['近 30 天新增用户', baseline == null || !last ? '—' : number.format(last.value - baseline), interval],
      ['累计注册用户', number.format(data.totalUsers), '排除平台管理员'],
      ['机构数', number.format(data.totalOrganizations), '含活跃成员的机构'],
      ['近 30 天消耗积分', consumed == null ? '—' : number.format(consumed), '按积分消耗流水统计'],
    ]} />}
    <div className="adm-overview-grid">
      <section className="adm-panel adm-chart-panel" aria-label="近 30 天趋势">
        <SectionHead title="近 30 天趋势" description="按日统计 · 北京时间" action={
          <div className="adm-chart-tabs" role="group" aria-label="选择趋势指标">
            <button type="button" aria-pressed={series === 'users'} onClick={() => setSeries('users')}>{baseline == null && data ? '累计用户' : '新增用户'}</button>
            <button type="button" aria-pressed={series === 'points'} onClick={() => setSeries('points')}>积分消耗</button>
          </div>
        } />
        <LoadStatus loading={dashboard.loading} error={dashboard.error} onRetry={dashboard.refresh} />
        {data && <TrendChart trend={series === 'users' ? dailyUsers : data.tokenConsumptionTrend}
          label={series === 'points' ? '每日积分消耗' : baseline == null ? '累计用户' : '每日新增用户'}
          unit={series === 'points' ? '积分' : baseline == null ? '累计用户' : '人'} />}
      </section>
      <section className="adm-panel adm-tasks" aria-label="待办事项">
        <SectionHead title="待办事项" description="打开对应列表继续处理" />
        <div className="adm-tasks-list">
          <Task href="/admin/feedback?status=pending" tone="amber" icon="feedback" title="待处理反馈" caption="查看待响应的问题与建议" count={feedback.data?.overview.pendingCount} />
          <Task href="/admin/cocreate?status=pending" icon="cocreate" title="待审核报名" caption="核对报名资料并确认资格" count={pendingCocreate} />
          <Task href="/admin/cocreate?status=unrewarded" tone="green" icon="points" title="待发放积分" caption="已通过审核且符合发放条件" count={cocreate.data?.summary?.unrewarded} />
        </div>
        <LoadStatus loading={cocreate.loading} error={cocreate.error} onRetry={cocreate.refresh} />
      </section>
    </div>
    <section className="adm-panel" aria-label="最近反馈">
      <SectionHead title="最近反馈" table action={
        <a className="adm-text-link" href="/admin/feedback?status=all">查看全部反馈<Icon name="arrow" /></a>
      } />
      {notice && <p className="adm-message adm-success" role="status">{notice}</p>}
      <LoadStatus loading={feedback.loading} error={feedback.error} onRetry={feedback.refresh} />
      {feedback.data && <FeedbackTable items={feedback.data.items.slice(0, 4)} label="最近反馈" onSelect={setSelected} />}
    </section>
    {selected && <FeedbackDialog item={selected} onCancel={() => setSelected(null)} onSaved={message => {
      setSelected(null)
      setNotice(message)
      feedback.refresh()
    }} />}
  </>
}
