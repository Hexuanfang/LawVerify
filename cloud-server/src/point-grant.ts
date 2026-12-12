import type { PoolClient } from 'pg'

export async function creditStoredPoints(client: PoolClient, grant: {
  organizationId: string
  userId: string
  points: number
  operationKey: string
  note: string
  metadata: Record<string, unknown>
}) {
  const { organizationId, userId, points, operationKey, note, metadata } = grant
  const { rows: [account] } = await client.query<{ balance_points: number }>(`
    INSERT INTO point_accounts (organization_id, user_id, balance_points) VALUES ($1, $2, $3)
    ON CONFLICT (organization_id, user_id) DO UPDATE
      SET balance_points = point_accounts.balance_points + EXCLUDED.balance_points, updated_at = NOW()
    RETURNING balance_points
  `, [organizationId, userId, points])
  await client.query(`
    INSERT INTO point_ledger_entries (
      organization_id, commercial_user_id, workspace_user_id, entry_type, operation_key, change_points, note, metadata
    ) VALUES ($1, $2::uuid, $2::text, 'adjust', $3, $4, $5, $6::jsonb)
  `, [organizationId, userId, operationKey, points, note, JSON.stringify(metadata)])
  return account.balance_points
}
