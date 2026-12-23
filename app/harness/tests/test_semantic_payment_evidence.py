"""普通事实回包遗漏及付款计划关系的独立合成开发对抗。"""
from importlib import import_module
from types import SimpleNamespace
from time import monotonic
import unittest

from evidence_harness.core.contracts import Document, Evidence


facts = import_module("evidence_harness.skills.harness-verify-evidence.scripts.facts")
batch = import_module("evidence_harness.skills.harness-verify-evidence.scripts.batch_evidence")

PAYMENT = "甲物流公司于2024年4月12日实际支付合同ZX-214货款人民币8000元"
OTHER = "甲物流公司于2024年4月13日实际支付合同ZX-215货款人民币9000元。"
MISSING_REASON = "现有引文中未找到该笔合同付款记录。"


def evidence(text, name="receipt", index=0):
    return Evidence(f"{name}-{index}", Document(name, "v1", f"{name}.docx"),
                    {"location": {"position": f"#/texts/{index}", "pages": []}}, text)


def run_for(sources, statement=PAYMENT, *, fragment=None, kind="未分类", authorized=True):
    verifier = SimpleNamespace(settings=SimpleNamespace(timeout=180), model=None,
                               retrieval=None, clock=monotonic)
    run = facts._Run(verifier, None, {"track": "litigation", "stage": "first_instance"})
    run.fragment = fragment or statement + "。"
    run.authority = SimpleNamespace(
        materials={source.document.document_id: SimpleNamespace(document=source.document, kind=kind)
                   for source in sources} if authorized else {},
        procedure_sources={},
    )
    return run


def initial_receipt(run, sources, *, statement=PAYMENT, coverage="NONE", reason=MISSING_REASON,
                    missing=None, reviewed=None, references=None):
    item = batch.BatchItem("fixture-fragment", "b3", run, run.fragment, sources)
    row = {"coverage": coverage,
           "reviewed_evidence_ids": list(item.by_alias()) if reviewed is None else reviewed,
           "references": [] if references is None else references,
           "reason": reason,
           "missing": ["对应付款的原始记录。"] if missing is None else missing}
    batch.apply_initial([item], {"b3": {"fragment_id": "b3", "overflow": False,
                                       "claims": [{"quote": statement, "statement": statement,
                                                   "assessment": row}], "excluded_spans": []}}, {})
    return run.claims[0]


