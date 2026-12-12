import { randomUUID } from 'node:crypto'

import { isPlatformAdminEmail } from './commercial/admin-identifiers.js'
import { AppError } from './core/app-error.js'
import { updateDevStore } from './infrastructure/dev-store.js'
import { isDatabaseEnabled, withTransaction } from './infrastructure/postgres.js'
import { creditStoredPoints } from './point-grant.js'

export const maxUserPointGrant = 2_147_483_647

function unavailableRecipient() {
  return new AppError('该用户已不存在或没有可用的积分账户。', 404, 'ADMIN_POINTS_RECIPIENT_UNAVAILABLE')
}

function balanceLimitExceeded() {
  return new AppError('发放后积分余额会超过上限，请减少本次发放数量。', 409, 'ADMIN_POINTS_BALANCE_LIMIT')
}

function checkPreviousGrant(previousPoints: number, points: number) {
  if (previousPoints !== points) {
    throw new AppError('这笔发放已使用其他积分数量，请刷新后重新操作。', 409, 'ADMIN_POINTS_GRANT_CONFLICT')
  }
}

export async function grantAdminUserPoints(userId: string, points: number, idempotencyKey: string, adminUserId: string) {
  const operationKey = `admin-user-points:${userId.toLowerCase()}:${idempotencyKey.toLowerCase()}`
  const note = '管理员发放积分'
  const metadata = { source: 'admin_user_grant', grantedByUserId: adminUserId }

  if (!isDatabaseEnabled()) {
    await updateDevStore(store => {
      const previous = store.pointLedgerEntries.find(entry => entry.operationKey === operationKey)
      if (previous) {
        checkPreviousGrant(previous.changePoints, points)
        return
      }

      const user = store.users.find(item => item.id === userId && item.status === 'active')
      if (!user || isPlatformAdminEmail(user.email)) throw unavailableRecipient()
      const membership = store.memberships
        .filter(item => item.userId === userId && item.status === 'active'
          && store.organizations.some(org => org.id === item.organizationId && org.status === 'active'))
        .sort((left, right) => left.createdAt.localeCompare(right.createdAt) || left.id.localeCompare(right.id))[0]
      if (!membership) throw unavailableRecipient()
      const { organizationId } = membership
      const account = store.pointAccounts.find(item => item.userId === userId && item.organizationId === organizationId)
      const balancePoints = (account?.balancePoints ?? 0) + points
      if (balancePoints > maxUserPointGrant) throw balanceLimitExceeded()
      if (account) account.balancePoints = balancePoints
      else store.pointAccounts.push({ userId, organizationId, balancePoints })
      store.pointLedgerEntries.unshift({
        id: `point-${randomUUID()}`, organizationId, userId, entryType: 'adjust', operationKey,
        changePoints: points, note, metadata, createdAt: new Date().toISOString(),
      })
    })
  } else {
    try {
      await withTransaction(async client => {
        // 同一用户的发放串行执行。非键锁仍允许共创流水引用该用户。
        const { rows: [user] } = await client.query<{ email: string; status: string }>(
          'SELECT email, status FROM users WHERE id = $1 FOR NO KEY UPDATE', [userId],
        )
        if (!user || isPlatformAdminEmail(user.email)) throw unavailableRecipient()
        const { rows: [previous] } = await client.query<{ change_points: number }>(
          'SELECT change_points FROM point_ledger_entries WHERE operation_key = $1', [operationKey],
        )
        if (previous) {
          checkPreviousGrant(previous.change_points, points)
          return
        }

        if (user.status !== 'active') throw unavailableRecipient()
        const { rows: [membership] } = await client.query<{ organization_id: string }>(`
          SELECT m.organization_id
          FROM organization_memberships m
          JOIN organizations o ON o.id = m.organization_id AND o.status = 'active'
          WHERE m.user_id = $1 AND m.status = 'active'
          ORDER BY m.created_at ASC, m.id ASC
          LIMIT 1
        `, [userId])
        if (!membership) throw unavailableRecipient()
        await creditStoredPoints(client, {
          organizationId: membership.organization_id, userId, points, operationKey, note, metadata,
        })
      })
    } catch (error) {
      if (typeof error === 'object' && error && 'code' in error && error.code === '22003') {
        throw balanceLimitExceeded()
      }
      throw error
    }
  }

  return { pointsGranted: points }
}
