import unittest
from unittest.mock import Mock

from document_review.claim_completion import align, completion_bindings
from document_review.claim_results import nested_citation
from document_review.upstream import profile_for


class ClosureTests(unittest.TestCase):
    def test_original_approval_needs_exact_anchor_and_cannot_override_defer(self):
        anchor = {"start": 1, "end": 3, "quote": "交付"}
        candidates = [{"candidate_id": "a", "claim": {"binding": "bound"}, "anchors": [anchor]}]
        original = {"decision": "approved", "anchors": [{**anchor, "origin": "WORKING_DOCUMENT"}]}
        selected = {"originalApproval": {"a": original}}
        self.assertEqual(completion_bindings(selected, candidates), {"a": "bound"})
        self.assertFalse(completion_bindings({**selected, "claimApproval": {"a": {"decision": "deferred"}}}, candidates))
        original["anchors"][0]["start"] += 1
        self.assertFalse(completion_bindings(selected, candidates))

    def tasks(self, count=35):
        return {str(i): {"binding": "v1", "fragment": "f"+str(i % 5), "statement": "甲交付%d元" % i,
                         "quote": "甲交付%d元" % i, "candidates": [{"quote": "交付", "references": ["收款记录"]}]}
                for i in range(count)}

    def test_group_and_reuse_35_bindings(self):
        def compare(_, data, timeout):
            self.assertLessEqual(timeout, 35)
            return {"rows": [{"row": row["row"], "candidate": 0, "relation": "SAME"} for row in data["rows"]]}
        model = Mock(side_effect=compare)
        tasks = self.tasks()
        first = align(tasks, {}, timeout=90, model=model)
        self.assertEqual(len(first), 35)
        self.assertEqual(model.call_count, 4)
        self.assertEqual([r["statement"] for r in model.call_args_list[0].args[1]["rows"][:7]],
                         [tasks[str(i)]["statement"] for i in range(0, 35, 5)])
        model.reset_mock()
        self.assertTrue(all(r["reused"] for r in align(tasks, first, timeout=90, model=model).values()))
        model.assert_not_called()
        tasks["1"]["binding"] = "v2"
        tasks["5"]["candidates"][0]["references"] = ["变更"]
        result = align(tasks, first, timeout=90, model=model)
        self.assertEqual(len(model.call_args.args[1]["rows"]), 2)
        self.assertFalse(result["1"].get("reused"))

    def test_invalid_response_timeout_and_duplicate_rows_stop(self):
        for answer in ([], [{"row": 0, "candidate": 0, "relation": "SAME"}]*10,
                       [{"row": i, "candidate": 1, "relation": "SAME"} for i in range(10)]):
            model = Mock(return_value={"rows": answer})
            self.assertEqual(align(self.tasks(), {}, timeout=90, model=model), {})
            model.assert_called_once()
        model = Mock(side_effect=TimeoutError)
        self.assertEqual(align(self.tasks(), {}, timeout=0, model=model), {})
        model.assert_not_called()
        self.assertEqual(align(self.tasks(), {}, timeout=90, model=model), {})
        model.assert_called_once()

    def test_retry_never_enlarges_fragment_scope(self):
        model = Mock(return_value={"rows": [{"row": 0, "candidate": None, "relation": "NONE"}]})
        tasks = self.tasks(4)
        rows = align(tasks, {}, timeout=90, model=model, allowed_fragments={"f1"})
        self.assertEqual(set(rows), {"1"})
        self.assertEqual(len(model.call_args.args[1]["rows"]), 1)
        cached = align(tasks, rows, timeout=90, model=model, allowed_fragments=set())
        self.assertTrue(cached["1"]["reused"])
        model.assert_called_once()

    def test_budget_stop_preserves_finished_batch(self):
        from desktop_backend.task_cost import BudgetError
        model = Mock(side_effect=[{"rows": [{"row": i, "candidate": None, "relation": "NONE"} for i in range(10)]},
                                  BudgetError("CASE_BUDGET_EXCEEDED")])
        result = align(self.tasks(), {}, timeout=90, model=model)
        self.assertEqual(model.call_count, 2)
        self.assertEqual(sum(r.get("blocked") == "CASE_BUDGET_EXCEEDED" for r in result.values()), 25)
        self.assertEqual(sum(r.get("relation") == "NONE" for r in result.values()), 10)

    def test_exact_nested_citation_needs_unique_verified_source(self):
        quote = "《示例法》第一条"
        text = "依据" + quote + "，应当交付。"
        mapping = {"primary_anchor_refs": [{"start": 6, "end": 6+len(text), "quote": text}]}
        law = {"anchor": {"start": 2, "end": 2+len(quote), "quote": quote}, "kind": "statute",
               "status": "SOURCE_LINKED", "identity": {"id": "l"}, "verification": {"source_status": "LOCATED"}}
        def found(*rows):
            return nested_citation({"element_type": "E-LAW"}, mapping, {"start": 6},
                                   {"text": text, "result": {"legal_references": {"items": rows}}})
        self.assertEqual(found(law), law)
        self.assertIsNone(found(law, law))
        self.assertIsNone(found({**law, "verification": None}))
        self.assertIsNone(found({**law, "anchor": {**law["anchor"], "start": 0}}))

    def test_only_live_approved_bindings(self):
        selected = {"claimApproval": {"1": {"binding": "b", "decision": "approved"},
                                     "2": {"binding": "b", "decision": "deferred"},
                                     "3": {"binding": "old", "decision": "approved"}},
                    "checkCategories": ["facts"], "modelTransfer": True}
        def profile(online=True, **changes):
            return profile_for({"confirmed": {**selected, **changes}, "case": {}, "stage": "first_instance"}, {},
                               {"materials": [], "caseNumbers": []},
                               {"candidates": [{"candidate_id": str(i), "claim": {"binding": "b"}} for i in range(1, 4)]},
                               {"initial_evidence": []}, online=online)
        self.assertEqual(profile()["claim_completion"], {"1": "b"})
        for cfg in [profile(False), profile(modelTransfer=False), profile(claimConfirmationPending=True),
                    profile(checkCategories=["legal"])]:
            self.assertNotIn("claim_completion", cfg)
