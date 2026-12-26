from dataclasses import replace
from decimal import Decimal
import unittest

from evidence_harness.core.contracts import Evidence
from evidence_harness.core.payment_records import payment_record, payment_records
from evidence_harness.verification.review_services import ReviewServices
from evidence_harness.verification.unified import verify_document
from evidence_harness.verify import Verification
from test_harness import Scripted, assessment, cite, split
import test_service as fixtures


CLAIM = "甲公司于2025年7月5日支付编号AB-19的货款人民币7893元。"
OCR = CLAIM.replace("7893", "７８９ ３")
OTHER = CLAIM.replace("AB-19", "AB-20")
COUNTER = CLAIM.replace("7893", "9 003")


class PaymentRecordsTest(unittest.TestCase):
    def test_amount_and_record_spans_retain_original_text(self):
        text = "标题\n" + OTHER + "\n " + OCR
        first, second = payment_records(text, path="scan.PDF")
        self.assertNotEqual(first.identity, second.identity)
        self.assertEqual(second.amount, Decimal("7893"))
        self.assertEqual(text[slice(*second.amount_span)], "７８９ ３")
        self.assertEqual(text[slice(*second.span)], OCR)
        self.assertFalse(list(payment_records(OCR, path="native.docx")))
        for value in ("7  893", "78\n93", "78,93", "7.893", "7,89,3"):
            self.assertIsNone(payment_record(CLAIM.replace("7893", value), ocr=True))
        for value in ("未支付", "拟支付", "可能支付", "支付合计"):
            self.assertIsNone(payment_record(CLAIM.replace("支付", value)))
        self.assertIsNone(payment_record(CLAIM.replace("7月5日", "2月30日")))

    def verify(self, texts, *, cite_first=True, allowed=True, kind="银行回单"):
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        doc = replace(fixture.settings.catalog.initial["receipt-1"].document, path="scan.pdf")
        evidence = [Evidence(str(i), doc, {"location": {"position": f"第{i}行", "pages": [1]}}, text)
                    for i, text in enumerate(texts, 1)]
        catalog = replace(fixture.settings.catalog, initial={e.evidence_id: e for e in evidence})
        settings = replace(fixture.settings, catalog=catalog, allow_model_transfer=allowed)
        material = replace(fixture.authority.materials[doc.document_id], document=doc, kind=kind)
        authority = replace(fixture.authority, text=CLAIM, materials={doc.document_id: material})
        refs = [cite(evidence[0])] if cite_first else []
        row = assessment("c1", list(catalog.initial), "FULL" if refs else "NONE", refs)
        model = Scripted(split(CLAIM, (CLAIM,)), {"assessments": [row]})
        verifier = Verification(settings, model, fixtures.Retrieval([]))
        request = fixture.payload | {"fragment": CLAIM, "initial_evidence": [{"evidence_id": e.evidence_id} for e in evidence]}
        result = verify_document(verifier, authority, ReviewServices(authority, catalog), request)
        self.assertEqual(len(model.calls), 0 if not allowed else 1 if kind == "起诉状" else 2)
        return result["evidence"]

    def test_cited_ocr_amount_and_omitted_counterevidence(self):
        claim, = self.verify(["凭证\n" + OCR, OTHER])["claims"]
        self.assertEqual(claim["verdict"], "SUPPORTED")
        self.assertEqual(claim["references"][0]["quote"], OCR)
        claim, = self.verify([COUNTER], cite_first=False)["claims"]
        self.assertEqual(claim["verdict"], "CONTRADICTED")
        self.assertEqual(claim["references"][0]["relation"], "OPPOSE")
        claim, = self.verify([COUNTER])["claims"]
        self.assertEqual(claim["verdict"], "CONTRADICTED")
        self.assertEqual([ref["relation"] for ref in claim["references"]], ["OPPOSE"])
        claim, = self.verify([OCR, COUNTER])["claims"]
        self.assertEqual(claim["verdict"], "CONFLICT")
        self.assertEqual([ref["relation"] for ref in claim["references"]], ["SUPPORT", "OPPOSE"])

    def test_no_promotion_for_other_event_and_no_bypass_of_permissions(self):
        for text in (OTHER, CLAIM.replace("甲公司", "乙公司"), CLAIM.replace("7月5日", "7月6日"),
                     CLAIM.replace("货款", "服务费"), CLAIM.replace("支付", "退还")):
            claim, = self.verify([text], cite_first=False)["claims"]
            self.assertEqual(claim["verdict"], "NOT_FOUND")
        for text in (OTHER, CLAIM.replace("编号", "回单编号"), CLAIM.replace("甲公司", "乙公司")):
            claim, = self.verify([text])["claims"]
            self.assertNotEqual(claim["verdict"], "SUPPORTED")
            self.assertEqual(claim["references"][0]["relation"], "CONTEXT")
        self.assertEqual(self.verify([OCR], allowed=False)["run_status"], "INCOMPLETE")
        self.assertNotEqual(self.verify([OCR], kind="起诉状")["summary"]["status"], "ALL_SUPPORTED")
