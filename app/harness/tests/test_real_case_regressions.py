import unittest
from importlib import import_module
from types import SimpleNamespace
from time import monotonic

from evidence_harness.core.contracts import Document, Evidence, HarnessError
from test_harness import assessment, span, cite

facts = import_module("evidence_harness.skills.harness-verify-evidence.scripts.facts")
amounts = import_module("evidence_harness.skills.harness-recalculate-amount.scripts.loss_share")
batch = import_module("evidence_harness.skills.harness-verify-evidence.scripts.batch_evidence")
rules = import_module("evidence_harness.skills.harness-verify-evidence.scripts.evidence_rules")
search = import_module("evidence_harness.skills.harness-verify-evidence.scripts.supplement_search")
law = import_module("evidence_harness.legal.legal_mcp")


class RealCaseRegressionTests(unittest.TestCase):
    def test_heading_and_missing_contract_scope_recovered_without_resplitting_prior_claim(self):
        text = "（一）双方约定盈亏五五分担。该约定覆盖合伙期间产生的全部盈亏。"
        verifier = SimpleNamespace(settings=SimpleNamespace(timeout=90), model=None, retrieval=None, clock=monotonic)
        run = facts._Run(verifier, None, {"track": "litigation", "stage": "first_instance"})
        run.initialize_claims(text, {"claims": [{"quote": "双方约定盈亏五五分担。", "statement": "双方约定分担盈亏。"}],
                                     "excluded_spans": [], "overflow": False})
        previous = run.claims[0].copy()
        run.recover_unprocessed()
        self.assertEqual(run.claims[0], previous)
        self.assertEqual(run.claims[1]["quote"], "该约定覆盖合伙期间产生的全部盈亏。")
        self.assertFalse(run.claims[1]["assessment_complete"])
        self.assertEqual(run.unprocessed, [])
        self.assertEqual(run.issues, [])
        self.assertEqual(run.excluded[0]["quote"], "（一）")

    def test_defined_transaction_period_and_participant_contribution_cannot_be_excluded(self):
        self.assertTrue(rules.factual_exclusion("自2024年1月至2024年5月期间，双方频繁进行股票交易"))
        self.assertTrue(rules.factual_exclusion("被答辩人提供资金，答辩人提供选股建议"))

    def test_exact_discourse_cue_does_not_create_standalone_fact(self):
        text = "答辩人认为，双方应当严格按照约定的五五比例分担。"
        split = {"claims": [{"quote": "双方", "statement": "双方"},
                            {"quote": "约定的五五比例分担。", "statement": "约定五五分担"}],
                 "excluded_spans": [], "overflow": False}
        _, _, excluded, unprocessed, _ = facts.split_fragment(text, split)
        self.assertEqual([x["quote"] for x in excluded], ["答辩人认为，", "应当严格按照"])
        self.assertEqual(unprocessed, [])
        self.assertNotIn("双方未支付款项", facts.DISCOURSE_CUES)

    def test_recovered_holding_gap_has_focused_recall_and_keeps_exact_quote(self):
        text = "在持仓期间（2024年5月27日至2026年5月21日，共466天），公司发布公告。"
        verifier = SimpleNamespace(settings=SimpleNamespace(timeout=90), model=None, retrieval=None, clock=monotonic)
        run = facts._Run(verifier, None, {"track": "litigation", "stage": "first_instance"})
        run.initialize_claims(text, {"claims": [{"quote": "公司发布公告。", "statement": "公司发布公告。"}],
                                     "excluded_spans": [], "overflow": False})
        run.recover_unprocessed()
        self.assertIn("466天 持仓", dict((claim["claim_id"], queries) for claim, queries in run.supplement_plan(0))["c2"])
        self.assertEqual(text[run.claims[1]["start"]:run.claims[1]["end"]], run.claims[1]["quote"])

    def test_distribution_qualifier_recovers_original_context_without_replacing_claims(self):
        text = "双方合作。期间经历了甲股票（盈利840元）、乙股票（盈利2800元）的盈利分配，随后发生争议。"
        verifier = SimpleNamespace(settings=SimpleNamespace(timeout=90), model=None, retrieval=None, clock=monotonic)
        run = facts._Run(verifier, None, {"track": "litigation", "stage": "first_instance"})
        run.initialize_claims(text, {"claims": [{"quote": "期间经历了甲股票（盈利840元）、乙股票（盈利2800元）", "statement": "交易盈利"}],
                                     "excluded_spans": [{"quote": "双方合作。", "reason": "背景"},
                                                        {"quote": "随后发生争议。", "reason": "背景"}], "overflow": False})
        run.recover_unprocessed()
        self.assertIn("期间经历了甲股票（盈利840元）、乙股票（盈利2800元）的盈利分配", run.claims[1]["quote"])
        self.assertEqual(run.unprocessed, [])

    def test_authoritative_whole_article_requires_explicit_paragraph_boundary(self):
        self.assertEqual(law._paragraph_address("第三十三条第二款"), ("第三十三条", 2))
        self.assertEqual(law._paragraph_text("第三十三条 第一款完整原文。\n第二款完整原文。", "第三十三条", 2), "第二款完整原文。")
        self.assertIsNone(law._paragraph_text("第三十三条 第一款完整原文。第二款完整原文。", "第三十三条", 2))
        self.assertIsNone(law._paragraph_address("第三十三条第二款第一项"))

    def test_invalid_claim_anchor_does_not_discard_other_exact_fact(self):
        text = "账户持有股票。交易亏损78509.27元。"
        claims, indices, _, unprocessed, _ = facts.split_fragment(text, {
            "claims": [{"quote": "账户持有股票。", "statement": "账户持有股票。"},
                       {"quote": "亏了很多", "statement": "亏损78509.27元。"}],
            "excluded_spans": [], "overflow": False})
        self.assertEqual(indices, [0])
        self.assertEqual(claims[0]["quote"], "账户持有股票。")
        self.assertEqual(unprocessed[0]["quote"], "交易亏损78509.27元。")

    def test_unrelated_exact_quote_cannot_support_holding_dates(self):
        fragment = "在持仓期间（2024年5月27日至2026年5月21日，共466天），"
        source = Evidence("e1", Document("material", "v1", "source.pdf"), {}, "力反对呈请。")
        claim = {"claim_id": "c1", **span(fragment, fragment, statement="持仓期间为2024年5月27日至2026年5月21日，共466天。"), "references": []}
        row = assessment("c1", [source.evidence_id], "FULL", [cite(source)])
        result = facts.read_assessment(row, {source.evidence_id: source}, [], claim=claim)
        self.assertEqual(result["verdict"], "INDETERMINATE")
        self.assertEqual(result["references"][0]["relation"], "CONTEXT")

    def test_partial_without_support_is_uncertain(self):
        source = Evidence("e1", Document("material", "v1", "source.pdf"), {}, "证券记录：78,509.27元。")
        row = assessment("c1", [source.evidence_id], "PARTIAL", [cite(source, "CONTEXT")])
        result = facts.read_assessment(row, {source.evidence_id: source}, [])
        self.assertEqual(result["verdict"], "INDETERMINATE")

    def test_exclusion_overlaps_exact_claim(self):
        text = "实际支付50元，依法驳回。"
        result = {"claims": [{"quote": "实际支付50元", "statement": "实际支付50元"}],
                  "excluded_spans": [{"quote": text, "reason": "法律请求"}], "overflow": False}
        claims, _, excluded, unprocessed, _ = facts.split_fragment(text, result)
        self.assertEqual(claims[0]["quote"], "实际支付50元")
        self.assertEqual(excluded[0]["quote"], "，依法驳回。")
        self.assertEqual(unprocessed, [])

    def test_multiple_actual_quotes_cover_distinct_dates_and_days(self):
        text = "持仓从2024年5月27日至2026年5月21日，共466天。"
        first = Evidence("e1", Document("source", "v1", "source.pdf"), {}, "买入：2024-05-27")
        second = Evidence("e2", first.document, {}, "卖出：2026年5月21日，持有466天。")
        claim = {"statement": text}
        items = {item.evidence_id: item for item in (first, second)}
        row = assessment("c1", list(items), "FULL", [cite(first), cite(second)])
        self.assertEqual(facts.read_assessment(row, items, [], claim=claim)["verdict"], "SUPPORTED")
        row["references"] = [cite(second)]
        self.assertEqual(facts.read_assessment(row, items, [], claim=claim)["verdict"], "PARTIAL")

    def test_no_shared_fact_cannot_support_non_numeric_claim(self):
        evidence = Evidence("e1", Document("source", "v1", "source.pdf"), {}, "法院确认已送达诉讼材料。")
        row = assessment("c1", ["e1"], "FULL", [cite(evidence)])
        claim = {"statement": "双方签署委托理财协议。"}
        self.assertEqual(facts.read_assessment(row, {"e1": evidence}, [], claim=claim)["verdict"], "INDETERMINATE")

    def test_wrapped_announcement_keeps_event_and_date_in_same_original_span(self):
        original = "公司公告显示，债权人\n于2025年2月4日向香港特别行政区高等\n法院提出了对公司的清盘呈请。"
        item = Evidence("e1", Document("source", "v1", "source.pdf"), {}, original)
        claim = {"statement": "2025年2月4日债权人向香港高等法院提出清盘呈请。"}
        short = span("于2025年2月4日向香港特别行政区高等\n", original, evidence_id="e1", relation="SUPPORT", reason="核对公告")
        row = assessment("c1", ["e1"], "FULL", [short])
        self.assertEqual(facts.read_assessment(row, {"e1": item}, [], claim=claim)["verdict"], "PARTIAL")
        anchors = batch.BatchItem("case", "b1", None, "", [item]).anchors({"b1e1": item})
        self.assertEqual(anchors["b1e1"]["b1e1s1"]["quote"], original)
        row["references"] = [cite(item)]
        self.assertEqual(facts.read_assessment(row, {"e1": item}, [], claim=claim)["verdict"], "SUPPORTED")

    def test_split_restores_unique_original_whitespace_and_retains_ambiguity_check(self):
        fragment = "实际支付 50 元。"
        value = facts.locate(fragment, {"quote": "实际支付50元"}, "INVALID_SPLIT")
        self.assertEqual(value["quote"], "实际支付 50 元")
        self.assertEqual(fragment[value["start"]:value["end"]], value["quote"])
        with self.assertRaisesRegex(HarnessError, "INVALID_SPLIT"):
            facts.locate(fragment + fragment, {"quote": "实际支付50元"}, "INVALID_SPLIT")

    def test_repeated_punctuation_exclusions_do_not_invalidate_real_claims(self):
        fragment = "甲付款，乙收款，丙签收。"
        split = {"claims": [{"quote": claim, "statement": claim} for claim in ("甲付款", "乙收款", "丙签收")],
                 "excluded_spans": [{"quote": "，", "reason": "标点"}, {"quote": "。", "reason": "标点"}], "overflow": False}
        claims, _, excluded, unprocessed, _ = facts.split_fragment(fragment, split)
        self.assertEqual(len(claims), 3)
        self.assertEqual(excluded, [])
        self.assertEqual(unprocessed, [])

    def test_abbreviated_exclusion_preserves_valid_claim_and_unprocessed_original(self):
        fragment = "实际支付50元。如果法院认可该约定，则应当依法处理。"
        split = {"claims": [{"quote": "实际支付50元", "statement": "实际支付50元"}],
                 "excluded_spans": [{"quote": "如果法院认可…依法处理。", "reason": "法律论述"}], "overflow": False}
        claims, _, excluded, unprocessed, _ = facts.split_fragment(fragment, split)
        self.assertEqual(len(claims), 1)
        self.assertEqual(excluded, [])
        self.assertEqual(unprocessed[0]["quote"], "。如果法院认可该约定，则应当依法处理。")

    def test_single_structural_particle_between_anchored_claims(self):
        fragment = "总亏损100元中剩余50元。"
        split = {"claims": [{"quote": "总亏损100元", "statement": "总亏损100元"},
                            {"quote": "剩余50元", "statement": "剩余50元"}], "excluded_spans": [], "overflow": False}
        _, _, excluded, unprocessed, _ = facts.split_fragment(fragment, split)
        self.assertEqual([row["quote"] for row in excluded], ["中"])
        self.assertEqual(unprocessed, [])

    def test_ocr_formatted_original_numeric_anchors_remain_real_evidence(self):
        text = "2024/05/ 27- 2 026/ 05/ 21\n累计盈亏○ 盈亏率 清仓次数 持仓天数\n- 78, 50 9. 27\n- 76. 53% 1次 466天"
        claim = "2024年5月27日至2026年5月21日持仓466天，亏损78,509.27元。"
        self.assertEqual(rules.quantitative_coverage(claim, [text]), (4, 4))
        self.assertEqual(rules.missing_event_terms(claim, [text]), [])
        source = Evidence("e1", Document("source", "v1", "source.pdf"), {}, text)
        result = facts.read_assessment(assessment("c1", ["e1"], "FULL", [cite(source)]), {"e1": source}, [], claim={"statement": claim})
        self.assertEqual(result["verdict"], "SUPPORTED")
        self.assertEqual(result["references"][0]["quote"], text)
        self.assertEqual(rules.quantitative_coverage("持仓1466天", ["1 466天"]), (0, 1))

    def test_supplement_search_keeps_specific_dates_and_amounts(self):
        quote = "在持仓期间（2024年5月27日至2026年5月21日，共466天）"
        self.assertEqual(search.queries_for(quote, quote, 1), ("2024年5月27日 2026年5月21日 466天 持仓",))
        self.assertEqual(search.queries_for(quote, quote, 2), ("466天 持仓",))

    def test_quantified_holding_period_cannot_disappear_as_background(self):
        text = "在持仓期间（2024年5月27日至2026年5月21日，共466天），发生争议。"
        result = {"claims": [], "excluded_spans": [{"quote": text, "reason": "背景"}], "overflow": False}
        _, _, excluded, unprocessed, _ = facts.split_fragment(text, result)
        self.assertEqual(excluded, [])
        self.assertEqual(unprocessed[0]["quote"], text)

    def test_case_identifier_and_decision_are_separate_from_context(self):
        claim = "本案案由为合伙合同纠纷，案号为（2026）冀1082民初****号。"
        self.assertEqual(rules.quantitative_coverage(claim, ["案由：合伙合同纠纷"]), (0, 1))
        self.assertEqual(rules.quantitative_coverage(claim, ["案号：（2026）冀1082民初****号"]), (1, 1))
        text = "被答辩人在466天的时间里选择不卖出该股票。"
        self.assertIn("当事人作出继续持仓的明确决定", rules.missing_event_terms(text, ["历史交易明细：持仓天数466天"]))
        self.assertNotIn("当事人作出继续持仓的明确决定", rules.missing_event_terms(text, ["我决定继续持有。", "持仓天数466天"]))

    def test_final_loss_does_not_refute_historical_profit(self):
        source = Evidence("e1", Document("source", "v1", "source.pdf"), {}, "交易明细：累计盈亏 -78509.27元。")
        row = assessment("c1", ["e1"], "NONE", [cite(source, "OPPOSE")])
        claim = {"statement": "当事人在持仓期间曾获得过盈利。"}
        result = facts.read_assessment(row, {"e1": source}, [], claim=claim)
        self.assertEqual(result["verdict"], "INDETERMINATE")
        self.assertEqual(result["references"][0]["relation"], "CONTEXT")

    def test_loss_share_and_excess_are_recalculated_without_asserting_basis(self):
        text = "全部亏损78,509.27元应按五五分担的合伙约定处理，即被告应承担39,254.64元。原告诉请被告承担76,009元，其超出部分36,754.36元。"
        results = amounts.loss_share_checks(text)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(row["verdict"] == "INDETERMINATE" and not row["references"] for row in results))
        self.assertIn("39254.64 元", results[0]["reason"])
        self.assertIn("36754.36 元", results[1]["reason"])
        self.assertEqual([row["verdict"] for row in amounts.loss_share_checks(text.replace("36,754.36", "36,750.36"))],
                         ["INDETERMINATE", "CONTRADICTED"])

    def test_tiered_hypothetical_does_not_use_threshold_as_total_loss(self):
        text = "其次，如果按照被答辩人的逻辑，亏损5000元以内的按五五分（答辩人承担2500元），则总亏损78,509.27元中剩余的73,509.27元同样应当按照五五比例分担，即答辩人另行承担36,754.64元，合计答辩人应承担39,254.64元。"
        results = amounts.loss_share_checks(text)
        self.assertEqual(len(results), 4)
        self.assertTrue(all(row["verdict"] == "INDETERMINATE" and "算术一致" in row["reason"] for row in results))
        self.assertIn("2500.00 + 36754.64 = 39254.64", results[-1]["reason"])
        self.assertEqual(amounts.loss_share_checks(text.replace("另行承担36,754.64", "另行承担36,754.00"))[2]["verdict"], "CONTRADICTED")
