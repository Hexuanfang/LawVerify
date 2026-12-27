import type { PoolClient } from 'pg'
import type { AuthenticatedActor } from './commercial/types.js'
import type { PointActionType } from './types.js'
import { isDatabaseEnabled, query, withTransaction } from './infrastructure/postgres.js'
import { consumePointAction, refundPointAction } from './point-service.js'
import { AppError } from './core/app-error.js'

type RecoveryRequest = {
  id: string
  organization_id: string
  user_id: string
  actor: AuthenticatedActor
  consumption_key: string
  entry_id: string | null
}

// 在一个数据库快照内读取终态和实际流水。只认当前组织、账号、成员和角色。
export async function getAiCharge(id: string, actor: AuthenticatedActor) {
  const result = await query<{ status: string; points: number; actionType: string }>(
    `SELECT r.status, -c.change_points AS points, c.action_type AS "actionType"
     FROM ai_gateway_requests r
     JOIN point_ledger_entries c ON c.id::text=r.entry_id AND c.operation_key=r.consumption_key
       AND c.organization_id=r.organization_id AND c.commercial_user_id=r.user_id
       AND c.entry_type='consume' AND c.change_points<0
     LEFT JOIN point_ledger_entries f ON f.related_entry_id=c.id AND f.entry_type='refund'
     WHERE r.id=$1 AND r.organization_id=$2 AND r.user_id=$3
       AND r.actor->>'membershipId'=$4 AND r.actor->>'role'=$5
       AND ((r.status='succeeded' AND f.id IS NULL)
         OR (r.status='refunded' AND f.organization_id=r.organization_id AND f.commercial_user_id=r.user_id
           AND f.operation_key='ai-refund:' || r.id AND f.change_points=-c.change_points))`,
    [id, actor.organizationId, actor.userId, actor.membershipId, actor.role])
  return result.rows.length === 1 ? result.rows[0] : undefined
}

export async function beginAiRequest(id: string, actor: AuthenticatedActor, actionType: PointActionType | null) {
  if (!isDatabaseEnabled()) throw new AppError('智能分析需要持久化账务数据库。', 503, 'AI_DATABASE_REQUIRED')
  await withTransaction(async client => {
    const result = await client.query(
      `INSERT INTO ai_gateway_requests(id, organization_id, user_id, actor, status, consumption_key)
       VALUES($1,$2,$3,$4::jsonb,'running',$5) ON CONFLICT DO NOTHING RETURNING id`,
      [id, actor.organizationId, actor.userId, JSON.stringify(actor), 'ai:' + id],
    )
    if (!result.rowCount) throw new AppError('此请求已经处理，请使用新的请求编号。', 409, 'AI_REQUEST_DUPLICATE')
    if (actionType !== null) {
      const consumed = await consumePointAction(actor, {
        actionType, idempotencyKey: 'ai:' + id, resourceType: 'cloud_ai', note: '云端智能分析',
      }, client)
      if (consumed.duplicated) throw new AppError('此请求已经处理，请使用新的请求编号。', 409, 'AI_REQUEST_DUPLICATE')
      // 请求准入及消费流水所在事务一起提交，供应商调用始终发生在事务之后。
      await client.query('UPDATE ai_gateway_requests SET entry_id=$2, updated_at=NOW() WHERE id=$1',
        [id, consumed.entry.id])
    }
  })
}

export async function touchAiRequest(id: string) {
  const result = await query("UPDATE ai_gateway_requests SET updated_at=NOW() WHERE id=$1 AND status='running'", [id])
  return Boolean(result.rowCount)
}

export async function completeAiRequest(id: string) {
  const result = await query("UPDATE ai_gateway_requests SET status='succeeded', updated_at=NOW() WHERE id=$1 AND status='running'", [id])
  if (!result.rowCount) throw new AppError('该分析请求已结束，请重新发起。', 409, 'AI_REQUEST_NOT_RUNNING')
}

async function recoverLockedRequest(client: PoolClient, item: RecoveryRequest, note: string) {
  const { actor } = item
  if (actor.organizationId !== item.organization_id || actor.userId !== item.user_id) {
    throw new Error('AI request actor does not own its billing account')
  }
  const source = await client.query<{ id: string; entry_type: string; change_points: number; organization_id: string; commercial_user_id: string }>(
    'SELECT id, entry_type, change_points, organization_id, commercial_user_id FROM point_ledger_entries WHERE operation_key=$1',
    [item.consumption_key])
  const consumption = source.rows[0]
  if (consumption) {
    if (consumption.organization_id !== item.organization_id || consumption.commercial_user_id !== item.user_id ||
        consumption.entry_type !== 'consume' || consumption.change_points >= 0 ||
        (item.entry_id && item.entry_id !== consumption.id)) {
      throw new Error('AI request has an inconsistent consumption reference')
    }
    try {
      await refundPointAction(actor, {
        sourceEntryId: consumption.id, sourceOperationKey: item.consumption_key,
        refundOperationKey: 'ai-refund:' + item.id, note,
      }, client)
    } catch (error) {
      // 仅经校验完整返还过的来源允许直接终结。
      if ((error as { code?: string }).code !== 'POINT_REFUND_ALREADY_PROCESSED') throw error
    }
  } else if (item.entry_id) {
    // 不将有消费引用但查不到流水的异常请求误判为已退款。
    throw new Error('AI request references a missing consumption entry')
  }
  await client.query("UPDATE ai_gateway_requests SET status='refunded', entry_id=COALESCE(entry_id,$2), updated_at=NOW() WHERE id=$1", [item.id, consumption?.id ?? null])
}

async function recoverRequest(id: string, note: string) {
  await withTransaction(async client => {
    const result = await client.query<RecoveryRequest>(
      `SELECT id, organization_id, user_id, actor, consumption_key, entry_id
       FROM ai_gateway_requests WHERE id=$1 AND status='refund_pending' FOR UPDATE SKIP LOCKED`, [id])
    if (result.rows[0]) await recoverLockedRequest(client, result.rows[0], note)
  })
}

export async function failAiRequest(id: string) {
  // 先持久化退款意图。退款或终态提交失败时由对账任务接管。
  await query("UPDATE ai_gateway_requests SET status='refund_pending', updated_at=NOW() WHERE id=$1 AND status='running'", [id])
  try {
    await recoverRequest(id, '智能分析失败退回')
  } catch {
    console.error('AI refund requires reconciliation:', id)
  }
}

export async function reconcileAiRequests() {
  if (!isDatabaseEnabled()) return
  // 仅接管租约失效或已有明确退款意图的请求，状态条件在数据库锁内重新检查。
  // 先提交退款意图，确保恢复过程中退款失败的请求留在待退款状态。
  const candidates = await withTransaction(async client => {
    const result = await client.query<{ id: string }>(
      `SELECT id FROM ai_gateway_requests
       WHERE status='refund_pending' OR (status='running' AND updated_at < NOW() - INTERVAL '15 minutes')
       ORDER BY updated_at LIMIT 100 FOR UPDATE SKIP LOCKED`)
    for (const item of result.rows) {
      await client.query("UPDATE ai_gateway_requests SET status='refund_pending', updated_at=NOW() WHERE id=$1", [item.id])
    }
    return result.rows
  })
  for (const item of candidates) {
    try {
      await recoverRequest(item.id, '未完成智能分析退回')
    } catch {
      console.error('AI reconciliation pending:', item.id)
    }
  }
}
