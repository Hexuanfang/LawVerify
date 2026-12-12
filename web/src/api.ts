const API_BASE = (
  (import.meta.env.DEV ? (import.meta.env.VITE_CLOUD_API_BASE as string | undefined)?.trim() : '')
  || (import.meta.env.DEV ? 'http://127.0.0.1:8788' : '')
).replace(/\/$/, '')
const TOKEN_STORAGE_KEY = 'lawverify-cloud-token'
const DESKTOP_TOKEN_QUERY_KEY = 'desktopToken'
let analyticsToken = ''

export class ApiError extends Error {
  status: number
  code: string

  constructor(message: string, status = 0, code = 'API_ERROR') {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
  }
}

type Envelope<T> = {
  success: boolean
  data: T
  error?: {
    message?: string
    code?: string
  }
}

export type CocreateWorkYears = 'under_3' | '3_to_4' | '5_to_9' | '10_plus'
export type CocreateReviewFilter = 'all' | 'pending' | 'approved' | 'unrewarded'
export type AdminFeedbackStatus = 'pending' | 'reviewing' | 'resolved' | 'ignored'
export type AdminFeedbackType = 'bug' | 'suggestion' | 'experience' | 'other'

export type AdminFeedbackItem = {
  id: string
  userEmail: string
  userName: string
  feedbackType: AdminFeedbackType
  feedbackTypeLabel: string
  title: string
  content: string
  contact?: string
  appVersion?: string
  clientPlatform?: string
  pageContext?: string
  caseName?: string
  status: AdminFeedbackStatus
  statusLabel: string
  adminNote?: string
  createdAt: string
  updatedAt: string
  handledAt?: string
  handledByEmail?: string
}

type AdminFeedbackQueue = {
  overview: { totalCount: number; pendingCount: number; reviewingCount: number; resolvedCount: number }
  items: AdminFeedbackItem[]
  total: number
  page: number
  pageSize: number
}

export type CocreateApplication = {
  id: string
  name: string
  email: string
  phone: string
  workYears: CocreateWorkYears
  region: string
  lawFirm: string
  practiceAreas: string
  resume: string
  expectations: string
}

export type CocreateReviewItem = Omit<CocreateApplication, 'email' | 'phone'> & {
  email: string | null
  phone: string | null
  contact: string | null
  status: 'pending' | 'approved'
  registered: boolean
  pointsGranted: string
  canGrantPoints: boolean
  pointsGrantBlockedReason: string | null
  pointsRecipient: { userId: string; account: string } | null
  productAccount: string | null
  submittedAt: string
}

export type CocreateReviewList = {
  counts: Record<'all' | 'pending' | 'approved', number>
  summary?: { pending: number; approved: number; unrewarded: number; totalPointsGranted: string }
  total?: number
  items: CocreateReviewItem[]
  page: number
  pageSize: number
}

function getDefaultHttpErrorMessage(response: Response) {
  if (response.status === 503) {
    return '账户中心服务正在维护，请稍后重试。'
  }

  if (response.status >= 500) {
    return '账户中心服务暂时不可用，请稍后重试。'
  }

  return `Request failed: ${response.status} ${response.statusText}`.trim()
}

function getAuthToken() {
  return window.localStorage.getItem(TOKEN_STORAGE_KEY) ?? ''
}

function setAuthToken(token: string) {
  if (!token.trim()) {
    window.localStorage.removeItem(TOKEN_STORAGE_KEY)
    return
  }

  window.localStorage.setItem(TOKEN_STORAGE_KEY, token)
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers ?? {})
  if (!headers.has('Content-Type') && !(init?.body instanceof FormData)) {
    headers.set('Content-Type', 'application/json')
  }

  const token = getAuthToken()
  if (token) {
    headers.set('Authorization', `Bearer ${token}`)
  }

  let response: Response
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers,
    })
  } catch (error) {
    const message = error instanceof Error ? error.message : '网络请求失败，请稍后重试。'
    throw new ApiError(message, 0, 'NETWORK_ERROR')
  }

  let payload: Envelope<T> | null = null
  try {
    payload = await response.json() as Envelope<T>
  } catch {
    payload = null
  }

  if (!response.ok || !payload?.success) {
    throw new ApiError(
      payload?.error?.message || getDefaultHttpErrorMessage(response),
      response.status,
      payload?.error?.code || 'API_ERROR',
    )
  }

  if (/^\/api\/billing\/orders\/[^/]+$/.test(path)) {
    const order = (payload.data as { order?: { id: string; status: string } })?.order
    if (order?.status === 'paid') void sendProductEvent('payment.completed', order.id)
  }
  return payload.data
}

