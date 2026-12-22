from importlib import import_module
import unittest

from evidence_harness.legal.citations import approved_source
from test_e05_case_citation import fixture_cases


compare_reviewed_record = import_module(
    "evidence_harness.skills.harness-compare-related-cases.scripts.comparison"
).compare_reviewed_record


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.record = fixture_cases()["records"]["样例-2020-100"]
        self.source = approved_source(self.record)
        self.facts = {"element": {"value": "成立"}, "matter": {"value": "付款"}}

    def compare(self, direction, facts, limitations=()):
        annotation = {"facts": facts, "limitations": list(limitations)}
        return compare_reviewed_record(self.record["case_number"], self.record, self.source, direction, annotation,
                                       self.facts)

    def test_e08_1_support_and_adverse_with_material_differences(self):
        supporting = self.compare("supporting", {"element": "成立", "matter": "付款"})
        adverse = self.compare("adverse", {"element": "不成立", "matter": "付款"}, ["程序不同"])
        self.assertEqual(supporting["differences"], [])
        self.assertEqual(len(supporting["same"]), 2)
        self.assertEqual(adverse["differences"], [{"fact_id": "element", "current": "成立", "case": "不成立"}])
        self.assertEqual(adverse["source"]["locator"], "理由第一段")
        self.assertEqual(adverse["limitations"], ["程序不同"])

    def test_e08_2_unrecorded_case_fact_is_undetermined(self):
        candidate = self.compare("adverse", {"element": "不成立"})
        self.assertEqual(candidate["undetermined"], ["matter"])
        self.assertEqual(candidate["same"], [])
