import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep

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
