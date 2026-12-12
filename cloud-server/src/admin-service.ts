import { getPlatformAdminEmails } from './commercial/admin-identifiers.js'
import { isDatabaseEnabled, query } from './infrastructure/postgres.js'
import { readDevStore } from './infrastructure/dev-store.js'

type TrendPoint = {
  date: string
  label: string
  value: number
}

const TREND_DAYS = 30
const trendDay = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', dateStyle: 'short' })

function getExcludedAdminEmails() {
  return getPlatformAdminEmails()
}

function isExcludedAdminEmail(email: string | undefined | null, excludedEmails = getExcludedAdminEmails()) {
  return Boolean(email && excludedEmails.includes(email.trim().toLowerCase()))
}

function getTrendDates() {
  const today = new Date(`${trendDay.format(new Date())}T00:00:00Z`)
  return Array.from({ length: TREND_DAYS }, (_, index) => {
    const date = new Date(today)
    date.setUTCDate(today.getUTCDate() - TREND_DAYS + 1 + index)
    return date.toISOString().slice(0, 10)
  })
}

function buildCumulativeTrend(dates: string[], dailyCounts: Map<string, number>, baseline: number): TrendPoint[] {
  let runningTotal = baseline
  return dates.map(date => {
    runningTotal += dailyCounts.get(date) ?? 0
    return { date, label: date.slice(5), value: runningTotal }
  })
}

function buildDailyTrend(dates: string[], dailyValues: Map<string, number>): TrendPoint[] {
  return dates.map(date => ({ date, label: date.slice(5), value: dailyValues.get(date) ?? 0 }))
}

function getFirstMembershipDates(memberships: Awaited<ReturnType<typeof readDevStore>>['memberships']) {
  const dates = new Map<string, string>()
  for (const membership of memberships) {
    const current = dates.get(membership.userId)
    if (!current || membership.createdAt < current) dates.set(membership.userId, membership.createdAt)
  }
  return dates
}

