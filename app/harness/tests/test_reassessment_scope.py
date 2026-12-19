from dataclasses import replace
from pathlib import Path
import unittest

import test_service as fixtures
from evidence_harness.adapters.qwen import batch_schema
from evidence_harness.core.contracts import Catalog, read_json
from evidence_harness.service import VERIFY_PATH
from evidence_harness.core.service_contracts import load_authority
from evidence_harness.verify import Verification
from test_batch import assessment
from test_harness import span


FIRST = "2025年5月10日，合成甲星公司向合成乙禾公司支付A-110设备定金5000元。"
SECOND = "2025年5月12日，合成甲星公司向合成乙禾公司支付B-420设备货款8000元。"


class PaymentModel:
    supports_combined_evidence = True

    def __init__(self, omit_support=False):
        self.calls = []
        self.omit_support = omit_support

    def call(self, stage, data, timeout):
        self.calls.append((stage, data["items"][0]))
        item = data["items"][0]
        evidence = item["evidence"]
        good = assessment(evidence, evidence[0])
        good["references"].append({"span_id": evidence[1]["spans"][0]["span_id"], "relation": "OPPOSE",
                                   "reason": "首轮记录有明确冲正反证。"})
        row = {"fragment_id": item["fragment_id"]}
        if stage == "batch_initial":
            row.update(claims=[span(FIRST, item["fragment"], statement=FIRST, assessment=good),
                               span(SECOND, item["fragment"], statement=SECOND, assessment=assessment(evidence))],
                       excluded_spans=[], overflow=False)
        else:
            if self.omit_support:
                good.update(coverage="NONE", references=good["references"][1:])
            grades = {"c1": good, "c2": assessment(evidence, evidence[-1])}
            row["assessments"] = [grades[claim["claim_id"]] | {"claim_id": claim["claim_id"]}
                                  for claim in item["claims"]]
        return {"items": [row]}


class ReassessmentScopeTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ServiceTests()
        self.fixture.setUp()
        sample = Path(__file__).resolve().parents[1] / "examples" / "synthetic-e2e"
        self.catalog = Catalog.load(sample / "case.catalog.json")
        self.authority = replace(load_authority(sample / "case.snapshot.json", self.catalog), text=FIRST + "\n" + SECOND)
        initial, = self.catalog.initial.values()
        opposition = replace(initial, evidence_id="bank-reversal", locator={"page": 2},
                             text="A-110设备定金对应的银行转账已冲正。")
        self.catalog = replace(self.catalog, initial=self.catalog.initial | {"bank-reversal": opposition})
        self.request = read_json(sample / "request.json", "INVALID_FIXTURE")
        self.request.update(fragment=self.authority.text, initial_evidence=[{"evidence_id": initial.evidence_id},
                                                                            {"evidence_id": opposition.evidence_id}])

    def verify(self, new_text, *, omit_support=False, model=None):
        model = model or PaymentModel(omit_support=omit_support)
        new = self.catalog.retrieved({"path": "supplement-bank.docx", "text": new_text, "line_start": 1, "line_end": 1})
        verifier = Verification(replace(self.fixture.settings, catalog=self.catalog), model, fixtures.Retrieval([new]))
        with fixtures.listen(verifier, self.authority, self.fixture.token) as port:
            status, result = fixtures.call(port, "POST", VERIFY_PATH, payload=self.request, token=self.fixture.token)
        self.assertEqual(status, 200)
        if type(model) is PaymentModel:
            self.assertEqual([stage for stage, _ in model.calls], ["batch_initial", "batch_reassess"])
        return result, model.calls[-1][1]

    def test_independent_receipt_reassesses_one_claim_and_preserves_confirmed_refs(self):
        result, payload = self.verify("银行回单：" + SECOND)
        self.assertEqual([row["claim_id"] for row in payload["claims"]], ["c2"])
        first, second = result["evidence"]["claims"]
        self.assertEqual(first["verdict"], "CONFLICT")
        self.assertTrue(first["assessment_complete"])
        self.assertEqual([row["relation"] for row in first["references"]], ["SUPPORT", "OPPOSE"])
        self.assertEqual(second["verdict"], "SUPPORTED")
        self.assertEqual(second["references"][0]["document_id"], "synthetic-bank-supplement")

    def test_mixed_or_overlapping_receipt_keeps_both_claims_in_reassessment(self):
        for new_text in (SECOND + "\nA-110 对应付款已冲正。", SECOND.replace("B-420", "A-110")):
            with self.subTest(new_text=new_text):
                _, payload = self.verify("银行回单：" + new_text)
                self.assertEqual([row["claim_id"] for row in payload["claims"]], ["c1", "c2"])

    def test_dropped_support_in_reassessment_keeps_prior_support_and_opposition(self):
        result, _ = self.verify("银行回单：" + SECOND + "\nA-110 对应付款已冲正。", omit_support=True)
        self.assertEqual(result["conclusion"]["status"], "REVIEW_REQUIRED")
        first, _ = result["evidence"]["claims"]
        self.assertEqual([row["relation"] for row in first["references"]], ["SUPPORT", "OPPOSE"])
        self.assertTrue(first["assessment_complete"])
        self.assertEqual(first["verdict"], "CONFLICT")
        self.assertIn("保留此前核验的原文引证", first["reason"])
        self.assertEqual(result["evidence"]["issues"], [])

    def test_unrequested_known_claim_cannot_replace_previous_support_or_opposition(self):
        class ExtraOldClaim(PaymentModel):
            def call(self, stage, data, timeout):
                result = super().call(stage, data, timeout)
                if stage == "batch_reassess":
                    # g2-full 同形：只送 c2，回包额外给未送入的 c1 一条不同证据。
                    evidence = data["items"][0]["evidence"]
                    result["items"][0]["assessments"].insert(0, assessment(evidence, evidence[-1]) | {"claim_id": "c1"})
                return result

        model = ExtraOldClaim()
        result, payload = self.verify("银行回单：" + SECOND, model=model)
        self.assertEqual([stage for stage, _ in model.calls], ["batch_initial", "batch_reassess"])
        self.assertEqual([row["claim_id"] for row in payload["claims"]], ["c2"])
        first, second = result["evidence"]["claims"]
        self.assertEqual(first["verdict"], "CONFLICT")
        self.assertTrue(first["assessment_complete"])
        self.assertEqual([(row["evidence_id"], row["relation"]) for row in first["references"]],
                         [("initial-payment-receipt", "SUPPORT"), ("bank-reversal", "OPPOSE")])
        self.assertEqual(second["verdict"], "SUPPORTED")
        self.assertEqual(second["references"][0]["document_id"], "synthetic-bank-supplement")
        self.assertEqual(result["evidence"]["issues"], [])

    def test_duplicate_reassessment_only_repairs_duplicate_claim(self):
        class DuplicateClaim(PaymentModel):
            def call(self, stage, data, timeout):
                result = super().call(stage, data, timeout)
                if stage == "batch_reassess" and len(self.calls) == 2:
                    rows = result["items"][0]["assessments"]
                    rows.append(rows[-1].copy())
                return result

        model = DuplicateClaim()
        response, _ = self.verify("银行回单：" + SECOND + "\nA-110 对应付款已冲正。", model=model)
        self.assertEqual([[claim["claim_id"] for claim in data["claims"]]
                          for stage, data in model.calls if stage == "batch_reassess"], [["c1", "c2"], ["c2"]])
        first, second = response["evidence"]["claims"]
        self.assertEqual(first["verdict"], "CONFLICT")
        self.assertTrue(first["assessment_complete"])
        self.assertEqual([row["relation"] for row in first["references"]], ["SUPPORT", "OPPOSE"])
        self.assertTrue(second["assessment_complete"])
        self.assertEqual(second["references"][0]["document_id"], "synthetic-bank-supplement")
        self.assertEqual(response["evidence"]["issues"], [])

    def test_invalid_reassessment_is_repaired_once_then_leaves_original_anchors(self):
        class InvalidShape(PaymentModel):
            def call(self, stage, data, timeout):
                result = super().call(stage, data, timeout)
                if stage == "batch_reassess":
                    result["items"][0]["assessments"] = {}
                return result

        model = InvalidShape()
        result, _ = self.verify("银行回单：" + SECOND + "\nA-110 对应付款已冲正。", model=model)
        self.assertEqual([stage for stage, _ in model.calls], ["batch_initial", "batch_reassess", "batch_reassess"])
        first, _ = result["evidence"]["claims"]
        self.assertEqual(result["conclusion"]["status"], "INCOMPLETE")
        self.assertEqual(first["verdict"], "CONFLICT")
        self.assertFalse(first["assessment_complete"])
        self.assertEqual([row["relation"] for row in first["references"]], ["SUPPORT", "OPPOSE"])
        self.assertEqual([(error["code"], error["claim_id"]) for error in result["evidence"]["issues"]],
                         [("INVALID_ASSESSMENTS", "c1"), ("INVALID_ASSESSMENTS", "c2")])

    def test_reassessment_schema_limits_rows_and_ids_to_the_requested_claims(self):
        item = {"fragment_id": "b1", "evidence": [], "claims": [{"claim_id": "c2"}]}
        schema = batch_schema([item], initial=False)
        rows = schema["properties"]["items"]["prefixItems"][0]["properties"]["assessments"]
        self.assertEqual((rows["minItems"], rows["maxItems"]), (1, 1))
        self.assertEqual(rows["items"]["properties"]["claim_id"], {"type": "string", "enum": ["c2"]})
