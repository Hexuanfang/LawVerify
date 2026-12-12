import { isPlatformAdminEmail } from './commercial/admin-identifiers.js'
import { recordAuditEvent } from './commercial/audit-service.js'
import type { AuthenticatedActor } from './commercial/types.js'
import { AppError } from './core/app-error.js'
import { updateDevStore } from './infrastructure/dev-store.js'
import { isDatabaseEnabled, withTransaction } from './infrastructure/postgres.js'

function verifyRecipient(user: { email: string } | undefined, userId: string, email: string, actor: AuthenticatedActor) {
  if (!user) throw new AppError('该用户已不存在。', 404, 'ADMIN_USER_NOT_FOUND')
  if (userId === actor.userId || isPlatformAdminEmail(user.email)) {
    throw new AppError('不能删除平台管理员账号。', 403, 'ADMIN_USER_DELETE_FORBIDDEN')
  }
  if (user.email !== email) {
    throw new AppError('确认邮箱与当前账号邮箱不一致，请刷新列表后重新核对。', 409, 'ADMIN_USER_EMAIL_MISMATCH')
  }
}

function unsettledOrder() {
  return new AppError('该用户有尚未结束的支付订单，请在订单处理完成后重试。', 409, 'ADMIN_USER_HAS_UNSETTLED_ORDER')
}

export async function deleteAdminUser(userId: string, email: string, actor: AuthenticatedActor) {
  if (isDatabaseEnabled()) {
    await withTransaction(async client => {
      const { rows: [user] } = await client.query<{ email: string }>(
        'SELECT email FROM users WHERE id = $1 FOR UPDATE', [userId],
      )
      verifyRecipient(user, userId, email, actor)

      const { rowCount } = await client.query(`
        SELECT 1 FROM payment_orders
        WHERE (commercial_user_id = $1::uuid OR workspace_user_id = $1::text)
          AND ((status = 'pending' AND expires_at > NOW()) OR (status = 'paid' AND point_log_id IS NULL))
        LIMIT 1
      `, [userId])
      if (rowCount) throw unsettledOrder()

      // 按现有外键规则清理账号关系，同时保留订单及积分流水用于对账。
      await client.query('DELETE FROM users WHERE id = $1', [userId])
      await recordAuditEvent({ actor, action: 'admin.user.delete', entityType: 'user', entityId: userId }, client)
    })
  } else {
    await updateDevStore(store => {
      verifyRecipient(store.users.find(user => user.id === userId), userId, email, actor)
      const hasUnsettledOrder = store.paymentOrders.some(order => order.userId === userId
        && ((order.status === 'pending' && Date.parse(order.expiresAt ?? '') > Date.now())
          || (order.status === 'paid' && !order.pointLogId)))
      if (hasUnsettledOrder) throw unsettledOrder()

      store.users = store.users.filter(user => user.id !== userId)
      store.memberships = store.memberships.filter(membership => membership.userId !== userId)
      store.pointAccounts = store.pointAccounts.filter(account => account.userId !== userId)
      store.userFeedbacks = store.userFeedbacks.filter(feedback => feedback.userId !== userId)
      store.referralCodes = store.referralCodes.filter(code => code.userId !== userId)
      store.referrals = store.referrals.filter(referral => referral.inviterId !== userId && referral.inviteeId !== userId)
      store.analyticsPreferences = store.analyticsPreferences.filter(preference => preference.userId !== userId)
      store.productEvents = store.productEvents.filter(event => event.userId !== userId)
    })
  }

  return { id: userId }
}