export async function getAdminDashboard() {
  const excludedEmails = getExcludedAdminEmails()
  const dates = getTrendDates()
  const windowStartKey = dates[0]

  if (!isDatabaseEnabled()) {
    const store = await readDevStore()
    const monitoredUsers = store.users.filter((user) => !isExcludedAdminEmail(user.email, excludedEmails))
    const monitoredUserIds = new Set(monitoredUsers.map((user) => user.id))
    const monitoredOrganizationIds = new Set(
      store.memberships
        .filter((membership) => monitoredUserIds.has(membership.userId))
        .map((membership) => membership.organizationId),
    )
    const membershipCreatedAtByUser = getFirstMembershipDates(store.memberships)

    const userDailyCounts = new Map<string, number>()
    let userBaseline = 0

    for (const user of monitoredUsers) {
      const createdAt = membershipCreatedAtByUser.get(user.id) ?? new Date().toISOString()
      const key = trendDay.format(new Date(createdAt))
      if (key < windowStartKey) {
        userBaseline += 1
        continue
      }
      userDailyCounts.set(key, (userDailyCounts.get(key) ?? 0) + 1)
    }

    const pointsDailyValues = new Map<string, number>()
    for (const entry of store.pointLedgerEntries) {
      if (entry.entryType !== 'consume') {
        continue
      }
      if (isExcludedAdminEmail(store.users.find((user) => user.id === entry.userId)?.email, excludedEmails)) {
        continue
      }
      const key = trendDay.format(new Date(entry.createdAt))
      if (key < windowStartKey) {
        continue
      }
      pointsDailyValues.set(key, (pointsDailyValues.get(key) ?? 0) + Math.abs(entry.changePoints))
    }

    return {
      totalUsers: monitoredUsers.length,
      totalOrganizations: monitoredOrganizationIds.size,
      totalPointsConsumed: Math.abs(
        store.pointLedgerEntries
          .filter((entry) =>
            entry.entryType === 'consume'
            && !isExcludedAdminEmail(store.users.find((user) => user.id === entry.userId)?.email, excludedEmails),
          )
          .reduce((sum, e) => sum + e.changePoints, 0)
      ),
      userGrowthBaseline: userBaseline,
      userGrowthTrend: buildCumulativeTrend(dates, userDailyCounts, userBaseline),
      tokenConsumptionTrend: buildDailyTrend(dates, pointsDailyValues),
    }
  }

  const usersCountResult = await query<{ count: string }>(
    'SELECT COUNT(*) as count FROM users WHERE LOWER(email) <> ALL($1::text[])',
    [excludedEmails],
  )
  const orgsCountResult = await query<{ count: string }>(`
    SELECT COUNT(DISTINCT m.organization_id) as count
    FROM organization_memberships m
    JOIN users u ON u.id = m.user_id
    WHERE m.status = 'active' AND LOWER(u.email) <> ALL($1::text[])
  `, [excludedEmails])
  const pointsConsumedResult = await query<{ sum: string }>(`
    SELECT SUM(change_points) as sum
    FROM point_ledger_entries
    WHERE entry_type = 'consume'
      AND LOWER(COALESCE(workspace_user_email, '')) <> ALL($1::text[])
  `, [excludedEmails])
  const userBaselineResult = await query<{ count: string }>(
    `SELECT COUNT(*) as count FROM users
      WHERE created_at < ($1::date::timestamp AT TIME ZONE 'Asia/Shanghai') AND LOWER(email) <> ALL($2::text[])`,
    [windowStartKey, excludedEmails],
  )
  const userTrendResult = await query<{ day: string; count: string }>(`
    SELECT (created_at AT TIME ZONE 'Asia/Shanghai')::date::text AS day, COUNT(*)::text AS count
    FROM users
    WHERE created_at >= ($1::date::timestamp AT TIME ZONE 'Asia/Shanghai')
      AND LOWER(email) <> ALL($2::text[])
    GROUP BY 1
    ORDER BY 1
  `, [windowStartKey, excludedEmails])
  const pointsTrendResult = await query<{ day: string; value: string }>(`
    SELECT (created_at AT TIME ZONE 'Asia/Shanghai')::date::text AS day, COALESCE(SUM(ABS(change_points)), 0)::text AS value
    FROM point_ledger_entries
    WHERE entry_type = 'consume'
      AND created_at >= ($1::date::timestamp AT TIME ZONE 'Asia/Shanghai')
      AND LOWER(COALESCE(workspace_user_email, '')) <> ALL($2::text[])
    GROUP BY 1
    ORDER BY 1
  `, [windowStartKey, excludedEmails])

  const userDailyCounts = new Map(
    userTrendResult.rows.map((row) => [row.day, parseInt(row.count, 10)])
  )
  const pointsDailyValues = new Map(
    pointsTrendResult.rows.map((row) => [row.day, parseInt(row.value, 10)])
  )

  const userGrowthBaseline = parseInt(userBaselineResult.rows[0].count, 10)
  return {
    totalUsers: parseInt(usersCountResult.rows[0].count, 10),
    totalOrganizations: parseInt(orgsCountResult.rows[0].count, 10),
    totalPointsConsumed: Math.abs(parseInt(pointsConsumedResult.rows[0].sum || '0', 10)),
    userGrowthBaseline,
    userGrowthTrend: buildCumulativeTrend(dates, userDailyCounts, userGrowthBaseline),
    tokenConsumptionTrend: buildDailyTrend(dates, pointsDailyValues),
  }
}

