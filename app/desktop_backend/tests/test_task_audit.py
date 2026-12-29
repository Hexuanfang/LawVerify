import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from desktop_backend.task_audit import ENV, TaskAudit, worker_flow
from document_review.task_flow import bind, current, digest
from desktop_backend.task_cost import BudgetError, paid_request, reconcile, refunded_ocr_requests
from desktop_backend.files import RequestError
from harness.evidence_harness.runtime.tasks import RuntimeEvent


class TaskAuditTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "task-audit-v1.sqlite"
        self.enterContext(patch("desktop_backend.task_cost.account_identity", return_value="a" * 64))
        self.enterContext(patch("desktop_backend.task_cost.quote", return_value=2))

    def test_budget_extension_is_bound_to_case_revision_account_and_spending(self):
        from desktop_backend.workspace import Workspace

        workspace = Workspace(self.path.parent / "workspace", self.path.parent)
        case_id = "case-1"
        snapshot = {"schemaVersion": 1, "id": case_id, "name": "合成案卷", "materials": [],
                    "documents": [], "maxPoints": 2}
        rev = workspace.handle({"op": "saveDocumentProjection", "caseId": case_id, "snapshot": snapshot})
        path = workspace.root / "cases" / case_id / self.path.name
        first = TaskAudit(path, "first", "candidate")
        first.start("case", max_points=2, account="a" * 64)
        change = {"op": "extendCaseBudget", "caseId": case_id, "revision": rev, "extensionId": str(uuid4()),
                  "previousCap": 2, "newCap": 4, "committedPoints": 2, "reason": "补证重核"}
        with bind(first.flow()), paid_request("evidence_summary", str(uuid4())):
            with self.assertRaises(RequestError):
                workspace.handle(change)
        with self.assertRaises(RequestError):
            workspace.handle(change)
        first.finish("completed")
        for incorrect in ({"revision": 0}, {"previousCap": 1}, {"newCap": 2}, {"committedPoints": 0}):
            with self.assertRaises(RequestError):
                workspace.handle({**change, **incorrect})
        with patch("desktop_backend.task_cost.account_identity", return_value="b" * 64):
            with self.assertRaises(RequestError):
                workspace.handle(change)
        result = workspace.handle(change)
        self.assertEqual(result["maxPoints"], 4)
        self.assertEqual(len(result["extensions"]), 1)
        self.assertEqual(workspace.handle(change), result)
        self.assertEqual(workspace.latest(case_id)["snapshot"], snapshot)
        with self.assertRaises(RequestError):
            workspace.handle({**change, "newCap": 6})
        with self.assertRaises(RequestError):
            workspace.handle({"op": "saveDocumentProjection", "caseId": case_id, "revision": rev,
                              "snapshot": {**snapshot, "maxPoints": 4}})
        second = TaskAudit(path, "second", "candidate")
        second.start("case", max_points=2, account="a" * 64)
        with bind(second.flow()):
            with paid_request("evidence_summary", str(uuid4())):
                pass
            with self.assertRaisesRegex(BudgetError, "CASE_BUDGET_EXCEEDED"):
                with paid_request("evidence_summary", str(uuid4())):
                    self.fail("exceeded budget")
        second.finish("completed")
        self.assertEqual(second.replay()["budget"]["committedPoints"], 4)
        self.assertEqual(second.replay()["budget"]["extensions"], result["extensions"])

    def test_worker_rechecks_revision_after_quote_before_marking_dispatch(self):
        from desktop_backend.workspace import Workspace

        workspace = Workspace(self.path.parent / "workspace", self.path.parent)
        case = workspace.root / "cases" / "case-1"
        case.mkdir()
        (case / "1.json").write_text("{}", "utf8")
        audit = TaskAudit(case / self.path.name, "review", "candidate")
        audit.revision = 1
        audit.start("case", max_points=8, account="a" * 64)

        def revoke(_kind):
            with workspace.lock():
                (case / "2.json").write_text("{}", "utf8")
            return 2

        with patch.dict(os.environ, {ENV: audit.env(digest("prepared"))}), worker_flow(), \
                patch("desktop_backend.task_cost.quote", side_effect=revoke):
            with self.assertRaisesRegex(RequestError, "案卷已更新"):
                with paid_request("evidence_summary", str(uuid4()), before_send=lambda: self.fail("marked")):
                    self.fail("sent")
        budget = audit.replay()["budget"]
        self.assertEqual(budget["reservedPoints"], 0)
        self.assertEqual(budget["unknownRequests"], [])

    def test_case_limit_is_atomic_and_persists_across_jobs(self):
        audit = TaskAudit(self.path, "prepare", "candidate")
        audit.start("case", max_points=6, account="a" * 64)

        def send(_):
            with bind(audit.flow()):
                try:
                    with paid_request("document_parse", str(uuid4())):
                        return True
                except BudgetError as error:
                    self.assertEqual(error.reason, "CASE_BUDGET_EXCEEDED")
                    return False

        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sum(pool.map(send, range(12))), 3)
        audit.finish("completed")
        review = TaskAudit(self.path, "review", "candidate")
        review.start("case")
        with bind(review.flow()), self.assertRaisesRegex(BudgetError, "CASE_BUDGET_EXCEEDED"):
            with paid_request("evidence_summary", str(uuid4())):
                self.fail("sent beyond cap")
        review.finish("partial")
        self.assertEqual(review.replay()["budget"]["committedPoints"], 6)

    def test_verification_worker_commits_events_before_return_and_preserves_unknown_charge(self):
        audit = TaskAudit(self.path, "review", "candidate")
        audit.start("case", max_points=8, account="a" * 64)
        request = str(uuid4())

        def record(i):
            task = digest(["skill", i])
            for state in ("started", "completed"):
                flow.observer(RuntimeEvent(i, audit.run_id, task, "F9.verify", state, 1.0), ())

        with patch.dict(os.environ, {ENV: audit.env(digest("prepared"))}), worker_flow():
            flow = current()
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(record, range(24)))
            with audit.connect() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM attempts WHERE end_event IS NOT NULL").fetchone()[0], 24)
            with self.assertRaises(TimeoutError), paid_request("evidence_summary", request):
                self.assertEqual(audit.replay()["budget"]["reservedPoints"], 2)
                raise TimeoutError
            self.assertEqual(audit.replay()["budget"]["unknownRequests"], [request])

        audit.recover_abandoned()
        self.assertEqual(audit.replay()["state"], "interrupted")
        self.assertEqual(audit.replay()["budget"]["unknownRequests"], [request])
        self.assertEqual(len(audit.replay()["tasks"]), 25)

    def test_interrupted_gateway_checks_charge_before_admitting_more_requests(self):
        from evidence_harness.core.contracts import HarnessError

        for status in ("refunded", "completed", "unknown"):
            with self.subTest(status=status):
                folder = self.path.parent / status
                folder.mkdir()
                audit = TaskAudit(folder / self.path.name, "review", "candidate")
                audit.start("case", max_points=10, account="a" * 64)
                request = str(uuid4())
                error = HarnessError("NETWORK_ERROR")
                with bind(audit.flow()), patch("desktop_backend.task_cost._charge") as lookup:
                    if status == "unknown":
                        lookup.side_effect = RequestError("尚未结算")
                    else:
                        lookup.return_value = (status, 2)
                    with self.assertRaises(HarnessError), paid_request("evidence_summary", request, settle_interrupted=True):
                        raise error
                    lookup.assert_called_once_with(request, "evidence_summary", timeout=2, allow_legacy=False)
                    self.assertEqual(error.retryable, status == "refunded")
                    if status == "unknown":
                        with self.assertRaises(BudgetError), paid_request("evidence_summary", str(uuid4())):
                            self.fail("未知请求阻断后续发送")
                    else:
                        with paid_request("evidence_summary", str(uuid4())):
                            pass
                audit.finish("partial")
                budget = audit.replay()["budget"]
                self.assertEqual(budget["unknownRequests"], [request] if status == "unknown" else [])
                self.assertEqual(budget["reservedPoints"], 2 if status == "unknown" else 0)
                self.assertEqual(budget["committedPoints"], {"refunded": 2, "completed": 4, "unknown": 0}[status])

    def test_recovery_waits_for_service_and_authoritative_refund(self):
        from io import BytesIO
        from desktop_backend.task_cost import recovery_status

        for outcome in ("refunded", "completed"):
            with self.subTest(outcome=outcome):
                folder = self.path.parent / outcome
                folder.mkdir()
                audit = TaskAudit(folder / self.path.name, "review", "candidate")
                audit.start("case")
                with bind(audit.flow()), self.assertRaises(TimeoutError), paid_request("evidence_summary", str(uuid4())):
                    raise TimeoutError
                audit.finish("partial")
                with patch("desktop_backend.task_cost.gateway_origin", return_value="https://gateway.invalid"), \
                        patch("desktop_backend.task_cost.gateway_token", return_value="synthetic"), \
                        patch("desktop_backend.task_cost.build_opener") as opener, \
                        patch("desktop_backend.task_cost._charge") as charge:
                    send = opener.return_value.open
                    send.side_effect = OSError()
                    self.assertEqual(recovery_status(audit), "waiting")
                    charge.assert_not_called()
                    send.side_effect = lambda *args, **kwargs: BytesIO(b'{"chat":true}')
                    charge.side_effect = RequestError("未结算")
                    self.assertEqual(recovery_status(audit), "waiting")
                    charge.side_effect = None
                    charge.return_value = (outcome, 2)
                    self.assertEqual(recovery_status(audit), "ready" if outcome == "refunded" else "hold")
                    self.assertEqual(send.call_args.args[0].get_method(), "GET")
                    with patch("desktop_backend.task_cost.account_identity", return_value="b" * 64):
                        self.assertEqual(recovery_status(audit), "hold")

    def test_review_defers_refunds_until_finished_and_replays_only_settlement(self):
        from desktop_backend.task_cost import finish_review_refunds
        from evidence_harness.core.contracts import HarnessError

        run = uuid4()
        audit = TaskAudit(self.path, run.hex, "candidate")
        audit.start("case", max_points=10, account="a" * 64)
        failed = [str(uuid4()), str(uuid4())]
        with bind(audit.flow()), patch("desktop_backend.task_cost._charge", return_value=("refund_pending", 2)), \
                patch("desktop_backend.task_cost.gateway_origin", return_value="https://gateway.invalid"), \
                patch("desktop_backend.task_cost.gateway_token", return_value="synthetic"), \
                patch("desktop_backend.task_cost.finish_gateway_review") as finish:
            for kind, request in zip(("evidence_summary", "document_parse"), failed, strict=True):
                with self.assertRaises(HarnessError), paid_request(kind, request, settle_interrupted=True) as group:
                    self.assertEqual(group, str(run))
                    raise HarnessError("NETWORK_ERROR")
            with paid_request("case_reference", str(uuid4()), settle_interrupted=True):
                pass
            finish_review_refunds(audit)
            finish.assert_not_called()
            self.assertEqual(audit.replay()["budget"]["reservedPoints"], 4)
            audit.finish("partial")
            finish.side_effect = [OSError(), {"running": 1, "refunded": []}, {"running": 0, "refunded": failed}]
            finish_review_refunds(audit)
            finish_review_refunds(audit)
            self.assertEqual(audit.replay()["budget"]["reservedPoints"], 4)
            finish_review_refunds(audit)
            finish_review_refunds(audit)
            self.assertEqual(finish.call_count, 3)
            budget = audit.replay()["budget"]
            self.assertEqual(budget["unknownRequests"], [])
            self.assertEqual(budget["reservedPoints"], 0)
            self.assertEqual(budget["committedPoints"], 2)

    def test_verification_worker_skips_busy_mode_change_and_restores_write_timeout(self):
        audit = TaskAudit(self.path, "review", "candidate")
        audit.start("case")
        prepared = digest("prepared")
        from sqlite3 import Connection, connect

        class ReaderAwareConnection(Connection):
            def execute(self, sql, *args):
                if sql == "PRAGMA journal_mode=WAL":
                    observed.append(super().execute("PRAGMA busy_timeout").fetchone()[0])
                if sql == "BEGIN IMMEDIATE":
                    observed.append(super().execute("PRAGMA busy_timeout").fetchone()[0])
                return super().execute(sql, *args)

        observed = []
        with audit.connect() as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT state FROM runs").fetchall()
            with patch("desktop_backend.task_audit.sqlite3.connect", side_effect=lambda *args, **kw: connect(
                    *args, factory=ReaderAwareConnection, **kw)):
                with patch.dict(os.environ, {ENV: audit.env(prepared)}), worker_flow():
                    reader.rollback()
                    event = RuntimeEvent(1, audit.run_id, digest("task"), "F9.verify", "started", 1.0)
                    current().observer(event, (prepared,))
        self.assertEqual(observed, [0, 10000])
        audit.finish("cancelled")
        self.assertEqual(audit.replay()["tasks"][0]["state"], "cancelled")

    def test_cancelled_dispatch_preserves_reservation_and_blocks_retry(self):
        first = TaskAudit(self.path, "first", "candidate")
        first.start("case", max_points=10, account="a" * 64)
        request_id = str(uuid4())
        with bind(first.flow()), self.assertRaises(TimeoutError):
            with paid_request("case_reference", request_id):
                raise TimeoutError
        first.finish("cancelled")
        second = TaskAudit(self.path, "second", "compatibility")
        second.start("case")
        with bind(second.flow()), self.assertRaisesRegex(BudgetError, "MODEL_REQUEST_UNCONFIRMED"):
            with paid_request("evidence_summary", str(uuid4())):
                self.fail("unknown charge was retried")
        second.finish("failed")
        replay = first.replay()
        self.assertEqual(replay["budget"]["reservedPoints"], 2)
        self.assertEqual(replay["budget"]["unknownRequests"], [request_id])
        self.assertEqual(replay["budget"]["unknownAttempts"], [{"requestId": request_id, "runId": "first"}])
        self.assertEqual(replay["tasks"][0]["attempts"][0]["state"], "unknown")
        self.assertEqual(replay["state"], "cancelled")

    def test_only_reserved_batches_mark_dispatch_and_refund_unblocks_resume(self):
        from document_review.run_local import DispatchGuard

        audit = TaskAudit(self.path, "first", "candidate")
        audit.start("case", max_points=2, account="a" * 64)
        identity = {"runId": audit.run_id, "allowOnline": True}
        path = self.path.parent / "first.json"
        guard = DispatchGuard(path, identity, {}, {}, audit=audit, defer_until_send=True)
        batches = [digest("first"), digest("second")]
        for number, batch in enumerate(batches, 1):
            guard.begin(number, [f"b{number}"], batch)
            audit.observe(RuntimeEvent(number, audit.run_id, batch, "D7", "started", 1.0), ())
        request = str(uuid4())
        with bind(audit.flow(), batches[0]), self.assertRaises(TimeoutError):
            with paid_request("evidence_summary", request,
                              before_send=lambda: guard.before_send({"items": [{"fragment_id": "b1"}]})):
                with bind(audit.flow(), batches[1]), self.assertRaisesRegex(BudgetError, "CASE_BUDGET_EXCEEDED"):
                    with paid_request("evidence_summary", str(uuid4()),
                                      before_send=lambda: guard.before_send({"items": [{"fragment_id": "b2"}]})):
                        self.fail("sent beyond cap")
                raise TimeoutError
        audit.finish("cancelled")
        marker, = self.path.parent.glob("*.pending")
        self.assertEqual(json.loads(marker.read_text("utf8"))["fragments"], ["b1"])
        resumed = TaskAudit(self.path, "second", "candidate")
        resumed.start("case")
        with self.assertRaisesRegex(ValueError, "MODEL_REQUEST_UNCONFIRMED"):
            DispatchGuard(path, identity, {}, {}, audit=resumed)
        with patch("desktop_backend.task_cost._charge", return_value=("refunded", 2)):
            reconcile(audit, request)
        DispatchGuard(path, identity, {}, {}, audit=resumed)
        self.assertFalse(marker.exists())
        resumed.finish("completed")

    def test_claim_pending_requires_same_account_refund_after_restart(self):
        from desktop_backend.preparation import check_claim_requests
        from document_review.claim_batches import ClaimBatchCache

        folder = self.path.parent / "claim-batches" / digest("old")
        folder.mkdir(parents=True)
        cache = ClaimBatchCache(folder, {"gateway": True})
        key = cache.key("D3", {})
        marker = folder / (key + ".pending")
        first = TaskAudit(self.path, "first", "candidate")
        first.start("case")

        def send():
            from document_review.claim_batches import gateway_request_id
            with paid_request("evidence_summary", gateway_request_id.get()):
                raise TimeoutError

        with bind(first.flow()), self.assertRaises(TimeoutError):
            cache.evaluate("D3", {}, send, int, True)
        first.finish("failed")
        request = json.loads(marker.read_text("utf8"))["request_id"]
        resumed = TaskAudit(self.path, "second", "candidate")
        resumed.start("case")
        other = folder.parent / digest("new")
        other.mkdir()
        with self.assertRaises(RequestError):
            check_claim_requests(other, resumed)
        with patch("desktop_backend.task_cost._charge", return_value=("refunded", 2)):
            reconcile(first, request)
        with patch("desktop_backend.task_cost.account_identity", return_value="b" * 64):
            with self.assertRaises(RequestError):
                check_claim_requests(other, resumed)
        self.assertTrue(marker.exists())
        check_claim_requests(folder, resumed)
        self.assertFalse(marker.exists())
        self.assertEqual(cache.evaluate("D3", {}, lambda: 7, int, True), 7)

    def test_claim_pending_keeps_charged_request_without_result(self):
        from desktop_backend.preparation import check_claim_requests

        first = TaskAudit(self.path, "first", "candidate")
        first.start("case")
        request = str(uuid4())
        with bind(first.flow()), self.assertRaises(TimeoutError):
            with paid_request("evidence_summary", request):
                raise TimeoutError
        first.finish("failed")
        with patch("desktop_backend.task_cost._charge", return_value=("completed", 2)):
            reconcile(first, request)
        folder = self.path.parent / "claim-batches" / digest("old")
        folder.mkdir(parents=True)
        key = digest("batch")
        marker = folder / (key + ".pending")
        marker.write_text(json.dumps({"key": key, "request_id": request}), "utf8")
        with self.assertRaises(RequestError):
            check_claim_requests(folder.parent / digest("new"), first)
        self.assertTrue(marker.exists())

    def test_failed_dispatch_marker_releases_reservation_without_sending(self):
        audit = TaskAudit(self.path, "first", "candidate")
        audit.start("case", max_points=2, account="a" * 64)

        def failed_marker():
            self.assertEqual(audit.replay()["budget"]["reservedPoints"], 2)
            raise OSError("cannot save marker")

        with bind(audit.flow()), self.assertRaisesRegex(OSError, "cannot save marker"):
            with paid_request("evidence_summary", str(uuid4()), before_send=failed_marker):
                self.fail("sent without marker")
        audit.finish("failed")
        replay = audit.replay()
        self.assertEqual(replay["tasks"][0]["attempts"][0]["state"], "not_sent")
        self.assertEqual(replay["budget"]["reservedPoints"], 0)
        self.assertEqual(replay["budget"]["unknownRequests"], [])

    def test_legacy_gateway_requires_exact_refund_pair_and_missing_route(self):
        from io import BytesIO
        from urllib.error import HTTPError
        from desktop_backend.task_cost import _charge

        request = str(uuid4())
        path = "/api/ai/requests/" + request + "/charge"
        kind = "evidence_summary"
        debit = {"id": "one", "operationKey": "ai:" + request, "entryType": "consume",
                 "actionType": kind, "delta": -2}
        refund = {"id": "two", "operationKey": "ai-refund:" + request, "entryType": "refund",
                  "actionType": kind, "delta": 2}

        def response(data):
            return BytesIO(json.dumps(data).encode())

        def missing_route():
            return HTTPError(path, 404, "missing", {}, response(
                {"success": False, "error": {"message": "Route not found: GET " + path}}))

        with patch("desktop_backend.task_cost.gateway_origin", return_value="https://gateway.invalid"), \
                patch("desktop_backend.task_cost.gateway_token", return_value="synthetic"), \
                patch("desktop_backend.task_cost.build_opener") as opener:
            send = opener.return_value.open
            for items in ([debit], [debit, refund, refund], [debit, refund | {"delta": 1}],
                          [debit, refund | {"actionType": "case_reference"}],
                          [debit, refund | {"operationKey": "ai-refund:" + str(uuid4())}]):
                send.side_effect = [missing_route(), response({"success": True, "data": {"items": items}})]
                with self.assertRaises(RequestError):
                    _charge(request, kind)
            send.side_effect = [missing_route(), response({"success": True, "data": {"items": [refund, debit]}})]
            self.assertEqual(_charge(request, kind), ("refunded", 2))
            self.assertEqual(send.call_args.args[0].full_url, "https://gateway.invalid/api/account/point-ledger")
            send.reset_mock()
            send.side_effect = HTTPError(path, 404, "missing", {}, response(
                {"success": False, "error": {"code": "AI_CHARGE_UNAVAILABLE"}}))
            with self.assertRaises(RequestError):
                _charge(request, kind)
            self.assertEqual(send.call_count, 1)

    def test_unknown_charge_requires_matching_authoritative_settlement_after_restart(self):
        from io import BytesIO
        for status, committed in (("refunded", 0), ("succeeded", 3)):
            with self.subTest(status=status):
                path = self.path.parent / status / self.path.name
                path.parent.mkdir()
                first = TaskAudit(path, "first", "candidate")
                first.start("case", max_points=4, account="a" * 64)
                request_id = str(uuid4())
                with bind(first.flow()), self.assertRaises(TimeoutError):
                    with paid_request("document_parse", request_id):
                        raise TimeoutError
                first.finish("failed")
                restarted = TaskAudit(path, "first", "compatibility")
                self.assertEqual(refunded_ocr_requests(path), set())
                reply = {"requestId": request_id, "points": 3, "status": status, "actionType": "document_parse"}
                with patch("desktop_backend.task_cost.gateway_origin", return_value="https://gateway.invalid"), \
                        patch("desktop_backend.task_cost.gateway_token", return_value="synthetic"), \
                        patch("desktop_backend.task_cost.build_opener") as opener:
                    send = opener.return_value.open
                    with patch("desktop_backend.task_cost.account_identity", return_value="b" * 64):
                        with self.assertRaises(RequestError):
                            reconcile(restarted, request_id)
                    send.assert_not_called()
                    for invalid in ({"requestId": str(uuid4())}, {"status": "refund_pending"},
                                    {"actionType": "case_reference"}, {"points": True}):
                        send.return_value = BytesIO(json.dumps(reply | invalid).encode())
                        with self.assertRaises(RequestError):
                            reconcile(restarted, request_id)
                        self.assertEqual(restarted.replay()["budget"]["reservedPoints"], 2)
                    send.side_effect = lambda *args, **kwargs: BytesIO(json.dumps(reply).encode())
                    with ThreadPoolExecutor(2) as pool:
                        results = list(pool.map(lambda _: reconcile(restarted, request_id), range(2)))
                    self.assertEqual(results[0], results[1])
                    self.assertEqual(send.call_args.args[0].get_method(), "GET")
                replay = restarted.replay()
                self.assertEqual(replay["budget"]["unknownRequests"], [])
                self.assertEqual(replay["budget"]["reservedPoints"], 0)
                self.assertEqual(replay["budget"]["committedPoints"], committed)
                self.assertEqual(refunded_ocr_requests(path), {request_id} if status == "refunded" else set())
                with patch("desktop_backend.task_cost.account_identity", return_value="b" * 64):
                    self.assertEqual(refunded_ocr_requests(path), set())
                events = replay["tasks"][0]["events"]
                self.assertEqual([event[1] for event in events], ["started", "unknown", results[0]["state"]])
                second = TaskAudit(path, "second", "compatibility")
                second.start("case")
                with bind(second.flow()):
                    with self.assertRaisesRegex(BudgetError, "MODEL_REQUEST_UNCONFIRMED"):
                        with paid_request("document_parse", request_id):
                            self.fail("original request reissued")
                    if committed:
                        with self.assertRaisesRegex(BudgetError, "CASE_BUDGET_EXCEEDED"):
                            with paid_request("document_parse", str(uuid4())):
                                self.fail("exceeded budget")
                    else:
                        with paid_request("document_parse", str(uuid4())):
                            pass
                second.finish("completed")

    def test_published_unsent_batch_requires_proof_and_matching_owner(self):
        from document_review.run_local import DispatchGuard

        first = TaskAudit(self.path, "first", "candidate")
        first.start("case")
        identity = {"runId": first.run_id, "revision": 3, "allowOnline": True}
        dependencies = {"runtime_sha256": digest("runtime"), "snapshot": {}, "scope": {}}
        path = self.path.parent / "first.json"
        guard = DispatchGuard(path, identity, dependencies, {}, audit=first)
        batch = digest("batch")
        guard.begin(1, ["b1"], batch)
        first.observe(RuntimeEvent(1, first.run_id, batch, "D7", "started", 1), ())
        for action, state in [("F7.evaluate", "not_sent"), ("F8.resolve", "completed")]:
            for step in ["started", state]:
                first.observe(RuntimeEvent(2, first.run_id, digest(action), action, step, 2), (batch,))
        first.observe(RuntimeEvent(3, first.run_id, batch, "D7", "completed", 3), ())
        with bind(first.flow(), digest("another")), paid_request("evidence_summary", str(uuid4())):
            pass
        first.finish("partial")
        prior = {"run_id": first.run_id, "revision": 3, "dependencies": dependencies,
                 "receipt": {"batches": [{"fragment_ids": ["b1"]}]}}
        second = TaskAudit(self.path, "second", "candidate")
        second.start("case")
        retry = {**identity, "revision": 4, "runId": second.run_id}
        def resume():
            DispatchGuard(path, retry, dependencies, {}, audit=second, prior=prior)

        with patch("desktop_backend.task_cost.account_identity", return_value="b" * 64):
            with self.assertRaisesRegex(ValueError, "MODEL_REQUEST_UNCONFIRMED"):
                resume()
        for state in ("failed", "started", "completed", "unknown"):
            with first.connect() as db, db:
                db.execute("UPDATE events SET state=? WHERE action='F7.evaluate' AND sequence IN "
                           "(SELECT end_event FROM attempts)", (state,))
            with self.assertRaisesRegex(ValueError, "MODEL_REQUEST_UNCONFIRMED"):
                resume()
        with first.connect() as db, db:
            db.execute("UPDATE events SET state='not_sent' WHERE action='F7.evaluate' AND sequence IN "
                       "(SELECT end_event FROM attempts)")
        resume()
        self.assertFalse(list(path.parent.glob("*.pending")))
        second.finish("completed")

    def test_pending_refund_is_reserved_but_does_not_block_another_run(self):
        from desktop_backend.task_cost import claim_request_retryable, finish_review_refunds
        from evidence_harness.core.contracts import HarnessError

        first = TaskAudit(self.path, uuid4().hex, "candidate")
        first.start("case", max_points=4, account="a" * 64)
        request = str(uuid4())
        with bind(first.flow()), patch("desktop_backend.task_cost._charge", return_value=("refund_pending", 2)):
            with self.assertRaises(HarnessError), paid_request("evidence_summary", request, settle_interrupted=True):
                raise HarnessError("NETWORK_ERROR")
        first.finish("partial")
        with patch("desktop_backend.task_cost.gateway_origin"), patch("desktop_backend.task_cost.gateway_token"), \
                patch("desktop_backend.task_cost.finish_gateway_review", side_effect=OSError):
            finish_review_refunds(first)
        second = TaskAudit(self.path, uuid4().hex, "candidate")
        second.start("case", max_points=4, account="a" * 64)
        self.assertTrue(claim_request_retryable(second, request))
        budget = first.replay()["budget"]
        self.assertEqual((budget["unknownRequests"], budget["pendingRefunds"], budget["reservedPoints"]), ([], 1, 2))
        with bind(second.flow()):
            with self.assertRaisesRegex(BudgetError, "MODEL_REQUEST_UNCONFIRMED"), paid_request("evidence_summary", request):
                self.fail("request id reused")
            with paid_request("evidence_summary", str(uuid4()), settle_interrupted=True):
                pass
            with self.assertRaisesRegex(BudgetError, "CASE_BUDGET_EXCEEDED"), paid_request("evidence_summary", str(uuid4())):
                self.fail("unsettled refund cannot be spent twice")
        second.finish("completed")

    def test_unknown_model_request_isolated_to_original_batch(self):
        audit = TaskAudit(self.path, uuid4().hex, "candidate")
        audit.start("case")
        first, second = digest("first"), digest("second")
        for batch in (first, second):
            audit.observe(RuntimeEvent(1, audit.run_id, batch, "D7", "started", 1), ())
        with bind(audit.flow(), first), self.assertRaises(TimeoutError), paid_request("evidence_summary", str(uuid4())):
            raise TimeoutError
        with patch("desktop_backend.task_cost.sleep"):
            for batch in (first, digest("missing"), None):
                with bind(audit.flow(), batch), self.assertRaisesRegex(BudgetError, "MODEL_REQUEST_UNCONFIRMED"):
                    with paid_request("evidence_summary", str(uuid4()), settle_interrupted=True):
                        self.fail("unverified batch sent")
            with bind(audit.flow(), second), paid_request("evidence_summary", str(uuid4()), settle_interrupted=True):
                pass
        audit.finish("partial")
        self.assertEqual(len(audit.replay()["budget"]["unknownRequests"]), 1)

    def test_delayed_charge_response_only_retries_status_lookup(self):
        from evidence_harness.core.contracts import HarnessError

        audit = TaskAudit(self.path, uuid4().hex, "candidate")
        audit.start("case")
        request, sends = str(uuid4()), []
        with bind(audit.flow()), patch("desktop_backend.task_cost.sleep"), patch(
                "desktop_backend.task_cost._charge", side_effect=[RequestError("未结算"), ("completed", 2)]) as lookup:
            with self.assertRaises(HarnessError), paid_request("evidence_summary", request, settle_interrupted=True):
                sends.append(request)
                raise HarnessError("MODEL_OUTPUT_INCOMPLETE")
            self.assertEqual([call.args[0] for call in lookup.call_args_list], [request, request])
            self.assertEqual(sends, [request])
            with paid_request("evidence_summary", str(uuid4()), settle_interrupted=True):
                pass
        audit.finish("partial")
        self.assertEqual(audit.replay()["budget"]["unknownRequests"], [])

    def test_settled_group_refund_without_quote_allows_only_original_account(self):
        from desktop_backend.task_cost import claim_request_retryable, finish_review_refunds

        first = TaskAudit(self.path, uuid4().hex, "candidate")
        first.start("case")
        request = str(uuid4())
        with bind(first.flow()), patch("desktop_backend.task_cost._charge", return_value=("refund_pending", None)):
            with self.assertRaises(TimeoutError), paid_request("evidence_summary", request, settle_interrupted=True):
                raise TimeoutError
        first.finish("partial")
        self.assertFalse(claim_request_retryable(first, request))
        with patch("desktop_backend.task_cost.finish_gateway_review",
                   return_value={"running": 0, "refunded": [request]}), \
                patch("desktop_backend.task_cost.gateway_origin"), patch("desktop_backend.task_cost.gateway_token"):
            finish_review_refunds(first)
        with patch("desktop_backend.task_cost.account_identity", return_value="b" * 64):
            self.assertFalse(claim_request_retryable(first, request))
        self.assertTrue(claim_request_retryable(first, request))
        with first.connect() as db, db:
            db.execute("UPDATE review_refunds SET settled=0")
        self.assertFalse(claim_request_retryable(first, request))

    def test_retry_incomplete_uses_original_full_batch_identity(self):
        from document_review.run_local import DispatchGuard

        first = TaskAudit(self.path, "first", "candidate")
        first.start("case")
        identity = {"runId": first.run_id, "revision": 3, "allowOnline": True, "forceFull": True}
        dependencies = {"runtime_sha256": digest("runtime"), "snapshot": {}, "scope": {}}
        path = self.path.parent / "first.json"
        batch = digest("batch")
        guard = DispatchGuard(path, identity, dependencies, {}, audit=first)
        guard.begin(1, ["b1"], batch)
        first.observe(RuntimeEvent(1, first.run_id, batch, "D7", "started", 1.0), ())
        with bind(first.flow(), batch), paid_request("evidence_summary", str(uuid4())):
            pass
        first.observe(RuntimeEvent(2, first.run_id, batch, "D7", "completed", 2.0), ())
        first.finish("partial")

        prior = {"run_id": first.run_id, "revision": 3, "dependencies": dependencies,
                 "receipt": {"batches": [{"fragment_ids": ["b1"]}], "reuse": {"reasons": {"b1": "FORCE_FULL"}}}}
        second = TaskAudit(self.path, "second", "candidate")
        second.start("case")
        retry = {**identity, "runId": second.run_id, "revision": 4, "forceFull": False}
        with patch("desktop_backend.task_cost.account_identity", return_value="b" * 64):
            with self.assertRaisesRegex(ValueError, "MODEL_REQUEST_UNCONFIRMED"):
                DispatchGuard(path, retry, dependencies, {}, audit=second, prior=prior)
        DispatchGuard(path, retry, dependencies, {}, audit=second, prior=prior)
        self.assertFalse(list(path.parent.glob("*.pending")))
        second.finish("completed")

    def test_consecutive_partial_retries_validate_legacy_dispatch_profile(self):
        from document_review.run_local import DispatchGuard
        from evidence_harness.verification.case_review import fingerprint

        first = TaskAudit(self.path, "first", "candidate")
        first.start("case")
        identity = {"runId": first.run_id, "revision": 3, "allowOnline": True, "forceFull": False}
        deps = {"snapshot": {}, "scope": {}, "materials": {}, "projection_sha256": None,
                "runtime_sha256": digest("runtime"), "profile_sha256": digest("old")}
        path = self.path.parent / "first.json"
        batch = digest("batch")
        guard = DispatchGuard(path, identity, deps, {}, audit=first)
        guard.begin(1, ["b7"], batch)
        first.observe(RuntimeEvent(1, first.run_id, batch, "D7", "started", 1.0), ())
        with bind(first.flow(), batch), paid_request("evidence_summary", str(uuid4())):
            pass
        first.observe(RuntimeEvent(2, first.run_id, batch, "D7", "completed", 2.0), ())
        first.finish("partial")

        receipt = {"document": {"sha256": digest("draft")}, "batches": [{"fragment_ids": ["b7"]}],
                   "reuse": {"source_run_id": "source"}}
        source = {"run_id": "source", "status": "PARTIAL", "receipt": receipt,
                  "receipt_sha256": fingerprint(receipt), "dependencies": deps}
        prior = {"run_id": first.run_id, "revision": 3, "receipt": receipt,
                 "dependencies": {**deps, "profile_sha256": digest("saved")}}
        second = TaskAudit(self.path, "second", "candidate")
        second.start("case")
        retry = {**identity, "runId": second.run_id, "revision": 4}
        current = {**deps, "profile_sha256": digest("current")}
        source_path = path.with_name("source.json")
        source_path.write_text(json.dumps({**source, "receipt_sha256": digest("invalid")}))
        with self.assertRaisesRegex(ValueError, "MODEL_REQUEST_UNCONFIRMED"):
            DispatchGuard(path, retry, current, {}, audit=second, prior=prior)
        source_path.write_text(json.dumps(source))
        DispatchGuard(path, retry, current, {}, audit=second, prior=prior)
        self.assertFalse(list(path.parent.glob("*.pending")))
        second.finish("completed")

    def test_dispatch_marker_requires_all_requests_in_the_same_batch_to_be_refunded(self):
        from contextlib import ExitStack
        from document_review.run_local import DispatchGuard

        first = TaskAudit(self.path, "first", "candidate")
        first.start("case", max_points=8, account="a" * 64)
        identity = {"runId": first.run_id, "allowOnline": True}
        marker = self.path.parent / "first.json"
        guard = DispatchGuard(marker, identity, {}, {}, audit=first)
        batch = digest("batch")
        other = digest("other")
        guard.begin(1, ["b1"], batch)
        guard.begin(2, ["b2"], other)
        first.observe(RuntimeEvent(1, first.run_id, batch, "D7", "started", 1.0), ())
        first.observe(RuntimeEvent(2, first.run_id, other, "D7", "started", 1.0), ())
        requests = [str(uuid4()) for _ in range(3)]
        with self.assertRaises(TimeoutError), ExitStack() as in_flight:
            for parent, request in zip((batch, batch, other), requests, strict=True):
                with bind(first.flow(), parent):
                    in_flight.enter_context(paid_request("evidence_summary", request))
            raise TimeoutError
        first.finish("partial")
        second = TaskAudit(self.path, "second", "candidate")
        second.start("case")
        with patch("desktop_backend.task_cost._charge", return_value=("refunded", 2)):
            reconcile(first, requests[0])
            reconcile(first, requests[2])
            with self.assertRaisesRegex(ValueError, "MODEL_REQUEST_UNCONFIRMED"):
                DispatchGuard(marker, identity, {}, {}, audit=second)
            reconcile(first, requests[1])
        with patch("desktop_backend.task_cost.account_identity", return_value="b" * 64):
            with self.assertRaisesRegex(ValueError, "MODEL_REQUEST_UNCONFIRMED"):
                DispatchGuard(marker, identity, {}, {}, audit=second)
        DispatchGuard(marker, identity, {}, {}, audit=second)
        self.assertFalse(list(marker.parent.glob("*.pending")))
        second.finish("completed")

    def test_final_publication_is_distinct_from_resumable_partial_output(self):
        for state in ("partial", "completed"):
            audit = TaskAudit(self.path, state, "candidate")
            audit.start("case")
            audit.flow().checkpoint("D7.publish", "result", state)
            audit.finish("interrupted")
            published = audit.published("D7.publish", state)
            self.assertIsNotNone(published)
            self.assertEqual(audit.published("D7.publish", state, include_partial=False),
                             published if state == "completed" else None)

    def test_cross_process_dependencies_and_resume_are_bound_to_actual_batches(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "task-audit-v1.sqlite"
        first = TaskAudit(path, "first", "candidate")
        first.start({"secret": "sensitive"})
        flow = first.flow()
        flow.task("D6", digest("sensitive"), lambda: None, after=())
        with patch.dict(os.environ, {ENV: first.env(flow.prepared)}), worker_flow():
            worker = current()
            proof = worker.restored("F6.prove", "source", after=("D6",))
            worker.verified_inputs({"a": proof})
            requests = [{"items": [{"fragment_id": key}]} for key in ("a", "b")]

            def execute(value, inputs):
                payload = next(item for item in requests if digest(item) == value)
                observer = worker.batch_observer(payload)
                for seq, state in enumerate(("started", "completed"), 1):
                    observer(RuntimeEvent(seq, "skill", value, "S1.batch", state, 1.0))

            graph = worker.graph({"D7": execute}, after=("D6",))
            graph.run({str(key): worker.batch_spec(item) for key, item in enumerate(requests)},
                      on_result=lambda key, result: worker.accepted_result(graph.identities[key]))
            worker.checkpoint("D7.checkpoint", "sensitive", "partial")
        resumed = TaskAudit(path, "second", "candidate")
        resumed.start({"secret": "sensitive"})
        previous = resumed.resume("first")
        resumed.flow().checkpoint("D7.resume", "first", "completed", previous=previous)
        resumed.finish("completed")
        with resumed.connect() as db:
            events = list(db.execute("SELECT task_id,action,state,dependencies FROM events"))
            self.assertNotIn("sensitive", repr(events))
            self.assertEqual(dict(db.execute("SELECT run_id,state FROM runs")),
                             {"first": "interrupted", "second": "completed"})
            batches = {key: json.loads(deps) for key, action, state, deps in events
                       if action == "D7" and state == "completed"}
            self.assertEqual(batches[graph.identities["0"]], [flow.prepared, proof])
            self.assertEqual(batches[graph.identities["1"]], [flow.prepared])
            self.assertCountEqual([json.loads(deps)[0] for _, action, state, deps in events
                                   if action == "S1.batch" and state == "started"],
                                  batches.keys())
            self.assertEqual(json.loads(events[-1][-1]), [previous])
        replay = first.replay()
        self.assertEqual(replay["runEvents"], ["running", "interrupted"])
        self.assertEqual(sum(len(task["attempts"]) for task in replay["tasks"]), 5)
        self.assertEqual(replay, first.replay())
