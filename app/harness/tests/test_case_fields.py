import unittest

from evidence_harness.verification.case_fields import normalize_amount, normalize_date, normalize_field, source_role


class CaseFieldTests(unittest.TestCase):
    def test_amount_preserves_exact_value_without_inventing_currency(self):
        self.assertEqual(normalize_amount("人民币50万元"), {"value": "500000", "currency": "CNY"})
        self.assertEqual(normalize_amount("500,000.00元"), {"value": "500000", "currency": None})
        self.assertIsNone(normalize_amount("人民币100美元"))
        self.assertIsNone(normalize_amount("12,00元"))
        self.assertEqual(normalize_field("currency", "USD"), {"value": "USD"})

    def test_date_does_not_invent_precision(self):
        self.assertEqual(normalize_date("2025年5月"), {"value": "2025-05", "precision": "MONTH"})
        self.assertEqual(normalize_date("2025-05-12"), {"value": "2025-05-12", "precision": "DAY"})
        self.assertEqual(normalize_date("2025年5月1日至2025年5月12日"),
                         {"value": ["2025-05-01", "2025-05-12"], "precision": "RANGE"})
        self.assertIsNone(normalize_date("5月12日"))
        self.assertIsNone(normalize_date("2025-02-29"))

    def test_source_roles_are_not_interchangeable(self):
        self.assertEqual(source_role("银行回单"), "PERFORMANCE_RECORD")
        self.assertEqual(source_role("买卖合同"), "CONTRACT_TERM")
        self.assertEqual(source_role("起诉状"), "PARTY_STATEMENT")
        self.assertEqual(source_role("民事判决书"), "ADJUDICATION_RECORD")
        self.assertEqual(source_role("未分类"), "UNKNOWN")