function sendProductEvent(name: 'app.open' | 'auth.login' | 'payment.completed', id: string = crypto.randomUUID()) {
  if (!analyticsToken || analyticsToken !== getAuthToken()) return Promise.resolve()
  return request('/api/account/events', { method: 'POST', body: JSON.stringify({ events: [{
    id, name, surface: 'web', outcome: 'success', durationMs: 0,
  }] }) }).then(() => {}).catch(() => {})
}

export function isAuthApiError(error: unknown): error is ApiError {
  return error instanceof ApiError
    && error.status === 401
    && ['UNAUTHORIZED', 'INVALID_TOKEN', 'INVALID_SESSION', 'SESSION_REPLACED'].includes(error.code)
}

export const authStorage = {
  getToken: getAuthToken,
  setToken: setAuthToken,
  clear() {
    window.localStorage.removeItem(TOKEN_STORAGE_KEY)
  },
}

export function consumeDesktopTokenFromUrl() {
  const currentUrl = new URL(window.location.href)
  const desktopToken = currentUrl.searchParams.get(DESKTOP_TOKEN_QUERY_KEY)?.trim() ?? ''
  if (!desktopToken) {
    return ''
  }

  setAuthToken(desktopToken)
  currentUrl.searchParams.delete(DESKTOP_TOKEN_QUERY_KEY)
  const nextUrl = `${currentUrl.pathname}${currentUrl.search ? currentUrl.search : ''}${currentUrl.hash}`
  window.history.replaceState({}, '', nextUrl)
  return desktopToken
}

