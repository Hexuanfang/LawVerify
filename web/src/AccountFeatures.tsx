import { useEffect, useState } from 'react'
import { api } from './api'

export function AccountFeatures() {
  const [referral, setReferral] = useState<Awaited<ReturnType<typeof api.getReferralSummary>> | null>(null)
  const [copied, setCopied] = useState(false)
  const [notice, setNotice] = useState('')
  useEffect(() => {
    let live = true
    api.getReferralSummary().then(r => { if (live) setReferral(r) }).catch(() => { if (live) setNotice('邀请信息加载失败，请刷新重试。') })
    return () => { live = false }
  }, [])
  return <section className="card form-grid account-invitation">
    <h3>邀请好友</h3>
    <div className="account-invitation-code">
      <span>邀请码</span>
      <strong>{referral?.code ?? '加载中...'}</strong>
    </div>
    <button className="primary-button" type="button" disabled={!referral} onClick={async () => {
      if (!referral) return
      setNotice('')
      try {
        await navigator.clipboard.writeText(referral.inviteUrl)
        setCopied(true)
      } catch {
        setCopied(false)
        setNotice('复制失败，请重试。')
      }
    }}>{copied ? '已复制' : '复制邀请链接'}</button>
    {notice ? <p role="status">{notice}</p> : null}
  </section>
}
