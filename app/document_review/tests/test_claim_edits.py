import unittest
import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from document_review.association import snapshot_identity
from document_review.claim_edits import apply_edit, apply_ledger, claim_closure, original_only_ids, plan_binding
from document_review.claim_handoff import claim_binding, claim_metadata
from document_review.decomposition_normalization import anchor_key
from document_review.decomposition import build_decomposition, fingerprint
from document_review.decomposition_claims import extract_decomposition
from document_review.decomposition_review import review_decomposition
from document_review.incremental import restrict_claim_reuse
from document_review.docx import read_document
from document_review.upstream import check_candidates
from desktop_backend.claim_operations import edit, edit_selection_scope, page, pending_edit_review, preview, selection_scope, pending_supplements, supplement_selection_scope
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

    def test_supplement_scope_requires_current_material_and_confirmation(self):
        plan = deepcopy(self.plan)
        doc = {'id': 'draft'}
        selected = self.fact['check_id']
        plan['dispatch_mapping'] = [{'check_id': row['check_id'], 'fragment_id': 'one' if row['check_id'] == selected else 'two'} for row in plan['checks']]
        task = {'id': 'task', 'documentId': 'draft', 'affectedDocuments': ['draft'], 'anchors': self.fact['anchors'], 'attachments': ['m'], 'checked': {}}
        snapshot = {'materials': [{'id': 'm', 'file': {'hash': 'a' * 64}, 'status': 'ready', 'parseRevision': 1, 'regions': [{'text': '收款凭证'}]}], 'supplementTasks': [task]}
        receipt = {'historyRunId': 'prior', 'scope': {'index_generation': 'old'}, 'document': {'sha256': plan['input_identity']['document_version']}}
        manifest = {'documents': [{'document_id': 'm'}]}
        tasks = pending_supplements(snapshot, doc, receipt)
        self.assertEqual(tasks, [task])
        scope = supplement_selection_scope(plan, doc, receipt, snapshot, tasks, ['task'], ['one', 'two'], manifest)
        self.assertTrue(scope['full_scope_required'])
        self.assertEqual(scope['required_fragment_ids'], ['one', 'two'])
        self.assertEqual(scope['supplement_task_ids'], ['task'])
        with self.assertRaises(RequestError):
            supplement_selection_scope(plan, doc, receipt, snapshot, tasks, [], ['one', 'two'], manifest)
        with self.assertRaises(RequestError):
            supplement_selection_scope(plan, doc, receipt, snapshot, tasks, ['task'], ['one', 'two'], {'documents': []})
        task['checked']['draft'] = {'binding': scope['supplement_bindings']['task']}
        self.assertEqual(pending_supplements(snapshot, doc, receipt), [task])
        task['checked']['draft']['runId'] = 'reviewed'
        self.assertEqual(pending_supplements(snapshot, doc, receipt), [])
        snapshot['materials'][0]['parseRevision'] = 2
        self.assertEqual(pending_supplements(snapshot, doc, receipt), [task])
        snapshot['materials'][0]['status'] = 'error'
        self.assertTrue(supplement_selection_scope(plan, doc, receipt, snapshot, [task], ['task'], ['one', 'two'], manifest)['full_scope_required'])
        snapshot['materials'][0]['regions'] = []
        with self.assertRaises(RequestError):
            supplement_selection_scope(plan, doc, receipt, snapshot, [task], ['task'], ['one', 'two'], manifest)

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

    def test_saved_receipt_allows_bound_pagination_but_not_edits_or_stale_sources(self):
        from desktop_backend import preparation
        from desktop_backend.claim_operations import current_plan
        from document_review.decomposition import PLAN_FILE

        workspace = MagicMock()
        workspace.root = Path(self.enterContext(TemporaryDirectory()))
        root = workspace.root / "cases" / "case" / "prepared"
        index, doc = root / "indexes" / ("a" * 64), root / "documents" / ("b" * 64)
        index.mkdir(parents=True)
        associated = doc / "associated"
        associated.mkdir(parents=True)
        plan = deepcopy(self.plan)
        identity = plan["input_identity"]
        confirmed = {"confirmed": True, "sourceInputsKey": "inputs"}
        identity.update(document_id="draft", confirmed_context_digest=fingerprint(confirmed),
                        source_key="source", material_restrictions=[])
        plan["association"] = {"run_key": "saved-association"}
        binding = plan_binding(plan)
        summary = {"upstream": {"decomposition": {"planBinding": binding}}}
        saved = {"document_version": identity["document_version"], "index_generation": "generation",
                 "association_run_key": "saved-association"}
        workspace.latest.return_value = {"revision": 2, "snapshot": {"documents": [{"id": "draft"}],
            "harnessReceipts": {"draft": {"claimReview": {"binding": saved}}}}}
        request = {"caseId": "case", "revision": 2, "review": {"documentId": "draft",
            "hash": identity["document_version"], "stage": identity["stage"]},
            "claimPage": {"planBinding": binding, "limit": 1}}
        upstream = {"confirmed": confirmed, "sourceInputsKey": "inputs", "sourceKey": "source"}
        self.enterContext(patch.object(preparation, "inputs", return_value=({}, {}, [], "new", "new", {}, [], upstream)))
        caches = {index.name: (index, {"generation": "generation"}),
                  doc.name: (doc, {"generation": "generation", "summary": summary})}
        self.enterContext(patch.object(preparation, "cached", side_effect=lambda w, case, kind, key: caches.get(key)))
        preparation.write_json(associated / PLAN_FILE, plan)
        preparation.write_json(associated / "connections.json", {"snapshot": plan["snapshot"], "scope": {}})
        self.enterContext(patch("desktop_backend.claim_operations.rebind_decomposition"))
        self.assertEqual(page(workspace, request)["total"], len(plan["checks"]))
        with self.assertRaises(RequestError):
            current_plan(workspace, request)
        with self.assertRaises(RequestError):
            page(workspace, {**request, "claimPage": {"planBinding": binding, "targets": []}})
        upstream["sourceInputsKey"] = "changed"
        with self.assertRaises(RequestError):
            page(workspace, request)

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

    def test_remove_restore_keeps_original_independent_review_and_sources(self):
        original = deepcopy(self.plan)
        selected = self.requests[0]
        operation, details = preview(self.plan, self.request("REMOVE", [selected]))
        operation["affectedCheckIds"] = details["affectedCheckIds"]
        ledger = {"schemaVersion":1,"revision":1,"operations":[operation]}
        ledger["digest"] = fingerprint(ledger)
        removed = apply_ledger(deepcopy(original), ledger)
        cid = selected["check_id"]
        self.assertEqual(original_only_ids(removed), {cid})
        self.assertEqual(removed["source_requirements"], original["source_requirements"])
        self.assertEqual(removed["coverage"], original["coverage"])
        self.assertEqual(removed["review"]["released_check_ids"], original["review"]["released_check_ids"])
        updated = next(row for row in removed["checks"] if row["check_id"] == cid)
        self.assertNotEqual(claim_binding(removed, updated), claim_binding(original, selected))
        self.plan = removed
        with self.assertRaises(RequestError):
            preview(removed, self.request("REMOVE", [updated]))
        with self.assertRaises(RequestError):
            preview(removed, self.request("ATTRIBUTION", [updated], [{"speaker":"被告"}]))
        restore, details = preview(removed, self.request("RESTORE", [updated]))
        restore["affectedCheckIds"] = details["affectedCheckIds"]
        ledger = {"schemaVersion":1,"revision":2,"operations":[operation,restore]}
        ledger["digest"] = fingerprint(ledger)
        restored = apply_ledger(deepcopy(original), ledger)
        self.assertFalse(original_only_ids(restored))
        self.assertEqual(restored["source_requirements"], original["source_requirements"])
        self.assertEqual(restored["manual_edits"]["pending_edit_ids"], [])

    def test_edit_scope_includes_original_fragment_and_requires_full_scope_on_stale_inputs(self):
        plan = deepcopy(self.plan)
        selected = self.requests[0]
        anchor = selected["anchors"][0]
        plan["association"] = {"fragments":[{"fragment_id":"one","block_id":anchor["block_id"],"start":anchor["start"],"end":anchor["end"]}]}
        plan["dispatch_mapping"] = [{"check_id":selected["check_id"],"fragment_id":"one"}]
        identity = plan["input_identity"]
        operation = {"editId":"edit","documentVersion":identity["document_version"],"indexGeneration":identity["index_generation"],
                     "affectedCheckIds":[selected["check_id"]],"parentAnchors":[{"anchors":[anchor]}]}
        ledger = {"schemaVersion":1,"revision":1,"operations":[operation]}
        ledger["digest"] = fingerprint(ledger)
        document = {"claimEdits":ledger,"phase":"awaiting"}
        receipt = {"document":{"sha256":identity["document_version"]},"scope":{"index_generation":identity["index_generation"]}}
        self.assertTrue(pending_edit_review(document,receipt))
        selected_scope = edit_selection_scope(plan, document, receipt, 1, ["one","two"])
        self.assertEqual(selected_scope["required_fragment_ids"], ["one"])
        self.assertIn(selected["check_id"], selected_scope["affected_check_ids"])
        self.assertFalse(selected_scope["allow_expansion"])
        with self.assertRaises(RequestError):
            edit_selection_scope(plan,document,receipt,2,["one","two"])
        stale = {**receipt,"scope":{"index_generation":"changed"}}
        self.assertEqual(edit_selection_scope(plan,document,stale,1,["one","two"])["required_fragment_ids"],["one","two"])

    def test_modify_necessary_source_retains_real_anchor_and_release(self):
        target = self.requests[0]
        self.plan["dispatch_mapping"] = [{"check_id":target["check_id"],"fragment_id":"one","primary_anchor_refs":target["anchors"]}]
        anchors = [{key:anchor[key] for key in ("start","end","quote")} for anchor in target["anchors"]]
        choice = {"approved":True,"issue":"核对货款","kinds":["合同"],"anchors":anchors,"claimBinding":claim_binding(self.plan,target)}
        operation, details = preview(self.plan,self.request("CONFIGURE",[target],[{"choice":choice}]))
        self.assertEqual(details["outputs"][0]["state"],"VERIFIED")
        rebuilt,_ = apply_edit(self.plan,operation)
        self.assertEqual(rebuilt["source_requirements"],self.plan["source_requirements"])
        self.assertNotEqual(details["outputs"][0]["binding"],choice["claimBinding"])
        bad = choice | {"claimBinding":"wrong"}
        with self.assertRaises(RequestError):
            preview(self.plan,self.request("CONFIGURE",[target],[{"choice":bad}]))

    def test_edit_commit_persists_pending_approval_and_immutable_title_only(self):
        workspace = MagicMock()
        current = {"revision":1,"snapshot":{"documents":[{"id":"draft","phase":"complete","items":[],"reviewContext":{"confirmed":True,"claimConfirmationPending":False}}]}}
        workspace.latest.side_effect = lambda *_: current
        def save(case_id, revision, snapshot, prior, **flags):
            current.update(revision=revision+1,snapshot=snapshot)
        workspace.save.side_effect = save
        req = self.request("RENAME",[self.requests[0]],[{"title":"支付货款"}]) | {"caseId":"case","review":{"documentId":"draft"},"op":"previewClaimEdit"}
        with patch("desktop_backend.claim_operations.current_plan", return_value=(self.plan,None)), patch("desktop_backend.claim_operations.preparation.check_current"):
            result = edit(workspace,req)
            workspace.save.assert_not_called()
            self.assertTrue(result["displayOnly"])
            edit(workspace,req | {"op":"commitClaimEdit","claimEdit":req["claimEdit"] | {"previewDigest":result["previewDigest"]}})
            document = current["snapshot"]["documents"][0]
            self.assertNotIn("claimEdits",document)
            self.assertEqual(document["phase"],"complete")
            self.assertFalse(document["reviewContext"]["claimConfirmationPending"])
            req = self.request("REMOVE",[self.requests[0]]) | {"caseId":"case","review":{"documentId":"draft"},"op":"previewClaimEdit","revision":2}
            req["claimEdit"]["approveOutputs"] = True
            result = edit(workspace,req)
            submitted = req | {"op":"commitClaimEdit","claimEdit":req["claimEdit"] | {"previewDigest":result["previewDigest"]}}
            edit(workspace,submitted)
            document = current["snapshot"]["documents"][0]
            self.assertTrue(document["reviewContext"]["claimConfirmationPending"])
            self.assertEqual(document["claimEdits"]["revision"],1)
            self.assertEqual(document["phase"],"awaiting")
            self.assertEqual(edit(workspace,submitted)["revision"],3)
            self.assertEqual(workspace.save.call_count,2)


if __name__ == "__main__":
    unittest.main()