export const api = {
  submitCocreateApplication(application: CocreateApplication) {
    return request<{ id: string }>('/api/web/cocreate/applications', {
      method: 'POST', body: JSON.stringify(application),
    })
  },
  searchCocreateApplications(filters: { query: string; status: CocreateReviewFilter; page: number; includeSummary?: boolean }, signal?: AbortSignal) {
    return request<CocreateReviewList>('/api/admin/cocreate/applications/search', {
      method: 'POST', body: JSON.stringify(filters), signal,
    })
  },
  approveCocreateApplication(id: string) {
    return request<{ id: string; status: 'approved' }>(`/api/admin/cocreate/applications/${encodeURIComponent(id)}/approve`, {
      method: 'PATCH',
    })
  },
  grantCocreatePoints(id: string, grant: { idempotencyKey: string; recipientUserId: string }) {
    return request<{ pointsGranted: string; pointsBalance: number; message: string }>(`/api/admin/cocreate/applications/${encodeURIComponent(id)}/grant-points`, {
      method: 'POST', body: JSON.stringify(grant),
    })
  },
  getReferralSummary() {
    return request<{ code: string; inviteUrl: string; invited: number; rewarded: number; earnedPoints: number;
      enabled: boolean; inviterPoints: number; inviteePoints: number; minPaymentFen: number }>('/api/account/referrals')
  },
  async getAnalyticsPreference() {
    const token = getAuthToken()
    const result = await request<{ enabled: boolean }>('/api/account/analytics-preference')
    if (getAuthToken() === token) analyticsToken = result.enabled ? token : ''
    return result
  },
  async setAnalyticsPreference(enabled: boolean) {
    analyticsToken = ''
    const token = getAuthToken()
    const result = await request<{ enabled: boolean }>('/api/account/analytics-preference', { method: 'PUT', body: JSON.stringify({ enabled }) })
    if (getAuthToken() === token) analyticsToken = result.enabled ? token : ''
    return result
  },
  trackProductEvent(name: 'app.open' | 'auth.login' | 'payment.completed') {
    return sendProductEvent(name)
  },
  getProductAnalytics(signal?: AbortSignal) {
    return request<{ days: number; items: Array<{ name: string; surface: string; count: number; failures: number; averageDurationMs: number }> }>('/api/admin/analytics', { signal })
  },
  register(payload: {
    organizationName: string
    ownerName?: string
    phone: string
    email: string
    password: string
    inviteCode?: string
  }) {
    return request<{
      token: string
      user: {
        id: string
        email: string
        name: string
      }
      organization: {
        id: string
        name: string
        role: string
      }
    }>('/api/account/register', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },
  login(payload: {
    email: string
    password: string
  }) {
    return request<{
      token: string
      user: {
        id: string
        email: string
        name: string
      }
      organization: {
        id: string
        name: string
        role: string
      }
      isPlatformAdmin?: boolean
    }>('/api/account/login', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },
  logout() {
    return request<{ ok: boolean }>('/api/account/logout', {
      method: 'POST',
    })
  },
  // 官网注册来源与律所咨询复用反馈接口，可在 /admin/feedback 查看。
  submitFeedback(payload: {
    feedbackType: 'bug' | 'suggestion' | 'experience' | 'other'
    title: string
    content: string
    contact?: string
    clientPlatform?: string
    pageContext?: string
  }) {
    return request<{
      item: {
        id: string
        status: 'pending' | 'reviewing' | 'resolved' | 'ignored'
        createdAt: string
      }
    }>('/api/account/feedback', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },
  getProfile() {
    return request<{
      user: {
        id: string
        email: string
        name: string
      }
      organization: {
        id: string
        name: string
        membershipId: string
        role: string
      }
    }>('/api/account/profile')
  },
  getSiteConfig() {
    return request<{
      siteName: string
      appName: string
      webOrigin: string
      supportEmail: string
      accountCenterUrl: string
    }>('/api/web/site/config')
  },
  getPlans() {
    return request<{
      items: Array<{
        id: string
        name: string
        priceLabel: string
        billingCycle: string
        description: string
        highlights: string[]
        points: number
        recommended?: boolean
      }>
    }>('/api/web/plans')
  },
  getReleases() {
    return request<{
      items: Array<{
        id: string
        version: string
        platform?: 'win32' | 'darwin'
        arch?: 'x64' | 'arm64'
        signingStatus?: 'signed'
        channel: string
        sizeLabel: string
        publishedAt: string
        sha256: string
        notes: string[]
        downloadUrl: string
        checksumUrl?: string
      }>
    }>('/api/web/releases')
  },
  getAccountSummary() {
    return request<{
      id: string
      displayName: string
      email: string
      tierName: string
      pointsBalance: number
      subscriptionExpiresAt: string
    }>('/api/account/me')
  },
  getUsageSummary() {
    return request<{
      items: Array<{
        label: string
        value: string
      }>
    }>('/api/account/usage/summary')
  },
  getPointPolicies() {
    return request<{
      items: Array<{
        actionType: string
        label: string
        description: string
        unitLabel: string
        pointsPerUnit: number
      }>
    }>('/api/account/points/policies')
  },
  getPointLedger() {
    return request<{
      items: Array<{
        id: string
        createdAt: string
        description: string
        delta: number
        balanceAfter: number
        entryType?: 'recharge' | 'consume' | 'refund' | 'adjust' | 'freeze' | 'unfreeze'
        actionType?: string
        operationKey?: string
      }>
    }>('/api/account/point-ledger')
  },
  getAdminDashboard(signal?: AbortSignal) {
    return request<{
      totalUsers: number
      totalOrganizations: number
      totalPointsConsumed: number
      userGrowthBaseline?: number
      userGrowthTrend: Array<{
        date: string
        label: string
        value: number
      }>
      tokenConsumptionTrend: Array<{
        date: string
        label: string
        value: number
      }>
    }>('/api/admin/dashboard', { signal })
  },
  getAdminUsers(signal?: AbortSignal) {
    return request<{
      users: Array<{
        id: string
        email: string
        name: string
        phone?: string | null
        createdAt: string
        pointsBalance: number
      }>
    }>('/api/admin/users', { signal })
  },
  deleteAdminUser(userId: string, email: string) {
    return request<{ id: string }>(`/api/admin/users/${encodeURIComponent(userId)}`, {
      method: 'DELETE',
      body: JSON.stringify({ email }),
    })
  },
  grantAdminUserPoints(userId: string, grant: { points: number; idempotencyKey: string }) {
    return request<{ pointsGranted: number }>(`/api/admin/users/${encodeURIComponent(userId)}/grant-points`, {
      method: 'POST',
      body: JSON.stringify(grant),
    })
  },
  getAdminUsage(signal?: AbortSignal) {
    return request<{
      users: Array<{
        name: string
        email: string
        totalConsumed: number
        actionCount: number
        lastConsumedAt: string
      }>
      logs: Array<{
        id: string
        name: string
        email: string
        actionType: string
        changePoints: number
        note: string
        createdAt: string
      }>
    }>('/api/admin/usage', { signal })
  },
  getAdminUsageActivity(signal?: AbortSignal) {
    return request<{ daily: number; weekly: number; monthly: number; halfYear: number }>('/api/admin/usage/activity', { signal })
  },
  getAdminFeedback(filters: {
    query: string
    status: 'all' | AdminFeedbackStatus
    type: 'all' | AdminFeedbackType
    page: number
  }, signal?: AbortSignal) {
    const query = new URLSearchParams({ ...filters, page: String(filters.page), view: 'queue' })
    return request<AdminFeedbackQueue>(`/api/admin/feedback?${query}`, { signal })
  },
  updateAdminFeedback(payload: {
    id: string
    status: AdminFeedbackStatus
    adminNote?: string
  }) {
    return request<{
      item: {
        id: string
        status: 'pending' | 'reviewing' | 'resolved' | 'ignored'
        statusLabel: string
        updatedAt: string
        handledAt?: string
        handledByEmail?: string
      }
    }>(`/api/admin/feedback/${encodeURIComponent(payload.id)}`, {
      method: 'PATCH',
      body: JSON.stringify({
        status: payload.status,
        adminNote: payload.adminNote,
      }),
    })
  },
  getBillingOrders() {
    return request<{
      items: Array<{
        id: string
        orderNo: string
        packageId: string
        packageName: string
        amountFen: number
        points: number
        channel: 'alipay' | 'wechat'
        status: 'pending' | 'paid' | 'closed' | 'failed'
        qrCodeContent: string
        paymentUrl?: string
        providerOrderId?: string
        createdAt: string
        paidAt?: string
      }>
      summary: {
        total: number
        paid: number
        pending: number
      }
    }>('/api/billing/orders')
  },
  getBillingOrder(orderId: string) {
    return request<{
      order: {
        id: string
        orderNo: string
        packageId: string
        packageName: string
        amountFen: number
        points: number
        channel: 'alipay' | 'wechat'
        status: 'pending' | 'paid' | 'closed' | 'failed'
        qrCodeContent: string
        paymentUrl?: string
        providerOrderId?: string
        createdAt: string
        paidAt?: string
      }
    }>(`/api/billing/orders/${encodeURIComponent(orderId)}`)
  },
  getBillingCatalog() {
    return request<{
      providers: Array<{
        id: 'alipay' | 'wechat'
        label: string
        enabled: boolean
        reason?: string
      }>
      packages: Array<{
        id: string
        name: string
        amountFen: number
        points: number
        description: string
      }>
    }>('/api/billing/catalog')
  },
  createBillingOrder(payload: {
    packageId: string
    channel: 'alipay' | 'wechat'
  }) {
    return request<{
      order: {
        id: string
        orderNo: string
        packageId: string
        packageName: string
        amountFen: number
        points: number
        channel: 'alipay' | 'wechat'
        status: 'pending' | 'paid' | 'closed' | 'failed'
        qrCodeContent: string
        paymentUrl?: string
        providerOrderId?: string
        createdAt: string
        paidAt?: string
      }
      providers: Array<{
        id: 'alipay' | 'wechat'
        label: string
        enabled: boolean
        reason?: string
      }>
      packages: Array<{
        id: string
        name: string
        amountFen: number
        points: number
        description: string
      }>
    }>('/api/billing/orders', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  },
  completeBillingOrderForDevelopment(orderId: string) {
    return request<{
      order: {
        id: string
        orderNo: string
        packageId: string
        packageName: string
        amountFen: number
        points: number
        channel: 'alipay' | 'wechat'
        status: 'pending' | 'paid' | 'closed' | 'failed'
        qrCodeContent: string
        paymentUrl?: string
        providerOrderId?: string
        createdAt: string
        paidAt?: string
      }
    }>(`/api/billing/orders/${encodeURIComponent(orderId)}/dev-complete`, {
      method: 'POST',
    })
  },
  getInvoiceRequests() {
    return request<{
      items: Array<{
        id: string
        orderId: string
        title: string
        taxNo: string
        registeredAddress: string
        registeredPhone: string
        bankName: string
        bankAccount: string
        recipientEmail?: string
        amountLabel: string
        status: 'draft' | 'submitted' | 'issued'
      }>
    }>('/api/invoices/requests')
  },
  createInvoiceRequest(payload?: {
    orderId?: string
    title: string
    taxNo: string
    registeredAddress: string
    registeredPhone: string
    bankName: string
    bankAccount: string
    recipientEmail?: string
  }) {
    return request<{
      request: {
        id: string
        orderId: string
        title: string
        taxNo: string
        registeredAddress: string
        registeredPhone: string
        bankName: string
        bankAccount: string
        recipientEmail?: string
        amountLabel: string
        status: 'draft' | 'submitted' | 'issued'
      }
    }>('/api/invoices/requests', {
      method: 'POST',
      body: JSON.stringify(payload ?? {}),
    })
  },
}
