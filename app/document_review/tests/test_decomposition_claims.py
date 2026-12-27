import unittest
import json
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

from document_review.association import snapshot_identity
from document_review.decomposition import build_decomposition, fingerprint, utf16_size
from document_review.decomposition_claims import claim_source_blocks, extraction_inputs, extract_decomposition, read_model_candidates
from document_review.docx import read_document
from score_decomposition import score_first_pass
from test_screening import docx, paragraph, http_responder


class FirstPassTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))

    def structural(self, *texts, title="民事起诉状", stage="first_instance", context=None, contents=None):
        path = self.folder / "draft.docx"
        docx(path, contents if contents is not None else "".join(paragraph(text) for text in (title, *texts)))
        report = read_document(path, include_structure=True)
        return self.from_report(report, title, stage, context)

    def from_report(self, report, title, stage="first_instance", context=None):
        scope = {"case_id": "case", "snapshot_id": "app-1", "index_generation": "generation"}
        return build_decomposition(report, scope, snapshot_identity(scope, report),
                                   {"track": "litigation", "stage": stage}, {},
                                   context={"filename": title + ".docx", "confirmed_type": title, **(context or {})})

    def plan(self, *texts, **kwargs):
        return extract_decomposition(self.structural(*texts, **kwargs))

    def check_integrity(self, plan):
        ids = {row["check_id"] for row in plan["checks"]}
        self.assertEqual(len(ids), len(plan["checks"]))
        self.assertEqual(plan["review"]["released_check_ids"], [])
        self.assertEqual(plan["plan_digest"], fingerprint({key: value for key, value in plan.items() if key != "plan_digest"}))
        blocks = {row["block_id"]: row for row in plan["blocks"]}
        regions = {row["region_id"]: row for row in plan["regions"]}
        def check_anchor(a):
            block = blocks[a["block_id"]]
            start = block["snapshot_anchor"]["start"]
            self.assertEqual(block["text"].encode("utf-16-le")[(a["start"]-start)*2:(a["end"]-start)*2].decode("utf-16-le"), a["quote"])
        for row in plan["checks"]:
            self.assertIn(row["element_type"], regions[row["region_id"]]["allowed_elements"])
            self.assertIn(row["state"], ("CANDIDATE", "UNRESOLVED"))
            for a in row["anchors"]:
                check_anchor(a)
            for field in row["fields"]:
                check_anchor(field["anchor"])
        for relation in plan["relations"]:
            self.assertIn(relation["source_check_id"], ids)
            self.assertIn(relation["target_check_id"], ids)
        for group in plan["groups"]:
            self.assertTrue(set(group["member_check_ids"]) <= ids)
        for req in plan["source_requirements"]:
            self.assertIn(req["check_id"], ids)
        for block in plan["blocks"]:
            ranges = [row for row in plan["coverage"]["claim_ranges"] if row["block_id"] == block["block_id"]]
            self.assertEqual(ranges[0]["start"], block["snapshot_anchor"]["start"])
            self.assertEqual(ranges[-1]["end"], block["snapshot_anchor"]["end"])
            self.assertTrue(all(a["end"] == b["start"] for a, b in zip(ranges, ranges[1:])))

    def test_requests_agreement_payment_and_calculation(self):
        plan = self.plan("诉讼请求", "请求返还本金50万元并支付利息3万元。", "事实与理由",
                         "双方约定借款50万元、借期一年、年利率12%。", "原告于4月1日实际交付50万元。",
                         "截止起诉日利息共计3万元。")
        checks = plan["checks"]
        self.assertEqual([row["element_type"] for row in checks], ["E-CLAIM", "E-CLAIM", "E-FACT", "E-FACT", "E-CALC"])
        self.assertEqual({row["name"] for row in checks[2]["fields"]}, {"amount", "term", "rate"})
        self.assertEqual(checks[2]["fields"][0]["value"], "500000")
        self.assertEqual(set(checks[-1]["calculation_missing_inputs"]), {"base", "rate", "period", "method"})
        self.check_integrity(plan)

    def test_numbered_topic_heading_and_explicit_legal_relationship(self):
        heading = "（二）合伙关系的履行"
        conclusion = "上述交易充分证明双方合伙关系真实"
        fact = "甲于5月1日买入股票"
        plan = self.plan(heading, conclusion + "。", fact + "。", title="民事答辩状")
        self.assertEqual([(row["statement"], row["element_type"]) for row in plan["checks"]],
                         [(conclusion, "E-LAW"), (fact, "E-FACT")])
        self.assertTrue(all(span["disposition"] == "STRUCTURE" for block in plan["blocks"] if block["text"] == heading
                            for span in block["dispositions"]))
        self.check_integrity(plan)

    def test_defense_response_target_heading_preserves_original_without_new_fact_or_request(self):
        heading = "（一）关于第一项诉讼请求：判令被告支付亏损分摊款5万元"
        quoted = "（二）关于第二项诉讼请求“判令被告支付利息1万元”"
        response = "答辩人不认可该项诉请"
        plan = self.plan(heading, quoted, response + "。", title="民事答辩状")
        self.assertFalse(any(heading in row["statement"] or "判令被告支付" in row["statement"] for row in plan["checks"]))
        self.assertTrue(any(row["statement"] == response and row["element_type"] == "E-CROSS" for row in plan["checks"]))
        self.assertTrue(any(row["reason"] == "NO_ANCHORED_FIRST_PASS_CANDIDATE" for row in plan["review"]["unresolved_ranges"]))
        self.check_integrity(plan)

    def test_fact_domains_and_recorded_amounts_do_not_become_calculations(self):
        plan = self.plan("事实与理由",
                         "车辆交强险期限自2025年4月1日至2026年3月31日，商业险则自2025年3月1日至2026年2月28日。",
                         "车辆送修，维修费用共计6000元。",
                         "教育培训服务总价为三万元，学员已经实际缴费。",
                         "股份转让价款按投资成本五万元及年化13%的投资利息计算，支付节点约定为摘牌后满六个自然月。")
        checks = plan["checks"]
        self.assertEqual([r["element_type"] for r in checks], ["E-FACT"] * 8)
        self.assertTrue(any(f["name"] == "amount" and f["raw"] == "三万元" and f["value"] == "30000"
                            for r in checks for f in r["fields"]))
        self.assertTrue(any(f["name"] == "term" and "六个自然月" in f["raw"] for r in checks for f in r["fields"]))
        self.check_integrity(plan)

    def test_recorded_payment_total_and_actual_calculation_stay_distinct(self):
        from document_review.decomposition_claims import derived_calculation
        self.assertFalse(derived_calculation("王某通过银行转账支付房款共计2193799元"))
        self.assertTrue(derived_calculation("甲公司应支付房款共计100万元"))
        self.assertTrue(derived_calculation("按100万元和20万元计算得房款共计120万元"))
        self.assertTrue(derived_calculation("利息共计3万元"))

    def test_response_group_negative_period_and_distinct_events(self):
        plan = self.plan("原告所称4月1日付款3万元与事实不符。", "答辩人于4月11日付款3.5万元，此后未再付款。",
                         title="答辩状")
        checks = plan["checks"]
        self.assertEqual([row["element_type"] for row in checks], ["E-CROSS", "E-FACT", "E-FACT"])
        self.assertEqual(checks[0]["speaker"], "原告")
        self.assertEqual(checks[0]["stance"], "DENY")
        self.assertEqual(checks[-1]["polarity"], "NEGATE")
        group, = [row for row in plan["groups"] if row["group_kind"] == "RESPONSE"]
        self.assertEqual(group["member_check_ids"], [row["check_id"] for row in checks])
        negative, = [req for req in plan["source_requirements"] if req["check_id"] == checks[-1]["check_id"] and req["source_kind"] == "CASE_EVIDENCE"]
        self.assertEqual(set(negative["missing_inputs"]), {"account", "channel", "complete_period"})
        other = self.plan("答辩人于5月10日就合同A支付5万元至账户A，于同日就合同B支付5万元至账户B。", title="答辩状")
        self.assertEqual(len(other["checks"]), 2)
        self.check_integrity(plan)
        self.check_integrity(other)

    def test_numbered_evidence_and_purpose_in_prose(self):
        plan = self.plan("第 2 项：借款催讨公证书。", "微信截图证明对方构成欺诈。", title="证据清单")
        self.assertEqual([(c["element_type"], c["statement"]) for c in plan["checks"]], [
            ("E-EVID", "第 2 项：借款催讨公证书"), ("E-EVID", "微信截图"), ("E-PURP", "对方构成欺诈")])
        self.assertEqual(plan["checks"][-1]["stance"], "UNKNOWN")
        self.check_integrity(plan)

    def test_original_disposition_and_negative_payment_are_kept_for_review(self):
        appeal = self.plan("原审驳回我方赔偿请求。", title="民事上诉状", stage="second_instance")
        check, = appeal["checks"]
        self.assertEqual(check["element_type"], "E-ERR")
        self.assertEqual(check["speaker"], "原审")
        self.assertTrue(any(r["source_kind"] == "PROCEDURE_SOURCE" for r in appeal["source_requirements"]))
        self.check_integrity(appeal)
        facts = self.plan("被告自2023年4月1日后未再付。", "被告于2023年4月11日支付利息35,000元。")
        self.assertEqual([c["polarity"] for c in facts["checks"]], ["NEGATE", "AFFIRM"])
        self.check_integrity(facts)

    def test_table_evidence_and_two_purposes(self):
        table = (paragraph("证据清单") + '<w:tbl><w:tr><w:trPr><w:tblHeader/></w:trPr>'
                 + ''.join(f'<w:tc>{paragraph(t)}</w:tc>' for t in ("证据编号", "证据名称", "证明目的")) + '</w:tr><w:tr>'
                 + ''.join(f'<w:tc>{paragraph(t)}</w:tc>' for t in ("02", "微信聊天记录", "承认欠款并构成欺诈")) + '</w:tr></w:tbl>')
        plan = self.plan(title="证据清单", contents=table)
        self.assertEqual([row["element_type"] for row in plan["checks"]], ["E-EVID", "E-PURP", "E-PURP"])
        self.assertEqual([a["quote"] for a in plan["checks"][0]["anchors"]], ["02", "微信聊天记录"])
        group, = plan["groups"]
        self.assertEqual(len(group["member_check_ids"]), 3)
        self.check_integrity(plan)

    def test_cross_target_prior_error_and_mixed_regions(self):
        plan = self.plan("对证据X的真实性不予认可，理由为签署信息不明。", title="质证意见")
        cross, = plan["checks"]
        self.assertEqual(cross["element_type"], "E-CROSS")
        req, = [row for row in plan["source_requirements"] if row["source_kind"] == "PROCEDURE_SOURCE"]
        self.assertIn("证据X", req["source_hint"])
        self.assertEqual(req["state"], "SOURCE_SCOPE_UNCONFIRMED")
        plan = self.plan("一审认定被告已付全部货款错误，一审适用法律亦错误。", title="民事上诉状", stage="second_instance")
        self.assertEqual([c["element_type"] for c in plan["checks"]], ["E-ERR", "E-ERR"])
        self.assertEqual(plan["checks"][0]["speaker"], "一审")
        plan = self.plan("答辩意见", "请求驳回原告全部诉讼请求。", "反诉请求", "判令原告支付违约金2万元。", title="答辩状")
        self.assertEqual(plan["classification"], "MIXED")
        self.assertEqual(len({row["region_id"] for row in plan["checks"]}), 2)
        self.check_integrity(plan)

    def test_missing_candidate_vs_unread_and_conservative(self):
        plan = self.plan("事实与理由：原告进行了交付。")
        self.assertTrue(any(row["field"] == "独立诉请" and row["state"] == "CANDIDATE" for row in plan["missing_fields"]))
        structure = self.structural("事实与理由：原告进行了交付。")
        structure["coverage"]["limitations"] = [{"part": "unread"}]
        plan = extract_decomposition(structure)
        self.assertEqual(plan["missing_fields"], [])
        plan = self.plan("对证据1真实性不予认可。", title="质证意见", context={"confirmed_type": None, "filename": "民事起诉状.docx"})
        self.assertFalse(any(row["element_type"] in {"E-CROSS", "E-EVID"} for row in plan["checks"]))
        self.assertTrue(plan["review"]["unresolved_ranges"])

    def test_conditional_repeat_utf16_and_continuation(self):
        plan = self.plan("原告称已经交付货物，我方否认。即使认定已经交付，我方也仅在约定范围内承担责任。", title="答辩状")
        self.assertEqual([row["element_type"] for row in plan["checks"]], ["E-CROSS", "E-FACT", "E-LAW"])
        self.assertEqual(plan["checks"][-1]["modality"], "CONDITIONAL")
        self.assertEqual(len(plan["checks"][-1]["anchors"]), 2)
        text = "📄 2025年5月10日甲向乙转账1万元。"
        plan = self.plan("事实与理由", text, text)
        check, = plan["checks"]
        self.assertEqual(len(check["anchors"]), 2)
        self.assertEqual(check["anchors"][0]["end"] - check["anchors"][0]["start"], utf16_size(text[:-1]))
        self.check_integrity(plan)
        plan = self.plan("事实与理由", "2025年5月10日甲向乙转账1万元。", "该笔转账的流水号为TX-01。")
        check, = plan["checks"]
        self.assertEqual(len(check["anchors"]), 2)
        self.assertIn("identifier", [f["name"] for f in check["fields"]])

    def test_element_matrix_and_permissions(self):
        plan = self.plan("原告：甲。", "诉讼请求", "判令乙支付1万元。", "事实与理由",
                         "双方签订合同。", "利息合计100元。", "提交银行转账记录为证。", "《测试法》第一条适用。",
                         "援引（2025）京01民终12号。", "本案争议焦点为合同效力。", "申请期限为十日。")
        types = {row["element_type"] for row in plan["checks"]}
        self.assertTrue({"E-SUBJ", "E-CLAIM", "E-FACT", "E-CALC", "E-EVID", "E-LAW", "E-CASE", "E-FOCUS", "E-PROC"} <= types, types)
        self.assertTrue(all(row["state"] == "PERMISSION_REQUIRED" for row in plan["source_requirements"] if row["source_kind"] in {"STATUTE", "PRECEDENT"}))
        self.check_integrity(plan)

    def test_fixed_model_permission_validation_and_replay(self):
        class Marker:
            calls = []
            def extract_claims(self, batch):
                self.calls.append(batch)
                item = batch[0]
                return {"blocks": [{"id": row["id"], "unresolved": []} for row in batch],
                        "checks": [{"element_type": "E-FACT", "anchors": [{"id": item["id"], "quote": item["text"]}]}]}
        marker = Marker()
        structure = self.structural("事实与理由", "货物保持在乙处。")
        plan = extract_decomposition(structure, marker)
        self.assertFalse(marker.calls)
        structure = self.structural("事实与理由", "货物保持在乙处。", context={"model_transfer_allowed": True})
        plan = extract_decomposition(structure, marker)
        self.assertEqual(len(marker.calls), 1)
        self.assertEqual(plan["checks"][0]["methods"], ["MODEL"])
        self.assertEqual(plan, extract_decomposition(structure, marker))
        self.check_integrity(plan)
        class BadMarker:
            def extract_claims(self, batch):
                return {"blocks": [{"id": row["id"], "unresolved": []} for row in batch],
                        "checks": [{"element_type": "E-FACT", "anchors": [{"id": batch[0]["id"], "quote": "伪造原文"}]}]}
        plan = extract_decomposition(structure, BadMarker())
        self.assertEqual(plan["checks"], [])
        self.assertTrue(any(row["reason"] == "MODEL_RESPONSE_UNAVAILABLE_OR_INVALID" for row in plan["review"]["unresolved_ranges"]))
        class TimeoutMarker:
            def extract_claims(self, batch):
                raise TimeoutError("fixed timeout")
        plan = extract_decomposition(self.structural("原告实际交付100元。", context={"model_transfer_allowed": True}), TimeoutMarker())
        self.assertEqual(len(plan["checks"]), 1)
        self.assertTrue(any(row["reason"] == "MODEL_TIMEOUT" for row in plan["review"]["unresolved_ranges"]))

    def test_optional_entity_suggestions_never_replace_original_or_discard_claim(self):
        text = "甲公司与乙公司签订租赁合同，乙公司支付保证金"
        structure = self.structural(text + "。")
        blocks, regions = claim_source_blocks(structure)
        batch = list(extraction_inputs(blocks, regions, structure["argument_units"]))
        item, _, _ = next(row for row in batch if text in row[0]["text"])
        def ref(quote):
            return {"id": item["id"], "quote": quote}
        response = {"blocks": [{"id": row[0]["id"], "unresolved": []} for row in batch], "checks": [{
            "element_type": "E-FACT", "anchors": [ref(text)], "annotations": [
                {"field": "subject", "value": "甲乙两家公司", "anchor": ref(text)},
                {"field": "object", "value": "乙公司", "anchor": ref("乙公司")},
                {"field": "object", "value": "租赁合同", "anchor": ref("租赁合同")},
                {"field": "polarity", "value": "AFFIRM", "anchor": ref(text)},
            ]}]}
        rows, gaps = read_model_candidates(response, batch, regions)
        self.assertEqual(gaps, [])
        row, = rows
        self.assertEqual(row["statement"], text)
        self.assertEqual([(a["field"], a["value"]) for a in row["model_annotations"]],
                         [("object", "租赁合同"), ("polarity", "AFFIRM")])

    def test_bad_semantic_annotation_only_defers_its_anchored_claim(self):
        first = "甲公司于5月1日支付100元"
        second = "乙公司于5月2日支付200元"
        structure = self.structural(first + "。" + second + "。")
        blocks, regions = claim_source_blocks(structure)
        batch = list(extraction_inputs(blocks, regions, structure["argument_units"]))
        item, _, _ = next(row for row in batch if first in row[0]["text"])
        def ref(quote):
            return {"id": item["id"], "quote": quote}
        response = {"blocks": [{"id": row[0]["id"], "unresolved": []} for row in batch], "checks": [
            {"element_type": "E-FACT", "anchors": [ref(first)], "annotations": [
                {"field": "speaker", "value": "乙公司", "anchor": ref(second)}]},
            {"element_type": "E-FACT", "anchors": [ref(second)], "annotations": [
                {"field": "polarity", "value": "AFFIRM", "anchor": ref(second)}]},
        ]}
        rows, gaps = read_model_candidates(response, batch, regions)
        row, = rows
        self.assertEqual(row["statement"], second)
        gap, = gaps
        self.assertEqual(gap["quote"], first)
        self.assertEqual(gap["reason"], "MODEL_RESPONSE_UNAVAILABLE_OR_INVALID")

    def test_exact_gold_scoring(self):
        structure = self.structural("诉讼请求", "请求返还本金50万元并支付利息3万元。")
        plan = extract_decomposition(structure)
        block = structure["blocks"][-1]
        gold = []
        for quote in ("请求返还本金50万元", "支付利息3万元"):
            start = block["snapshot_anchor"]["start"] + utf16_size(block["text"].split(quote)[0])
            gold.append({"element_type": "E-CLAIM", "speaker": "原告", "polarity": "AFFIRM", "modality": "REQUEST",
                         "anchors": [{"origin": "WORKING_DOCUMENT", "block_id": block["block_id"], "start": start,
                                      "end": start + utf16_size(quote), "quote": quote}]})
        score = score_first_pass(plan, gold)
        self.assertEqual((score["recall"], score["precision"], score["attributes_correct"]), (1, 1, 6))
        self.assertEqual(score_first_pass({**plan, "checks": plan["checks"][:1]}, gold)["recall"], .5)
        self.assertEqual(score_first_pass({**plan, "checks": plan["checks"] + plan["checks"][:1]}, gold)["precision"], 2/3)

    def test_conflict_distinct_citations_alternative_and_legal_evaluation(self):
        plan = self.plan("原告于5月1日转账3万元，流水号为PAY-01。", "原告于5月1日转账3.5万元，流水号为PAY-01。",
                         "请求返还本金3万元。备位请求赔偿2万元。", "被告未支付货款，构成违约。",
                         "依据《测试法》第一条及《示例法》第二条。", "援引（2025）京01民终12号及（2024）京02民终34号。")
        kinds = [row["element_type"] for row in plan["checks"]]
        self.assertEqual(kinds.count("E-CASE"), 2)
        self.assertEqual(kinds.count("E-LAW"), 3)
        relation_types = {row["relation_type"] for row in plan["relations"]}
        self.assertTrue({"CONFLICTS_WITH", "ALTERNATIVE_TO", "DEPENDS_ON"} <= relation_types, relation_types)
        self.check_integrity(plan)

    def test_ambiguous_model_repeated_quote_and_long_batches(self):
        class Marker:
            def __init__(self):
                self.calls = []
            def extract_claims(self, batch):
                self.calls.append(batch)
                return {"blocks": [{"id": row["id"], "unresolved": []} for row in batch], "checks": []}
        marker = Marker()
        structure = self.structural("事实与理由", *[f"第{i}段原文：" + "文" * 1100 for i in range(14)],
                                    "长行" + "文" * 12500, context={"model_transfer_allowed": True})
        plan = extract_decomposition(structure, marker)
        self.assertGreater(len(marker.calls), 2)
        self.assertTrue(all(len(batch) <= 12 and sum(len(row["text"]) for row in batch) <= 12000 for batch in marker.calls))
        self.assertTrue(plan["review"]["unresolved_ranges"])
        self.check_integrity(plan)
        class Ambiguous:
            def extract_claims(self, batch):
                return {"blocks": [{"id": row["id"], "unresolved": []} for row in batch],
                        "checks": [{"element_type": "E-FACT", "anchors": [{"id": batch[0]["id"], "quote": "同样"}]}]}
        structure = self.structural("事实与理由", "同样同样。", context={"model_transfer_allowed": True})
        plan = extract_decomposition(structure, Ambiguous())
        self.assertEqual(plan["checks"], [])
        self.assertTrue(any(row["reason"] == "MODEL_RESPONSE_UNAVAILABLE_OR_INVALID" for row in plan["review"]["unresolved_ranges"]))

    def test_attachment_is_versioned_and_separate(self):
        path = self.folder / "draft.docx"
        docx(path, paragraph("民事起诉状") + paragraph("请求支付1万元。"))
        report = read_document(path, include_structure=True)
        scope = {"case_id": "case", "snapshot_id": "app-1", "index_generation": "generation"}
        material = {"document_id": "attached", "document_version": "v2", "sha256": "ab" * 32, "path": "a.pdf"}
        context = {"confirmed_type": "民事起诉状", "attachments": [{**material, "pages": [1],
                   "regions": [{"region_id": "r1", "locator": {"page": 1}, "text": "甲于5月1日付款1万元。"}]}]}
        structural = build_decomposition(report, scope, snapshot_identity(scope, report), {"track": "litigation", "stage": "first_instance"},
                                         {"a.pdf": material}, context=context)
        plan = extract_decomposition(structural)
        attached = [a for row in plan["checks"] for a in row["anchors"] if a["origin"] == "ATTACHMENT"]
        self.assertEqual(len(attached), 1)
        self.assertEqual((attached[0]["attachment_id"], attached[0]["document_version"], attached[0]["location"]["page"]), ("attached", "v2", 1))
        self.assertEqual(attached[0]["quote"], "甲于5月1日付款1万元")

    def test_qwen_extraction_uses_existing_gateway_transport(self):
        from document_review.paragraph_marker import QwenParagraphMarker
        calls = []
        def response(path, authorization, payload):
            calls.append((path, authorization, payload))
            batch = json.loads(payload["messages"][1]["content"])["blocks"]
            result = {"blocks": [{"id": item["id"], "unresolved": []} for item in batch],
                      "checks": [{"element_type": "E-FACT", "anchors": [{"id": batch[0]["id"], "quote": batch[0]["text"]}],
                                  "annotations": [{"field": "subject", "value": "货物", "anchor": {"id": batch[0]["id"], "quote": "货物"}}],
                                  "source_kinds": ["CASE_EVIDENCE"], "relation_hints": []}]}
            return 200, {"choices": [{"message": {"content": json.dumps(result)}, "finish_reason": "stop"}]}
        with http_responder(response) as port, patch("desktop_backend.gateway.desktop_gateway", return_value=False):
            marker = QwenParagraphMarker(f"http://127.0.0.1:{port}", "fixture-token")
            plan = extract_decomposition(self.structural("事实与理由", "货物保持在乙处。", context={"model_transfer_allowed": True}), marker)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0:2], ("/chat/completions", "Bearer fixture-token"))
        self.assertEqual(calls[0][2]["model"], "qwen3.8-flash")
        self.assertEqual(calls[0][2]["response_format"], {"type": "json_object"})
        self.assertEqual(plan["checks"][0]["methods"], ["MODEL"])
        self.assertEqual(plan["checks"][0]["model_annotations"][0]["value"], "货物")
        self.assertEqual(plan["checks"][0]["model_source_suggestions"], ["CASE_EVIDENCE"])

    def test_procedure_conditions_rhetoric_and_original_amount(self):
        plan = self.plan("申请人：甲。", "送达日期为5月1日，申请期限为10日，管辖连接点为甲地。", title="管辖权异议申请书")
        self.assertEqual([row["element_type"] for row in plan["checks"]].count("E-PROC"), 3)
        self.check_integrity(plan)
        plan = self.plan("对账单记载尚欠货款3万元。", "显然恶意。", "双方签订借款合同并实际交付3万元。")
        self.assertEqual([row["element_type"] for row in plan["checks"]], ["E-FACT", "E-FACT", "E-FACT"])
        self.assertFalse(any(row["block_id"] == plan["blocks"][2]["block_id"] for row in plan["review"]["unresolved_ranges"]))

    def test_embedded_legal_reference_and_duplicate_model_candidates(self):
        plan = self.plan("被告未支付货款，依据《测试法》第一条承担责任。")
        self.assertEqual([row["element_type"] for row in plan["checks"]], ["E-FACT", "E-LAW"])
        self.assertIn("REFERS_TO", {row["relation_type"] for row in plan["relations"]})
        statute = [field for field in plan["checks"][1]["fields"] if field["name"] == "statute"]
        self.assertEqual(statute[0]["anchor"]["quote"], "《测试法》第一条")
        self.check_integrity(plan)
        class DuplicateMarker:
            def extract_claims(self, batch):
                item = batch[0]
                check = {"element_type": "E-FACT", "anchors": [{"id": item["id"], "quote": "货物保持在乙处"}]}
                return {"blocks": [{"id": row["id"], "unresolved": []} for row in batch], "checks": [check, check]}
        plan = extract_decomposition(self.structural("事实与理由", "货物保持在乙处。", context={"model_transfer_allowed": True}), DuplicateMarker())
        self.assertEqual(len(plan["checks"]), 1)
        self.assertEqual(len(plan["checks"][0]["anchors"]), 1)
        self.check_integrity(plan)

    def test_sidecar_size_limit_is_explicit_and_keeps_consistent_candidates(self):
        from document_review.association import json_bytes
        structure = self.structural("事实与理由", *[f"2025年5月10日甲向乙转账{i}万元，流水号为X-{i}。" for i in range(1, 16)])
        full = extract_decomposition(structure)
        limit = (len(json_bytes(structure)) + len(json_bytes(full))) // 2
        with patch("desktop_backend.files.MAX_MESSAGE", limit):
            partial = extract_decomposition(structure)
        self.assertLessEqual(len(json_bytes(partial)), limit)
        self.assertLess(len(partial["checks"]), len(full["checks"]))
        self.assertGreater(partial["extraction"]["output_limit"]["omitted_candidates"], 0)
        self.assertTrue(any(row["reason"] == "FIRST_PASS_SIDECAR_SIZE_LIMIT" for row in partial["review"]["unresolved_ranges"]))
        self.check_integrity(partial)


if __name__ == "__main__":
    unittest.main()
