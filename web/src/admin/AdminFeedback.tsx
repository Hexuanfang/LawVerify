import { useCallback, useRef, useState, type FormEvent } from 'react'

import { api, type AdminFeedbackItem, type AdminFeedbackStatus, type AdminFeedbackType } from '../api'
import { Badge, DetailDialog, Filters, Heading, LoadStatus, Metrics, Pager, SearchField, SectionHead, SelectField, Table, formatDate, number, useAdminResource } from './AdminUi'

const statusOptions = {
  pending: '待处理', reviewing: '处理中', resolved: '已解决', ignored: '暂不处理',
} satisfies Record<AdminFeedbackStatus, string>

const typeOptions = {
  all: '全部类型', bug: '问题反馈', suggestion: '功能建议', experience: '体验评价', other: '其他',
} satisfies Record<'all' | AdminFeedbackType, string>

const statusFilterOptions = { all: '全部状态', ...statusOptions }

function initialStatus() {
  const status = new URLSearchParams(window.location.search).get('status')
  return status && Object.hasOwn(statusFilterOptions, status) ? status as keyof typeof statusFilterOptions : 'pending'
}

function platformLabel(item: AdminFeedbackItem) {
  if (item.clientPlatform === 'web') return '官网'
  return [item.appVersion ? `桌面端 ${item.appVersion}` : '桌面端', item.clientPlatform].filter(Boolean).join(' · ')
}

export function FeedbackTable({ items, label, onSelect }: {
  items: AdminFeedbackItem[]; label: string; onSelect: (item: AdminFeedbackItem) => void
}) {
  return <Table label={label} columns={['反馈', '类型', '状态', '提交时间', '操作']}
    empty={items.length ? undefined : '没有符合条件的反馈。'}>
    {items.map(item => <tr key={item.id}>
      <td><strong>{item.title}</strong><span className="adm-sub">{item.userName || item.userEmail} · {platformLabel(item)}</span></td>
      <td className="adm-nowrap">{item.feedbackTypeLabel}</td>
      <td><Badge status={item.status}>{item.statusLabel}</Badge></td>
      <td className="adm-nowrap">{formatDate(item.createdAt)}</td>
      <td><button className="adm-text-button" type="button" onClick={() => onSelect(item)} aria-label={`查看反馈：${item.title}`}>查看</button></td>
    </tr>)}
  </Table>
}

export function FeedbackDialog({ item, onCancel, onSaved }: {
  item: AdminFeedbackItem; onCancel: () => void; onSaved: (message: string) => void
}) {
  const [status, setStatus] = useState(item.status)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const saving = useRef(false)

  async function save(event: FormEvent<HTMLFormElement>) {
    if (saving.current) return
    const adminNote = String(new FormData(event.currentTarget).get('note') ?? '').trim()
    saving.current = true
    setPending(true)
    setError('')
    try {
      const result = await api.updateAdminFeedback({ id: item.id, status, adminNote })
      onSaved(`已保存处理记录，当前状态为「${result.item.statusLabel}」。`)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存失败，请重试。')
    } finally {
      saving.current = false
      setPending(false)
    }
  }

  return <DetailDialog title={item.title}
    description={`${item.userName || item.userEmail} · ${platformLabel(item)} · ${formatDate(item.createdAt)}`}
    action="保存处理记录" pending={pending} error={error} onCancel={onCancel} onSubmit={save}>
    <p className="adm-prewrap">{item.content}</p>
    <dl>
      <div><dt>账号</dt><dd>{item.userEmail}</dd></div>
      {item.contact && <div><dt>联系方式</dt><dd>{item.contact}</dd></div>}
      {item.pageContext && <div><dt>页面</dt><dd>{item.pageContext}</dd></div>}
      {item.caseName && <div><dt>案件</dt><dd>{item.caseName}</dd></div>}
      {item.handledAt && <div className="adm-full"><dt>最后处理</dt><dd>{formatDate(item.handledAt)} {item.handledByEmail}</dd></div>}
    </dl>
    <SelectField label="处理状态" value={status} options={statusOptions} onChange={setStatus} disabled={pending} />
    <label className="adm-field">
      <span>处理备注</span><textarea name="note" maxLength={500} rows={3} defaultValue={item.adminNote}
        readOnly={pending} placeholder="记录排查结果或下一步" />
    </label>
  </DetailDialog>
}

export function AdminFeedbackPage() {
  const [status, setStatus] = useState(initialStatus)
  const [type, setType] = useState<keyof typeof typeOptions>('all')
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<AdminFeedbackItem | null>(null)
  const [notice, setNotice] = useState('')
  const load = useCallback((signal: AbortSignal) => api.getAdminFeedback({ status, type, query, page }, signal), [status, type, query, page])
  const result = useAdminResource(load, query ? 200 : 0)
  const { data } = result
  const overview = result.previousData?.overview

  return <>
    <Heading title="用户反馈" description="优先查看待处理问题，更新状态并记录处理过程。" />
    {overview && <Metrics items={[
      ['待处理', number.format(overview.pendingCount), '等待管理员处理'],
      ['处理中', number.format(overview.reviewingCount), '已进入处理流程'],
      ['已解决', number.format(overview.resolvedCount), '已确认解决'],
      ['反馈总量', number.format(overview.totalCount), '包含暂不处理的记录'],
    ]} />}
    <section className="adm-panel" aria-label="反馈列表" aria-busy={result.loading}>
      <SectionHead title="反馈列表" table />
      <Filters onClear={() => { setQuery(''); setStatus('all'); setType('all'); setPage(1) }}>
        <SearchField value={query} placeholder="标题、反馈人或内容" onChange={value => { setQuery(value); setPage(1) }} />
        <SelectField label="状态" value={status} options={statusFilterOptions} onChange={value => { setStatus(value); setPage(1) }} />
        <SelectField label="类型" value={type} options={typeOptions} onChange={value => { setType(value); setPage(1) }} />
      </Filters>
      {notice && <p className="adm-message adm-success" role="status">{notice}</p>}
      <LoadStatus loading={result.loading} error={result.error} onRetry={result.refresh} />
      {data && <>
        <FeedbackTable items={data.items} label="反馈列表" onSelect={setSelected} />
        <Pager page={data.page} total={data.total} size={data.pageSize} unit="条反馈" onChange={setPage} />
      </>}
    </section>
    {selected && <FeedbackDialog item={selected} onCancel={() => setSelected(null)} onSaved={message => {
      setSelected(null)
      setNotice(message)
      result.refresh()
    }} />}
  </>
}
