"""No live model calls or external legal searches."""
from unittest import TestCase
from unittest.mock import Mock

from document_review.automatic_research import PLAN, automatic_research
from document_review.upstream import profile_for


def profile(online=True, *, statutes=True, cases=True, **updates):
    selected = {"checkCategories": ["facts", "legal"], "scope": "full", "modelTransfer": True,
                "legal": {"automaticResearch": "public-topics-v1", "relatedCases": cases, "statutes": statutes},
                "claimApproval": {"a": {"binding": "current", "decision": "approved"},
                                  "b": {"binding": "prior", "decision": "deferred"}}, **updates}
    return profile_for({"case": {}, "stage": "first_instance", "confirmed": selected, "materials": []}, {},
                       {"caseNumbers": [], "materials": []}, {"candidates": []}, {"initial_evidence": []}, online=online)


def receipt():
    return {"document": {"sha256": "file"}, "claim_review": {"checks": [
        {"check_id": "a", "binding": "current", "element_type": "E-CLAIM", "fragment_id": "f",
         "statement": "合成甲请求赔偿扩大损失73509元", "status": "NEEDS_REVIEW"},
        {"check_id": "b", "binding": "prior", "fragment_id": "f", "statement": "待核原句"}]}}


class DiscoveryTests(TestCase):
    def setUp(self):
        self.client = Mock()
        attempt = [{"status": "LOCATED", "provider": "test"}]
        self.client.search_statutes.return_value = (attempt, [{"name": "示例规则", "article": "示例条款",
                                                               "text": "合成示例中的合理措施"}])
        self.client.search_cases.return_value = (attempt, [{"case_number": "案号一", "excerpt": "示例裁判理由"}])

    def ask(self, prompt, data, timeout):
        self.assertNotIn("待核原句", str(data))
        if prompt == PLAN:
            return {"topics": [{"terms": ["减损义务", "扩大损失"], "rows": [0]},
                               {"terms": ["扩大损失", "减损义务"], "rows": [0]},
                               {"terms": ["合成甲73509"], "rows": [0]}]}
        return {"elements": [{"law": 0, "quote": "合理措施", "fact": "扩大损失", "row": 0,
                              "relation": "match", "reason": "需核对事实"},
                             {"law": 0, "quote": "杜撰条文", "fact": "扩大损失", "row": 0,
                              "relation": "match", "reason": "无效"},
                             {"law": 0, "quote": "合理措施", "fact": "杜撰事实", "row": 0,
                              "relation": "match", "reason": "无效"}],
                "comparisons": [{"case": 0, "quote": "示例裁判理由", "reason": "核对差异"}]}

    def test_unquoted_request_uses_both_directions_and_grounded_elements(self):
        result = automatic_research(receipt(), profile(), self.client, timeout=90, model=self.ask)
        self.assertEqual(result["status"], "REVIEW_REQUIRED")
        topic, = result["topics"]
        self.assertEqual(topic["check_ids"], ["a"])
        self.client.search_statutes.assert_called_once()
        self.assertEqual(self.client.search_cases.call_count, 2)
        self.assertNotEqual(*[call.args[0] for call in self.client.search_cases.call_args_list])
        self.assertNotIn("合成甲", str(self.client.method_calls))
        self.assertNotIn("73509", str(self.client.method_calls))
        candidate, = topic["cases"]
        self.assertEqual(candidate["directions"], ["supporting", "adverse"])
        element, = topic["elements"]
        self.assertEqual(element["evidence"], "unverified")
        self.assertEqual(topic["comparisons"][0]["quote"], "示例裁判理由")

    def test_permissions_and_approval_bindings_are_required(self):
        for cfg in (profile(False), profile(legal={"statutes": True, "guidingCases": True}),
                    profile(modelTransfer=False), profile(checkCategories=["facts"]), profile(scope="facts_amounts"),
                    profile(claimConfirmationPending=True), profile(cases=False, statutes=False)):
            self.assertIsNone(automatic_research(receipt(), cfg, self.client, timeout=60, model=self.ask))
        value = receipt()
        value["claim_review"]["checks"][0]["binding"] = "changed"
        result = automatic_research(value, profile(), self.client, timeout=60, model=Mock(side_effect=AssertionError))
        self.assertEqual(result["gaps"], ["NO_BOUND_CLAIMS"])
        self.assertFalse(self.client.method_calls)

    def test_permissions_are_independent_and_no_source_is_not_success(self):
        self.client.search_statutes.side_effect = TimeoutError
        topic, = automatic_research(receipt(), profile(cases=False), self.client, timeout=60, model=self.ask)["topics"]
        self.client.search_cases.assert_not_called()
        self.assertFalse(topic["searches"]["statutes"]["complete"])
        self.assertFalse(topic["elements"])
        self.client.reset_mock()
        cfg = profile(statutes=False)
        cfg["automatic_research"]["excluded_numbers"] = ["案号一"]
        topic, = automatic_research(receipt(), cfg, self.client, timeout=60, model=self.ask)["topics"]
        self.client.search_statutes.assert_not_called()
        self.assertEqual(topic["cases"], [])

    def test_grounded_status_and_reuse_only_for_identical_claims(self):
        def plan(prompt, data, timeout):
            if prompt == PLAN:
                return {"topics": [{"terms": ["减损义务"], "rows": [0]}]}
            return self.ask(prompt, data, timeout)
        value = receipt()
        check = value["claim_review"]["checks"][0]
        check.update(status="SUPPORTED", source_results=[{"source_kind": "CASE_EVIDENCE", "status": "SUPPORTED",
                                                          "reference_ids": ["evidence"]}])
        prior = automatic_research(value, profile(), self.client, timeout=60, model=plan)
        self.assertEqual(prior["topics"][0]["elements"][0]["evidence"], "supported")
        self.client.reset_mock()
        self.assertEqual(automatic_research(value, profile(), self.client, timeout=60, model=plan, previous=prior), prior)
        self.assertFalse(self.client.method_calls)
        partial = {**prior, "gaps": ["TIME_LIMIT"]}
        recovered = automatic_research(value, profile(), self.client, timeout=60, model=plan, previous=partial)
        self.assertEqual(recovered["topics"], prior["topics"])
        self.assertFalse(self.client.method_calls)
        check.update(status="CONTRADICTED")
        next_report = automatic_research(value, profile(), self.client, timeout=60, model=plan, previous=prior)
        self.assertEqual(next_report["topics"][0]["elements"][0]["evidence"], "disputed")
        self.client.search_statutes.assert_called_once()
