import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from desktop_backend.files import RequestError
from desktop_backend.review import ReviewProgress, Reviews
from desktop_backend.review_history import ReviewHistory
from desktop_backend.workspace import Workspace
from document_review.decomposition import fingerprint


WORD_FIXTURE = (Path(__file__).resolve().parents[2] / "law-view/public/fixtures/claim.docx").read_bytes()


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        staging = self.root / "staging"
        staging.mkdir()
        self.workspace = Workspace(self.root / "workspace-v1", staging)
        (staging / "input-1.bin").write_bytes(b"synthetic only")
        self.sha = self.workspace.handle({"op": "storeWorkspaceBlob", "caseId": "case-1", "file": "input-1.bin"})
        self.case = {"schemaVersion": 1, "id": "case-1", "name": "sample fixture",
                     "documents": [{"id": "doc-1", "items": [], "file": {"hash": self.sha, "name": "draft.docx"}}],
                     "materials": [{"id": "material-1", "file": {"hash": self.sha, "name": "source.docx"}}]}
        self.save(0, self.case)
        self.history = ReviewHistory(self.workspace)

    def save(self, revision, snapshot):
        return self.workspace.handle({"op": "saveDocumentProjection", "caseId": "case-1", "revision": revision, "snapshot": snapshot})

    def test_export_rejects_unchecked_supplements_and_changed_specialty_projection(self):
        from desktop_backend.claim_operations import pending_supplements, supplement_binding

        downloads = self.root / "downloads"
        downloads.mkdir()
        material = self.case["materials"][0] | {"status": "ready", "parseRevision": 1, "regions": [{"text": "凭证"}]}
        task = {"id": "task", "documentId": "doc-1", "affectedDocuments": ["doc-1"], "attachments": ["material-1"],
                "requirement": "补齐凭证", "anchors": [], "history": [], "checked": {}}
        case = self.case | {"materials": [material], "supplementTasks": [task]}
        self.save(1, case)
        receipt = self.receipt(2) | {"case_review": {"calculations": [{"id": "loan", "status": "SUPPORTED"}]},
                                   "specialty_configuration": [{"id": "loan", "state": "BOUND"}]}
        with self.workspace.lock():
            sources = {"material-1": {"sha256": self.sha, "document_version": "1"}}
            self.history.save("case-1", "doc-1", 2, "run-1", receipt, self.dependency(), sources)
            self.history.save("case-1", "doc-1", 2, "run-other", receipt, self.dependency(), {})
            self.history.save("case-1", "doc-1", 2, "run-partial",
                              receipt | {"summary": {"complete": False}}, self.dependency(), sources)
        projected = {"historyRunId": "run-1", "caseReview": receipt["case_review"],
                     "specialtyConfiguration": receipt["specialty_configuration"]}
        snapshot = case | {"harnessReceipts": {"doc-1": projected}}
        self.save(2, snapshot)
        request = {"name": "报告.docx", "file": "word-1.bin",
                   "guard": {"caseId": "case-1", "revision": 3, "reviews": {"run-1": []}}}
        (self.workspace.staging / request["file"]).write_bytes(WORD_FIXTURE)
        with self.assertRaisesRegex(RequestError, "补证材料尚待定向重核"):
            self.history.publish_word(request, downloads)
        task["checked"]["doc-1"] = {"binding": supplement_binding(snapshot, task)}
        self.assertEqual(pending_supplements(snapshot, case["documents"][0], projected), [task])
        for run_id, reason in (("missing", "历史不存在"), ("run-other", "补证重核回执"),
                               ("run-partial", "补证重核回执")):
            with self.subTest(run_id=run_id):
                task["checked"]["doc-1"] = {"binding": supplement_binding(snapshot, task), "runId": run_id}
                request["guard"]["revision"] = self.save(request["guard"]["revision"], snapshot)
                with self.assertRaisesRegex(RequestError, reason):
                    self.history.publish_word(request, downloads)
                self.assertFalse(list(downloads.iterdir()))
        task["checked"]["doc-1"] = {"binding": supplement_binding(snapshot, task), "runId": "run-1"}
        snapshot["harnessReceipts"]["doc-1"] = projected | {"caseReview": {"calculations": []}}
        request["guard"]["revision"] = self.save(request["guard"]["revision"], snapshot)
        with self.assertRaisesRegex(RequestError, "专项结果"):
            self.history.publish_word(request, downloads)
        self.assertFalse(list(downloads.iterdir()))
        snapshot["harnessReceipts"]["doc-1"] = projected
        revision = request["guard"]["revision"]
        self.history.save("case-1", "doc-1", revision, "run-2",
                          self.receipt(revision) | {"case_review": receipt["case_review"],
                                                    "specialty_configuration": receipt["specialty_configuration"]},
                          self.dependency(), sources)
        snapshot["harnessReceipts"]["doc-1"] = projected | {"historyRunId": "run-2"}
        request["guard"].update(revision=self.save(revision, snapshot), reviews={"run-2": []})
        self.assertTrue(Path(self.history.publish_word(request, downloads)).is_file())

    def test_export_blocks_stale_or_incomplete_guard_and_serializes_publication(self):
        from desktop_backend.review_history import publish
        downloads = self.root / "downloads"
        downloads.mkdir()
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 1, "run-1", self.receipt(), self.dependency(), {})
        snapshot = self.case | {"harnessReceipts": {"doc-1": {"historyRunId": "run-1"}}}
        self.save(1, snapshot)
        request = {"name": "报告.docx", "file": "word-1.bin",
                   "guard": {"caseId": "case-1", "revision": 2, "reviews": {"run-1": []}}}
        (self.workspace.staging / request["file"]).write_bytes(WORD_FIXTURE)
        for invalid in ({"name": "../报告.docx"}, {"file": "input-1.bin"},
                        {"guard": request["guard"] | {"reviews": {}}},
                        {"guard": request["guard"] | {"reviews": {"run-1": [{"decision_id": "stale"}]}}}):
            with self.assertRaises(RequestError):
                self.history.publish_word(request | invalid, downloads)
        self.assertFalse(list(downloads.iterdir()))
        original = self.history.publish_word(request, downloads)
        self.assertEqual(Path(original).read_bytes(), WORD_FIXTURE)
        started, release, competing = Event(), Event(), Event()

        def paused_publish(path, data):
            started.set()
            self.assertTrue(release.wait(5))
            publish(path, data)

        def change():
            competing.set()
            return self.save(2, snapshot | {"name": "updated"})

        with patch("desktop_backend.review_history.publish", side_effect=paused_publish):
            with ThreadPoolExecutor(max_workers=2) as pool:
                exporting = pool.submit(self.history.publish_word, request, downloads)
                try:
                    self.assertTrue(started.wait(5))
                    modifying = pool.submit(change)
                    self.assertTrue(competing.wait(5))
                    self.assertFalse(modifying.done())
                finally:
                    release.set()
                self.assertEqual(Path(exporting.result()).name, "报告 (1).docx")
                self.assertEqual(modifying.result(), 3)
        with self.assertRaisesRegex(RequestError, "案卷在导出期间已更新"):
            self.history.publish_word(request, downloads)
        self.assertEqual(len(list(downloads.iterdir())), 2)
        legacy = self.case | {"harnessReceipts": {"doc-1": {"document": {"sha256": self.sha}}}}
        self.save(3, legacy)
        legacy_request = request | {"guard": {"caseId": "case-1", "revision": 4, "reviews": {}}}
        self.assertEqual(Path(self.history.publish_word(legacy_request, downloads)).name, "报告 (2).docx")

    def test_review_and_export_require_registered_original_bytes(self):
        source = self.workspace.staging / "input-2.bin"
        source.write_bytes(b"material")
        material = self.workspace.handle({"op": "storeWorkspaceBlob", "caseId": "case-1", "file": source.name})
        snapshot = self.case | {"materials": [{"id": "material-1", "file": {"hash": material, "name": "source.docx"}}]}
        self.save(1, snapshot)
        self.history.save("case-1", "doc-1", 2, "run-1", self.receipt(2), self.dependency(),
                          {"material-1": {"sha256": material, "document_version": "1"}})
        self.save(2, snapshot | {"harnessReceipts": {"doc-1": {"historyRunId": "run-1"}}})
        downloads = self.root / "downloads"
        downloads.mkdir()
        request = {"name": "报告.docx", "file": "word-1.bin",
                   "guard": {"caseId": "case-1", "revision": 3, "reviews": {"run-1": []}}}
        (self.workspace.staging / request["file"]).write_bytes(WORD_FIXTURE)
        decision = {"checkId": "payment", "decision": "CONFIRMED", "reviewer": "测试", "reason": "核对原件"}
        for value in (material, self.sha):
            path = self.workspace.root / "blobs" / value
            original = path.read_bytes()
            for content in (None, b"corrupt"):
                with self.subTest(value=value, content=content):
                    if content is None:
                        path.unlink()
                    else:
                        path.write_bytes(content)
                    self.assertEqual(self.history.read("case-1", "run-1")["status"], "COMPLETE")
                    with self.assertRaisesRegex(RequestError, "原件缺失或损坏"):
                        self.history.append_decision("case-1", "run-1", decision)
                    with self.assertRaisesRegex(RequestError, "原件缺失或损坏"):
                        self.history.publish_word(request, downloads)
                    self.assertFalse(list(downloads.iterdir()))
                    self.assertFalse(self.history.decisions("case-1", "run-1"))
            path.write_bytes(original)
        self.assertTrue(Path(self.history.publish_word(request, downloads)).is_file())

    def test_native_export_and_check_reject_stale_inputs_even_with_current_revision(self):
        downloads = self.root / "downloads"
        downloads.mkdir()
        (self.workspace.staging / "word-1.bin").write_bytes(WORD_FIXTURE)
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 1, "run-1", self.receipt(), self.dependency(), {})
        current = self.case | {"harnessReceipts": {"doc-1": {"historyRunId": "run-1"}}}
        self.save(1, current)
        changed = current | {"materials": [current["materials"][0] | {"evidenceScope": "exclude"}]}
        self.save(2, changed)
        request = {"name": "报告.docx", "file": "word-1.bin",
                   "guard": {"caseId": "case-1", "revision": 3, "reviews": {"run-1": []}}}
        with self.assertRaises(RequestError):
            self.history.publish_word(request, downloads)
        self.assertFalse(list(downloads.iterdir()))
        with self.workspace.lock():
            with self.assertRaises(RequestError):
                self.history.append_decision("case-1", "run-1", {"checkId": "payment", "decision": "CONFIRMED",
                                                                 "reviewer": "复核人", "reason": "已读材料"})
            self.assertEqual(self.history.read("case-1", "run-1")["status"], "COMPLETE")
        self.save(3, current | {"name": "另一个案卷名称"})
        request["guard"]["revision"] = 4
        self.assertTrue(Path(self.history.publish_word(request, downloads)).is_file())

    def test_unsettled_request_stops_online_review_before_replacing_the_receipt(self):
        from desktop_backend.task_audit import execute
        from desktop_backend.task_cost import paid_request
        from uuid import uuid4

        request = {"caseId": "case-1", "review": {"allowOnline": True}}
        job = {"run_id": "first", "identity": {"kind": "review"}, "cancelled": Event()}

        def timeout(request, job):
            with paid_request("evidence_summary", str(uuid4())):
                raise TimeoutError()

        with patch("desktop_backend.task_cost.account_identity", return_value="a" * 64), \
                patch("desktop_backend.task_cost._charge", side_effect=RequestError("未结算")) as charge:
            with self.assertRaises(TimeoutError):
                execute(self.workspace, request, job, "candidate", timeout)
            job["run_id"] = "second"
            with self.assertRaisesRegex(RequestError, "任务中心核对扣费"):
                execute(self.workspace, request, job, "candidate", lambda *_: self.fail("review started"))
            self.assertEqual(job["audit"].replay()["state"], "failed")
            self.assertEqual(len(job["audit"].replay()["budget"]["unknownRequests"]), 1)
            charge.assert_called_once()
            job["run_id"] = "local"
            request["review"]["allowOnline"] = False
            self.assertEqual(execute(self.workspace, request, job, "candidate", lambda *_: {}), {})
            charge.assert_called_once()
            job["run_id"] = "resumed"
            request["review"]["allowOnline"] = True
            charge.side_effect = None
            charge.return_value = ("refunded", 2)
            self.assertEqual(execute(self.workspace, request, job, "candidate", lambda *_: {}), {"pending_charge_count": 0})
            self.assertEqual(job["audit"].replay()["budget"]["unknownRequests"], [])

    def test_saved_case_budget_applies_to_online_jobs_and_rejects_unsafe_changes(self):
        from desktop_backend.task_audit import execute
        from desktop_backend.task_cost import BudgetError, paid_request
        from uuid import uuid4

        request = {"caseId": "case-1", "review": {"allowOnline": True}}
        job = {"run_id": "budget", "identity": {"kind": "preparation"}, "cancelled": Event()}
        with patch("desktop_backend.task_cost.account_identity", return_value="a" * 64):
            self.assertEqual(self.save(1, {**self.case, "maxPoints": 0}), 2)
            with self.assertRaises(RequestError):
                self.save(2, self.case)
            with self.assertRaises(RequestError):
                self.save(2, {**self.case, "maxPoints": 1})

            def send(request, job):
                with paid_request("evidence_summary", str(uuid4())):
                    self.fail("Zero points must block dispatch")

            with self.assertRaisesRegex(BudgetError, "CASE_BUDGET_EXCEEDED"):
                execute(self.workspace, request, job, "compatibility", send)
            self.assertEqual(job["audit"].replay()["budget"]["maxPoints"], 0)
            self.assertEqual(job["audit"].replay()["budget"]["reservedPoints"], 0)

    def test_reject_budget_before_saving_if_history_has_unpriced_requests(self):
        from desktop_backend.task_audit import execute
        from desktop_backend.task_cost import paid_request
        from uuid import uuid4

        request = {"caseId": "case-1", "review": {"allowOnline": True}}
        job = {"run_id": "old", "identity": {"kind": "preparation"}, "cancelled": Event()}

        def send(request, job):
            with paid_request("evidence_summary", str(uuid4())):
                return {}

        with patch("desktop_backend.task_cost.account_identity", return_value="a" * 64):
            execute(self.workspace, request, job, "candidate", send)
            with self.assertRaisesRegex(RequestError, "未核价"):
                self.save(1, {**self.case, "maxPoints": 10})
            self.assertEqual(self.workspace.latest("case-1")["revision"], 1)

    def receipt(self, revision=1):
        scope = {"case_id": "case-1", "snapshot_id": f"app-{revision}", "index_generation": "generation"}
        return {"document": {"sha256": self.sha}, "snapshot": {"case_id": "case-1", "snapshot_id": scope["snapshot_id"],
                    "document_version": "v1", "parse_version": "p1", "rule_version": "r1"}, "scope": scope,
                "summary": {"complete": True}, "procedure": {"track": "litigation", "stage": "first_instance"},
                "items": [{"fragment_id": "b1", "result": {"legal_references": {"items": [{"verification": {"source_status": "LOCATED",
                             "source": {"provider": "yuandian", "version": "version", "target_text": "供应商原文"},
                             "citation": {"status": "VERIFIED_QUOTE", "spans": [{"start": 0, "end": 4, "quote": "供应商原文"}]}}}]}}}],
                "review_plan": {"checks": [{"check_id": "payment", "status": "EXECUTED"}]}}

    def dependency(self):
        return {"schema_version": 1, "fragments": {"b1": {"eligible": True}}, "profile_sha256": "profile", "runtime_sha256": "runtime"}

    def test_audit_projection_and_uncovered_units_block_publication(self):
        receipt = self.receipt()
        receipt["coverage"] = {"status": "COMPLETE"}
        receipt["recheck"] = {"tasks": [], "uncovered": [{"unit_id": "b2", "status": "UNPROCESSED"}]}
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 1, "run-1", receipt, self.dependency(), {})
        record = self.history.read("case-1", "run-1")
        cached = {"historyRunId": "run-1", "recheck": receipt["recheck"]}
        snapshot = self.case | {"harnessReceipts": {"doc-1": cached}}
        for altered in ({"historyRunId": "run-1"}, cached | {"recheck": {"tasks": [], "uncovered": []}}):
            with self.assertRaisesRegex(RequestError, "已变化"):
                self.history.current_review(record, snapshot | {"harnessReceipts": {"doc-1": altered}},
                                            require_projection=True)
        self.history.current_review(record, snapshot, require_projection=True)
        with self.assertRaisesRegex(RequestError, "未覆盖原文"):
            self.history.require_export_approval(record, cached, [])

    def test_field_decision_requires_current_complete_coverage_and_explicit_reason(self):
        receipt = self.receipt()
        receipt["coverage"] = {"status": "COMPLETE"}
        receipt["claim_review"] = {"status": "PARTIAL", "checks": [], "diagnostics": [
            {"kind": "MISSING_FIELD", "field": "主体信息", "field_id": "missing-1"},
            {"kind": "DECOMPOSITION_UNRESOLVED", "field_id": "gap-1"}]}
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 1, "run-1", receipt, self.dependency(), {})
        self.save(1, self.case | {"harnessReceipts": {"doc-1": {
            "historyRunId": "run-1", "claimReview": receipt["claim_review"]}}})
        decision = {"targetType": "FIELD", "checkId": "missing-1", "decision": "NOT_APPLICABLE",
                    "reviewer": "合成验收", "reason": "仅核验单笔付款"}
        with self.workspace.lock():
            for invalid in ({"reason": " "}, {"checkId": "gap-1"}, {"decision": "CONFIRMED"}):
                with self.assertRaises(RequestError):
                    self.history.append_decision("case-1", "run-1", decision | invalid)
            saved = self.history.append_decision("case-1", "run-1", decision)
            self.assertEqual(saved["run_id"], "run-1")
        self.save(2, self.case)
        with self.workspace.lock(), self.assertRaises(RequestError):
            self.history.append_decision("case-1", "run-1", decision)

    def test_p2_manual_edit_blocks_legacy_and_stale_claim_approval(self):
        old = self.receipt()
        binding = "a"*64
        old_claims = {"schema_version":1,"status":"COMPLETE","binding":{},"checks":[{"check_id":"payment","binding":binding,"status":"SUPPORTED"}]}
        old["claim_review"] = old_claims
        with self.workspace.lock():
            self.history.save("case-1","doc-1",1,"old-run",old,self.dependency(),{})
        current = self.case | {"harnessReceipts":{"doc-1":{"historyRunId":"old-run","claimReview":old_claims}}}
        self.save(1,current)
        ledger = {"schemaVersion":1,"revision":1,"operations":[{"editId":"edit-fixture"}]}
        ledger["digest"] = fingerprint(ledger)
        current = current | {"documents":[current["documents"][0] | {"claimEdits":ledger}]}
        decision = {"checkId":"payment","targetType":"CLAIM","claimBinding":binding,"decision":"CONFIRMED","reviewer":"固定验收人员","reason":"已核对原件"}
        legacy = {key:value for key,value in decision.items() if key not in {"targetType","claimBinding"}}
        with self.workspace.lock():
            self.workspace.save("case-1",2,current,self.workspace.latest("case-1"),claim_edit=True)
            with self.assertRaises(RequestError):
                self.history.append_decision("case-1","old-run",decision)
            with self.assertRaises(RequestError):
                self.history.append_decision("case-1","old-run",legacy)
        new = self.receipt(3)
        claims = old_claims | {"binding":{"edit_revision":1,"edit_digest":ledger["digest"]},
                              "checks":[{"check_id":"payment","binding":"b"*64,"status":"SUPPORTED"}]}
        new["claim_review"] = claims
        with self.workspace.lock():
            self.history.save("case-1","doc-1",3,"new-run",new,self.dependency(),{})
        self.save(3,current | {"harnessReceipts":{"doc-1":{"historyRunId":"new-run","claimReview":claims}}})
        with self.workspace.lock():
            with self.assertRaises(RequestError):
                self.history.append_decision("case-1","new-run",legacy)
            with self.assertRaises(RequestError):
                self.history.append_decision("case-1","new-run",decision)
            saved = self.history.append_decision("case-1","new-run",decision | {"claimBinding":"b"*64})
            self.assertEqual(saved["claimBinding"],"b"*64)

    def test_p1_c03_c04_immutable_history_redaction_decisions_and_removal(self):
        receipt = self.receipt()
        with self.workspace.lock():
            self.assertEqual(self.history.list("case-1"), [])
            self.history.save("case-1", "doc-1", 1, "run-1", receipt, self.dependency(), {"material-1": {"sha256": self.sha}})
            self.history.save("case-1", "doc-1", 1, "run-1", receipt, self.dependency(), {"material-1": {"sha256": self.sha}})
            record = self.history.read("case-1", "run-1")
            self.assertNotIn("供应商原文", json.dumps(record, ensure_ascii=False))
            decision = self.history.append_decision("case-1", "run-1", {"checkId": "payment", "decision": "NEEDS_REVIEW", "reviewer": "评测人员", "reason": "待核原件"})
            self.assertEqual(self.history.decisions("case-1", "run-1"), [decision])
            self.assertEqual(self.history.read("case-1", "run-1"), record)
        self.save(1, self.case | {"materials": []})
        with self.workspace.lock():
            with self.assertRaisesRegex(RequestError, "撤去"):
                self.history.read("case-1", "run-1")
            self.assertIsNone(self.history.select("case-1", "doc-1", 2))
        self.workspace.handle({"op": "deleteWorkspaceCase", "caseId": "case-1", "revision": 2})
        with self.workspace.lock():
            with self.assertRaises(RequestError):
                self.history.list("case-1")

    def test_history_respects_material_version_and_withdrawn_evidence_scope(self):
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 1, "run-1", self.receipt(), self.dependency(),
                              {"material-1": {"sha256": self.sha, "document_version": "1"}})
        (self.workspace.staging / "input-2.bin").write_bytes(b"replacement")
        replacement = self.workspace.handle({"op": "storeWorkspaceBlob", "file": "input-2.bin", "caseId": "case-1"})
        revision = 1
        for change in ({"evidenceScope": "exclude"}, {"evidenceExcludedPages": [1]},
                       {"parseRevision": 2}, {"file": {"hash": replacement, "name": "source.docx"}}):
            with self.subTest(change=change):
                snapshot = self.case | {"materials": [self.case["materials"][0] | change]}
                revision = self.save(revision, snapshot)
                with self.workspace.lock():
                    self.assertEqual(self.history.list("case-1")[0]["run_id"], "run-1")
                    with self.assertRaises(RequestError):
                        self.history.read("case-1", "run-1")
                    self.assertIsNone(self.history.select("case-1", "doc-1", revision))
        revision = self.save(revision, self.case)
        with self.workspace.lock():
            self.assertEqual(self.history.select("case-1", "doc-1", revision)["run_id"], "run-1")

    def test_d7_claim_review_requires_current_run_binding_and_supported_result(self):
        receipt = self.receipt()
        binding = "a" * 64
        claims = {"schema_version":1,"status":"PARTIAL","checks":[{"check_id":"c1","binding":binding,"status":"SUPPORTED"},
                  {"check_id":"c2","binding":binding,"status":"NEEDS_REVIEW"}]}
        receipt["claim_review"] = claims
        with self.workspace.lock():
            self.history.save("case-1","doc-1",1,"run-claim",receipt,self.dependency(),{"material-1":{"sha256":self.sha}})
        current = self.case | {"harnessReceipts":{"doc-1":{"historyRunId":"run-claim","claimReview":claims}}}
        self.save(1,current)
        decision = {"checkId":"c1","targetType":"CLAIM","claimBinding":binding,"decision":"CONFIRMED","reviewer":"本机操作人","reason":"已核对对应原件"}
        with self.workspace.lock():
            saved = self.history.append_decision("case-1","run-claim",decision)
            self.assertEqual(saved["claimBinding"],binding)
            self.assertEqual(saved["targetType"],"CLAIM")
            with self.assertRaises(RequestError):
                self.history.append_decision("case-1","run-claim",decision | {"claimBinding":"b"*64})
            with self.assertRaises(RequestError):
                self.history.append_decision("case-1","run-claim",decision | {"checkId":"c2"})
        stale = current | {"harnessReceipts":{"doc-1":{"historyRunId":"other","claimReview":claims}}}
        self.save(2,stale)
        with self.workspace.lock():
            with self.assertRaises(RequestError):
                self.history.append_decision("case-1","run-claim",decision)

    def test_opposite_reviewers_keep_history_until_their_latest_opinions_agree(self):
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 1, "run-1", self.receipt(), self.dependency(), {})
            payload = {"checkId": "payment", "decision": "CONFIRMED", "reviewer": "甲", "reason": "已查原件"}
            one = self.history.append_decision("case-1", "run-1", payload)
            two = self.history.append_decision("case-1", "run-1", payload | {
                "reviewer": "乙", "decision": "NEEDS_REVIEW", "reason": "需核对金额"})
        reviews = Reviews(self.workspace)
        self.addCleanup(reviews.close)
        request = {"op": "getEvidenceReview", "caseId": "case-1", "review": {"runId": "run-1"}}
        result = reviews.handle(request)
        self.assertEqual(result["decisions"], [one, two])
        self.assertEqual(result["decisionConflicts"], [{"targetType": "CHECK", "checkId": "payment",
                                                        "decisionIds": [one["decision_id"], two["decision_id"]]}])
        with self.workspace.lock():
            self.history.append_decision("case-1", "run-1", payload | {"reviewer": "乙", "reason": "复核金额一致"})
        result = reviews.handle(request)
        self.assertEqual(len(result["decisions"]), 3)
        self.assertEqual(result["decisionConflicts"], [])

    def test_reused_claim_inherits_only_verified_current_history_decision(self):
        binding = "a"*64
        claim = {"check_id":"payment","binding":binding,"fragment_id":"b1","status":"SUPPORTED","source_results":[]}
        old = self.receipt()
        old["claim_review"] = {"schema_version":1,"binding":{},"checks":[claim]}
        old["items"][0]["result"]["run_id"] = "same-fragment-run"
        old["case_review"] = {"status":"COMPLETE","facts":[],"events":[],"issues":[],"calculations":[],"conflicts":[],"limitations":[]}
        with self.workspace.lock():
            self.history.save("case-1","doc-1",1,"old-reuse",old,self.dependency(),{})
        current = self.case | {"harnessReceipts":{"doc-1":{"historyRunId":"old-reuse","claimReview":old["claim_review"]}}}
        self.save(1,current)
        with self.workspace.lock():
            decision = self.history.append_decision("case-1","old-reuse",{"targetType":"CLAIM","checkId":"payment","claimBinding":binding,
                "decision":"CONFIRMED","reviewer":"测试律师","reason":"已核对原件"})
        current["harnessReceipts"]["doc-1"]["claimDecisions"] = {"payment":{"decisionId":decision["decision_id"],"runId":"old-reuse","claimBinding":binding,"decision":"CONFIRMED"}}
        self.save(2,current)
        new = self.receipt(3)
        new["claim_review"] = old["claim_review"] | {"binding":{"edit_revision":1,"edit_digest":"b"*64}}
        new["items"][0]["result"]["run_id"] = "same-fragment-run"
        new["case_review"] = old["case_review"]
        new["reuse"] = {"source_run_id":"old-reuse","reasons":{"b1":"CURRENT_CLOSED_DEPENDENCIES_AND_REFERENCES_MATCH"},
                        "claimSelection":{"affected_check_ids":["other"]}}
        with self.workspace.lock():
            self.history.save("case-1","doc-1",3,"new-reuse",new,self.dependency(),{})
            inherited = self.history.inherit_claim_decisions("case-1","doc-1","new-reuse",current,new)
            self.assertEqual(len(inherited),1)
            self.assertEqual(inherited[0]["inheritedFrom"]["decisionId"],decision["decision_id"])
            self.assertEqual(inherited[0]["run_id"],"new-reuse")
            self.assertEqual(self.history.decisions("case-1","new-reuse"),inherited)
            self.history.append_decision("case-1", "old-reuse", {"targetType": "CLAIM", "checkId": "payment",
                "claimBinding": binding, "decision": "NEEDS_REVIEW", "reviewer": "另一律师", "reason": "原件待核"})
            self.history.save("case-1", "doc-1", 3, "conflict", new, self.dependency(), {})
            self.assertEqual(self.history.inherit_claim_decisions("case-1", "doc-1", "conflict", current, new), [])
            affected = {**new,"reuse":{**new["reuse"],"claimSelection":{"affected_check_ids":["payment"]}}}
            self.assertEqual(self.history.inherit_claim_decisions("case-1","doc-1","new-reuse",current,affected),[])
            changed = new | {"claim_review":new["claim_review"] | {"checks":[claim | {"source_results":[{"changed":True}]}]}}
            self.history.save("case-1","doc-1",3,"changed-reuse",changed,self.dependency(),{})
            self.assertEqual(self.history.inherit_claim_decisions("case-1","doc-1","changed-reuse",current,changed),[])

    def test_post_edit_d7_requires_explicit_current_edit_selection(self):
        ledger = {"schemaVersion":1,"revision":1,"operations":[{"editId":"edit"}]}
        ledger["digest"] = fingerprint(ledger)
        current = self.case | {"documents":[self.case["documents"][0] | {"claimEdits":ledger,"phase":"awaiting"}],
                               "harnessReceipts":{"doc-1":{"historyRunId":"old-run","document":{"sha256":self.sha}}}}
        with self.workspace.lock():
            self.workspace.save("case-1",1,current,self.workspace.latest("case-1"),claim_edit=True)
        reviews = Reviews(self.workspace)
        self.addCleanup(reviews.close)
        request = {"caseId":"case-1","revision":2,"review":{"documentId":"doc-1","hash":self.sha,"stage":"first_instance"}}
        job = {"cancelled":Event(),"progress":ReviewProgress()}
        with patch("desktop_backend.review.preparation.restore") as restore:
            with self.assertRaisesRegex(RequestError,"确认定向重核"):
                reviews.run(request,job)
            restore.assert_not_called()

    def test_first_review_passes_confirmed_case_number_to_local_harness(self):
        number = "（2026）京0101民初1号"
        self.case["documents"][0]["reviewContext"] = {"confirmed": True, "caseDetails": {"caseNumber": number}}
        self.save(1, self.case)
        reviews = Reviews(self.workspace)
        self.addCleanup(reviews.close)
        request = {"caseId": "case-1", "revision": 2, "review": {"documentId": "doc-1", "hash": self.sha, "stage": "first_instance"}}
        job = {"run_id": "first", "cancelled": Event(), "step": 0, "progress": ReviewProgress()}

        def restore(_workspace, _request, folder, _cancelled, *, audit=None):
            associated = folder / "review" / "associated"
            associated.mkdir(parents=True)
            (associated / "connections.json").write_text(json.dumps({"blocks": [{}]}), encoding="utf-8")
            return {"case_id": "case-1", "snapshot_id": "app-2", "documents": []}, [], []

        def process(python, cwd, module, command, folder, *args, **options):
            self.assertEqual(json.loads((folder / "current-case-number.json").read_bytes()), number)
            self.assertFalse((folder / "retry-incomplete.json").exists())
            raise RuntimeError("checked local profile")

        with patch("desktop_backend.review.preparation.restore", side_effect=restore), \
                patch("desktop_backend.review.python_module", side_effect=process), \
                self.assertRaisesRegex(RuntimeError, "checked local profile"):
            reviews.run(request, job)

    def test_p1_c03_current_and_stale_tasks_are_published_to_their_revisions(self):
        reviews = Reviews(self.workspace)
        self.addCleanup(reviews.close)
        received_prior = []
        request = {"caseId": "case-1", "revision": 1, "review": {"documentId": "doc-1", "hash": self.sha, "stage": "first_instance"}}
        def run_id(value):
            return {"run_id": value, "cancelled": Event(), "step": 0, "progress": ReviewProgress()}

        def process(python, cwd, module, command, folder, *args, **options):
            self.assertEqual(command, "finish")
            self.assertEqual(options["timeout"], 1920)
            self.assertEqual(args[args.index("--legal-source-cache") + 1],
                             self.workspace.root / "public-legal-sources.sqlite")
            self.assertEqual(args[args.index("--legacy-legal-source-cache") + 1],
                             self.workspace.root / "cases" / "case-1" / "legal-sources.sqlite")
            received_prior.append((folder / "prior-review.json").is_file())
            (folder / "review").mkdir(exist_ok=True)
            (folder / "review" / "review-dependencies.json").write_text(json.dumps(self.dependency()), encoding="utf-8")
            return json.dumps(self.receipt()).encode("utf-8")

        def restore(_workspace, _request, folder, _cancelled, *, audit=None):
            associated = folder / "review" / "associated"
            associated.mkdir(parents=True)
            (associated / "connections.json").write_text(json.dumps({"blocks": [{}] * 59}), encoding="utf-8")
            return {"case_id": "case-1", "snapshot_id": "app-1", "documents": []}, [], []

        with patch("desktop_backend.review.preparation.restore", side_effect=restore), \
                patch("desktop_backend.review.python_module", side_effect=process):
            first_job = run_id("run-first")
            first = reviews.run(request, first_job)
            self.assertEqual(first_job["progress"].read(0)["phase"], {"stage": "history_save", "done": 1, "total": 1})
            second = reviews.run(request, run_id("run-second"))
            self.assertEqual(first["history_run_id"], "run-first")
            self.assertEqual(second["history_run_id"], "run-second")
            self.assertEqual(received_prior, [False, True])
            full = request | {"review": request["review"] | {"forceFull": True}}
            reviews.run(full, run_id("run-full"))
            self.assertFalse(received_prior[-1])
            with patch.object(reviews.history, "save", side_effect=OSError("interrupted")):
                interrupted = reviews.run(full, run_id("run-interrupted"))
                self.assertFalse(interrupted["summary"]["complete"])
                self.assertNotIn("history_run_id", interrupted)

        def late(python, cwd, module, command, folder, *args, **options):
            self.assertEqual(command, "finish")
            self.save(1, self.case | {"name": "changed"})
            return json.dumps(self.receipt()).encode("utf-8")

        with patch("desktop_backend.review.preparation.restore", side_effect=restore), \
                patch("desktop_backend.review.python_module", side_effect=late):
            with self.assertRaisesRegex(RequestError, "案卷已更新"):
                reviews.run(request, run_id("run-late"))
        entries = reviews.handle({"op": "listEvidenceReviews", "caseId": "case-1", "review": {"documentId": "doc-1"}})
        self.assertEqual({row["run_id"] for row in entries}, {"run-first", "run-second", "run-full", "run-late"})
        record = reviews.handle({"op": "getEvidenceReview", "caseId": "case-1", "review": {"runId": "run-late"}})
        self.assertEqual(record["revision"], 1)

    def test_resume_selects_latest_partial_history_with_current_materials(self):
        receipt = self.receipt()
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 1, "run-complete", receipt, self.dependency(), {})
        self.save(1, self.case)
        receipt = self.receipt(2)
        receipt["summary"]["complete"] = False
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 2, "run-partial", receipt, self.dependency(), {})
            self.assertEqual(self.history.select("case-1", "doc-1", 2)["run_id"], "run-complete")
            self.assertEqual(self.history.select("case-1", "doc-1", 2, include_partial=True)["run_id"], "run-partial")

    def test_history_selection_rechecks_candidates_and_accepts_legacy_field_order(self):
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 1, "legacy", self.receipt(), self.dependency(), {})
            folder = self.history.folder("case-1")
            original = folder / "legacy.json"
            # 旧文件可有不同字段顺序，规范摘要仍应匹配。
            original.write_text(json.dumps(json.loads(original.read_text("utf8")), sort_keys=True), "utf8")
            self.history.save("case-1", "doc-1", 1, "new", self.receipt(), self.dependency(), {})
            self.assertEqual(self.history.select("case-1", "doc-1", 1)["run_id"], "new")
            newer = folder / "new.json"
            newer.write_bytes(newer.read_bytes().replace(b'"complete":true', b'"complete":false'))
            self.assertEqual(self.history.select("case-1", "doc-1", 1)["run_id"], "legacy")
            self.assertEqual(self.history.list("case-1")[-1]["status"], "INVALID")
            original.write_bytes(original.read_bytes()[:-1])
            self.assertIsNone(self.history.select("case-1", "doc-1", 1))

    def test_earlier_payment_history_must_still_be_authorized_and_match_current_source(self):
        source = {"document_id": "material-1", "sha256": self.sha, "document_version": "1"}
        manifest = {"documents": [source]}
        dependencies = self.dependency() | {"fragments": {"b1": {"eligible": True, "payment_claim": "payment"}}}
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 1, "older", self.receipt(), dependencies, {"material-1": source})
        self.save(1, self.case)
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 2, "current", self.receipt(2), dependencies, {"material-1": source})
            current = self.history.read("case-1", "current")
            self.assertEqual(self.history.earlier_payment_review(current, manifest)["run_id"], "older")
            self.assertIsNone(self.history.earlier_payment_review(current, {"documents": []}))
            self.assertIsNone(self.history.earlier_payment_review(current, {"documents": [source | {"document_version": "2"}]}))
        self.save(2, self.case | {"materials": [self.case["materials"][0] | {"evidenceScope": "exclude"}]})
        with self.workspace.lock():
            self.assertIsNone(self.history.earlier_payment_review(current, manifest))

    def test_p1_c04_corrupt_history_is_explicit(self):
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 1, "run-1", self.receipt(), self.dependency(), {})
            target = self.history.folder("case-1") / "run-1.json"
            value = json.loads(target.read_text(encoding="utf-8"))
            value["revision"] = 999
            target.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(RequestError, "损坏"):
                self.history.read("case-1", "run-1")
            self.assertEqual(self.history.list("case-1")[0]["status"], "INVALID")

    def test_corrupt_history_and_decisions_are_isolated(self):
        folder = self.history.folder("case-1", create=True)
        decisions = folder / "run-1.decisions"
        decisions.mkdir()
        for raw in (b"null", b"[]", b"{", b"[" * 1500 + b"]" * 1500):
            with self.subTest(raw=raw[:8]):
                (folder / "run-1.json").write_bytes(raw)
                (decisions / "item.json").write_bytes(raw)
                self.assertEqual(self.history.list("case-1")[0]["status"], "INVALID")
                self.assertIsNone(self.history.select("case-1", "doc-1", 1))
                with self.assertRaisesRegex(RequestError, "复核记录损坏"):
                    self.history.decisions("case-1", "run-1")

    def test_truncated_or_damaged_word_is_not_published(self):
        from io import BytesIO
        from zipfile import ZipFile

        downloads = self.root / "downloads"
        downloads.mkdir()
        request = {"name": "报告.docx", "file": "word-1.bin", "guard": {"caseId": "case-1", "revision": 1, "reviews": {}}}
        damaged = BytesIO()
        with ZipFile(BytesIO(WORD_FIXTURE)) as source, ZipFile(damaged, "w") as target:
            for name in source.namelist():
                target.writestr(name, b"<broken>" if name == "word/document.xml" else source.read(name))
        for data in (WORD_FIXTURE[:64], damaged.getvalue()):
            (self.workspace.staging / request["file"]).write_bytes(data)
            with self.assertRaisesRegex(RequestError, "无效的 Word"):
                self.history.publish_word(request, downloads)
            self.assertEqual(list(downloads.iterdir()), [])

    def test_duplicate_submission_and_full_incremental_competition(self):
        reviews = Reviews(self.workspace)
        self.addCleanup(reviews.close)
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        request = {"op": "startEvidenceReview", "caseId": "case-1", "revision": 1,
                   "review": {"documentId": "doc-1", "hash": self.sha, "stage": "first_instance",
                              "forceFull": True, "maxPoints": 4}}

        def run(request, job):
            entered.set()
            self.assertTrue(release.wait(10))
            return {"summary": {"complete": True}}

        with patch.object(reviews, "run", side_effect=run) as action, \
                patch("desktop_backend.task_cost.account_identity", return_value="a" * 64):
            with ThreadPoolExecutor(8) as pool:
                started = list(pool.map(lambda _: reviews.handle(request), range(8)))
            self.assertTrue(entered.wait(5))
            self.assertEqual(len({row["jobId"] for row in started}), 1)
            self.assertEqual(len({row["identity"]["runId"] for row in started}), 1)
            other = Reviews(Workspace(self.workspace.root, self.workspace.staging))
            self.addCleanup(other.close)
            with patch.object(other, "run") as competing:
                separate = other.handle(request | {"review": request["review"] | {"forceFull": False}})
                with self.assertRaisesRegex(RequestError, "同一案卷"):
                    other.jobs[separate["jobId"]]["future"].result(timeout=5)
                competing.assert_not_called()
            for change in ({"forceFull": False}, {"allowOnline": True}, {"maxPoints": 6}):
                with self.assertRaisesRegex(RequestError, "同一案卷"):
                    reviews.handle(request | {"review": request["review"] | change})
            with self.assertRaisesRegex(RequestError, "同一案卷"):
                reviews.handle(request | {"revision": 2})
            job_id = started[0]["jobId"]
            with self.assertRaisesRegex(RequestError, "版本不符"):
                reviews.handle({"op": "cancelEvidenceReview", "caseId": "other", "review": {"jobId": job_id}})
            self.assertFalse(reviews.jobs[job_id]["cancelled"].is_set())
            reviews.handle({"op": "cancelEvidenceReview", "review": {"jobId": job_id}})
            with self.assertRaisesRegex(RequestError, "取消中"):
                reviews.handle(request)
            release.set()
            reviews.jobs[job_id]["future"].result(timeout=5)
            action.assert_called_once()
            audit = reviews.handle({"op": "getEvidenceTaskAudit", "caseId": "case-1",
                                    "review": {"runId": started[0]["identity"]["runId"]}})
            self.assertEqual(audit["runEvents"], ["running", "cancelled"])

    def test_restart_audit_read_distinguishes_live_interrupted_and_published_work(self):
        from desktop_backend.task_audit import TaskAudit

        reviews = Reviews(self.workspace)
        self.addCleanup(reviews.close)
        path = self.workspace.root / "cases" / "case-1" / "task-audit-v1.sqlite"
        for run_id, expected in (("saved", "interrupted"), ("registered", "completed"),
                                 ("damaged", "interrupted"), ("unfinished", "interrupted")):
            with self.subTest(run=run_id):
                audit = TaskAudit(path, run_id, "candidate")
                request = {"op": "getEvidenceTaskAudit", "caseId": "case-1", "review": {"runId": run_id}}
                state_request = request | {"review": {"runId": run_id, "stateOnly": True}}
                with self.workspace.task_lock("case-1"):
                    audit.start("case")
                    flow = audit.flow()
                    flow.checkpoint("D7.publish", "result", "completed")
                    self.history.save("case-1", "doc-1", 1, run_id, self.receipt() | {"history_run_id": run_id},
                                      self.dependency(), {})
                    if run_id != "saved":
                        flow.checkpoint("D7.history", run_id, "completed", previous=audit.published("D7.publish"))
                    if run_id == "damaged":
                        (self.history.folder("case-1") / "damaged.json").write_text("{}", encoding="utf8")
                    if run_id == "unfinished":
                        flow.checkpoint("F7.prepare", "pending", "started")
                    self.assertEqual(reviews.handle(request)["runEvents"], ["running"])
                    self.assertEqual(reviews.handle(state_request), {"runId": run_id, "state": "running"})
                self.assertEqual(reviews.handle(state_request), {"runId": run_id, "state": expected})
                result = reviews.handle(request)
                self.assertEqual(result["runEvents"], ["running", expected])
                self.assertEqual(reviews.handle(request), result)
                self.assertEqual(reviews.handle(request | {"review": {"runId": run_id, "stateOnly": False}}), result)
                with self.assertRaisesRegex(RequestError, "任务审计读取参数无效"):
                    reviews.handle(request | {"review": {"runId": run_id, "stateOnly": "true"}})

    def test_partial_run_cannot_publish_complete_history_but_partial_history_can_resume(self):
        from desktop_backend.task_audit import TaskAudit

        path = self.workspace.root / "cases" / "case-1" / "task-audit-v1.sqlite"
        for run_id, complete in (("partial", False), ("unregistered", True)):
            audit = TaskAudit(path, run_id, "candidate")
            audit.start("case")
            receipt = self.receipt() | {"history_run_id": run_id, "summary": {"complete": complete}}
            with self.workspace.lock():
                self.history.save("case-1", "doc-1", 1, run_id, receipt, self.dependency(), {})
            audit.finish("partial")

        self.assertEqual(self.history.read("case-1", "unregistered")["status"], "COMPLETE")
        self.assertIsNone(self.history.select("case-1", "doc-1", 1))
        resumed = self.history.select("case-1", "doc-1", 1, include_partial=True)
        self.assertEqual(resumed["run_id"], "partial")
        snapshot = self.case | {"harnessReceipts": {"doc-1": {"historyRunId": "unregistered"}}}
        self.save(1, snapshot)
        downloads = self.root / "downloads"
        downloads.mkdir()
        (self.workspace.staging / "word-1.bin").write_bytes(WORD_FIXTURE)
        request = {"name": "报告.docx", "file": "word-1.bin",
                   "guard": {"caseId": "case-1", "revision": 2, "reviews": {"unregistered": []}}}
        with self.assertRaisesRegex(RequestError, "未完成发布"):
            self.history.publish_word(request, downloads)
        self.assertFalse(list(downloads.iterdir()))

    def test_unregistered_history_is_readable_but_not_eligible_for_reuse_or_decisions(self):
        from desktop_backend.task_audit import TaskAudit

        path = self.workspace.root / "cases" / "case-1" / "task-audit-v1.sqlite"
        source = {"document_id": "material-1", "sha256": self.sha, "document_version": "1"}
        deps = self.dependency() | {"fragments": {"b1": {"eligible": True, "payment_claim": "payment"}}}
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 1, "legacy", self.receipt(), deps, {"material-1": source})
            audit = TaskAudit(path, "orphan", "candidate")
            audit.start("case")
            audit.flow().checkpoint("D7.publish", "result", "completed")
            self.history.save("case-1", "doc-1", 1, "orphan", self.receipt() | {"history_run_id": "orphan"},
                              deps, {"material-1": source})
            with self.workspace.task_lock("case-1"):
                audit.recover_abandoned(self.history)
            self.assertEqual(audit.replay()["state"], "interrupted")
            self.assertEqual(self.history.read("case-1", "orphan")["status"], "COMPLETE")
            self.assertEqual(self.history.select("case-1", "doc-1", 1, include_partial=True)["run_id"], "legacy")
            with self.assertRaisesRegex(RequestError, "未完成发布"):
                self.history.append_decision("case-1", "orphan", {"checkId": "payment", "decision": "CONFIRMED",
                                                                  "reviewer": "甲", "reason": "核对原文"})
        self.save(1, self.case)
        with self.workspace.lock():
            self.history.save("case-1", "doc-1", 2, "current", self.receipt(2), deps, {"material-1": source})
            current = self.history.read("case-1", "current")
            selected = self.history.earlier_payment_review(current, {"documents": [source]})
            self.assertEqual(selected["run_id"], "legacy")

    def test_restart_closes_abandoned_dispatch_without_repeating_external_request(self):
        from desktop_backend.task_audit import TaskAudit
        from desktop_backend.task_cost import paid_request
        from document_review.task_flow import bind
        from uuid import uuid4

        audit = TaskAudit(self.workspace.root / "cases" / "case-1" / "task-audit-v1.sqlite", "old", "candidate")
        audit.start("case", max_points=4, account="a" * 64)
        request_id = str(uuid4())
        with patch("desktop_backend.task_cost.account_identity", return_value="a" * 64), \
                patch("desktop_backend.task_cost.quote", return_value=2):
            with bind(audit.flow()):
                dispatch = paid_request("document_parse", request_id)
                dispatch.__enter__()
            reviews = Reviews(self.workspace)
            self.addCleanup(reviews.close)
            request = {"op": "startEvidenceReview", "caseId": "case-1", "revision": 1,
                       "review": {"documentId": "doc-1", "hash": self.sha, "stage": "first_instance"}}
            def run(request, job):
                with paid_request("document_parse", str(uuid4())):
                    self.fail("abandoned dispatch was repeated")
            with patch.object(reviews, "run", side_effect=run):
                job_id = reviews.handle(request)["jobId"]
                with self.assertRaisesRegex(ValueError, "MODEL_REQUEST_UNCONFIRMED"):
                    reviews.jobs[job_id]["future"].result(timeout=5)
            dispatch.__exit__(None, None, None)
            record = audit.replay()
            self.assertEqual(record["state"], "interrupted")
            self.assertEqual(record["budget"]["unknownRequests"], [request_id])
            self.assertEqual(record["budget"]["reservedPoints"], 2)

    def test_interrupted_history_publication_can_be_retried_without_duplicate_record(self):
        args = ("case-1", "doc-1", 1, "first", self.receipt(), self.dependency(), {})
        with patch("desktop_backend.files.os.fsync", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.history.save(*args)
        folder = self.history.folder("case-1")
        self.assertEqual(list(folder.iterdir()), [])
        with patch("desktop_backend.files.sync_directory", side_effect=OSError("lost acknowledgement")):
            with self.assertRaises(OSError):
                self.history.save(*args)
        restarted = ReviewHistory(Workspace(self.workspace.root, self.workspace.staging))
        self.assertEqual(restarted.save(*args), "first")
        self.assertEqual(len(restarted.list("case-1", "doc-1")), 1)
        with self.assertRaises(RequestError):
            restarted.save(*args[:4], self.receipt(2), *args[5:])

    def test_task_read_rejects_wrong_case_and_revoked_snapshot_even_for_legacy_polling(self):
        reviews = Reviews(self.workspace)
        self.addCleanup(reviews.close)
        request = {"op": "startEvidenceReview", "caseId": "case-1", "revision": 1,
                   "review": {"documentId": "doc-1", "hash": self.sha, "stage": "first_instance"}}
        with patch.object(reviews, "run", return_value={"summary": {"complete": True}}):
            job = reviews.handle(request)["jobId"]
            reviews.jobs[job]["future"].result(timeout=5)
        poll = {"op": "readEvidenceReview", "review": {"jobId": job, "after": 0}}
        for mismatch in ({"caseId": "other"}, {"revision": 2}, {"revision": True}):
            with self.assertRaisesRegex(RequestError, "版本不符"):
                reviews.handle(poll | mismatch)
        self.assertTrue(reviews.handle(poll)["done"])
        changed = self.case | {"materials": [self.case["materials"][0] | {"evidenceScope": "exclude"}]}
        self.save(1, changed)
        with self.assertRaisesRegex(RequestError, "案卷已更新"):
            reviews.handle(poll)
        with self.assertRaisesRegex(RequestError, "已失效"):
            reviews.handle(poll | {"caseId": "case-1", "revision": 1})

    def test_p1_c03_repeated_completed_jobs_do_not_consume_active_slots(self):
        reviews = Reviews(self.workspace)
        self.addCleanup(reviews.close)
        request = {"op": "startEvidenceReview", "caseId": "case-1", "revision": 1,
                   "review": {"documentId": "doc-1", "hash": self.sha, "stage": "first_instance"}}
        jobs = []
        with patch.object(reviews, "run", return_value={"summary": {"complete": True}}):
            for _ in range(5):
                job = reviews.handle(request)["jobId"]
                jobs.append(job)
                reviews.jobs[job]["future"].result(timeout=5)
                read = reviews.handle({"op": "readEvidenceReview", "review": {"jobId": job}})
                self.assertTrue(read["done"])
            self.assertTrue(reviews.handle({"op": "readEvidenceReview", "review": {"jobId": jobs[0]}})["done"])
