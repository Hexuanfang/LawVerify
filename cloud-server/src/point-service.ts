import { randomUUID } from 'node:crypto'
import type { PoolClient } from 'pg'

import type { AuthenticatedActor } from './commercial/types.js'
import { AppError } from './core/app-error.js'
import { readDevStore, updateDevStore } from './infrastructure/dev-store.js'
import { getPool, isDatabaseEnabled, withTransaction } from './infrastructure/postgres.js'
import { pointPolicies } from './mock-data.js'
import type { PointActionType, PointLedgerEntryType, PointPolicy } from './types.js'

type QuotePointActionInput = { actionType: PointActionType; units?: number }
type ConsumePointActionInput = QuotePointActionInput & {
  idempotencyKey: string
  workspaceId?: string
  resourceType?: string
  resourceId?: string
  note?: string
}
type RefundPointActionInput = {
  refundOperationKey: string
  sourceOperationKey?: string
  sourceEntryId?: string
  note?: string
}
type LedgerEntry = {
  id: string
  entryType: PointLedgerEntryType
  actionType?: PointActionType
  operationKey?: string
  relatedEntryId?: string
  changePoints: number
  note: string
  metadata?: Record<string, unknown>
  createdAt: string
}
type PointLedgerRow = {
  id: string
  entry_type: PointLedgerEntryType
  action_type: PointActionType | null
  operation_key: string | null
  related_entry_id: string | null
  change_points: number
  note: string
  metadata: Record<string, unknown> | null
  organization_id: string
  commercial_user_id: string
  created_at: string
}
function normalizeUnits(units?: number) {
  const value = Number.isFinite(units) ? Math.trunc(Number(units)) : 1
  if (value <= 0) throw new AppError('计费数量必须大于 0。', 400, 'POINTS_UNITS_INVALID')
  if (value > 500) throw new AppError('单次计费数量过大，请拆分任务后重试。', 400, 'POINTS_UNITS_TOO_LARGE')
  return value
}
export function getPointPolicy(actionType: PointActionType): PointPolicy {
  const policy = pointPolicies.find(p => p.actionType === actionType)
  if (!policy) throw new AppError('未知的计费操作类型。', 400, 'POINTS_ACTION_INVALID')
  return policy
}
function getPrice(input: QuotePointActionInput) {
  const policy = getPointPolicy(input.actionType)
  const units = normalizeUnits(input.units)
  return { policy, units, requiredPoints: policy.pointsPerUnit * units }
}
function operationConflict() {
  return new AppError('该账务操作编号已用于其他操作。', 409, 'POINT_OPERATION_CONFLICT')
}
function assertSufficient(balance: number, requiredPoints: number) {
  if (balance < requiredPoints) {
    throw new AppError('当前积分不足，请先充值后再继续。', 400, 'POINTS_INSUFFICIENT', { requiredPoints, pointsBalance: balance })
  }
}
function assertSameConsumption(entry: LedgerEntry, input: ConsumePointActionInput, units: number, requiredPoints: number, note: string) {
  if (entry.entryType !== 'consume' || entry.actionType !== input.actionType || entry.changePoints !== -requiredPoints || entry.note !== note ||
      (entry.metadata?.units !== undefined && entry.metadata.units !== units) ||
      (['workspaceId', 'resourceType', 'resourceId'] as const).some(field =>
        (entry.metadata?.[field] ?? undefined) !== (input[field]?.trim() || undefined))) {
    throw operationConflict()
  }
}
function assertRefund(entry: LedgerEntry, source: LedgerEntry) {
  if (entry.entryType !== 'refund' || entry.relatedEntryId !== source.id || entry.changePoints !== -source.changePoints) {
    throw operationConflict()
  }
}
function assertSource(source: LedgerEntry | undefined, input: RefundPointActionInput): asserts source is LedgerEntry {
  if (!source || source.entryType !== 'consume' || source.changePoints >= 0) {
    throw new AppError('未找到可退款的积分消费记录。', 404, 'POINT_REFUND_SOURCE_NOT_FOUND')
  }
  if (input.sourceOperationKey?.trim() && source.operationKey !== input.sourceOperationKey.trim()) throw operationConflict()
}
function alreadyRefunded() {
  return new AppError('该积分消费记录已完成退款。', 409, 'POINT_REFUND_ALREADY_PROCESSED')
}
function entryResult(entry: LedgerEntry, balance: number, duplicated: boolean) {
  return {
    entry: { id: entry.id, createdAt: entry.createdAt, description: entry.note, delta: entry.changePoints,
      balanceAfter: balance, entryType: entry.entryType, actionType: entry.actionType, operationKey: entry.operationKey },
    pointsBalance: balance,
    duplicated,
  }
}
function fromStored(row: PointLedgerRow): LedgerEntry {
  return { id: row.id, entryType: row.entry_type, actionType: row.action_type ?? undefined,
    operationKey: row.operation_key ?? undefined, relatedEntryId: row.related_entry_id ?? undefined,
    changePoints: row.change_points, note: row.note, createdAt: row.created_at, metadata: row.metadata ?? undefined }
}
async function getStoredPointBalance(actor: AuthenticatedActor, client?: PoolClient, lock = false) {
  const executor = client ?? getPool()
  await executor.query(
    'INSERT INTO point_accounts (organization_id, user_id, balance_points) VALUES ($1,$2,0) ON CONFLICT (organization_id,user_id) DO NOTHING',
    [actor.organizationId, actor.userId])
  const result = await executor.query<{ balance_points: number }>(
    'SELECT balance_points FROM point_accounts WHERE organization_id=$1 AND user_id=$2' + (lock ? ' FOR UPDATE' : ''),
    [actor.organizationId, actor.userId])
  return result.rows[0]?.balance_points ?? 0
}
async function storedByKey(actor: AuthenticatedActor, key: string, client: PoolClient) {
  const result = await client.query<PointLedgerRow>(
    'SELECT * FROM point_ledger_entries WHERE organization_id=$1 AND commercial_user_id=$2 AND operation_key=$3',
    [actor.organizationId, actor.userId, key])
  return result.rows[0] ? fromStored(result.rows[0]) : undefined
}
async function storedSource(actor: AuthenticatedActor, input: RefundPointActionInput, client: PoolClient) {
  if (!input.sourceEntryId?.trim() && !input.sourceOperationKey?.trim()) {
    throw new AppError('退款需要指定来源消费记录。', 400, 'POINT_REFUND_SOURCE_REQUIRED')
  }
  if (!input.sourceEntryId?.trim()) return storedByKey(actor, input.sourceOperationKey!.trim(), client)
  const entryId = input.sourceEntryId.trim()
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(entryId)) return undefined
  const result = await client.query<PointLedgerRow>(
    'SELECT * FROM point_ledger_entries WHERE organization_id=$1 AND commercial_user_id=$2 AND id=$3',
    [actor.organizationId, actor.userId, entryId])
  return result.rows[0] ? fromStored(result.rows[0]) : undefined
}
async function insertStoredEntry(actor: AuthenticatedActor, entry: Omit<LedgerEntry, 'id' | 'createdAt'>, balance: number, client: PoolClient) {
  const result = await client.query<PointLedgerRow>(
    `INSERT INTO point_ledger_entries (
      organization_id, commercial_user_id, workspace_user_id, workspace_user_email, workspace_user_name,
      entry_type, action_type, operation_key, related_entry_id, change_points, note, metadata
    ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12::jsonb) RETURNING *`,
    [actor.organizationId, actor.userId, actor.userId, actor.email, actor.email, entry.entryType, entry.actionType,
      entry.operationKey, entry.relatedEntryId, entry.changePoints, entry.note, JSON.stringify(entry.metadata ?? {})])
  await client.query('UPDATE point_accounts SET balance_points=$3, updated_at=NOW() WHERE organization_id=$1 AND user_id=$2',
    [actor.organizationId, actor.userId, balance])
  return fromStored(result.rows[0])
}
async function pointTransaction<T>(client: PoolClient | undefined, operation: (client: PoolClient) => Promise<T>) {
  try {
    return await (client ? operation(client) : withTransaction(operation))
  } catch (error) {
    if ((error as { code?: string }).code === '23505') throw operationConflict()
    throw error
  }
}
export async function listPointPolicies() {
  return { items: pointPolicies }
}
export async function quotePointAction(actor: AuthenticatedActor, input: QuotePointActionInput) {
  const price = getPrice(input)
  const pointsBalance = isDatabaseEnabled() ? await getStoredPointBalance(actor) :
    (await readDevStore()).pointAccounts.find(a => a.organizationId === actor.organizationId && a.userId === actor.userId)?.balancePoints ?? 0
  return { ...price, pointsBalance, pointsSufficient: pointsBalance >= price.requiredPoints }
}
export async function consumePointAction(actor: AuthenticatedActor, input: ConsumePointActionInput, transaction?: PoolClient) {
  const key = input.idempotencyKey.trim()
  if (!key) throw new AppError('缺少幂等键，无法安全扣减积分。', 400, 'POINTS_IDEMPOTENCY_REQUIRED')
  const price = getPrice(input)
  const { policy, units, requiredPoints } = price
  const entry: Omit<LedgerEntry, 'id' | 'createdAt'> = {
    entryType: 'consume', actionType: policy.actionType, operationKey: key, changePoints: -requiredPoints,
    note: input.note?.trim() || (units === 1 ? policy.label + '消耗' : `${policy.label}消耗 (${units} ${policy.unitLabel})`),
    metadata: { units, workspaceId: input.workspaceId?.trim() || undefined,
      resourceType: input.resourceType?.trim() || undefined, resourceId: input.resourceId?.trim() || undefined },
  }
  if (!isDatabaseEnabled()) {
    return updateDevStore(store => {
      let account = store.pointAccounts.find(a => a.organizationId === actor.organizationId && a.userId === actor.userId)
      if (!account) {
        account = { organizationId: actor.organizationId, userId: actor.userId, balancePoints: 0 }
        store.pointAccounts.push(account)
      }
      const existing = store.pointLedgerEntries.find(e => e.operationKey === key)
      if (existing) {
        if (existing.organizationId !== actor.organizationId || existing.userId !== actor.userId) throw operationConflict()
        assertSameConsumption(existing, input, units, requiredPoints, entry.note)
        return { ...entryResult(existing, account.balancePoints, true), ...price }
      }
      assertSufficient(account.balancePoints, requiredPoints)
      const created = { ...entry, id: 'point-' + randomUUID(), createdAt: new Date().toISOString(),
        organizationId: actor.organizationId, userId: actor.userId }
      account.balancePoints -= requiredPoints
      store.pointLedgerEntries.unshift(created)
      return { ...entryResult(created, account.balancePoints, false), ...price }
    })
  }
  return pointTransaction(transaction, async client => {
    // 消费和退款均在同一账户行锁下校验并提交余额、流水。
    const balance = await getStoredPointBalance(actor, client, true)
    const existing = await storedByKey(actor, key, client)
    if (existing) {
      assertSameConsumption(existing, input, units, requiredPoints, entry.note)
      return { ...entryResult(existing, balance, true), ...price }
    }
    assertSufficient(balance, requiredPoints)
    const balanceAfter = balance - requiredPoints
    const created = await insertStoredEntry(actor, entry, balanceAfter, client)
    return { ...entryResult(created, balanceAfter, false), ...price }
  })
}
function refundEntry(source: LedgerEntry, input: RefundPointActionInput, key: string): Omit<LedgerEntry, 'id' | 'createdAt'> {
  return { entryType: 'refund', actionType: source.actionType, operationKey: key, relatedEntryId: source.id,
    changePoints: -source.changePoints, note: input.note?.trim() || source.note + '退款补回',
    metadata: { sourceEntryId: source.id, sourceOperationKey: source.operationKey } }
}
export async function refundPointAction(actor: AuthenticatedActor, input: RefundPointActionInput, transaction?: PoolClient) {
  const key = input.refundOperationKey.trim()
  if (!key) throw new AppError('缺少退款幂等键。', 400, 'POINT_REFUND_OPERATION_REQUIRED')
  if (!input.sourceEntryId?.trim() && !input.sourceOperationKey?.trim()) {
    throw new AppError('退款需要指定来源消费记录。', 400, 'POINT_REFUND_SOURCE_REQUIRED')
  }
  if (!isDatabaseEnabled()) {
    return updateDevStore(store => {
      const source = store.pointLedgerEntries.find(e => e.organizationId === actor.organizationId && e.userId === actor.userId &&
        (input.sourceEntryId?.trim() ? e.id === input.sourceEntryId.trim() : e.operationKey === input.sourceOperationKey?.trim()))
      assertSource(source, input)
      let account = store.pointAccounts.find(a => a.organizationId === actor.organizationId && a.userId === actor.userId)
      if (!account) {
        account = { organizationId: actor.organizationId, userId: actor.userId, balancePoints: 0 }
        store.pointAccounts.push(account)
      }
      const existing = store.pointLedgerEntries.find(e => e.operationKey === key)
      if (existing) {
        if (existing.organizationId !== actor.organizationId || existing.userId !== actor.userId) throw operationConflict()
        assertRefund(existing, source)
        return entryResult(existing, account.balancePoints, true)
      }
      const prior = store.pointLedgerEntries.filter(e => e.entryType === 'refund' && e.relatedEntryId === source.id)
      if (prior.length) {
        if (prior.length !== 1) throw operationConflict()
        assertRefund(prior[0], source)
        throw alreadyRefunded()
      }
      const created = { ...refundEntry(source, input, key), id: 'point-' + randomUUID(), createdAt: new Date().toISOString(),
        organizationId: actor.organizationId, userId: actor.userId }
      account.balancePoints += created.changePoints
      store.pointLedgerEntries.unshift(created)
      return entryResult(created, account.balancePoints, false)
    })
  }
  return pointTransaction(transaction, async client => {
    const source = await storedSource(actor, input, client)
    assertSource(source, input)
    // 来源消费不可变，账户锁保护同源退款校验及写入，数据库唯一索引提供最终约束。
    const balance = await getStoredPointBalance(actor, client, true)
    const existing = await storedByKey(actor, key, client)
    if (existing) {
      assertRefund(existing, source)
      return entryResult(existing, balance, true)
    }
    const prior = await client.query<PointLedgerRow>(
      "SELECT * FROM point_ledger_entries WHERE entry_type='refund' AND related_entry_id=$1",
      [source.id])
    if (prior.rows.length) {
      if (prior.rows.length !== 1 || prior.rows[0].organization_id !== actor.organizationId || prior.rows[0].commercial_user_id !== actor.userId) throw operationConflict()
      assertRefund(fromStored(prior.rows[0]), source)
      throw alreadyRefunded()
    }
    const entry = refundEntry(source, input, key)
    const balanceAfter = balance + entry.changePoints
    const created = await insertStoredEntry(actor, entry, balanceAfter, client)
    return entryResult(created, balanceAfter, false)
  })
}
