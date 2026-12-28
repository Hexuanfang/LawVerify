import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from unittest.mock import patch

from document_review.run_local import HARNESS
from document_review.association import get_json
from evidence_harness.verification.case_review import fingerprint
from test_case_review import CaseFixture
from test_review_plan import Model


def without_run_ids(value):
    if isinstance(value, list):
        return [without_run_ids(row) for row in value]
    if isinstance(value, dict):
        return {key: without_run_ids(row) for key, row in value.items() if key not in {"run_id", "history_run_id", "batches", "reuse"}}
    return value


def previous(receipt, path):
    return {"run_id": "history-one", "receipt": receipt, "receipt_sha256": fingerprint(receipt),
            "procedure": receipt["procedure"], "dependencies": get_json(path)}


class FixedLatencyModel(Model):
    def call(self, stage, payload, timeout):
        sleep(0.012)
        return super().call(stage, payload, timeout)


class IncrementalTests(unittest.TestCase):
    def test_payment_clause_proof_keeps_original_verdict_and_rejects_mismatches(self):
        from evidence_harness.verification.case_review import verify_payment_request

        quote = "被告甲支付货款100元"
        ref = {"evidence_id": "term", "quote": quote, "start": 0, "relation": "SUPPORT"}
        source = {"necessary": True, "assessment_complete": True, "verdict": "PARTIAL",
                  "scope": {}, "references": [ref]}
        check = {"anchors": [{"codepoints": {"quote": "请求" + quote}}], "sources": [source]}
        clauses = {"term": "合同"}
        self.assertTrue(verify_payment_request(check, clauses)["all_necessary_supported"])
        self.assertEqual(source["verdict"], "PARTIAL")
        self.assertEqual(verify_payment_request(check, {}), check)
        for change in ({"verdict": "CONFLICT"}, {"assessment_complete": False},
                       {"references": [ref, {**ref, "relation": "OPPOSE"}]}):
            invalid = {**check, "sources": [{**source, **change}]}
            self.assertEqual(verify_payment_request(invalid, clauses), invalid)
        check["anchors"][0]["codepoints"]["quote"] = "请求被告甲支付货款101元"
        self.assertEqual(verify_payment_request(check, clauses), check)

    def test_pending_payment_in_partial_checkpoint_is_not_reusable(self):
        from document_review.incremental import finish_dependencies
        from document_review.review import failed

        for status in ("INCOMPLETE", "INVALID_INPUT"):
            with self.subTest(status=status):
                entry = {"eligible": True, "check_ids": ["c1"], "payment_claim": "c1"}
                dependencies = {"fragments": {"b1": entry}}
                receipt = {"items": [{"fragment_id": "b1", "result": failed("b1", "pending", status)}]}
                finish_dependencies(dependencies, receipt)
                self.assertFalse(entry["eligible"])
                self.assertEqual(entry["reason"], "RESULT_NOT_CLOSED_AND_SUCCESSFUL")

    def test_d7_checkpoint_survives_process_exit_and_reopens_under_current_scope(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "checkpoint.json"
        child = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from test_case_review import CaseFixture
from document_review.review import publish_receipt
root = Path(sys.argv[1])
fixture = CaseFixture(root, [(f"S{i}", f"ID-{i}", str(100+i), "银行回单") for i in range(9)])
def commit(target, value, **options):
    publish_receipt(target, value, **options)
    if target == root / "checkpoint.json":
        os._exit(74)
with patch("document_review.run_local.publish_receipt", side_effect=commit):
    fixture.run(dependency_output=fixture.work / "before.json", checkpoint_path=root / "checkpoint.json",
                checkpoint_identity={"runId": "crash"})
"""
        result = subprocess.run([sys.executable, "-c", child, str(root)], cwd=Path(__file__).resolve().parents[2],
                                env={**os.environ, "PYTHONPATH": str(Path(__file__).parent)},
                                capture_output=True, timeout=40)
        self.assertEqual(result.returncode, 74, result.stderr.decode("utf8", errors="replace"))
        checkpoint = get_json(path)
        self.assertEqual(checkpoint["status"], "PARTIAL")
        self.assertFalse(checkpoint["receipt"]["summary"]["complete"])
        fixture = CaseFixture.__new__(CaseFixture)
        fixture.work = root / "review"
        fixture.config = fixture.work / "config.toml"
        fixture.policy = fixture.work / "profile.json"
        fixture.profile = get_json(fixture.policy)
        resumed, model = fixture.run("resumed.json", previous=checkpoint, dependency_output=fixture.work / "after.json")
        full, full_model = fixture.run("full.json", force_full=True, dependency_output=fixture.work / "full-deps.json")
        self.assertEqual(without_run_ids(resumed), without_run_ids(full))
        self.assertGreater(len(resumed["reuse"]["reused_fragment_ids"]), 0)
        self.assertLess(len(model.calls), len(full_model.calls))

    def test_d7_unknown_dispatch_is_not_sent_twice(self):
        from document_review.run_local import DispatchGuard

        root = Path(self.enterContext(TemporaryDirectory()))
        identity = {"runId": "one", "allowOnline": True}
        guard = DispatchGuard(root / "one.json", identity, {"scope": "case"}, {})
        guard.begin(1, ["b1", "b2"])
        with self.assertRaisesRegex(ValueError, "MODEL_REQUEST_UNCONFIRMED"):
            DispatchGuard(root / "rollback.json", {**identity, "execution": "compatibility"}, {"scope": "case"}, {})
        with self.assertRaisesRegex(ValueError, "MODEL_REQUEST_UNCONFIRMED"):
            DispatchGuard(root / "two.json", {**identity, "runId": "two"}, {"scope": "case"}, {"b1": {}})
        DispatchGuard(root / "two.json", {**identity, "runId": "two"}, {"scope": "case"}, {"b1": {}, "b2": {}})
        self.assertFalse(list(root.glob("*.pending")))

    def test_local_batch_only_blocks_recovery_after_gateway_dispatch(self):
        from document_review.run_local import DispatchGuard

        root = Path(self.enterContext(TemporaryDirectory()))
        identity = {"runId": "one", "allowOnline": True}
        guard = DispatchGuard(root / "one.json", identity, {}, {}, defer_until_send=True)
        guard.begin(1, ["b1"])
        guard.begin(2, ["b2"])
        DispatchGuard(root / "two.json", identity, {}, {})
        payload = {"items": [{"fragment_id": "b2"}]}
        guard.before_send(payload)
        guard.before_send(payload)
        with self.assertRaisesRegex(ValueError, "MODEL_REQUEST_UNCONFIRMED"):
            DispatchGuard(root / "two.json", identity, {}, {"b1": {}})
        DispatchGuard(root / "two.json", identity, {}, {"b2": {}})
        self.assertFalse(list(root.glob("*.pending")))

    def test_only_all_pre_send_failures_can_release_an_incomplete_batch(self):
        from document_review.run_local import DispatchGuard
        from evidence_harness.runtime.tasks import RuntimeEvent
        root = Path(self.enterContext(TemporaryDirectory()))
        guard = DispatchGuard(root / "one.json", {"runId": "one"}, {}, {})
        payload = {"items": [{"fragment_id": "b1"}]}
        guard.observe(payload, RuntimeEvent(1, "one", "first", "F7.assess", "not_sent", 1))
        self.assertTrue(guard.unsent(["b1"]))
        guard.observe(payload, RuntimeEvent(2, "one", "second", "F7.assess", "failed", 2))
        self.assertFalse(guard.unsent(["b1"]))
        self.assertFalse(guard.unsent(["b2"]))

    def test_retry_full_specialty_keeps_original_proof_path(self):
        from harness.evidence_harness.runtime import skill_runtime

        class PartialModel(Model):
            def call(self, stage, payload, timeout):
                if stage == "assess_requirements" and any("ID-1" in row["quote"] for row in payload["claims"]):
                    return {"assessments": []}
                return super().call(stage, payload, timeout)

        root = Path(self.enterContext(TemporaryDirectory()))
        fixture = CaseFixture(root, [(f"S{i}", f"ID-{i}", str(100 + i), "银行回单") for i in range(3)])
        path = fixture.work / "dependencies.json"
        first, _ = fixture.run(model=PartialModel(), force_full=True, bind_desktop_policy=True, dependency_output=path)
        self.assertFalse(first["summary"]["complete"])
        first["initial_candidates"] = {block["id"]: block["citations"]["evidence"]
                                       for block in fixture.connections["blocks"]}
        prior = previous(first, path)
        prior["status"] = "PARTIAL"
        (root / "retry-incomplete.json").write_text(json.dumps({"runId": prior["run_id"], "caseNumber": ""}), "utf8")
        invoke = skill_runtime.invoke_skill

        def check_path(skill, action, *args, **kwargs):
            self.assertNotEqual((skill, action), ("F6", "prove"))
            return invoke(skill, action, *args, **kwargs)

        with patch.object(skill_runtime, "invoke_skill", side_effect=check_path):
            result, model = fixture.run("retry.json", previous=prior, bind_desktop_policy=True)
        self.assertTrue(result["summary"]["complete"])
        self.assertEqual(result["reuse"]["reused_fragment_ids"], ["b1", "b3"])
        self.assertEqual(result["reuse"]["rerun_fragment_ids"], ["b2"])
        self.assertEqual(model.calls, ["assess_requirements"])

    def test_durable_checkpoint_reuses_completed_batch_after_interruption(self):
        from document_review.review import publish_receipt

        root = Path(self.enterContext(TemporaryDirectory()))
        fixture = CaseFixture(root, [(f"S{i}", f"ID-{i}", str(100 + i), "银行回单") for i in range(9)])
        path = root / "checkpoint.json"
        identity = {"runId": "initial-run"}

        def interrupt_after_checkpoint(target, value, **options):
            publish_receipt(target, value, **options)
            if target == path:
                raise RuntimeError("simulated application termination")

        with patch("document_review.run_local.publish_receipt", side_effect=interrupt_after_checkpoint):
            with self.assertRaisesRegex(RuntimeError, "application termination"):
                fixture.run(dependency_output=fixture.work / "before.json", checkpoint_path=path, checkpoint_identity=identity)
        checkpoint = get_json(path)
        self.assertEqual(checkpoint["status"], "PARTIAL")
        self.assertEqual(checkpoint["identity"], identity)
        self.assertGreater(checkpoint["receipt"]["summary"]["counts"].get("ALL_CHECKED_SUPPORTED", 0), 0)
        resumed, model = fixture.run("resumed.json", previous=checkpoint, dependency_output=fixture.work / "after.json")
        full, full_model = fixture.run("full.json", force_full=True, dependency_output=fixture.work / "full-deps.json")
        self.assertGreater(len(resumed["reuse"]["reused_fragment_ids"]), 0)
        self.assertLess(len(model.calls), len(full_model.calls))
        self.assertEqual(without_run_ids(resumed), without_run_ids(full))
    def test_p1_c01_c02_c05_50_independent_checks_3_changed(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        old_root, new_root = root / "old", root / "new"
        old_root.mkdir()
        new_root.mkdir()
        rows = [(f"S{i}", f"ID-{i:03d}", str(100 + i), "银行回单") for i in range(50)]
        old = CaseFixture(old_root, rows, snapshot_id="s1")
        dependency = old.work / "dependencies.json"
        prior, before_model = old.run(dependency_output=dependency)
        self.assertEqual(sum(row["eligible"] for row in get_json(dependency)["fragments"].values()), 50)
        changed = rows.copy()
        for i in (0, 17, 48):
            matter, identifier, amount, kind = changed[i]
            changed[i] = (matter, identifier, str(int(amount) + 1000), kind)
        new = CaseFixture(new_root, changed, count=51, snapshot_id="s2")
        history = previous(prior, dependency)
        history_hash = fingerprint(history)
        incremental, model = new.run("incremental.json", previous=history, dependency_output=new.work / "incremental-deps.json")
        full, full_model = new.run("full.json", force_full=True, dependency_output=new.work / "full-deps.json")
        self.assertEqual(len(incremental["reuse"]["reused_fragment_ids"]), 47)
        self.assertEqual(set(incremental["reuse"]["rerun_fragment_ids"]), {"b1", "b18", "b49"})
        self.assertEqual(len(model.calls), 3)
        self.assertEqual(len(before_model.calls), len(full_model.calls))
        self.assertEqual(without_run_ids(incremental), without_run_ids(full))
        self.assertEqual(fingerprint(history), history_hash)
        # 历史材料引用被篡改，即使重新计算外层摘要，也不能通过当前来源的精确复验。
        forged = json.loads(json.dumps(history))
        forged["receipt"]["items"][1]["result"]["review"]["checks"][0]["sources"][0]["references"][0]["quote"] = "伪造引文"
        forged["receipt_sha256"] = fingerprint(forged["receipt"])
        retry, retry_model = new.run("forged.json", previous=forged, dependency_output=new.work / "forged-deps.json")
        self.assertIn("b2", retry["reuse"]["rerun_fragment_ids"])
        self.assertEqual(len(retry_model.calls), 4)
        self.assertEqual(without_run_ids(retry), without_run_ids(full))

    def test_independent_audit_rechecks_only_invalidated_fragment(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        case = CaseFixture(root, [(f"S{i}", f"ID-{i}", str(100 + i), "银行回单") for i in range(4)])
        dependency = case.work / "dependencies.json"
        prior, _ = case.run(dependency_output=dependency)
        prior["recheck"] = {"tasks": [{"check_id": "check-1-0", "fragment_id": "b2", "action": "REVERIFY"}],
                            "uncovered": []}
        replay, model = case.run("recheck.json", previous=previous(prior, dependency))
        full, _ = case.run("full.json", force_full=True)
        self.assertEqual(replay["reuse"]["rerun_fragment_ids"], ["b2"])
        self.assertEqual(replay["reuse"]["reasons"]["b2"], "INDEPENDENT_AUDIT_RECHECK")
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(without_run_ids(replay), without_run_ids(full))

    def test_multi_requirement_and_cross_professional_change_matches_full_review(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        rows = [("S1", "ID-1", "100", "银行回单"), ("S1", "ID-2", "200", "合同"),
                ("S2", "ID-3", "300", "银行回单")]
        case = CaseFixture(root, rows)
        checks = case.profile["direction_review"]["checks"]
        checks["check-0-0"]["requirements"].append(
            {**checks["check-1-0"]["requirements"][0], "requirement_id": "contract", "purpose": "核对合同依据"})
        dependency = case.work / "dependencies.json"
        prior, _ = case.run(dependency_output=dependency)
        case.profile["facts"]["check-0-0-amount"]["value"] = "100"
        incremental, _ = case.run("incremental.json", previous=previous(prior, dependency))
        full, _ = case.run("full.json", force_full=True)
        self.assertIn("b3", incremental["reuse"]["reused_fragment_ids"])
        self.assertIn("b1", incremental["reuse"]["rerun_fragment_ids"])
        self.assertEqual(without_run_ids(incremental), without_run_ids(full))

    def test_p1_c02_changed_model_and_open_requirements_are_not_reused(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        old_root, new_root = root / "old", root / "new"
        old_root.mkdir()
        new_root.mkdir()
        rows = [("S1", "ID-1", "100", "银行回单"), ("S2", "ID-2", "100", "银行回单")]
        old = CaseFixture(old_root, rows)
        dependency = old.work / "dependencies.json"
        receipt, _ = old.run(dependency_output=dependency)
        new = CaseFixture(new_root, rows, snapshot_id="s2")
        policy = new.config.read_text(encoding="utf-8").replace('name = "qwen3.8-flash"', 'name = "qwen3.8-flash-new"')
        new.config.write_text(policy, encoding="utf-8")
        result, _ = new.run(previous=previous(receipt, dependency), dependency_output=new.work / "dependencies.json")
        self.assertEqual(result["reuse"]["reused_fragment_ids"], [])
        # 取消显式证据绑定的事项属于开放式查询，即使结果支持也不具备可复用资格。
        new.profile["direction_review"]["checks"]["check-0-0"]["requirements"][0].pop("evidence_id")
        result, _ = new.run("open.json", previous=previous(receipt, dependency), dependency_output=new.work / "open-deps.json")
        self.assertFalse(get_json(new.work / "open-deps.json")["fragments"]["b1"]["eligible"])
