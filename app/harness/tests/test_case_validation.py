import unittest
from dataclasses import asdict, replace
from datetime import date

from evidence_harness.core.contracts import Document, Evidence, HarnessError
from evidence_harness.core.review_contracts import _AuthorizedSnapshot, _MaterialScope, _Period, _SnapshotRef
from evidence_harness.verification.case_validation import INVALID_SOURCE, requested_check, validate_check


class CaseValidationTests(unittest.TestCase):
    def setUp(self):
        document = Document("receipt-1", "v1", "receipt.docx")
        self.evidence = Evidence("receipt", document, {"paragraph": "1"}, "2025年1月账户1银行流水\n本期无交易")
        self.period = _Period(date(2025, 1, 1), date(2025, 1, 31))
        self.text = "本期没有付款。"
        self.authority = _AuthorizedSnapshot(_SnapshotRef("case", "snapshot", "d1", "p1", "r1"), self.text,
            {document.document_id: _MaterialScope(document, "银行流水", "甲", "合同A", "账户1", "银行")},
            {self.evidence.source_key(): self.period})
        definition = {"statement": self.text, "anchors": [{"start": 0, "end": len(self.text), "quote": self.text}],
                      "requirements": [{"requirement_id": "period", "purpose": "本期付款核对", "kinds": ["银行流水"],
                          "subject": "甲", "matter": "合同A", "account": "账户1", "channel": "银行", "complete_period": True,
                          "period": {"first": "2025-01-01", "last": "2025-01-31"}}]}
        self.expected = requested_check(asdict(self.authority.snapshot), "check", definition)
        anchor = self.expected.anchors[0]
        absolute = anchor.codepoints(self.text)
        self.span = {"start": 0, "end": len(self.text)}
        reference = self.evidence.public()
        quote = reference.pop("text")
        reference.update(start=0, end=len(quote), quote=quote, relation="SUPPORT", reason="固定评测回包")
        self.check = {"check_id": "check", "issue_id": "issue", "all_necessary_supported": True,
                      "anchors": [{"utf16": anchor.utf16(), "codepoints": absolute, "fragment": absolute}],
                      "sources": [{"requirement_id": "period", "purpose": "本期付款核对", "necessary": True,
                                   "scope": {"case_id": "case", "period": ["2025-01-01", "2025-01-31"],
                                             "document_id": None, "document_version": None, "kinds": ["银行流水"],
                                             "subject": "甲", "matter": "合同A", "account": "账户1", "channel": "银行"},
                                   "assessment_complete": True, "verdict": "SUPPORTED", "error": None,
                                   "references": [reference]}]}

    def checked(self, authority=None):
        return validate_check(authority or self.authority, {"receipt": self.evidence}, self.check,
                              self.expected, "issue", self.span)

    def test_complete_period_is_rechecked_and_missing_period_fails_closed(self):
        # 这里仅验证合成语义结果的来源范围与完整期间；真假付款仍由既有 S1 语义核验负责。
        self.assertTrue(self.checked()["all_necessary_supported"])
        result = self.checked(replace(self.authority, complete_periods={}))
        self.assertFalse(result["all_necessary_supported"])
        self.assertEqual(result["sources"][0]["error"], INVALID_SOURCE)

    def test_forged_source_and_wrong_fragment_cannot_be_accepted(self):
        self.check["sources"][0]["references"][0]["quote"] = "伪造"
        self.assertFalse(self.checked()["all_necessary_supported"])
        self.span = {"start": 1, "end": len(self.text)}
        with self.assertRaises(HarnessError):
            self.checked()

    def test_necessary_sources_require_independent_support_at_each_bound_location(self):
        first, = self.expected.requirements
        second = replace(first, requirement_id="supplement", evidence_id="supplement", complete_period=False)
        self.expected = replace(self.expected, requirements=(replace(first, evidence_id="receipt"), second))
        original = self.check["sources"][0]
        other = replace(self.evidence, evidence_id="supplement", locator={"paragraph": "2"})
        reference = other.public()
        quote = reference.pop("text")
        reference.update(start=0, end=len(quote), quote=quote, relation="SUPPORT", reason="固定评测回包")
        extra = {**original, "requirement_id": "supplement", "references": [reference]}
        self.check["sources"].append(extra)
        evidence = {"receipt": self.evidence, "supplement": other}

        def check():
            return validate_check(self.authority, evidence, self.check, self.expected, "issue", self.span)

        self.assertTrue(check()["all_necessary_supported"])
        extra["references"] = original["references"]
        self.assertEqual(check()["sources"][1]["error"], INVALID_SOURCE)
        self.assertFalse(check()["all_necessary_supported"])
        extra["references"] = []
        self.assertFalse(check()["all_necessary_supported"])
        extra["references"] = [{**reference, "relation": "OPPOSE"}]
        self.assertFalse(check()["all_necessary_supported"])
