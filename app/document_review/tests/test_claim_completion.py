import unittest
from unittest.mock import Mock

from document_review.claim_completion import align, completion_bindings, pending_on_resume
from document_review.claim_results import nested_citation, partial_party_declaration
from document_review.upstream import profile_for


class ClosureTests(unittest.TestCase):
    def test_resume_only_unattempted_checks_on_unchanged_reused_fragments(self):
        tasks = self.tasks(10)
        rows = [{"check_id": cid, "binding": task["binding"], "fragment_id": task["fragment"],
                 "dispatch_state": "NOT_EXECUTED", "reason": "CLAIM_RESULT_MISSING"} for cid, task in tasks.items()]
        receipt = {"summary": {"complete": False}, "claim_review": {"checks": rows}}
        rows[1]["alignment"] = {"blocked": "CASE_BUDGET_EXCEEDED"}
        rows[2]["reason"] = "D5_CHECK_NOT_RELEASED"
        rows[3]["fragment_id"] = "f1"
        rows[5]["binding"] = "old"
        rows[6]["result_refs"] = [{"kind": "EVIDENCE_CLAIM"}]
        rows[7]["dispatch_state"] = "ORDINARY_EXECUTED"
        rows[8]["alignment"] = {"relation": "NONE"}
        reused = {"f0", "f1", "f2", "f3"}
        pending = pending_on_resume(tasks, receipt, reused)
        self.assertEqual(pending, {"0"})
        model = Mock(return_value={"rows": [{"row": 0, "candidate": 0, "relation": "SAME"}]})
        self.assertEqual(set(align(tasks, {}, timeout=90, model=model, allowed_fragments=set(),
                                   allowed_checks=pending)), {"0"})
        for override in ({"summary": {"complete": True}}, {"reuse": {"claimSelection": {"target": "f0"}}}):
            self.assertFalse(pending_on_resume(tasks, {**receipt, **override}, reused))

    def test_partial_identity_requires_literal_name_and_nested_roles(self):
        def partial(quote, statement):
            return partial_party_declaration({"element_type": "E-SUBJ", "polarity": "AFFIRM",
                                             "modality": "ASSERTED", "statement": quote}, quote, statement)
        self.assertTrue(partial("被答辩人（原告）：李小甲", "本案原告为李小甲"))
        self.assertTrue(partial("答辩人：\u200b 李小甲", "李小甲是本案被告及答辩人"))
        self.assertFalse(partial("被答辩人（原告）：李小甲", "本案被告为李小甲"))
        self.assertFalse(partial("被答辩人（原告）：李小甲", "本案原告为李小乙"))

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

    def test_scope_difference_uses_only_approved_fallback_and_revalidates_both_caches(self):
        tasks = self.tasks(2)
        previous = align(tasks, {}, timeout=90, model=Mock(return_value={"rows": [
            {"row": 0, "candidate": None, "relation": "NONE"},
            {"row": 1, "candidate": 0, "relation": "PARTIAL"}]}))
        for cid, task in tasks.items():
            task["fallback"] = {**task, "mode": "evidence", "ids": [cid], "candidates": [{"quote": "证据" + cid}]}
        model = Mock(return_value={"rows": [{"row": 0, "candidate": 0, "relation": "OPPOSE"}]})
        limited = align(tasks, previous, timeout=90, model=model, allowed_fragments=set())
        self.assertNotIn("assessment", limited["0"])
        model.assert_not_called()
        result = align(tasks, previous, timeout=90, model=model)
        self.assertEqual(result["0"]["assessment"]["relation"], "OPPOSE")
        self.assertNotIn("assessment", result["1"])
        self.assertEqual([r["mode"] for r in model.call_args.args[1]["rows"]], ["evidence"])
        cached = align(tasks, result, timeout=90, model=model)
        self.assertTrue(cached["0"]["assessment"]["reused"])
        model.assert_called_once()
        tasks["0"]["fallback"]["candidates"][0]["quote"] = "变更后的证据"
        model.side_effect = TimeoutError
        retry = align(tasks, result, timeout=90, model=model)
        self.assertTrue(retry["0"]["reused"])
        self.assertNotIn("assessment", retry["0"])
        self.assertEqual(model.call_count, 2)

    def test_invalid_evidence_batch_is_isolated_without_accepting_bad_rows(self):
        tasks = self.tasks(3)
        for task in tasks.values():
            task["mode"] = "evidence"
        model = Mock(side_effect=[{"rows": [{"row": i, "candidate": 0, "relation": "PARTIAL"} for i in range(3)]},
                                  {"rows": [{"row": 0, "candidate": None, "relation": "NONE"}]},
                                  {"rows": [{"row": 0, "candidate": 1, "relation": "SUPPORT"}]},
                                  {"rows": [{"row": 0, "candidate": 0, "relation": "OPPOSE"}]}])
        result = align(tasks, {}, timeout=90, model=model)
        self.assertEqual({k: row["relation"] for k, row in result.items()}, {"0": "NONE", "2": "OPPOSE"})
        self.assertEqual(model.call_count, 4)
        self.assertTrue(all("SAME" not in call.args[0] for call in model.call_args_list))

    def test_new_mismatch_and_follow_up_share_budget_and_timeout(self):
        from desktop_backend.task_cost import BudgetError
        tasks = self.tasks(1)
        tasks["0"]["fallback"] = {**tasks["0"], "mode": "evidence"}
        model = Mock(side_effect=[{"rows": [{"row": 0, "candidate": None, "relation": "NONE"}]},
                                  BudgetError("CASE_BUDGET_EXCEEDED")])
        result = align(tasks, {}, timeout=90, model=model)
        self.assertEqual([call.args[1]["rows"][0]["mode"] for call in model.call_args_list], ["align", "evidence"])
        self.assertEqual(result["0"]["blocked"], "CASE_BUDGET_EXCEEDED")
        self.assertEqual(result["0"]["relation"], "NONE")
        self.assertNotIn("assessment", result["0"])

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
