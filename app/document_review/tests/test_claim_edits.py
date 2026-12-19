import unittest
import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from document_review.association import snapshot_identity
from document_review.claim_edits import apply_edit, apply_ledger, claim_closure, plan_binding
from document_review.claim_handoff import claim_binding, claim_metadata
from document_review.decomposition_normalization import anchor_key
from document_review.decomposition import build_decomposition, fingerprint
from document_review.decomposition_claims import extract_decomposition
from document_review.decomposition_review import review_decomposition
from document_review.incremental import restrict_claim_reuse
from document_review.docx import read_document
from document_review.upstream import check_candidates
from desktop_backend.claim_operations import page, preview, selection_scope
from desktop_backend.files import RequestError
from test_screening import docx, paragraph


class ClaimEditTests(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "draft.docx"
        docx(path, "".join(paragraph(text) for text in ("民事起诉状", "原告：甲。", "被告：乙。",
             "诉讼请求：判令被告支付货款。", "判令被告承担诉讼费。", "事实与理由：原告已于2025年1月1日交付货物并收取货款。")))
        report = read_document(path, include_structure=True)
        scope = {"case_id": "case", "snapshot_id": "app-1", "index_generation": "generation"}
        structure = build_decomposition(report, scope, snapshot_identity(scope, report), {"track": "litigation", "stage": "first_instance"}, {},
                                        context={"filename": "民事起诉状.docx", "confirmed_type": "民事起诉状"})
        self.plan = review_decomposition(structure, extract_decomposition(structure))
        self.requests = [row for row in self.plan["checks"] if row["element_type"] == "E-CLAIM"]
        self.fact = next(row for row in self.plan["checks"] if row["element_type"] == "E-FACT")

    def request(self, action, targets, outputs=()):
        return {"revision": 1, "claimEdit": {"planBinding": plan_binding(self.plan), "action": action, "reviewer": "测试律师",
                "reason": "固定验收理由", "targets": [{"checkId": row["check_id"], "binding": claim_binding(self.plan, row)} for row in targets],
                "outputs": list(outputs)}}

    def test_merge_and_split_recompute_graph_without_automatic_release(self):
        operation, details = preview(self.plan, self.request("MERGE", self.requests))
        self.assertEqual(len(details["outputs"]), 1)
        self.assertEqual(details["outputs"][0]["state"], "UNRESOLVED")
        rebuilt, _ = apply_edit(self.plan, operation)
        self.assertEqual(len([row for row in rebuilt["checks"] if row["element_type"] == "E-CLAIM"]), 1)
        self.assertFalse(set(row["check_id"] for row in self.requests) & set(rebuilt["review"]["released_check_ids"]))
        operation["affectedCheckIds"] = details["affectedCheckIds"]
        ledger = {"schemaVersion": 1, "revision": 1, "operations": [operation]}
        ledger["digest"] = fingerprint(ledger)
        result = apply_ledger(deepcopy(self.plan), ledger)
        self.assertEqual(result["manual_edits"]["pending_edit_ids"], [])
        self.assertEqual(result["manual_edits"]["edit_digest"], ledger["digest"])
        merged = next(row for row in result["checks"] if row["element_type"] == "E-CLAIM")
        self.plan = result
        _, split = preview(result, self.request("SPLIT", [merged], [{"anchors": [a]} for a in merged["anchors"]]))
        self.assertEqual(len(split["outputs"]), 2)
        self.assertTrue(all(row["state"] == "VERIFIED" for row in split["outputs"]))

    def test_edit_rebuild_keeps_one_diagnostic_per_source_range_and_reason(self):
        plan = self.plan
        # 模拟已有独立复核范围和重新生成覆盖记录相同的情况。
        before = plan["review"]["unresolved_ranges"]
        self.assertTrue(before)
        plan["review"]["unresolved_ranges"] = before + deepcopy(before)
        operation,_ = preview(plan,self.request("MERGE",self.requests))
        merged,_ = apply_edit(plan,operation)
        merged["plan_digest"]=fingerprint(merged)
        self.plan = merged
        targets=[row for row in merged["checks"] if row["element_type"]=="E-CLAIM"]
        operation,_ = preview(merged,self.request("SPLIT",targets,[{"anchors":[a]} for a in targets[0]["anchors"]]))
        corrected,_ = apply_edit(merged,operation)
        for result in (merged,corrected):
            records=result["review"]["unresolved_ranges"]
            keyed={(*anchor_key(row),row.get("reason")) for row in records}
            self.assertEqual(len(records),len(keyed))
        before_keys={(*anchor_key(row),row.get("reason")) for row in before}
        after_keys={(*anchor_key(row),row.get("reason")) for row in corrected["review"]["unresolved_ranges"]}
        fact_anchor=self.fact["anchors"][0]
        self.assertTrue({key for key in before_keys if key[:3]==anchor_key(fact_anchor)[:3]} <= after_keys)

    def test_attribution_preserved_as_unresolved_and_stale_binding_rejected(self):
        operation, details = preview(self.plan, self.request("ATTRIBUTION", [self.requests[0]], [{"speaker": "被告"}]))
        self.assertEqual(details["outputs"][0]["speaker"], "被告")
        self.assertEqual(details["outputs"][0]["state"], "UNRESOLVED")
        request = self.request("ATTRIBUTION", [self.requests[0]], [{"speaker": "被告"}])
        request["claimEdit"]["targets"][0]["binding"] = "bad"
        with self.assertRaises(RequestError):
            preview(self.plan, request)
        operation["indexGeneration"] = "previous"
        ledger = {"schemaVersion": 1, "revision": 1, "operations": [operation]}
        ledger["digest"] = fingerprint(ledger)
        self.assertEqual(apply_ledger(deepcopy(self.plan), ledger)["manual_edits"]["pending_edit_ids"], [operation["editId"]])
        renewed, _ = preview(self.plan, self.request("ATTRIBUTION", [self.requests[0]], [{"speaker":"被告"}]) | {"revision":2})
        ledger = {"schemaVersion":1,"revision":2,"operations":[operation,renewed]}
        ledger["digest"] = fingerprint(ledger)
        self.assertEqual(apply_ledger(deepcopy(self.plan), ledger)["manual_edits"]["pending_edit_ids"], [])

    def test_split_rejects_dropped_words_and_tampered_utf16(self):
        anchor = self.fact["anchors"][0]
        quote = anchor["quote"]
        end = quote.index("并")
        first = {**anchor, "end": anchor["start"]+end, "quote": quote[:end]}
        last = {**anchor, "start": anchor["start"]+end+1, "quote": quote[end+1:]}
        with self.assertRaises(RequestError):
            preview(self.plan, self.request("SPLIT", [self.fact], [{"anchors": [first]}, {"anchors": [last]}]))
        first["quote"] = "伪造"
        with self.assertRaises(RequestError):
            preview(self.plan, self.request("SPLIT", [self.fact], [{"anchors": [first]}, {"anchors": [last]}]))

    def test_selection_closes_groups_and_shared_fragments(self):
        plan = deepcopy(self.plan)
        first, second = [row["check_id"] for row in self.requests]
        related = self.fact["check_id"]
        plan["dispatch_mapping"] = [{"check_id": first, "fragment_id": "one"}, {"check_id": second, "fragment_id": "two"},
                                    {"check_id": related, "fragment_id": "two"}]
        plan["groups"].append({"member_check_ids": [first, second]})
        self.assertTrue({first, second, related} <= claim_closure(plan, {first}))
        scope = selection_scope(plan, [{"checkId": first, "binding": claim_binding(plan, self.requests[0])}])
        self.assertEqual(scope["required_fragment_ids"], ["one", "two"])

    def test_complete_pagination_over_200_independent_claims(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        path = folder / "many.docx"
        docx(path, "".join(paragraph(text) for text in ["民事起诉状", "原告：甲。", "被告：乙。", "诉讼请求："] +
             [f"判令被告支付第{i+1}笔货款人民币{i+1000}元。" for i in range(205)]))
        report = read_document(path, include_structure=True)
        scope = {"case_id": "case", "snapshot_id": "app-1", "index_generation": "generation"}
        struct = build_decomposition(report, scope, snapshot_identity(scope, report), {"track":"litigation","stage":"first_instance"}, {},
                                     context={"filename":"民事起诉状.docx","confirmed_type":"民事起诉状"})
        plan = review_decomposition(struct, extract_decomposition(struct))
        self.assertGreater(len(plan["checks"]), 200)
        draft = {"candidates":[{"candidate_id":row["check_id"],"fragment_id":row["anchors"][0]["block_id"],
                 "kind":"诉请","statement":row["statement"],"anchors":row["anchors"],"suggested_kinds":[],"claim":claim_metadata(plan,row)} for row in plan["checks"]]}
        for name, value in (("review-plan.json",draft),("case.catalog.json",{"initial_evidence":[]}),("connections.json",{"blocks":[]})):
            (folder/name).write_text(json.dumps(value,ensure_ascii=False),encoding="utf-8")
        last = draft["candidates"][-1]["candidate_id"]
        self.assertIn(last,{row["candidate_id"] for row in check_candidates(draft,[],decomposition=plan,include_ids=[last])})
        workspace = MagicMock()
        workspace.latest.return_value = {"revision":1,"snapshot":{"documents":[{"id":"draft"}]}}
        request = {"caseId":"case","revision":1,"review":{"documentId":"draft"}}
        with patch("desktop_backend.claim_operations.current_plan", return_value=(plan, folder)):
            result = []
            for offset in range(0, len(plan["checks"]), 100):
                value = page(workspace, request | {"claimPage":{"kind":"claims","offset":offset,"limit":100,"planBinding":plan_binding(plan)}})
                result.extend(row["check_id"] for row in value["rows"])
                self.assertTrue(all(row["candidate"]["candidate_id"]==row["check_id"] for row in value["rows"]))
            self.assertEqual(result, [row["check_id"] for row in plan["checks"]])
            with self.assertRaises(RequestError):
                page(workspace, request | {"claimPage":{"kind":"claims","limit":101}})

    def test_targeted_recheck_forces_selected_fragment_and_expansion_gate(self):
        dependencies = {"fragments": {name: {} for name in ("one", "two", "three")}}
        selection = {"required_fragment_ids":["one"],"allow_expansion":False}
        receipt = {"reasons":{}}
        reused = {name: {} for name in dependencies["fragments"]}
        self.assertFalse(restrict_claim_reuse(dependencies, reused, receipt, selection))
        self.assertEqual(receipt["claimSelection"]["rerun_fragment_ids"], ["one"])
        self.assertEqual(set(reused), {"two","three"})
        reused.pop("three")
        self.assertTrue(restrict_claim_reuse(dependencies, reused, receipt, selection))
        self.assertEqual(receipt["claimSelection"]["expanded_fragment_ids"], ["three"])
        self.assertFalse(restrict_claim_reuse(dependencies, reused, receipt, selection | {"allow_expansion":True}))


if __name__ == "__main__":
    unittest.main()
