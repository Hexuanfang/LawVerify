import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from desktop_backend.files import RequestError
from desktop_backend.review import ReviewProgress, Reviews
from desktop_backend.review_history import ReviewHistory
from desktop_backend.workspace import Workspace
from document_review.decomposition import fingerprint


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

        def restore(_workspace, _request, folder, _cancelled):
            associated = folder / "review" / "associated"
            associated.mkdir(parents=True)
            (associated / "connections.json").write_text(json.dumps({"blocks": [{}] * 59}), encoding="utf-8")
            return {"case_id": "case-1", "snapshot_id": "app-1", "documents": []}, [], []

        with patch("desktop_backend.review.preparation.restore", side_effect=restore), \
                patch("desktop_backend.review.python_module", side_effect=process):
            first = reviews.run(request, run_id("run-first"))
            second = reviews.run(request, run_id("run-second"))
            self.assertEqual(first["history_run_id"], "run-first")
            self.assertEqual(second["history_run_id"], "run-second")
            self.assertEqual(received_prior, [False, True])
            full = request | {"review": request["review"] | {"forceFull": True}}
            reviews.run(full, run_id("run-full"))
            self.assertFalse(received_prior[-1])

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
