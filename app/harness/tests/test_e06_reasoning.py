import unittest
from decimal import Decimal
from importlib import import_module

import test_service as fixtures

from evidence_harness.verification.review_services import ReviewServices


check_dependencies = import_module(
    "evidence_harness.skills.harness-review-legal-elements.scripts.dependencies"
).check_dependencies
simple_interest = import_module(
    "evidence_harness.skills.harness-recalculate-amount.scripts.loan_interest"
).simple_interest


def fact_inputs(values, *, failures=(), snapshot=None):
    approved = {}
    results = []
    for key, value in values.items():
        quote = f"{key}记录为{value}。"
        approved[key] = {"value": value, "check_id": "c-" + key, "anchor_quote": quote}
        results.append({"check_id": "c-" + key, "anchors": [{"utf16": {"quote": quote}}],
                        "all_necessary_supported": key not in failures,
                        "sources": [{"verdict": "SUPPORTED" if key not in failures else "CONFLICT"}]})
    return approved, {"run_id": "verified-run", "status": "COMPLETE", "snapshot": snapshot, "checks": results}


class ReasoningTests(unittest.TestCase):
    def test_e06_1_only_missing_premises_reported(self):
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        facts, run = fact_inputs({"proved": "有"})
        context = ReviewServices(fixture.authority, fixture.settings.catalog, {"facts": facts})
        incomplete = check_dependencies(context, "incomplete", [
            {"id": "f", "kind": "fact", "fact_id": "unknown", "requires": []},
            {"id": "c", "kind": "conclusion", "requires": ["missing", "f"]},
        ], run)
        self.assertEqual({item["reason"] for item in incomplete["issues"]}, {"MISSING_PREMISE", "FACT_NOT_SUPPORTED"})
        complete = check_dependencies(context, "complete", [
            {"id": "f", "kind": "fact", "fact_id": "proved", "requires": []},
            {"id": "value", "kind": "value", "requires": []},
            {"id": "c", "kind": "conclusion", "requires": ["f", "value"]},
        ], run)
        self.assertEqual(complete["issues"], [])
        self.assertEqual(complete["status"], "NO_CONFIGURED_GAP_FOUND")

    def test_e06_2_shared_interest_respects_segments_and_reviewed_rounding(self):
        annual_rate = Decimal("0.365")
        amount = simple_interest([(Decimal("1000"), 10)], annual_rate, 365, 2, "HALF_UP")
        self.assertEqual(str(amount), "10.00")
        self.assertEqual(str(amount - Decimal("9")), "1.00")
        segments = [(Decimal("700"), 1), (Decimal("300.5"), 1)]
        self.assertEqual(str(simple_interest(segments, annual_rate, 365, 3, "HALF_UP")), "1.001")
        self.assertEqual(str(simple_interest(segments, annual_rate, 365, 3, "HALF_EVEN")), "1.000")
