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
export async function getAiCharge(id: string, actor: AuthenticatedActor, reviewId?: string) {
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
           AND f.operation_key='ai-refund:' || r.id AND f.change_points=-c.change_points)
         OR (r.status='refund_pending' AND r.review_id=$6 AND f.id IS NULL))`,
    [id, actor.organizationId, actor.userId, actor.membershipId, actor.role, reviewId ?? null])
  return result.rows.length === 1 ? result.rows[0] : undefined
}

export async function beginAiRequest(id: string, actor: AuthenticatedActor, actionType: PointActionType | null, reviewId?: string) {
  if (!isDatabaseEnabled()) throw new AppError('智能分析需要持久化账务数据库。', 503, 'AI_DATABASE_REQUIRED')
  await withTransaction(async client => {
    if (reviewId) {
      const run = await client.query(`INSERT INTO ai_review_runs(id,organization_id,user_id,membership_id,role)
        VALUES($1,$2,$3,$4,$5) ON CONFLICT(id) DO UPDATE SET updated_at=NOW()
        WHERE ai_review_runs.closed_at IS NULL AND ai_review_runs.organization_id=EXCLUDED.organization_id
          AND ai_review_runs.user_id=EXCLUDED.user_id AND ai_review_runs.membership_id=EXCLUDED.membership_id
          AND ai_review_runs.role=EXCLUDED.role RETURNING id`,
        [reviewId,actor.organizationId,actor.userId,actor.membershipId,actor.role])
      if (!run.rowCount) throw new AppError('核验任务已结束或账号不匹配。', 409, 'AI_REVIEW_CLOSED')
    }
    const result = await client.query(
      `INSERT INTO ai_gateway_requests(id, organization_id, user_id, actor, status, consumption_key, review_id)
       VALUES($1,$2,$3,$4::jsonb,'running',$5,$6) ON CONFLICT DO NOTHING RETURNING id`,
      [id, actor.organizationId, actor.userId, JSON.stringify(actor), 'ai:' + id, reviewId ?? null],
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
  const result = await query<{review_id: string | null}>("UPDATE ai_gateway_requests SET updated_at=NOW() WHERE id=$1 AND status='running' RETURNING review_id", [id])
  if (result.rows[0]?.review_id) await query('UPDATE ai_review_runs SET updated_at=NOW() WHERE id=$1 AND closed_at IS NULL', [result.rows[0].review_id])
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

export async function failAiRequest(id: string) {
  // 所有失败入口只登记待退。任务结束或定时对账后才变动余额。
  await query("UPDATE ai_gateway_requests SET status='refund_pending', updated_at=NOW() WHERE id=$1 AND status='running'", [id])
}

// 锁定同一轮任务，先封住新请求，再在一个事务内按原消费流水逐笔冲回。
export async function finishAiReview(id: string, actor?: AuthenticatedActor) {
  return withTransaction(async client => {
    const run = await client.query(`UPDATE ai_review_runs SET closed_at=COALESCE(closed_at,NOW())
      WHERE id=$1 AND (closed_at IS NOT NULL OR updated_at<NOW()-INTERVAL '15 minutes'
        OR $2::uuid IS NOT NULL)
        AND ($2::uuid IS NULL OR (organization_id=$2 AND user_id=$3 AND membership_id=$4 AND role=$5))
      RETURNING id`, [id, actor?.organizationId ?? null, actor?.userId ?? null, actor?.membershipId ?? null, actor?.role ?? null])
    if (!run.rowCount) {
      if (actor) throw new AppError('未找到当前账号的核验任务。', 404, 'AI_REVIEW_UNAVAILABLE')
      return
    }
    const rows = await client.query<RecoveryRequest & {status: string}>(`SELECT id,organization_id,user_id,actor,consumption_key,entry_id,status
      FROM ai_gateway_requests WHERE review_id=$1 ORDER BY id FOR UPDATE`, [id])
    const running = rows.rows.filter(row => row.status === 'running').length
    if (running) return { reviewId: id, refunded: [], running }
    const refunded: string[] = []
    for (const row of rows.rows) {
      if (row.status === 'refund_pending') await recoverLockedRequest(client, row, '智能核验结束统一退回')
      if (row.status === 'refund_pending' || row.status === 'refunded') refunded.push(row.id)
    }
    return { reviewId: id, refunded, running }
  })
}

export async function reconcileAiRequests() {
  if (!isDatabaseEnabled()) return
  // 独立请求和旧客户端没有任务结束信号，按账号在定时对账中统一处理。
  await query(`UPDATE ai_gateway_requests SET status='refund_pending',updated_at=NOW()
    WHERE status='running' AND updated_at<NOW()-INTERVAL '15 minutes'`)
  const accounts = await query<{organization_id: string; user_id: string}>(`SELECT organization_id,user_id
    FROM ai_gateway_requests WHERE review_id IS NULL AND status='refund_pending'
    GROUP BY organization_id,user_id ORDER BY min(updated_at) LIMIT 100`)
  for (const account of accounts.rows) {
    try {
      await withTransaction(async client => {
        const pending = await client.query<RecoveryRequest>(`SELECT id,organization_id,user_id,actor,consumption_key,entry_id
          FROM ai_gateway_requests WHERE review_id IS NULL AND status='refund_pending'
            AND organization_id=$1 AND user_id=$2 ORDER BY id LIMIT 100 FOR UPDATE SKIP LOCKED`,
          [account.organization_id, account.user_id])
        // 旧记录中损坏的消费引用单独留待核查，正常流水仍在本次事务统一入账。
        for (const item of pending.rows) {
          await client.query('SAVEPOINT legacy_refund')
          try {
            await recoverLockedRequest(client, item, '智能服务定时统一退回')
          } catch {
            await client.query('ROLLBACK TO SAVEPOINT legacy_refund')
            console.error('AI reconciliation pending:', item.id)
          }
          await client.query('RELEASE SAVEPOINT legacy_refund')
        }
      })
    } catch {
      console.error('AI reconciliation pending for account batch')
    }
  }
  // 客户端异常退出时回收过期任务，已关闭任务的迟到失败也由同一入口结算。
  const groups = await query<{id: string}>(`SELECT id FROM ai_review_runs r
    WHERE (closed_at IS NULL AND updated_at<NOW()-INTERVAL '15 minutes')
      OR (closed_at IS NOT NULL AND EXISTS (SELECT 1 FROM ai_gateway_requests a
          WHERE a.review_id=r.id AND a.status='refund_pending'))
    ORDER BY updated_at LIMIT 100`)
  for (const row of groups.rows) {
    try { await finishAiReview(row.id) }
    catch { console.error('AI review refund requires reconciliation:', row.id) }
  }
}