class ExactPaymentOmissionTests(unittest.TestCase):
    def test_missing_evidence_does_not_exclude_an_explicit_numbered_fact(self):
        statement = "甲公司于2025年6月17日支付编号TX045的货款人民币6085元"
        run = run_for([], statement=statement)
        run.initialize_claims(run.fragment, {"overflow":False,"claims":[],
            "excluded_spans":[{"quote":run.fragment,"reason":"待证事实，无对应证据支持或反驳"}]})
        self.assertEqual(len(run.unprocessed), 1)
        run.recover_unprocessed()
        self.assertEqual(len(run.claims), 1)
        self.assertFalse(run.claims[0]["assessment_complete"])
        self.assertEqual(run.claims[0]["quote"], run.fragment)
        self.assertEqual(run.excluded, [])

    def test_classified_transaction_record_uses_formal_local_assessment(self):
        statement = "甲公司于2025年7月2日支付交易编号TX123的货款人民币7893元"
        source = evidence(statement.replace("7893", "7 893") + "。")
        run = run_for([source], statement=statement, kind="银行流水")
        item = batch.BatchItem("fixture", "b1", run, run.fragment, [source])
        result = batch.deterministic_record_result(item)
        self.assertIsNotNone(result)
        batch.apply_initial([item], {"b1": result}, {})
        self.assertEqual(run.claims[0]["verdict"], "SUPPORTED")
        reference, = run.claims[0]["references"]
        self.assertEqual(source.text[reference["start"]:reference["end"]], reference["quote"])
        for kind in ("未分类", "民事起诉状"):
            run = run_for([source], statement=statement, kind=kind)
            self.assertIsNone(batch.deterministic_record_result(batch.BatchItem("fixture", "b1", run, run.fragment, [source])))

    def test_numbered_record_recovers_amount_mismatch_from_reviewed_original(self):
        statement = "乙公司于2025年6月28日退还编号TX056的预付款人民币7328元"
        source = evidence("财务凭证\n" + statement.replace("7328", "8 029") + "。")
        run = run_for([source], statement=statement)
        result = initial_receipt(run, [source], statement=statement)
        self.assertEqual(result["verdict"], "CONTRADICTED")
        reference, = result["references"]
        self.assertEqual(reference["relation"], "OPPOSE")
        self.assertEqual(reference["quote"], source.text[reference["start"]:reference["end"]])
        self.assertIn("8 029", reference["quote"])

    def test_numbered_record_does_not_recover_unrelated_or_disputed_records(self):
        statement = "甲公司于2025年7月2日支付编号TR123的货款人民币7893元"
        for text in (statement.replace("甲公司", "乙公司"), statement.replace("TR123", "TR124"),
                     statement.replace("7月2日", "7月3日"), "原告自称" + statement):
            with self.subTest(text=text):
                source = evidence(text + "。")
                result = initial_receipt(run_for([source], statement=statement), [source], statement=statement)
                self.assertEqual(result["verdict"], "INDETERMINATE")
                self.assertEqual(result["references"], [])
        source = evidence(statement + "。")
        result = initial_receipt(run_for([source], statement=statement, kind="民事起诉状"), [source], statement=statement)
        self.assertEqual(result["verdict"], "INDETERMINATE")

    def test_complete_direct_span_in_multi_slot_response_is_recovered(self):
        source = evidence(PAYMENT + "。", index=7)
        other = evidence(OTHER, index=8)
        run = run_for([other, source])
        result = initial_receipt(run, [other, source])
        self.assertEqual(result["verdict"], "SUPPORTED")
        self.assertTrue(result["assessment_complete"])
        self.assertEqual(result["missing"], [])
        ref, = result["references"]
        self.assertEqual(ref["evidence_id"], source.evidence_id)
        self.assertEqual(ref["document_version"], source.document.document_version)
        self.assertEqual(source.text[ref["start"]:ref["end"]], ref["quote"])

    def test_different_identifiers_dates_amounts_and_speaker_do_not_recover(self):
        for modified in (PAYMENT.replace("ZX-214", "ZX-215"),
                         PAYMENT.replace("4月12日", "4月13日"),
                         PAYMENT.replace("8000", "9000"),
                         PAYMENT.replace("甲物流公司", "乙物流公司"),
                         "原告自称" + PAYMENT, "如若" + PAYMENT, "尚需核对：" + PAYMENT):
            with self.subTest(text=modified):
                source = evidence(modified + "。")
                result = initial_receipt(run_for([source]), [source])
                self.assertEqual(result["verdict"], "INDETERMINATE")
                self.assertEqual(result["references"], [])

    def test_same_transaction_competitor_blocks_unselected_exact_support(self):
        for other in (PAYMENT.replace("8000", "8100"),
                      PAYMENT.replace("实际支付", "尚未支付"),
                      PAYMENT.replace("ZX-214", "zx-214").replace("8000", "8100"),
                      "甲物流公司于2024/04/12支付另一项目8000元。",
                      "甲物流公司于2024年4月12日支付另一项目8000元。"):
            with self.subTest(other=other):
                sources = [evidence(PAYMENT + "。", index=0), evidence(other + "。", index=1)]
                result = initial_receipt(run_for(sources), sources)
                self.assertEqual(result["verdict"], "INDETERMINATE")

    def test_no_recovery_from_private_document_or_unbound_authority(self):
        source = evidence(PAYMENT + "。")
        for kind, authorized in (("民事起诉状", True), ("未分类", False)):
            with self.subTest(kind=kind, authorized=authorized):
                run = run_for([source], kind=kind, authorized=authorized)
                result = initial_receipt(run, [source])
                self.assertEqual(result["verdict"], "INDETERMINATE")

    def test_substantive_uncertainty_or_malformed_response_not_promoted(self):
        source = evidence(PAYMENT + "。")
        for options in ({"coverage": "UNCERTAIN"},
                        {"reason": "记录真实性存疑，不能确认签名。"},
                        {"reason": "缺少银行原始凭证，文字记载无法确认实际履行。"},
                        {"reason": "未找到经签章确认的记录，真实性有争议。"},
                        {"reviewed": []}, {"missing": [None]}):
            with self.subTest(options=options):
                run = run_for([source])
                result = initial_receipt(run, [source], **options)
                self.assertNotEqual(result["verdict"], "SUPPORTED")

    def test_attributed_claim_and_source_identical_still_not_actual_payment(self):
        statement = "原告自称" + PAYMENT
        source = evidence(statement + "。")
        result = initial_receipt(run_for([source], statement=statement), [source], statement=statement)
        self.assertEqual(result["verdict"], "INDETERMINATE")

    def test_existing_counterevidence_is_preserved(self):
        negative = PAYMENT.replace("实际支付", "未支付")
        sources = [evidence(PAYMENT + "。", index=1), evidence(negative + "。", index=2)]
        result = initial_receipt(run_for(sources), sources, references=[
            {"span_id": "b3e2s1", "relation": "OPPOSE", "reason": "同一合同未付款。"}])
        self.assertEqual(result["verdict"], "CONTRADICTED")
        self.assertEqual(result["references"][0]["relation"], "OPPOSE")

    def test_compound_fragment_not_recovered(self):
        source = evidence(PAYMENT + "。")
        run = run_for([source], fragment=PAYMENT + "，且双方确认其他债务均已经结清。")
        result = initial_receipt(run, [source])
        self.assertEqual(result["verdict"], "INDETERMINATE")


