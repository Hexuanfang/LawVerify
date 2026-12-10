import { useCallback, useRef, useState } from 'react'

import { api, ApiError, type CocreateReviewFilter, type CocreateReviewItem } from '../api'
import { cocreateWorkYearLabels } from '../Cocreate'
import { Badge, DetailDialog, Filters, Heading, LoadStatus, Metrics, Pager, SearchField, SectionHead, SelectField, Table, formatDate, number, useAdminResource } from './AdminUi'

const statusOptions = {
  all: '全部申请', pending: '待审核', approved: '已确认', unrewarded: '待发放积分',
} satisfies Record<CocreateReviewFilter, string>

const award = 50_000

function initialStatus(): CocreateReviewFilter {
  const status = new URLSearchParams(window.location.search).get('status')
  return status && Object.hasOwn(statusOptions, status) ? status as CocreateReviewFilter : 'all'
}

function CohortDialog({ item, grant, onCancel, onSuccess, onRecipientChanged }: {
  item: CocreateReviewItem
  grant: boolean
  onCancel: () => void
  onSuccess: (message: string) => void
  onRecipientChanged: () => void
}) {
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const saving = useRef(false)
  const storageKey = `lawverify-cocreate-points:${item.id}`
  const isRetry = grant && Boolean(sessionStorage.getItem(storageKey))

  async function submit() {
    if (saving.current) return
    saving.current = true
    setPending(true)
    setError('')
    try {
      if (!grant) {
        await api.approveCocreateApplication(item.id)
        onSuccess(`已确认「${item.name}」的共创资格。`)
        return
      }
      const recipient = item.pointsRecipient
      if (!recipient) return
      const saved = sessionStorage.getItem(storageKey)
      const request = saved ? JSON.parse(saved) as { idempotencyKey: string; recipientUserId: string }
        : { idempotencyKey: crypto.randomUUID(), recipientUserId: recipient.userId }
      sessionStorage.setItem(storageKey, JSON.stringify(request))
      const result = await api.grantCocreatePoints(item.id, request)
      sessionStorage.removeItem(storageKey)
      onSuccess(result.message)
    } catch (cause) {
      if (cause instanceof ApiError && cause.code === 'COCREATE_POINTS_RECIPIENT_CHANGED') {
        sessionStorage.removeItem(storageKey)
        onRecipientChanged()
        return
      }
      setError(cause instanceof Error ? cause.message : '操作失败，请重试。')
    } finally {
      saving.current = false
      setPending(false)
    }
  }

  if (grant) return <DetailDialog title="确认发放积分"
    description={isRetry ? '重试会查询或继续上一笔操作，使用该笔操作的接收账号。' : '请核对本次积分的接收账号。'}
    action={isRetry ? '重试上笔发放' : '确认发放'} pending={pending} error={error} onCancel={onCancel} onSubmit={submit}>
    <dl>
      <div className="adm-full"><dt>{isRetry ? '当前匹配账号' : '接收账号'}</dt><dd>{item.name} · {item.pointsRecipient?.account}</dd></div>
      <div><dt>本次发放</dt><dd>{number.format(award)} 积分</dd></div>
      <div><dt>此前已发放</dt><dd>{number.format(BigInt(item.pointsGranted))} 积分</dd></div>
    </dl>
  </DetailDialog>

  return <DetailDialog title={`${item.name}的共创报名`} description={`提交于 ${formatDate(item.submittedAt)}`}
    action={item.status === 'pending' ? '确认共创资格' : undefined} pending={pending} error={error} onCancel={onCancel} onSubmit={submit}>
    <dl>
      <div><dt>律所</dt><dd>{item.lawFirm}</dd></div>
      <div><dt>地区</dt><dd>{item.region}</dd></div>
      <div><dt>工作年限</dt><dd>{cocreateWorkYearLabels[item.workYears]}</dd></div>
      <div><dt>擅长领域</dt><dd>{item.practiceAreas}</dd></div>
      <div><dt>已注册账号</dt><dd>{item.registered ? '是' : '否'}</dd></div>
      <div><dt>登录关联账号</dt><dd>{item.productAccount ?? '未关联'}</dd></div>
      {item.email && <div><dt>邮箱</dt><dd>{item.email}</dd></div>}
      {item.phone && <div><dt>手机号</dt><dd>{item.phone}</dd></div>}
      {item.contact && <div className="adm-full"><dt>历史联系方式</dt><dd>{item.contact}</dd></div>}
      <div className="adm-full"><dt>简要履历</dt><dd className="adm-prewrap">{item.resume}</dd></div>
      <div className="adm-full"><dt>共创期望</dt><dd className="adm-prewrap">{item.expectations}</dd></div>
    </dl>
  </DetailDialog>
}