export async function getAdminUsers() {
  const excludedEmails = getExcludedAdminEmails()

  if (!isDatabaseEnabled()) {
    const store = await readDevStore()
    const registrationDates = getFirstMembershipDates(store.memberships)
    return {
      users: store.users.filter((user) => !isExcludedAdminEmail(user.email, excludedEmails)).map(u => ({
        id: u.id,
        email: u.email,
        phone: u.phone ?? null,
        name: u.name,
        createdAt: registrationDates.get(u.id) ?? '',
        pointsBalance: store.pointAccounts.find(pa => pa.userId === u.id)?.balancePoints || 0,
      }))
    }
  }

  const usersResult = await query<{
    id: string
    email: string
    phone: string | null
    name: string
    created_at: string
    balance_points: number
  }>(`
    SELECT u.id, u.email, COALESCE(u.verified_phone, u.phone) AS phone, u.name, u.created_at,
      COALESCE(pa.balance_points, 0) as balance_points
    FROM users u
    LEFT JOIN point_accounts pa ON u.id = pa.user_id
    WHERE LOWER(u.email) <> ALL($1::text[])
    ORDER BY u.created_at DESC
  `, [excludedEmails])

  return {
    users: usersResult.rows.map(row => ({
      id: row.id,
      email: row.email,
      phone: row.phone,
      name: row.name,
      createdAt: row.created_at,
      pointsBalance: row.balance_points,
    }))
  }
}

export async function getAdminUsageActivity(now = new Date()) {
  const excludedEmails = getExcludedAdminEmails()
  const todayStart = Date.parse(`${trendDay.format(now)}T00:00:00+08:00`)
  const daysAgo = (days: number) => todayStart - days * 86_400_000
  const weekStart = daysAgo(6)
  const monthStart = daysAgo(29)
  const halfYearStart = daysAgo(179)

  if (!isDatabaseEnabled()) {
    const store = await readDevStore()
    const userIds = new Set(store.users.filter(user => !isExcludedAdminEmail(user.email, excludedEmails)).map(user => user.id))
    const latestByUser = new Map<string, number>()
    for (const entry of store.pointLedgerEntries) {
      if (entry.entryType !== 'consume' || entry.changePoints === 0 || !userIds.has(entry.userId)) continue
      const time = Date.parse(entry.createdAt)
      if (!Number.isFinite(time) || time < halfYearStart || time > now.getTime()) continue
      const current = latestByUser.get(entry.userId)
      if (current === undefined || time > current) latestByUser.set(entry.userId, time)
    }
    const latest = [...latestByUser.values()]
    return {
      daily: latest.filter(time => time >= todayStart).length,
      weekly: latest.filter(time => time >= weekStart).length,
      monthly: latest.filter(time => time >= monthStart).length,
      halfYear: latest.length,
    }
  }

  const { rows: [activity] } = await query<{ daily: number; weekly: number; monthly: number; halfYear: number }>(`
    SELECT
      COUNT(*) FILTER (WHERE latest_consumption >= $1::timestamptz)::int AS daily,
      COUNT(*) FILTER (WHERE latest_consumption >= $2::timestamptz)::int AS weekly,
      COUNT(*) FILTER (WHERE latest_consumption >= $3::timestamptz)::int AS monthly,
      COUNT(*)::int AS "halfYear"
    FROM (
      SELECT MAX(ple.created_at) AS latest_consumption
      FROM point_ledger_entries ple
      JOIN users u ON u.id::text = COALESCE(ple.commercial_user_id::text, ple.workspace_user_id)
      WHERE ple.entry_type = 'consume' AND ple.change_points <> 0
        AND ple.created_at >= $4::timestamptz AND ple.created_at <= $5::timestamptz
        AND LOWER(BTRIM(u.email)) <> ALL($6::text[])
      GROUP BY u.id
    ) recent_users
  `, [new Date(todayStart), new Date(weekStart), new Date(monthStart), new Date(halfYearStart), now, excludedEmails])
  return activity
}

