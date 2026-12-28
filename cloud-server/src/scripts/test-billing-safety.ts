import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { Pool } from 'pg'
import { config } from '../config.js'
import { createApp } from '../app.js'
import { registerAccount, verifyToken } from '../commercial/auth-service.js'
import { runMigrations } from '../infrastructure/migrations.js'
import { getPool, query } from '../infrastructure/postgres.js'
import { consumePointAction, refundPointAction, quotePointAction } from '../point-service.js'
import { beginAiRequest, completeAiRequest, failAiRequest, reconcileAiRequests, touchAiRequest } from '../ai-request-store.js'
import { billedAiRequest } from '../routes/ai.js'
import { mkdir, mkdtemp, readFile, rm } from 'node:fs/promises'
import { spawn } from 'node:child_process'
import path from 'node:path'
import { updateDevStore } from '../infrastructure/dev-store.js'

const testUrl = process.env.LAWVERIFY_BILLING_TEST_DATABASE_URL
if (!testUrl || !['127.0.0.1', 'localhost'].includes(new URL(testUrl).hostname)) {
  throw new Error('必须显式指定本机隔离测试数据库 LAWVERIFY_BILLING_TEST_DATABASE_URL')
}
const administrative = new Pool({ connectionString: testUrl })
const schema = 'billing_test_' + randomUUID().replace(/-/g, '')
const databaseUrl = new URL(testUrl)
databaseUrl.searchParams.set('options', '-c search_path=' + schema + ',public')
config.DATABASE_URL = databaseUrl.toString()
let failures = 0
let server: ReturnType<ReturnType<typeof createApp>['listen']> | undefined
async function check(name: string, test: () => Promise<void>) {
  try { await test(); console.log('PASS:', name) }
  catch (error) { failures++; console.error('FAIL:', name, error) }
}
async function fixture(balance: number) {
  const session = await registerAccount({
    email: randomUUID() + '@test.invalid', password: 'test-password-123',
    organizationName: '隔离测试机构',
  })
  const { sub, ...claims } = verifyToken(session.token)
  const actor = { userId: sub, ...claims }
  await query('UPDATE point_accounts SET balance_points=$1 WHERE user_id=$2', [balance, actor.userId])
  const points = async () => (await query<{ balance_points: number }>(
    'SELECT balance_points FROM point_accounts WHERE user_id=$1', [actor.userId])).rows[0].balance_points
  const ledger = async () => (await query<{ count: number; delta: number }>(
    "SELECT count(*)::int AS count, COALESCE(sum(change_points),0)::int AS delta FROM point_ledger_entries WHERE commercial_user_id=$1 AND entry_type IN ('consume','refund')",
    [actor.userId])).rows[0]
  return { actor, token: session.token, points, ledger }
}
const hasCode = (code: string) => (error: unknown) => (error as { code?: string }).code === code
const charge = (idempotencyKey = randomUUID() as string, units = 1) => ({
  actionType: 'document_parse' as const, units, idempotencyKey,
})
try {
  await administrative.query('CREATE SCHEMA ' + schema)
  await runMigrations()
  server = createApp().listen(0, '127.0.0.1')
  await new Promise<void>(resolve => server!.once('listening', resolve))
  const port = (server.address() as { port: number }).port
  const post = (path: string, token: string, body: unknown) => fetch('http://127.0.0.1:' + port + '/api/account/' + path, {
    method: 'POST', headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  await check('A14 positive insufficient balance', async () => {
    const f = await fixture(1)
    assert.equal((await quotePointAction(f.actor, charge())).pointsSufficient, false)
    await assert.rejects(consumePointAction(f.actor, charge()), hasCode('POINTS_INSUFFICIENT'))
    assert.equal(await f.points(), 1)
    assert.deepEqual(await f.ledger(), { count: 0, delta: 0 })
  })
  await check('A18 direct account writes forbidden, feedback allowed', async () => {
    const f = await fixture(8)
    const source = await consumePointAction(f.actor, charge())
    const debit = await post('points/consume', f.token, charge())
    const refund = await post('points/refund', f.token, { sourceEntryId: source.entry.id, refundOperationKey: randomUUID() })
    assert.equal(debit.status, 403)
    assert.equal(refund.status, 403)
    assert.equal((await post('points/consume', '', charge())).status, 401)
    assert.equal((await debit.json() as { error: { code: string } }).error.code, 'BILLING_PERMISSION_DENIED')
    assert.equal((await refund.json() as { error: { code: string } }).error.code, 'BILLING_PERMISSION_DENIED')
    assert.equal((await post('points/quote', f.token, charge())).status, 200)
    for (const route of ['points/policies', 'point-ledger']) {
      assert.equal((await fetch('http://127.0.0.1:' + port + '/api/account/' + route, {
        headers: { Authorization: 'Bearer ' + f.token },
      })).status, 200)
    }
    assert.equal((await post('feedback', f.token, { feedbackType: 'bug', title: '账务申诉', content: '测试用户申诉已有积分消费记录。' })).status, 200)
    assert.deepEqual(await f.ledger(), { count: 1, delta: -2 })
    assert.equal(await f.points(), 6)
  })
  await check('A19 100 distinct concurrent debits', async () => {
    const f = await fixture(10)
    const results = await Promise.allSettled(Array.from({ length: 100 }, () => consumePointAction(f.actor, charge())))
    assert.equal(results.filter(r => r.status === 'fulfilled').length, 5)
    assert.equal(results.filter(r => r.status === 'rejected' && hasCode('POINTS_INSUFFICIENT')(r.reason)).length, 95)
    assert.deepEqual(await f.ledger(), { count: 5, delta: -10 })
    assert.equal(await f.points(), 0)
  })
  await check('A20 100 same-key debits and conflicting payload', async () => {
    const f = await fixture(200)
    const input = charge()
    const results = await Promise.allSettled(Array.from({ length: 100 }, () => consumePointAction(f.actor, input)))
    const successful = results.flatMap(r => r.status === 'fulfilled' ? [r.value] : [])
    assert.equal(successful.length, 100)
    assert.equal(successful.filter(r => !r.duplicated).length, 1)
    assert.equal(new Set(successful.map(r => r.entry.id)).size, 1)
    await assert.rejects(consumePointAction(f.actor, { ...input, units: 2 }), hasCode('POINT_OPERATION_CONFLICT'))
    assert.deepEqual(await f.ledger(), { count: 1, delta: -2 })
    assert.equal(await f.points(), 198)
  })
  await check('A21 100 distinct refund keys for one 10-point debit', async () => {
    const f = await fixture(100)
    const source = await consumePointAction(f.actor, charge(randomUUID(), 5))
    const results = await Promise.allSettled(Array.from({ length: 100 }, () => refundPointAction(f.actor, {
      sourceEntryId: source.entry.id, refundOperationKey: randomUUID(),
    })))
    assert.equal(results.filter(r => r.status === 'fulfilled').length, 1)
    assert.equal(results.filter(r => r.status === 'rejected' && hasCode('POINT_REFUND_ALREADY_PROCESSED')(r.reason)).length, 99)
    assert.deepEqual(await f.ledger(), { count: 2, delta: 0 })
    assert.equal(await f.points(), 100)
  })
  await check('A18/A20 refund source ownership and key binding', async () => {
    const f = await fixture(20)
    const other = await fixture(20)
    const first = await consumePointAction(f.actor, charge())
    const second = await consumePointAction(f.actor, charge())
    const refundOperationKey = randomUUID()
    await refundPointAction(f.actor, { sourceEntryId: first.entry.id, refundOperationKey })
    await assert.rejects(refundPointAction(f.actor, { sourceEntryId: second.entry.id, refundOperationKey }), hasCode('POINT_OPERATION_CONFLICT'))
    await assert.rejects(refundPointAction(other.actor, { sourceEntryId: second.entry.id, refundOperationKey: randomUUID() }), hasCode('POINT_REFUND_SOURCE_NOT_FOUND'))
    assert.deepEqual(await f.ledger(), { count: 3, delta: -2 })
    assert.deepEqual(await other.ledger(), { count: 0, delta: 0 })
  })
  await check('A14 exact balance, zero and negative legacy balance', async () => {
    const f = await fixture(2)
    await consumePointAction(f.actor, charge())
    assert.equal(await f.points(), 0)
    await assert.rejects(consumePointAction(f.actor, charge()), hasCode('POINTS_INSUFFICIENT'))
    const negative = await fixture(-1)
    await assert.rejects(consumePointAction(negative.actor, charge()), hasCode('POINTS_INSUFFICIENT'))
    assert.equal(await negative.points(), -1)
    assert.deepEqual(await negative.ledger(), { count: 0, delta: 0 })
  })
  await check('A20 same refund key 100 times, same debit key different resource and tenant', async () => {
    const f = await fixture(100)
    const other = await fixture(100)
    const input = { ...charge(), resourceId: 'doc1' }
    const source = await consumePointAction(f.actor, input)
    await assert.rejects(consumePointAction(f.actor, { ...input, resourceId: 'doc2' }), hasCode('POINT_OPERATION_CONFLICT'))
    await assert.rejects(consumePointAction(other.actor, input), hasCode('POINT_OPERATION_CONFLICT'))
    const refund = { sourceEntryId: source.entry.id, refundOperationKey: randomUUID() }
    const results = await Promise.all(Array.from({ length: 100 }, () => refundPointAction(f.actor, refund)))
    assert.equal(results.filter(r => !r.duplicated).length, 1)
    assert.equal(new Set(results.map(r => r.entry.id)).size, 1)
    assert.equal(await f.points(), 100)
    assert.deepEqual(await f.ledger(), { count: 2, delta: 0 })
    assert.deepEqual(await other.ledger(), { count: 0, delta: 0 })
  })
  const requestState = async (id: string) => (await query<{ status: string; entry_id: string | null }>(
    'SELECT status, entry_id FROM ai_gateway_requests WHERE id=$1', [id])).rows[0]
  const stale = (id: string) => query("UPDATE ai_gateway_requests SET updated_at=NOW()-INTERVAL '16 minutes' WHERE id=$1", [id])
  await check('A20 atomic admission and 100 duplicated requests', async () => {
    const f = await fixture(100)
    const id = randomUUID()
    const results = await Promise.allSettled(Array.from({ length: 100 }, () => beginAiRequest(id, f.actor, 'document_parse')))
    assert.equal(results.filter(r => r.status === 'fulfilled').length, 1)
    assert.equal(results.filter(r => r.status === 'rejected' && hasCode('AI_REQUEST_DUPLICATE')(r.reason)).length, 99)
    await assert.rejects(beginAiRequest(id.toUpperCase(), f.actor, 'case_reference'), hasCode('AI_REQUEST_DUPLICATE'))
    const other = await fixture(100)
    await assert.rejects(beginAiRequest(id, other.actor, 'document_parse'), hasCode('AI_REQUEST_DUPLICATE'))
    assert.deepEqual(await other.ledger(), { count: 0, delta: 0 })
    assert.ok((await requestState(id)).entry_id)
    await completeAiRequest(id)
    await failAiRequest(id)
    await stale(id)
    await reconcileAiRequests()
    assert.equal((await requestState(id)).status, 'succeeded')
    assert.equal(await f.points(), 98)
    assert.deepEqual(await f.ledger(), { count: 1, delta: -2 })
  })
  await check('A23 gateway success and failure conserve the actual V1 charge', async () => {
    const f = await fixture(100)
    await billedAiRequest(f.actor, 'case_reference', async commit => { await commit(); return 'ok' })
    await assert.rejects(billedAiRequest(f.actor, 'document_parse', async () => { throw Error('mock upstream failure') }))
    assert.equal(await f.points(), 93)
    await reconcileAiRequests()
    assert.equal(await f.points(), 95)
    assert.deepEqual(await f.ledger(), { count: 3, delta: -5 })
  })
  await check('A24 atomic admission rollback after debit and before entry reference', async () => {
    const f = await fixture(100)
    const id = randomUUID()
    await query(`CREATE FUNCTION reject_entry_reference() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
      IF NEW.entry_id IS NOT NULL AND OLD.entry_id IS NULL THEN RAISE EXCEPTION 'injected admission fault'; END IF;
      RETURN NEW; END $$`)
    await query('CREATE TRIGGER test_admission BEFORE UPDATE ON ai_gateway_requests FOR EACH ROW EXECUTE FUNCTION reject_entry_reference()')
    try { await assert.rejects(beginAiRequest(id, f.actor, 'document_parse'), /injected admission fault/) }
    finally { await query('DROP TRIGGER test_admission ON ai_gateway_requests'); await query('DROP FUNCTION reject_entry_reference()') }
    assert.equal(await requestState(id), undefined)
    assert.equal(await f.points(), 100)
    assert.deepEqual(await f.ledger(), { count: 0, delta: 0 })
    await beginAiRequest(id, f.actor, 'document_parse')
    await completeAiRequest(id)
    assert.equal(await f.points(), 98)
  })
  await check('A24/A25 refund commit fault, two recovery workers and late result rejection', async () => {
    const f = await fixture(100)
    const id = randomUUID()
    await beginAiRequest(id, f.actor, 'case_reference')
    await query(`CREATE FUNCTION reject_refund_terminal() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
      IF NEW.status='refunded' THEN RAISE EXCEPTION 'injected terminal fault'; END IF;
      RETURN NEW; END $$`)
    await query('CREATE TRIGGER test_refund BEFORE UPDATE ON ai_gateway_requests FOR EACH ROW EXECUTE FUNCTION reject_refund_terminal()')
    try {
      await failAiRequest(id)
      assert.equal((await requestState(id)).status, 'refund_pending')
      assert.equal(await f.points(), 95)
      assert.deepEqual(await f.ledger(), { count: 1, delta: -5 })
    } finally { await query('DROP TRIGGER test_refund ON ai_gateway_requests'); await query('DROP FUNCTION reject_refund_terminal()') }
    await Promise.all([reconcileAiRequests(), reconcileAiRequests()])
    assert.equal((await requestState(id)).status, 'refunded')
    await assert.rejects(completeAiRequest(id), hasCode('AI_REQUEST_NOT_RUNNING'))
    assert.equal(await touchAiRequest(id), false)
    await failAiRequest(id)
    assert.equal(await f.points(), 100)
    assert.deepEqual(await f.ledger(), { count: 2, delta: 0 })
  })
  await check('A25 heartbeat protects a running request; stale recovery is irreversible', async () => {
    const f = await fixture(20)
    const active = randomUUID()
    const expired = randomUUID()
    await beginAiRequest(active, f.actor, 'document_parse')
    await beginAiRequest(expired, f.actor, 'document_parse')
    await stale(active)
    await stale(expired)
    assert.equal(await touchAiRequest(active), true)
    await Promise.all([reconcileAiRequests(), reconcileAiRequests()])
    assert.equal((await requestState(active)).status, 'running')
    assert.equal((await requestState(expired)).status, 'refunded')
    await assert.rejects(completeAiRequest(expired), hasCode('AI_REQUEST_NOT_RUNNING'))
    await completeAiRequest(active)
    assert.equal(await f.points(), 18)
    assert.deepEqual(await f.ledger(), { count: 3, delta: -2 })
  })
  await check('A24 legacy request gap, no-charge request and missing recorded debit', async () => {
    const f = await fixture(40)
    const legacy = randomUUID()
    await query(`INSERT INTO ai_gateway_requests(id,organization_id,user_id,actor,status,consumption_key)
      VALUES($1,$2,$3,$4,'running',$5)`, [legacy, f.actor.organizationId, f.actor.userId, JSON.stringify(f.actor), 'ai:' + legacy])
    await consumePointAction(f.actor, { ...charge('ai:' + legacy), resourceType: 'cloud_ai' })
    const free = randomUUID()
    const broken = randomUUID()
    await beginAiRequest(free, f.actor, null)
    await beginAiRequest(broken, f.actor, null)
    await query('UPDATE ai_gateway_requests SET entry_id=$2 WHERE id=$1', [broken, randomUUID()])
    await stale(legacy); await stale(free); await stale(broken)
    await Promise.all([reconcileAiRequests(), reconcileAiRequests()])
    assert.equal((await requestState(legacy)).status, 'refunded')
    assert.ok((await requestState(legacy)).entry_id)
    assert.equal((await requestState(free)).status, 'refunded')
    assert.equal((await requestState(broken)).status, 'refund_pending')
    assert.equal(await f.points(), 40)
    assert.deepEqual(await f.ledger(), { count: 2, delta: 0 })
    // 该模拟损坏请求留待人工核查，避免干扰后续测试的待退款日志。
    await query('DELETE FROM ai_gateway_requests WHERE id=$1', [broken])
  })
  await check('A24/A25 abrupt worker exit after debit and recovery by two fresh processes', async () => {
    const f = await fixture(20)
    const id = randomUUID()
    const runWorker = (operation: string) => new Promise<number | null>((resolve, reject) => {
      const child = spawn(process.execPath, ['--import', 'tsx', '--input-type=module', '-e',
        `import { config } from './src/config.ts';
        import { beginAiRequest, reconcileAiRequests } from './src/ai-request-store.ts';
        config.DATABASE_URL = process.env.S1B_CHILD_DATABASE_URL;
        if (process.env.S1B_CHILD_OPERATION === 'crash') {
          await beginAiRequest(process.env.S1B_CHILD_REQUEST_ID, JSON.parse(process.env.S1B_CHILD_ACTOR), 'case_reference');
          process.exit(71);
        }
        await reconcileAiRequests();
        process.exit(0);`], {
        cwd: config.cloudServerRoot, stdio: 'inherit',
        env: { ...process.env, S1B_CHILD_DATABASE_URL: config.DATABASE_URL,
          S1B_CHILD_OPERATION: operation, S1B_CHILD_REQUEST_ID: id, S1B_CHILD_ACTOR: JSON.stringify(f.actor) },
      })
      child.once('error', reject)
      child.once('exit', resolve)
    })
    assert.equal(await runWorker('crash'), 71)
    assert.equal((await requestState(id)).status, 'running')
    assert.ok((await requestState(id)).entry_id)
    assert.equal(await f.points(), 15)
    await stale(id)
    assert.deepEqual(await Promise.all([runWorker('recover'), runWorker('recover')]), [0, 0])
    assert.equal((await requestState(id)).status, 'refunded')
    assert.equal(await f.points(), 20)
    assert.deepEqual(await f.ledger(), { count: 2, delta: 0 })
  })
  await check('A26 recovered request cannot deliver late successful result', async () => {
    const f = await fixture(10)
    const id = randomUUID()
    let delivered = false
    await assert.rejects(billedAiRequest(f.actor, 'document_parse', async commit => {
      await stale(id)
      await reconcileAiRequests()
      await commit()
      delivered = true
    }, id), hasCode('AI_REQUEST_NOT_RUNNING'))
    assert.equal(delivered, false)
    assert.equal(await f.points(), 10)
    assert.deepEqual(await f.ledger(), { count: 2, delta: 0 })
  })
  await check('A39 known historical protocol charge fixture and repeated compensation', async () => {
    const f = await fixture(100)
    const protocol = []
    for (let i = 0; i < 6; i++) protocol.push(await consumePointAction(f.actor, { actionType: 'case_reference', idempotencyKey: randomUUID() }))
    const paid = await consumePointAction(f.actor, { actionType: 'case_reference', idempotencyKey: randomUUID() })
    const unknown = await consumePointAction(f.actor, { actionType: 'case_reference', idempotencyKey: randomUUID() })
    for (const debit of protocol.slice(0, 2)) {
      await refundPointAction(f.actor, { sourceEntryId: debit.entry.id, refundOperationKey: randomUUID() })
    }
    const before = await f.points()
    const candidates = await query<{ id: string; change_points: number }>(
      `SELECT c.id,c.change_points FROM point_ledger_entries c WHERE c.id=ANY($1::uuid[])
       AND NOT EXISTS (SELECT 1 FROM point_ledger_entries r WHERE r.related_entry_id=c.id AND r.entry_type='refund')`,
      [protocol.map(debit => debit.entry.id)])
    assert.equal(candidates.rows.length, 4)
    assert.equal(candidates.rows.reduce((sum, row) => sum - row.change_points, 0), 20)
    const compensate = () => Promise.all(candidates.rows.map(row => refundPointAction(f.actor, {
      sourceEntryId: row.id, refundOperationKey: 'historical:' + row.id,
    })))
    await Promise.all([compensate(), compensate()])
    assert.equal(await f.points(), before + 20)
    assert.equal((await query("SELECT id FROM point_ledger_entries WHERE related_entry_id=ANY($1::uuid[])", [[paid.entry.id, unknown.entry.id]])).rowCount, 0)
    assert.deepEqual(await f.ledger(), { count: 14, delta: -10 })
  })
  await check('A21 database blocks duplicate source; migration fails safely on historical duplicates', async () => {
    const f = await fixture(20)
    const debit = await consumePointAction(f.actor, charge())
    const { entry } = await refundPointAction(f.actor, { sourceEntryId: debit.entry.id, refundOperationKey: randomUUID() })
    const duplicate = () => query(`INSERT INTO point_ledger_entries
      (organization_id,commercial_user_id,workspace_user_id,workspace_user_email,workspace_user_name,entry_type,
      action_type,operation_key,related_entry_id,change_points,note,metadata)
      SELECT organization_id,commercial_user_id,workspace_user_id,workspace_user_email,workspace_user_name,entry_type,
      action_type,$2,related_entry_id,change_points,note,metadata FROM point_ledger_entries WHERE id=$1`,
      [entry.id, randomUUID()])
    await assert.rejects(duplicate(), hasCode('23505'))
    await query('DROP INDEX idx_cloud_point_ledger_refund_source')
    await duplicate()
    const migration = await readFile(new URL('../../migrations/014_point_refund_source_unique.sql', import.meta.url), 'utf8')
    await assert.rejects(query(migration), hasCode('23505'))
    assert.equal((await query("SELECT id FROM point_ledger_entries WHERE related_entry_id=$1", [debit.entry.id])).rowCount, 2)
    // 只删除本用例人工插入的重复流水并恢复测试库约束。
    await query('DELETE FROM point_ledger_entries WHERE related_entry_id=$1 AND id<>$2', [debit.entry.id, entry.id])
    await query(migration)
  })
  await check('V1 development store strict balance and refund idempotency', async () => {
    const f = await fixture(3)
    const oldRoot = config.cloudServerRoot
    const oldUrl = config.DATABASE_URL
    const isolatedDir = path.join(oldRoot, '.work')
    await mkdir(isolatedDir, { recursive: true })
    const root = await mkdtemp(path.join(isolatedDir, 'billing-dev-'))
    try {
      config.cloudServerRoot = root
      config.DATABASE_URL = undefined
      await updateDevStore(store => {
        store.pointAccounts.push({ organizationId: f.actor.organizationId, userId: f.actor.userId, balancePoints: 3 })
      })
      const source = await consumePointAction(f.actor, charge())
      await assert.rejects(consumePointAction(f.actor, charge()), hasCode('POINTS_INSUFFICIENT'))
      const refund = { sourceEntryId: source.entry.id, refundOperationKey: randomUUID() }
      const results = await Promise.all(Array.from({ length: 10 }, () => refundPointAction(f.actor, refund)))
      assert.equal(results.filter(r => !r.duplicated).length, 1)
      assert.equal(results[0].pointsBalance, 3)
      await assert.rejects(refundPointAction(f.actor, { ...refund, refundOperationKey: randomUUID() }), hasCode('POINT_REFUND_ALREADY_PROCESSED'))
    } finally {
      config.cloudServerRoot = oldRoot
      config.DATABASE_URL = oldUrl
      await rm(root, { recursive: true, force: true })
    }
  })
} finally {
  if (server) await new Promise<void>(resolve => server!.close(() => resolve()))
  await getPool().end()
  await administrative.query('DROP SCHEMA IF EXISTS ' + schema + ' CASCADE')
  await administrative.end()
}
if (failures) process.exitCode = 1
