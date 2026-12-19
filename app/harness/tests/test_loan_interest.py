import unittest
from dataclasses import replace

import test_service as fixtures
from evidence_harness.core.contracts import Document, Evidence
from evidence_harness.service import VERIFY_PATH
from evidence_harness.verify import Verification
from test_batch import assessment as batch_assessment
from test_harness import FIRST, Scripted, span


NUMBER = "SYN-LOAN-001"
BORROWER = "合成借款人甲"
CORRECT = "利息合计：1755.62元"
WRONG = "利息合计：1800.00元"
DOCUMENT = f"合成借款文书\n借款编号：{NUMBER}\n借款人：{BORROWER}\n计息截止日：2025-03-01\n{CORRECT}"
CONTRACT = f"合成借款合同\n借款编号：{NUMBER}\n借款人：{BORROWER}\n币种：CNY\n合同本金：100000.00\n年利率：12%"
LEDGER = (f"合成放款及还款流水\n借款编号：{NUMBER}\n借款人：{BORROWER}\n币种：CNY\n"
          "覆盖起日：2025-01-01\n覆盖截止日：2025-03-01\n流水明细：\n"
          "D1|放款|2025-01-01|100000.00\nP1|归还本金|2025-02-01|20000.00")


class LoanInterestTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ServiceTests()
        self.fixture.setUp()
        self.settings = self.fixture.settings
        self.authority = replace(self.fixture.authority, text=DOCUMENT)
        self.register("contract-p1", "借款合同", CONTRACT)
        self.register("ledger-p1", "放款及还款流水", LEDGER)
        self.profile = {"loan_interest": {"approved": True, "rule_id": "synthetic-loan-simple-interest",
                        "version": "v1", "snapshot_rule_version": self.authority.snapshot.rule_version,
                        "method": "simple_interest_actual_days", "day_basis": 365, "currency": "CNY",
                        "minor_units": 2, "rounding": "HALF_UP", "repayment_basis": "principal_on_transaction_date"}}

    def register(self, evidence_id, kind, text):
        catalog = self.settings.catalog
        document = Document(evidence_id, "v1", f"{evidence_id}.txt")
        excerpt = Evidence(evidence_id, document, {"line_start": 1, "line_end": len(text.splitlines())}, text)
        self.settings = replace(self.settings, catalog=replace(catalog, by_path={**catalog.by_path, document.path: document},
                                initial={**catalog.initial, evidence_id: excerpt}))
        prototype = next(iter(self.authority.materials.values()))
        material = replace(prototype, document=document, kind=kind)
        self.authority = replace(self.authority, materials={**self.authority.materials, document.document_id: material})

    def invoke(self, text=CORRECT, ids=("contract-p1", "ledger-p1"), *, batch_item=None, model=None):
        payload = {key: self.fixture.payload[key] for key in ("schema_version", "snapshot", "track", "stage")}
        interest = {"fragment": text, "initial_evidence": [{"evidence_id": value} for value in ids]}
        if batch_item is not None:
            interest = {"items": [{"fragment_id": "interest", **interest}, batch_item]}
        search = fixtures.Retrieval()
        model = model or Scripted()
        verifier = Verification(self.settings, model, search)
        with fixtures.listen(verifier, self.authority, self.fixture.token, review_profile=self.profile) as port:
            code, value = fixtures.call(port, "POST", VERIFY_PATH, token=self.fixture.token, payload=payload | interest)
        self.assertEqual(code, 200)
        self.assertEqual(search.queries, [])
        if batch_item is None:
            self.assertEqual(model.calls, [])
        return value

    def test_complete_input_calculates_interest_across_principal_repayment(self):
        result = self.invoke()
        self.assertEqual(result["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")
        claim, = result["evidence"]["claims"]
        self.assertEqual(claim["verdict"], "SUPPORTED")
        self.assertEqual(claim["quote"], CORRECT)
        self.assertIn("复算利息 1755.62 元", claim["reason"])
        self.assertIn("本金 100000.00 元计 31 天", claim["reason"])
        self.assertIn("本金 80000.00 元计 28 天", claim["reason"])
        self.assertIn("差额（复算减文书）0.00 元", claim["reason"])
        self.assertEqual([row["evidence_id"] for row in claim["references"]], ["contract-p1", "contract-p1", "ledger-p1"])
        for row in claim["references"]:
            raw = self.settings.catalog.initial[row["evidence_id"]].text
            self.assertEqual(raw[row["start"]:row["end"]], row["quote"])

    def test_wrong_document_interest_preserves_the_signed_difference(self):
        self.authority = replace(self.authority, text=DOCUMENT.replace(CORRECT, WRONG))
        result = self.invoke(WRONG)
        self.assertEqual(result["conclusion"]["status"], "REVIEW_REQUIRED")
        claim, = result["evidence"]["claims"]
        self.assertEqual(claim["verdict"], "CONTRADICTED")
        self.assertIn("差额（复算减文书）-44.38 元", claim["reason"])
        self.assertEqual(claim["missing"], [])

    def assert_gap(self, ids, reason):
        result = self.invoke(ids=ids)
        self.assertEqual(result["conclusion"]["status"], "REVIEW_REQUIRED")
        claim, = result["evidence"]["claims"]
        self.assertEqual(claim["verdict"], "INDETERMINATE")
        self.assertEqual(claim["missing"], [claim["reason"]])
        self.assertIn(reason, claim["reason"])
        self.assertNotIn("复算利息", claim["reason"])
        self.assertNotIn("差额", claim["reason"])
        self.assertEqual(claim["references"], [])

    def test_missing_ledger_or_contract_rate_only_reports_the_gap(self):
        self.assert_gap(("contract-p1",), "缺少")
        self.register("no-rate", "借款合同", CONTRACT.replace("年利率：12%", ""))
        self.assert_gap(("no-rate", "ledger-p1"), "固定年利率")

    def test_incomplete_unallocated_or_mismatched_ledger_only_reports_the_gap(self):
        scenarios = [
            (LEDGER.replace("覆盖截止日：2025-03-01", "覆盖截止日：2025-02-25"), "完整流水"),
            (LEDGER.replace("归还本金", "还款"), "实际冲减本金"),
            (LEDGER.replace(BORROWER, "合成借款人乙"), "缺少"),
            (LEDGER.replace("P1|", "D1|"), "重复"),
            (LEDGER.replace("币种：CNY", "币种：USD"), "币种"),
            (LEDGER.replace("归还本金|2025-02-01|20000.00", "归还本金|2025-02-01|120000.00"), "超过"),
        ]
        for text, reason in scenarios:
            with self.subTest(reason=reason):
                self.register("changed-ledger", "放款及还款流水", text)
                self.assert_gap(("contract-p1", "changed-ledger"), reason)

    def test_rule_of_another_snapshot_is_not_used(self):
        self.profile["loan_interest"]["snapshot_rule_version"] = "other"
        self.assert_gap(("contract-p1", "ledger-p1"), "已评审")

    def test_mixed_batch_calls_model_only_for_the_ordinary_fact_at_most_30_seconds(self):
        self.authority = replace(self.authority, text=DOCUMENT + "\n" + FIRST)
        source = {"evidence_id": "b2e1", "spans": [{"span_id": "b2e1s1"}]}
        fact = {"fragment_id": "b2", "overflow": False, "excluded_spans": [],
                "claims": [span(FIRST, FIRST, statement=FIRST, assessment=batch_assessment([source], source))]}
        model = Scripted({"items": [fact]})
        result = self.invoke(batch_item={"fragment_id": "fact", "fragment": FIRST,
                                        "initial_evidence": [{"evidence_id": "receipt-1"}]}, model=model)
        self.assertEqual([item["fragment_id"] for item in result["items"]], ["interest", "fact"])
        self.assertEqual([item["conclusion"]["status"] for item in result["items"]], ["ALL_CHECKED_SUPPORTED"] * 2)
        ((stage, payload, timeout),) = model.calls
        self.assertEqual(stage, "batch_initial")
        self.assertEqual([item["fragment_id"] for item in payload["items"]], ["b2"])
        self.assertLessEqual(timeout, 30)
