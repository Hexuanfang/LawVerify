import { useEffect, useRef, useState, type FormEvent } from 'react'

import { api, type CocreateWorkYears } from './api'
import { clearApplyIntent, readApplyIntent, track } from './site'
import './cocreate.css'

export const cocreateWorkYearLabels: Record<CocreateWorkYears, string> = {
  under_3: '不足 3 年',
  '3_to_4': '3 至不足 5 年',
  '5_to_9': '5 至不足 10 年',
  '10_plus': '10 年及以上',
}

export function CocreatePage({ signedIn }: { signedIn: boolean }) {
  const [submitted, setSubmitted] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  const pendingRequest = useRef<{ id: string; fields: string } | null>(null)
  const sending = useRef(false)
  const successHeading = useRef<HTMLHeadingElement>(null)

  useEffect(() => {
    if (submitted) successHeading.current?.focus()
  }, [submitted])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (sending.current) return
    const formData = new FormData(event.currentTarget)
    const read = (name: string) => String(formData.get(name) ?? '').trim()
    const email = read('email').toLowerCase()
    const phone = read('phone').replace(/[\s()-]/g, '').replace(/^(?:\+?86|0086)/, '')
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      setError('请输入正确的邮箱地址。')
      event.currentTarget.querySelector<HTMLInputElement>('input[name="email"]')?.focus()
      return
    }
    if (!/^1[3-9][0-9]{9}$/.test(phone)) {
      setError('请输入有效的中国大陆手机号。')
      event.currentTarget.querySelector<HTMLInputElement>('input[name="phone"]')?.focus()
      return
    }
    const fields = {
      name: read('name'), email, phone, workYears: read('workYears') as CocreateWorkYears,
      region: read('region'), lawFirm: read('lawFirm'), practiceAreas: read('practiceAreas'),
      resume: read('resume'), expectations: read('expectations'),
    }
    const serialized = JSON.stringify(fields)
    sending.current = true
    setBusy(true)
    setError('')
    try {
      if (pendingRequest.current?.fields !== serialized) {
        pendingRequest.current = { id: crypto.randomUUID(), fields: serialized }
      }
      await api.submitCocreateApplication({ id: pendingRequest.current.id, ...fields })
      setSubmitted(true)
      if (readApplyIntent() === 'cocreate') clearApplyIntent()
      track('cocreate_apply_submit', 'cocreate')
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '提交失败，请稍后重试。')
    } finally {
      sending.current = false
      setBusy(false)
    }
  }

  return (
    <section className="card stack cocreate-page" aria-labelledby="cocreate-page-title">
      <div className="cocreate-brand">
        <img src="/brand/lawverify-wordmark.svg" alt="LawVerify" width={146} height={42} />
        <span>律师共创计划</span>
      </div>
      <h1 id="cocreate-page-title" ref={successHeading} tabIndex={submitted ? -1 : undefined}>
        {submitted ? '报名已提交，等待审核' : '一起做出更懂律师的 AI'}
      </h1>
      {submitted ? (
        <div className="stack" role="status">
          <img className="cocreate-wechat-photo" src="/xiao-hetao.jpg" alt="LawVerify 的小核桃" width={144} height={144} />
          <h2>下一步，来和小核桃打个招呼</h2>
          <p>我们会审核你的报名。审核通过后即可参与共创。</p>
          <p>微信号 <strong>info_LawVerify</strong><br />好友验证请写「共创报名 + 你的姓名」。</p>
          <div className="hero-actions">
            <button className="primary-button" type="button" onClick={async () => {
              try { await navigator.clipboard.writeText('info_LawVerify'); setCopied(true) } catch { setCopied(false) }
            }}>{copied ? '已复制微信号' : '复制微信号'}</button>
            <a className="ghost-button" href="/">返回首页</a>
          </div>
        </div>
      ) : (
        <>
          <p><strong>招募 50 位执业律师，入选可享终身全功能 VIP。</strong> LawVerify 将文书里的事实逐句与本案证据对照，提示依据不足、支持不完整或前后矛盾的地方，方便你回到原件复核。无论是自己写的还是 AI 辅助生成的文书，最终判断都由律师作出。</p>
          <ul>
            <li><strong>试一试，直接提意见。</strong> 哪一步太绕、哪条提示不清楚、哪个功能该优先做，都欢迎告诉我们。需要举例时，请用虚构场景。</li>
            <li><strong>一起把反馈变成改进。</strong> 我们会在共创群同步进展。你也可以自愿参与官网署名、共创案例集和发布活动；公开署名前会征得你的同意。</li>
          </ul>
          <p>报名无需注册 LawVerify 账号。已有账号的律师，请填写注册时使用的邮箱或手机号。{!signedIn && <>你也可以<a href="/login?apply=cocreate">先登录</a>，提交时关联账号。</>}</p>
          <p className="muted">报名信息用于共创筛选和联系。请勿填写客户姓名、案号或上传案卷材料。</p>
          <p className="muted">本轮限 50 位，民商事诉讼律师优先。参与要求、VIP 权益范围及活动安排以共创协议为准。</p>
          <form className="cocreate-form" aria-busy={busy} onSubmit={submit}>
            <h2>填写共创申请</h2>
            <label className="cocreate-extra">姓名<input name="name" required maxLength={80} readOnly={busy} autoComplete="name" placeholder="请输入姓名" /></label>
            <label>邮箱<input name="email" type="email" required maxLength={254} readOnly={busy} autoComplete="email" placeholder="请输入邮箱" /></label>
            <label>手机号<input name="phone" type="tel" required maxLength={32} readOnly={busy} autoComplete="tel" placeholder="请输入中国大陆手机号" /></label>
            <label>工作年限<select name="workYears" required defaultValue="" disabled={busy}>
              <option value="">请选择</option>
              {Object.entries(cocreateWorkYearLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select></label>
            <label>所在地区<input name="region" required maxLength={120} readOnly={busy} placeholder="例如：浙江省杭州市" /></label>
            <label>所在律所<input name="lawFirm" required maxLength={160} readOnly={busy} autoComplete="organization" placeholder="请输入律所名称" /></label>
            <label>擅长领域<input name="practiceAreas" required maxLength={300} readOnly={busy} placeholder="例如：民商事诉讼、证据审查" /></label>
            <label className="cocreate-extra">简要履历<textarea name="resume" required maxLength={2000} readOnly={busy} rows={3} placeholder="简述执业经历及主要业务" /></label>
            <label className="cocreate-extra">共创期望<textarea name="expectations" required maxLength={2000} readOnly={busy} rows={3} placeholder="最想改善哪个办案环节？希望怎样参与共创？" /></label>
            {error && <div className="form-error" role="alert">{error}</div>}
            <div className="hero-actions">
              <button className="primary-button" type="submit" disabled={busy}>{busy ? '提交中…' : '提交申请'}</button>
              <a className="ghost-button" href="/">返回首页</a>
            </div>
          </form>
        </>
      )}
    </section>
  )
}