export function AdminCocreatePage() {
  const [status, setStatus] = useState(initialStatus)
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(1)
  const [selection, setSelection] = useState<{ item: CocreateReviewItem; grant: boolean }>()
  const [notice, setNotice] = useState('')
  const [actionError, setActionError] = useState('')
  const load = useCallback((signal: AbortSignal) => api.searchCocreateApplications({ query, status, page, includeSummary: true }, signal), [query, status, page])
  const result = useAdminResource(load, query ? 200 : 0)
  const { data } = result
  const summary = result.previousData?.summary

  function afterAction(message: string, failed = false) {
    setSelection(undefined)
    setNotice(failed ? '' : message)
    setActionError(failed ? message : '')
    result.refresh()
  }

  return <>
    <Heading title="共创审核" description="核实报名资料、确认共创资格并发放积分。" />
    {summary && <Metrics items={[
      ['待审核报名', number.format(summary.pending), '等待审核资格'],
      ['已确认共创', number.format(summary.approved), '通过审核的申请人'],
      ['待发放积分', number.format(summary.unrewarded), '符合条件且尚未发放'],
      ['累计已发放积分', number.format(BigInt(summary.totalPointsGranted)), '按实际发放记录统计'],
    ]} />}
    <section className="adm-panel" aria-label="共创报名" aria-busy={result.loading}>
      <SectionHead title="共创报名" table />
      <Filters onClear={() => { setQuery(''); setStatus('all'); setPage(1) }}>
        <SearchField value={query} placeholder="姓名、邮箱、手机号、律所或地区" onChange={value => { setQuery(value); setPage(1) }} />
        <SelectField label="状态" value={status} options={statusOptions} onChange={value => { setStatus(value); setPage(1) }} />
      </Filters>
      {notice && <p className="adm-message adm-success" role="status">{notice}</p>}
      {actionError && <p className="adm-message" role="alert">{actionError}</p>}
      <LoadStatus loading={result.loading} error={result.error} onRetry={result.refresh} />
      {data && <>
        <Table label="共创报名" columns={['申请人 / 账号', '律所 / 地区', '状态', '#已发放积分', '操作']}
          empty={data.items.length ? undefined : '没有符合条件的报名。'}>
          {data.items.map(item => <tr key={item.id}>
            <td><strong>{item.name}</strong><span className="adm-sub">{item.productAccount || item.email || item.phone || '尚未关联账号'}</span></td>
            <td><strong>{item.lawFirm}</strong><span className="adm-sub">{item.region}</span></td>
            <td><Badge status={item.status}>{statusOptions[item.status]}</Badge></td>
            <td className="adm-numeric">{number.format(BigInt(item.pointsGranted))}</td>
            <td>
              <div className="adm-action-list">
                <button className="adm-text-button" type="button" onClick={() => setSelection({ item, grant: false })}>
                  {item.status === 'pending' ? '查看并审核' : '查看详情'}
                </button>
                {item.canGrantPoints && item.pointsRecipient && <button className="adm-text-button" type="button" onClick={() => setSelection({ item, grant: true })}>发放积分</button>}
              </div>
              {item.status === 'approved' && item.pointsGrantBlockedReason && <small className="adm-sub">{item.pointsGrantBlockedReason}</small>}
            </td>
          </tr>)}
        </Table>
        <Pager page={data.page} total={data.total ?? (status === 'unrewarded' ? 0 : data.counts[status])}
          size={data.pageSize} unit="份报名" onChange={setPage} />
      </>}
    </section>
    {selection && <CohortDialog item={selection.item} grant={selection.grant} onCancel={() => setSelection(undefined)}
      onSuccess={afterAction} onRecipientChanged={() => afterAction('积分接收账号有变化，已刷新报名资料，请核实后重试。', true)} />}
  </>
}
