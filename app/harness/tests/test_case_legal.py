import unittest
from time import monotonic

from evidence_harness.verification.case_legal import CaseLegalResults, reused_citation
from evidence_harness.verification.case_rules import review_case_rules
from evidence_harness.verification.review_services import ReviewServices
from test_verify_direction_applicability import HistoricalSource
from test_verify_direction_reasoning import ArgumentFixture
from test_verify_direction_case_search import SearchSource, activate
from evidence_harness.runtime.skill_runtime import _execution, invoke_skill, skill_run
from evidence_harness.legal.legal_references import schedule_references


class CaseRuleReplayTests(unittest.TestCase):
    def test_professionals_share_approved_facts_and_keep_distinct_sources(self):
        fixture = ArgumentFixture()
        activate(fixture.profile)
        source = SearchSource()
        status, result = fixture.result(source=source)
        self.assertEqual(status, 200)
        review = result["review"]
        context = ReviewServices(fixture.authority, fixture.settings.catalog, fixture.profile, source)
        procedure = {"track": "litigation", "stage": "first_instance"}
        source.calls.clear()
        source.queries.clear()

        @skill_run
        def execute():
            with schedule_references([("", [])], context, monotonic, monotonic() + 10, None, procedure) as tasks:
                def citation(value):
                    from datetime import date
                    task = tasks[0].query("statute", value["name"], value["provision"],
                                          value["version"], date.fromisoformat(value["event_date"]))
                    return invoke_skill("S5", "citation", context, value, source_task=task)

                ruling = invoke_skill("S5", "applicability", context, "rule", review, verify_citation=citation)
                reasoning = invoke_skill("S6", "reasoning", context, "argument", review, [ruling], procedure)
                comparison = invoke_skill("S8", "comparison", context, "issue", review, [ruling], tasks[0])
            self.assertEqual(ruling["status"], "REVIEWED_RULE_MATCH")
            self.assertEqual(reasoning["status"], "COMPLETE")
            self.assertEqual(comparison["search_status"], "DETAIL_COMPARISON_REQUIRED")
            self.assertEqual(len(source.calls), 1)
            self.assertEqual(len(source.queries), 2)
            events = _execution.get().events
            first = next(event.task_id for event in events if event.action == "F6.verified_fact")
            self.assertEqual(sum(event.task_id == first and event.state == "started" for event in events), 1)
            self.assertGreaterEqual(sum(event.task_id == first and event.state == "reused" for event in events), 2)
            self.assertTrue(any(event.action == "F9.quote" for event in events))

        execute()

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
