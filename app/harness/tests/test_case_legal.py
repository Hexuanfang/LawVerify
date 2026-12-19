import unittest
from time import monotonic

from evidence_harness.verification.case_legal import CaseLegalResults, reused_citation
from evidence_harness.verification.case_rules import review_case_rules
from evidence_harness.verification.review_services import ReviewServices
from test_verify_direction_applicability import HistoricalSource
from test_verify_direction_reasoning import ArgumentFixture


class CaseRuleReplayTests(unittest.TestCase):
    def test_p1_b02_b05_exact_citation_result_reused_and_cross_fact_reasoning(self):
        fixture = ArgumentFixture()
        fake = HistoricalSource()
        status, result = fixture.result(source=fake)
        self.assertEqual(status, 200)
        ruling = result["review"]["issues"][0]["applicability"][0]
        self.assertEqual(ruling["status"], "REVIEWED_RULE_MATCH")
        query = fixture.profile["applicability"]["rule"]["windows"][0]["citation"] | {"event_date": "2020-12-30"}
        now = monotonic()
        cache = CaseLegalResults(clock=lambda: now)
        cache.remember(query, ruling["citation"])
        context = ReviewServices(fixture.authority, fixture.settings.catalog, fixture.profile)
        self.assertEqual(reused_citation(context, cache, query), ruling["citation"])
        self.assertEqual(reused_citation(context, cache, query | {"event_date": "2020-12-31"})["source_status"], "CASE_LEGAL_SOURCE_REQUIRED")
        checks = {row["check_id"]: row for row in result["review"]["checks"]}
        report = {"events": [], "status": "PARTIAL", "facts": [row | {"fact_id": key, "status": "VERIFIED"} for key, row in fixture.profile["facts"].items()]}
        calls_before = list(fake.calls)
        answer = review_case_rules(context, report, checks, fixture.settings.catalog.initial, {"track": "litigation", "stage": "first_instance"}, cache)
        issue, = answer["issues"]
        self.assertEqual(issue["reasoning"]["status"], "COMPLETE")
        self.assertEqual(fake.calls, calls_before)
        del checks["c3"]
        issue, = review_case_rules(context, report, checks, fixture.settings.catalog.initial, {"track": "litigation", "stage": "first_instance"}, cache)["issues"]
        self.assertEqual(issue["reasoning"]["status"], "REVIEW_REQUIRED")
        now += 61
        self.assertEqual(reused_citation(context, cache, query)["source_status"], "CASE_LEGAL_SOURCE_REQUIRED")
        denied = ReviewServices(fixture.authority, fixture.settings.catalog, fixture.profile | {"legal_egress": {"statutes": False}})
        self.assertEqual(reused_citation(denied, cache, query)["source_status"], "CASE_LEGAL_SOURCE_REQUIRED")