export async function getAdminUsage() {
  const excludedEmails = getExcludedAdminEmails()

  if (!isDatabaseEnabled()) {
    const store = await readDevStore()
    const usageByUser = new Map<string, {
      name: string
      email: string
      totalConsumed: number
      actionCount: number
      lastConsumedAt: string
    }>()

    const logs = store.pointLedgerEntries
      .filter((entry) =>
        entry.entryType === 'consume'
        && !isExcludedAdminEmail(store.users.find((user) => user.id === entry.userId)?.email, excludedEmails),
      )
      .slice(0, 100)
      .map(e => {
        const user = store.users.find(u => u.id === e.userId)
        const email = user?.email || '-'
        const name = user?.name || email
        const consumed = Math.abs(e.changePoints)
        const current = usageByUser.get(email)
        if (!current) {
          usageByUser.set(email, {
            name,
            email,
            totalConsumed: consumed,
            actionCount: 1,
            lastConsumedAt: e.createdAt,
          })
        } else {
          current.totalConsumed += consumed
          current.actionCount += 1
          if (current.lastConsumedAt < e.createdAt) {
            current.lastConsumedAt = e.createdAt
          }
        }

        return {
          id: e.id,
          name,
          email,
          actionType: e.actionType || '-',
          changePoints: e.changePoints,
          note: e.note,
          createdAt: e.createdAt,
        }
      })

    return {
      users: Array.from(usageByUser.values()).sort((left, right) => {
        if (right.totalConsumed !== left.totalConsumed) {
          return right.totalConsumed - left.totalConsumed
        }
        return right.actionCount - left.actionCount
      }),
      logs,
    }
  }

  const userStatsResult = await query<{
    name: string | null
    email: string
    total_consumed: string
    action_count: string
    last_consumed_at: string
  }>(`
    SELECT
      COALESCE(u.name, COALESCE(ple.workspace_user_email, '-')) AS name,
      COALESCE(ple.workspace_user_email, '-') AS email,
      COALESCE(SUM(ABS(change_points)), 0)::text AS total_consumed,
      COUNT(*)::text AS action_count,
      MAX(ple.created_at)::text AS last_consumed_at
    FROM point_ledger_entries ple
    LEFT JOIN users u ON LOWER(u.email) = LOWER(ple.workspace_user_email)
    WHERE ple.entry_type = 'consume'
      AND LOWER(COALESCE(ple.workspace_user_email, '')) <> ALL($1::text[])
    GROUP BY COALESCE(ple.workspace_user_email, '-'), COALESCE(u.name, COALESCE(ple.workspace_user_email, '-'))
    ORDER BY SUM(ABS(change_points)) DESC, COUNT(*) DESC, MAX(ple.created_at) DESC
  `, [excludedEmails])

  const logsResult = await query<{
    id: string
    name: string | null
    workspace_user_email: string
    action_type: string
    change_points: number
    note: string
    created_at: string
  }>(`
    SELECT
      ple.id,
      u.name,
      ple.workspace_user_email,
      ple.action_type,
      ple.change_points,
      ple.note,
      ple.created_at
    FROM point_ledger_entries ple
    LEFT JOIN users u ON LOWER(u.email) = LOWER(ple.workspace_user_email)
    WHERE ple.entry_type = 'consume'
      AND LOWER(COALESCE(ple.workspace_user_email, '')) <> ALL($1::text[])
    ORDER BY ple.created_at DESC
    LIMIT 100
  `, [excludedEmails])

  return {
    users: userStatsResult.rows.map(row => ({
      name: row.name || row.email,
      email: row.email,
      totalConsumed: parseInt(row.total_consumed, 10),
      actionCount: parseInt(row.action_count, 10),
      lastConsumedAt: row.last_consumed_at,
    })),
    logs: logsResult.rows.map(row => ({
      id: row.id,
      name: row.name || row.workspace_user_email,
      email: row.workspace_user_email,
      actionType: row.action_type,
      changePoints: row.change_points,
      note: row.note,
      createdAt: row.created_at,
    }))
  }
}
