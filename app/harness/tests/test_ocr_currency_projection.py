from importlib import import_module
import unittest


rules = import_module("evidence_harness.skills.harness-verify-evidence.scripts.evidence_rules")


class OcrCurrencyProjectionTests(unittest.TestCase):
    def test_split_digits_inside_explicit_currency_are_one_amount(self):
        for raw, expected in (("人民币9 023元", "9023元"), ("人民币92 49元", "9249元")):
            with self.subTest(raw=raw):
                matched, total = rules.quantitative_coverage("付款" + expected, ["付款" + raw])
                self.assertEqual((matched, total), (1, 1))

    def test_ambiguous_boundaries_and_different_amount_remain_distinct(self):
        for raw in ("人民币92\n49元", "人民币92\t49元", "人民币92元、49元", "人民币92 59元"):
            with self.subTest(raw=raw):
                self.assertEqual(rules.quantitative_coverage("付款9249元", ["付款" + raw]), (0, 1))
