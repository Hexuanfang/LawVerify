from dataclasses import replace
from threading import Barrier
import unittest

import test_service as fixtures
import test_verify_direction_applicability as temporal
from test_verify_direction_reasoning import ArgumentFixture
from test_verify_direction_context import http


POSITIVE = "设备交付 合同履行 返还支持"
NEGATIVE = "设备交付 返还请求被驳回"
PUBLIC_NUMBER = "(2023)沪0101民初55号"


class SearchSource(temporal.HistoricalSource):
    def __init__(self, adverse="NOT_FOUND", supporting=True):
        super().__init__()
        self.queries = []
        self.adverse = adverse
        self.supporting = supporting

    def search_cases(self, query, *, timeout):
        self.queries.append(query)
        if query == POSITIVE and self.supporting:
            return ([{"provider": "yuandian", "status": "NOT_FOUND"}, {"provider": "pkulaw", "status": "LOCATED"}],
                    [{"provider": "pkulaw", "case_number": PUBLIC_NUMBER, "court": "合成法院"}])
        status = self.adverse if query == NEGATIVE else "NOT_FOUND"
        return [{"provider": "yuandian", "status": status}, {"provider": "pkulaw", "status": status}], []


def activate(profile, issue="issue", *, fact="f1", rule="rule", trigger=True, permit=True):
    profile["direction_review"]["issues"][issue]["case_search"] = trigger
    if permit:
        profile.setdefault("legal_egress", {}).setdefault("issue_case_search", []).append(issue)
    profile.setdefault("comparisons", {})[issue] = {
        "rule_id": rule, "facts": [fact], "scope_label": "合成公开案例检索",
        "public_queries": {"supporting": POSITIVE, "adverse": NEGATIVE}}
    return profile


class DirectionCaseSearchTests(unittest.TestCase):
    def test_slow_explicit_case_does_not_block_either_issue_query_or_citation_binding(self):
        scenario = ArgumentFixture()
        activate(scenario.profile)
        number = "(2022)沪0101民初66号"
        anchor = "（2022）沪0101民初66号"
        fragment = scenario.fragment + "\n法律引证：" + anchor + "。"
        scenario.authority = replace(scenario.authority, text=scenario.authority.text.replace(scenario.fragment, fragment))
        scenario.payload["fragment"] = fragment
        scenario.profile["legal_egress"]["external_case_numbers"] = [number]
        scenario.profile["direction_review"]["issues"]["issue"]["citation_anchors"] = [anchor]
        rendezvous = Barrier(3)

        class Source(SearchSource):
            def search_cases(self, query, *, timeout):
                rendezvous.wait(3)
                return super().search_cases(query, timeout=timeout)

            def case(self, number, court, version, part, *, timeout):
                rendezvous.wait(3)
                return [{"provider": "yuandian", "status": "NOT_FOUND"}], []

        code, result = scenario.result(source=Source())
        self.assertEqual(code, 200)
        citation, = result["legal_references"]["items"]
        issue, = result["review"]["issues"]
        self.assertEqual(citation["identity"]["case_number"], number)
        self.assertEqual(issue["citation_ids"], [citation["citation_id"]])
        self.assertEqual(issue["citation_display_order"], [citation["citation_id"]])
        self.assertEqual(issue["case_comparison"]["directions"]["supporting"]["status"], "CANDIDATES_FOUND")

    def test_d06_1_distinct_egress_and_only_reviewed_public_words_leave(self):
        for trigger, permit in ((False, True), (True, False), (True, True)):
            with self.subTest(trigger=trigger, permit=permit):
                scenario = ArgumentFixture()
                activate(scenario.profile, trigger=trigger, permit=permit)
                scenario.profile["legal_egress"]["external_case_numbers"] = ["(2020)私有案卷案号123号"]
                source = SearchSource()
                status, answer = scenario.result(source=source)
                self.assertEqual(status, 200)
                issue = answer["review"]["issues"][0]
                self.assertCountEqual(source.queries, [POSITIVE, NEGATIVE] if trigger and permit else [])
                if not trigger:
                    self.assertNotIn("case_comparison", issue)
                elif not permit:
                    self.assertEqual(issue["case_comparison"]["search_status"], "MCP_EGRESS_NOT_AUTHORIZED")
                else:
                    self.assertEqual(issue["case_comparison"]["directions"]["supporting"]["candidates"][0]["case_number"],
                                     PUBLIC_NUMBER)

    def test_d06_2_provider_fallback_empty_and_fault_are_distinct(self):
        for fault, supporting in (("TIMEOUT", True), ("ACCESS_DENIED", True), ("NOT_FOUND", False)):
            with self.subTest(fault=fault):
                scenario = ArgumentFixture()
                activate(scenario.profile)
                status, result = scenario.result(source=SearchSource(fault, supporting))
                self.assertEqual(status, 200)
                cases = result["review"]["issues"][0]["case_comparison"]
                self.assertEqual(cases["directions"]["adverse"]["status"], fault)
                if supporting:
                    self.assertEqual(cases["status"], "INCOMPLETE")
                    self.assertEqual(result["conclusion"]["status"], "INCOMPLETE")
                    self.assertEqual(cases["directions"]["supporting"]["providers"][1]["provider"], "pkulaw")
                    self.assertEqual(cases["directions"]["supporting"]["candidates"][0]["status"], "CANDIDATE_ONLY")
                else:
                    self.assertEqual(cases["search_status"], "NO_RELATED_CASE_FOUND_IN_SCOPE")

    def test_d06_3_scope_reuse_and_explicit_citations_keep_their_budget(self):
        runner = temporal.DirectionApplicabilityTests()
        runner.setUp()

        def configure(profile):
            for i in (1, 2):
                activate(profile, f"issue-{i}", fact=f"fact-{i}", rule=f"rule-{i}")

        result, source = runner.scenario(["交付时点：2020-01-03", "另一交付：2020-01-03"],
                                         [temporal.law_rule, temporal.law_rule], legal=SearchSource(), configure=configure)
        self.assertCountEqual(source.queries, [POSITIVE, NEGATIVE])
        self.assertTrue(all(item["review"]["issues"][0]["case_comparison"]["directions"]["supporting"]["candidates"]
                            for item in result["items"]))

        scenario = ArgumentFixture()
        activate(scenario.profile)
        added = "。".join(f"《合成示例{i}条例》第一条" for i in range(1, 7)) + "。"
        extended = scenario.fragment + "\n" + added
        authority = replace(scenario.authority, text=scenario.authority.text.replace(scenario.fragment, extended))

        class Model(fixtures.Model):
            def call(self, stage, payload, timeout):
                if stage == "split":
                    text = payload["fragment"]
                    return {"claims": [], "excluded_spans": [{"start": 0, "end": len(text), "quote": text,
                                                               "reason": "合成既有审查"}], "overflow": False}
                return super().call(stage, payload, timeout)

        source = SearchSource()
        code, value = http(scenario.fixture, authority, scenario.payload | {"fragment": extended},
                           scenario.profile, model=Model(), legal_sources=source, settings=scenario.settings)
        self.assertEqual(code, 200)
        self.assertEqual(len(source.calls), 7)
        self.assertEqual(source.queries, [POSITIVE])
        self.assertEqual(value["review"]["issues"][0]["case_comparison"]["directions"]["adverse"]["status"],
                         "LEGAL_QUERY_LIMIT")
        self.assertEqual(len(value["legal_references"]["items"]), 6)
