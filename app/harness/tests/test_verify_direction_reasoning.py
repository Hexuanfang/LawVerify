from dataclasses import replace
import unittest

import test_service as fixtures
from evidence_harness.core.contracts import Evidence
from test_verify_direction_applicability import HistoricalSource, law_rule
from test_verify_direction_context import base, http, profile_for, unit


FACTS = ["交付日期：2020-12-30", "标的：合成设备", "履行主体：合成甲"]
CLAIM = "诉请：合成甲返还100元。"
RESULT = "结论：合成甲应返还100元。"
DEFENSE = "合成甲抗辩：已经返还。"
REPLY = "申请人答复：该笔回款另有用途。"
ANALYSES = ["日期已与合同交付条款核对。", "该标的落入经核对的合同范围。", "关于主体，合成甲系承担返还义务的一方。"]


class ArgumentFixture:
    def __init__(self, *, conclusion=RESULT):
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        self.fixture = fixture
        self.fragment = "\n".join(FACTS)
        self.authority = replace(fixture.authority, text="\n".join([CLAIM, self.fragment, conclusion,
                                                                   DEFENSE, REPLY, *ANALYSES]))
        bank = fixture.settings.catalog.by_path["银行回单.txt"]
        evidence = {f"e{i}": Evidence(f"e{i}", bank, {"page": i}, quote) for i, quote in enumerate(FACTS, 1)}
        self.settings = replace(fixture.settings, catalog=replace(fixture.settings.catalog, initial=evidence))
        checks = {f"c{i}": unit(self.authority, quote, issue="issue", evidence_id=f"e{i}")
                  for i, quote in enumerate(FACTS, 1)}
        issue = {"title": "返还争点", "rule_ids": ["rule"], "fact_ids": ["f1", "f2", "f3"], "argument_id": "argument"}
        facts = {f"f{i}": {"check_id": f"c{i}", "anchor_quote": quote, "value": quote.split("：")[-1]}
                 for i, quote in enumerate(FACTS, 1)}
        self.profile = profile_for(self.authority, checks, {"issue": issue}) | {
            "facts": facts, "applicability": {"rule": law_rule(self.authority, "f1")},
            "legal_egress": {"statutes": True}}
        self.argument = {
            "approved": True, "snapshot_rule_version": self.authority.snapshot.rule_version, "rule_id": "rule",
            "allowed_effects": ["返还"],
            "premises": [{"id": "norm", "kind": "rule", "requires": []},
                         {"id": "date", "kind": "fact", "requires": [], "fact_id": "f1"},
                         {"id": "conclusion", "kind": "conclusion", "requires": ["norm", "date"]}],
            "elements": [
                {"id": f"el{i}", "name": f"要件{i}", "burden": "主张方", "standard": "合成评审的证明标准",
                 "facts": [f"f{i}"], "analysis_anchor": analysis,
                 "review": {"evidence_ids": [f"e{i}"], "standard_met": True,
                            "authenticity": "CONFIRMED", "legality": "CONFIRMED", "relevance": "CONFIRMED",
                            "probative_value": "CONFIRMED"}}
                for i, analysis in enumerate(ANALYSES, 1)
            ],
            "request": {"kind": "CLAIM", "subjects": ["合成甲"], "amount": "100", "currency": "CNY",
                        "anchor": CLAIM, "effect": "返还"},
            "conclusion": {"subjects": ["合成甲"], "amount": "100", "currency": "CNY",
                           "anchor": conclusion, "effect": "返还"},
            "responses": [{"id": "d", "kind": "DEFENSE", "anchor": DEFENSE, "response_anchor": REPLY}],
        }
        self.profile["structured_arguments"] = {"argument": self.argument}
        self.payload = base(fixture, fragment=self.fragment, review_check_ids=list(checks),
                            initial_evidence=[{"evidence_id": key} for key in evidence])

    def result(self, *, source=None):
        return http(self.fixture, self.authority, self.payload, self.profile, settings=self.settings,
                    legal_sources=source or HistoricalSource())


class DirectionReasoningTests(unittest.TestCase):
    def ruling(self, scenario):
        code, value = scenario.result()
        self.assertEqual(code, 200)
        return value["review"]["issues"][0]["reasoning"]

    def test_d05_1_all_elements_and_independent_missing_fact(self):
        valid = ArgumentFixture()
        ruling = self.ruling(valid)
        self.assertEqual(ruling["status"], "COMPLETE")
        self.assertEqual([row["status"] for row in ruling["elements"]], ["ELEMENT_ESTABLISHED"] * 3)
        missing = ArgumentFixture()
        checks = missing.profile["direction_review"]["checks"]
        checks["c3"]["requirements"][0]["evidence_id"] = "unavailable"
        ruling = self.ruling(missing)
        self.assertEqual(ruling["status"], "REVIEW_REQUIRED")
        self.assertEqual(ruling["elements"][2]["missing_facts"], ["f3"])
        self.assertEqual((ruling["elements"][2]["element_id"], ruling["elements"][2]["burden"]), ("el3", "主张方"))

    def test_d05_2_cycles_causality_identity_and_statutory_values(self):
        scenario = ArgumentFixture()
        argument = scenario.argument
        argument["elements"][0] |= {"kind": "STATUTORY_VALUE"}
        argument["elements"][1] |= {"kind": "CAUSAL", "intermediate_facts": ["unproved-middle"]}
        del argument["elements"][1]["analysis_anchor"]
        argument["premises"][0]["requires"] = ["conclusion"]
        argument["comparisons"] = [{"left": "f2", "right": "f3", "test": "SAME_IDENTITY"},
                                   {"left": "f1", "right": "f2", "test": "MUTUALLY_EXCLUSIVE"}]
        ruling = self.ruling(scenario)
        self.assertEqual(ruling["elements"][0]["status"], "ELEMENT_ESTABLISHED")
        self.assertTrue({"CYCLE_REVIEW_REQUIRED", "IDENTITY_MISMATCH", "CONTRADICTORY_PREMISES",
                         "CAUSAL_PREMISE_REQUIRED", "SUBSUMPTION_REASON_REQUIRED"} <= set(ruling["reasons"]))

    def test_d05_3_defense_and_overclaim_in_litigation_or_arbitration(self):
        conclusion = "结论：合成甲和合成乙返还200元。"
        scenario = ArgumentFixture(conclusion=conclusion)
        scenario.argument["conclusion"] |= {"subjects": ["合成甲", "合成乙"], "amount": "200"}
        del scenario.argument["responses"][0]["response_anchor"]
        for procedure, kind in [({"track": "litigation", "stage": "first_instance"}, "CLAIM"),
                                ({"track": "arbitration", "stage": "final_award"}, "ARBITRATION")]:
            with self.subTest(kind=kind):
                scenario.payload.update(procedure)
                scenario.argument["request"]["kind"] = kind
                ruling = self.ruling(scenario)
                self.assertTrue({"RESPONSE_REQUIRED", "SUBJECT_OUTSIDE_REQUEST", "AMOUNT_OUTSIDE_REQUEST"}
                                <= set(ruling["reasons"]))
        del scenario.argument["request"]
        self.assertIn("REQUEST_SCOPE_REQUIRED", self.ruling(scenario)["reasons"])