class PaymentPlanRelationTests(unittest.TestCase):
    CLAIM = "乙商行在合同签署当日已实际付清设备款8000元"
    PLAN = "双方签署采购合同，约定乙商行以分期付款方式支付8000元设备款。"

    def evaluate(self, statement, text, relation, coverage):
        source = evidence(text)
        return facts.read_assessment(
            {"reviewed_evidence_ids": ["source"], "coverage": coverage,
             "references": [{"evidence_id": "source", "start": 0, "end": len(text),
                             "quote": text, "relation": relation, "reason": "模型固定关系"}],
             "missing": [], "reason": "固定回包"},
            {"source": source}, (), claim={"statement": statement})

    def test_plan_alone_neither_supports_nor_contradicts_actual_payment(self):
        for relation, coverage in (("OPPOSE", "NONE"), ("SUPPORT", "FULL")):
            with self.subTest(relation=relation):
                result = self.evaluate(self.CLAIM, self.PLAN, relation, coverage)
                self.assertEqual(result["verdict"], "INDETERMINATE")
                self.assertEqual(result["references"][0]["relation"], "CONTEXT")

    def test_actual_nonpayment_record_remains_opposition(self):
        for text in ("乙商行在合同签署当日尚未付清设备款8000元。",
                     "双方约定分期付款，但签署当日乙商行尚未支付8000元设备款。"):
            with self.subTest(text=text):
                result = self.evaluate(self.CLAIM, text, "OPPOSE", "NONE")
                self.assertEqual(result["verdict"], "CONTRADICTED")

    def test_actual_payment_record_remains_support(self):
        result = self.evaluate(self.CLAIM, self.CLAIM + "。", "SUPPORT", "FULL")
        self.assertEqual(result["verdict"], "SUPPORTED")

    def test_agreement_and_later_payment_in_same_sentence_is_not_plan_only(self):
        statement = "乙商行于2024年6月2日实际支付全部设备款及运费"
        text = "2024年6月1日，双方签署采购合同，约定设备款8000元，合同签订后，乙商行支付了全部设备款及运费，卖方出具收据。"
        rules = import_module("evidence_harness.skills.harness-verify-evidence.scripts.evidence_rules")
        source = evidence(text)
        ref = {"evidence_id": source.evidence_id, "start": 0, "end": len(text), "quote": text}
        self.assertFalse(rules.payment_arrangement_only(statement, ref, {source.evidence_id: source}))

    def test_contractual_claim_retains_actual_agreement_support(self):
        statement = "双方签署采购合同并约定分期付款"
        result = self.evaluate(statement, self.PLAN, "SUPPORT", "FULL")
        self.assertEqual(result["verdict"], "SUPPORTED")

    def test_award_interest_cutoff_is_not_actual_payment_assertion(self):
        statement = "仲裁裁决要求受让人支付本金和利息，利息计算至实际清偿之日"
        text = "合同约定受让人支付本金及利息，仲裁庭明确利息计算至2024年6月1日止。"
        result = self.evaluate(statement, text, "OPPOSE", "NONE")
        self.assertEqual(result["verdict"], "CONTRADICTED")
        self.assertEqual(result["references"][0]["relation"], "OPPOSE")

    def test_monetary_obligation_plan_is_not_actual_fulfillment(self):
        for statement, text in (
            ("采购方已实际付清工程款", "采购方承诺分期履行工程款义务。"),
            ("买方已经实际支付全部价款", "双方约定由买方分三期履行价款。"),
            ("承租人已实际支付全部租金", "承租人计划分期履行租金债务。"),
        ):
            for relation, coverage in (("OPPOSE", "NONE"), ("SUPPORT", "FULL")):
                with self.subTest(statement=statement, relation=relation):
                    result = self.evaluate(statement, text, relation, coverage)
                    self.assertEqual(result["verdict"], "INDETERMINATE")
                    self.assertEqual(result["references"][0]["relation"], "CONTEXT")

    def test_plan_and_completed_monetary_obligation_in_same_sentence(self):
        statement = "买方已实际支付首期设备款"
        rules = import_module("evidence_harness.skills.harness-verify-evidence.scripts.evidence_rules")
        for text in ("买方承诺分期履行价款，随后履行了首期付款义务。",
                     "买方承诺分期履行价款，随后已履行首期付款义务。",
                     "买方承诺分期履行价款，但截至当日尚未履行付款义务。"):
            with self.subTest(text=text):
                source = evidence(text)
                ref = {"evidence_id": source.evidence_id, "start": 0, "end": len(text), "quote": text}
                self.assertFalse(rules.payment_arrangement_only(statement, ref, {source.evidence_id: source}))


if __name__ == "__main__":
    unittest.main()
