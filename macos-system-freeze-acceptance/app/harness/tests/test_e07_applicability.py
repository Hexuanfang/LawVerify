import unittest
from dataclasses import asdict

import test_service as fixtures
from test_e04_statutes import RAW, detail, fixture_statutes
from test_e06_reasoning import fact_inputs
from evidence_harness.verification.review_services import ReviewServices
from evidence_harness.runtime.skill_runtime import skill_handler


def fixture_applicability(rule_version):
    primary = {"law_id": "act", "name": "测试条例", "provision": "12(1)",
               "version": "old", "mode": "quote", "text": RAW}
    return {"trial": {
        "approved": True, "version": "trial-v1", "snapshot_rule_version": rule_version,
        "start_fact": "start", "end_fact": "end",
        "conditions": [{"fact_id": "element", "equals": "成立"}],
        "exceptions": [{"fact_id": "exception", "equals": "存在"}],
        "windows": [{"from": "2010-01-01", "until": "2021-01-01", "citation": primary},
                    {"from": "2021-01-01", "until": "2021-04-01",
                     "citation": {**primary, "version": "new"},
                     "transition_authority": {"law_id": "transition", "name": "测试过渡规则", "provision": "1",
                                              "version": "v1", "mode": "quote", "text": RAW, "event_date": "2021-01-01"}}],
    }}


class ApplicabilityTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        self.snapshot = asdict(fixture.authority.snapshot)
        statutes = fixture_statutes()
        statutes["records"]["transition"] = {
            "name": "测试过渡规则", "provisions": {"1": [detail("v1", effective_from="2021-01-01", current=True)]},
        }
        self.context = ReviewServices(fixture.authority, fixture.settings.catalog, {
            "statutes": statutes, "applicability": fixture_applicability(self.snapshot["rule_version"]),
        })

    def invoke(self, values=None, failures=(), rule_id="trial"):
        original = {"start": "2020-01-05", "end": "2020-01-10", "element": "成立", "exception": "无"}
        facts, run = fact_inputs({**original, **(values or {})}, failures=failures, snapshot=self.snapshot)
        self.context.profile["facts"] = facts
        return skill_handler("harness-verify-statute-citation", "applicability")(self.context, rule_id, run)

    def test_e07_1_history_transition_and_reviewed_exception(self):
        historical = self.invoke()
        self.assertEqual(historical["status"], "REVIEWED_RULE_MATCH")
        self.assertEqual(historical["citation"]["source"]["version"], "old")
        transition = self.invoke({"start": "2021-01-02", "end": "2021-03-01"})
        self.assertEqual(transition["status"], "REVIEWED_RULE_MATCH")
        self.assertEqual(transition["transition_authority"]["source_status"], "LOCATED")
        exception = self.invoke({"exception": "存在"})
        self.assertEqual(exception["status"], "REVIEWED_EXCEPTION_TRIGGERED")
        boundary = self.invoke({"start": "2020-12-30", "end": "2021-01-02"})
        self.assertEqual(boundary["status"], "NO_APPROVED_RULE_WINDOW")

    def test_e07_2_conflict_and_unclear_date_do_not_release_result(self):
        conflict = self.invoke(failures=("element",))
        self.assertEqual(conflict["status"], "PREREQUISITES_REQUIRED")
        self.assertEqual(conflict["facts"]["element"]["status"], "CONFLICT")
        unclear = self.invoke({"start": "日期不明"})
        self.assertEqual(unclear["status"], "FACT_DATE_NOT_VERIFIED")
        self.assertEqual(self.invoke(rule_id="unknown")["status"], "RULE_NOT_COVERED")
        del self.context.profile["applicability"]["trial"]["windows"][1]["transition_authority"]
        self.assertEqual(self.invoke({"start": "2021-01-02", "end": "2021-03-01"})["status"],
                         "TRANSITION_AUTHORITY_REQUIRED")
