import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from document_review.association import json_bytes, snapshot_identity
from document_review.decomposition import build_decomposition, fingerprint, rebind_decomposition
from document_review.decomposition_claims import extract_decomposition
from document_review.decomposition_review import review_decomposition
from document_review.decomposition_reuse import reuse_reviewed
from document_review.docx import read_document
from test_screening import docx, http_responder, paragraph


class FixedReview:
    def __init__(self, specifications, *, first=None, repair=None, failed_review=False):
        self.specifications = specifications
        self.first = specifications if first is None else first
        self.repair = specifications if repair is None else repair
        self.failed_review = failed_review
        self.events = []

    @staticmethod
    def response(batch, specifications):
        checks = []
        for item in batch:
            for spec in specifications:
                quote, kind, polarity, modality, sources, *additional = spec
                if quote not in item["text"]:
                    continue
                ref = {"id": item["id"], "quote": quote}
                attrs = [{"field": "polarity", "value": polarity, "anchor": ref},
                         {"field": "modality", "value": modality, "anchor": ref}]
                if additional:
                    for name, value in additional[0].items():
                        attrs.append({"field": name, "value": value, "anchor": ref})
                checks.append({"element_type": kind, "anchors": [ref], "annotations": attrs,
                               "source_kinds": sources, "relation_hints": []})
        return {"blocks": [{"id": item["id"], "unresolved": []} for item in batch], "checks": checks}

    def extract_claims(self, batch):
        self.events.append(("extract", deepcopy(batch)))
        return self.response(batch, self.first)

    def review_claims(self, batch):
        self.events.append(("review", deepcopy(batch)))
        if self.failed_review:
            raise TimeoutError("fixed independent timeout")
        return self.response(batch, self.specifications)

    def repair_claims(self, batch, issues):
        self.events.append(("repair", deepcopy(batch)))
        if self.repair == "TIMEOUT":
            raise TimeoutError("fixed repair timeout")
        return self.response(batch, self.repair)


FACT_SOURCES = ["DOCUMENT", "CASE_EVIDENCE"]
CLAIM_SOURCES = ["DOCUMENT"]
CROSS_SOURCES = ["DOCUMENT", "PROCEDURE_SOURCE"]


def resign(plan):
    plan["plan_digest"] = fingerprint({k: v for k, v in plan.items() if k != "plan_digest"})
    return plan


class D5ReviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.count = 0

    def test_numbered_record_is_independently_released_without_model(self):
        quote = "乙公司于2025年6月28日退还编号TX056的预付款人民币7328元"
        structure = self.structure("事实与理由", quote + "。", online=True)

        class NoModel:
            def extract_claims(self, *_):
                raise AssertionError("完整编号原文无需重复模型抽取")

            def review_claims(self, *_):
                raise AssertionError("完整编号原文采用独立机械复核")

        plan = self.reviewed(structure, NoModel())
        self.assertEqual(len(plan["review"]["released_check_ids"]), 1)
        self.assertEqual(plan["review"]["unresolved_ranges"], [])
        self.assertEqual(plan["review"]["model_status"], "NOT_REQUIRED")
        self.assertEqual(plan["checks"][0]["review_basis"], "INDEPENDENT_MECHANICAL")
        self.assertEqual(plan["checks"][0]["anchors"][0]["quote"], quote)

    def test_conditional_or_compound_numbered_record_stays_in_semantic_inputs(self):
        from document_review.decomposition_claims import claim_source_blocks, extraction_inputs

        direct = "乙公司于2025年6月28日退还编号TX056的预付款人民币7328元"
        for text in ("如果" + direct, direct + "，但实际没有退款", "原告称" + direct):
            with self.subTest(text=text):
                structure = self.structure("事实与理由", text + "。", online=True)
                blocks, regions = claim_source_blocks(structure)
                self.assertTrue(list(extraction_inputs(blocks, regions, structure["argument_units"])))

    def test_work_remuneration_delivery_subcontract_and_controller_facts(self):
        rows = [
            ("王某按月领取报酬和值班补助", "AFFIRM"),
            ("王某于2021年2月从甲公司离职", "AFFIRM"),
            ("王某于2020年3月领取工资3000元", "AFFIRM"),
            ("甲建筑公司将项目再次分包给10家公司施工", "AFFIRM"),
            ("张某直接向甲公司供货", "AFFIRM"),
            ("张某为甲公司和乙公司的实际控制人", "AFFIRM"),
            ("甲公司与王某于2020年5月1日已经完成交房手续", "AFFIRM"),
            ("王某向甲公司支付房款共计2193799元", "AFFIRM"),
            ("王某通过银行转账向甲公司支付房款共计2193799元", "AFFIRM"),
            ("王某未领取工资", "NEGATE"),
            ("甲公司尚未完成交房手续", "NEGATE"),
            ("甲公司未向乙公司供货", "NEGATE"),
        ]
        specs=[(quote,"E-FACT",polarity,"ASSERTED",FACT_SOURCES) for quote,polarity in rows]
        marker=FixedReview(specs)
        structure=self.structure("事实与理由",*(quote+"。" for quote,_ in rows),online=True)
        plan=review_decomposition(structure,extract_decomposition(structure,marker),marker)
        self.assertEqual({(r["statement"],r["polarity"]) for r in plan["checks"] if r["state"]=="VERIFIED"},set(rows))
        self.assertEqual(len([r for r in plan["checks"] if r["state"]=="VERIFIED"]),len(rows))

    def test_employment_historical_advice_payroll_and_service_events(self):
        rows = [
            ("王某与甲劳动公司订立劳动合同", "AFFIRM"),
            ("甲劳动公司未依法缴纳王某社会保险费", "NEGATE"),
            ("某区法院向甲劳动公司发送司法建议", "AFFIRM"),
            ("甲劳动公司存在严重欠薪问题涉及30余名工人", "AFFIRM"),
            ("30余名工人工资已经全部发放完毕", "AFFIRM"),
            ("乙健身公司于2025年6月停止提供服务", "AFFIRM"),
            ("王某在乙健身公司消费38次", "AFFIRM"),
            ("乙健身公司未停止提供服务", "NEGATE"),
        ]
        specs=[(q,"E-FACT",polarity,"ASSERTED",FACT_SOURCES) for q,polarity in rows]
        marker=FixedReview(specs,first=[(q,k,"NEGATE" if "于2025年6月停止提供服务" in q else p,m,s) for q,k,p,m,s in specs])
        structure=self.structure("事实与理由",*(q+"。" for q,_ in rows),online=True)
        plan=review_decomposition(structure,extract_decomposition(structure,marker),marker)
        self.assertEqual({(row["statement"],row["polarity"]) for row in plan["checks"] if row["state"]=="VERIFIED"},set(rows))

    def test_employment_termination_paid_work_and_supply_completion(self):
        rows = [
            ("甲店于2025年8月单方终止用工关系", "AFFIRM"),
            ("王某从事甲店安排的有报酬的劳动", "AFFIRM"),
            ("甲材料公司向乙工程公司完成全部供货", "AFFIRM"),
            ("甲店未终止用工关系", "NEGATE"),
            ("王某未从事甲店安排的有报酬的劳动", "NEGATE"),
            ("甲材料公司尚未完成全部供货", "NEGATE"),
        ]
        specs = [(quote,"E-FACT",polarity,"ASSERTED",FACT_SOURCES) for quote,polarity in rows]
        marker = FixedReview(specs)
        structure = self.structure("事实与理由", *(quote+"。" for quote,_ in rows), online=True)
        plan = review_decomposition(structure,extract_decomposition(structure,marker),marker)
        self.assertEqual({(row["statement"],row["polarity"]) for row in plan["checks"] if row["state"]=="VERIFIED"},set(rows))

    def test_dated_court_report_production_fact_and_procedure_dependency(self):
        production = "甲设备公司未能生产出合格产品"
        judgment = "某区法院于2025年5月作出终审判决解除设备买卖合同"
        procedure = "乙机械公司已经申请强制执行"
        specs = [(production, "E-FACT", "NEGATE", "ASSERTED", FACT_SOURCES),
                 (judgment, "E-FACT", "AFFIRM", "REPORTED", FACT_SOURCES, {"speaker": "法院"}),
                 (procedure, "E-PROC", "AFFIRM", "ASSERTED", CROSS_SOURCES)]

        class RelatedReview(FixedReview):
            @staticmethod
            def response(batch, specifications):
                result = FixedReview.response(batch, specifications)
                source = next((row for row in result["checks"] if row["anchors"][0]["quote"] == procedure), None)
                target = next((row for row in result["checks"] if row["anchors"][0]["quote"] == judgment), None)
                if source and target:
                    source["relation_hints"] = [{"type": "DEPENDS_ON", "target": target["anchors"][0]}]
                return result

        structure = self.structure("事实与理由", production + "。", judgment + "。", procedure + "。", online=True)
        marker = RelatedReview(specs)
        plan = review_decomposition(structure, extract_decomposition(structure, marker), marker)
        released = {row["statement"]:row for row in plan["checks"] if row["state"] == "VERIFIED"}
        self.assertEqual(set(released), {production, judgment, procedure})
        self.assertEqual(released[judgment]["speaker"], "法院")
        self.assertEqual(released[procedure]["element_type"], "E-PROC")
        self.assertTrue(any(row["source_kind"] == "PROCEDURE_SOURCE" and row["check_id"] == released[procedure]["check_id"]
                            for row in plan["source_requirements"]))
        self.assertTrue(any(row["relation_type"] == "DEPENDS_ON" and row["source_check_id"] == released[procedure]["check_id"]
                            and row["target_check_id"] == released[judgment]["check_id"] for row in plan["relations"]))

    def test_request_for_future_dated_ruling_is_not_reported_judgment(self):
        quote = "请求法院于2025年5月判令甲公司支付款项"
        structure = self.structure("诉讼请求", quote + "。", online=True)
        marker = FixedReview([(quote, "E-CLAIM", "AFFIRM", "REQUEST", CLAIM_SOURCES)])
        plan = review_decomposition(structure, extract_decomposition(structure, marker), marker)
        self.assertFalse(any(row["element_type"] == "E-FACT" and row["speaker_basis"] == "REPORTED"
                             for row in plan["checks"] if row["state"] == "VERIFIED"))

    def test_independent_fact_events_and_unpaid_recorded_balance(self):
        facts = [
            ("甲医院采购药品价值18万元", "AFFIRM"),
            ("甲医院尚欠8万元货款未付清", "NEGATE"),
            ("甲公司向乙公司转让债权", "AFFIRM"),
            ("双方已办理股权质押登记手续", "AFFIRM"),
            ("甲公司在签订和解协议前未按合同履行付款义务", "NEGATE"),
        ]
        structure = self.structure("事实与理由",
                                   "，".join(quote for quote, _ in facts[:2]) + "。",
                                   "，".join(quote for quote, _ in facts[2:4]) + "。",
                                   facts[4][0] + "。", online=True)
        marker = FixedReview([(quote, "E-FACT", polarity, "ASSERTED", FACT_SOURCES)
                              for quote, polarity in facts])
        plan = review_decomposition(structure, extract_decomposition(structure, marker), marker)
        released = {(row["statement"], row["polarity"]) for row in plan["checks"] if row["state"] == "VERIFIED"}
        self.assertEqual(released, set(facts))

    def test_agreement_time_lead_is_required_for_payment_fact(self):
        text = "签订和解协议后，甲公司仍未履行付款义务"
        structure = self.structure("事实与理由", text + "。", online=True)
        complete = [(text, "E-FACT", "NEGATE", "ASSERTED", FACT_SOURCES)]
        marker = FixedReview(complete)
        plan = review_decomposition(structure, extract_decomposition(structure, marker), marker)
        self.assertEqual([row["statement"] for row in plan["checks"] if row["state"] == "VERIFIED"], [text])
        incomplete = FixedReview([("甲公司仍未履行付款义务", "E-FACT", "NEGATE", "ASSERTED", FACT_SOURCES)])
        plan = review_decomposition(structure, extract_decomposition(structure, incomplete), incomplete)
        self.assertFalse(plan["review"]["released_check_ids"])

    def test_reported_court_full_name_and_role_share_same_anchored_speaker(self):
        text = "某市海事法院裁定冻结甲公司300万元存款"
        structure = self.structure("事实与理由", text + "。", online=True)
        first = [(text, "E-FACT", "AFFIRM", "REPORTED", FACT_SOURCES, {"speaker": "某市海事法院"})]
        second = [(text, "E-FACT", "AFFIRM", "REPORTED", FACT_SOURCES, {"speaker": "法院"})]
        marker = FixedReview(second, first=first)
        plan = review_decomposition(structure, extract_decomposition(structure, marker), marker)
        self.assertEqual([row["speaker"] for row in plan["checks"] if row["state"] == "VERIFIED"], ["法院"])

    def test_actual_cessation_polarity_does_not_invert_negated_cessation(self):
        text = "张某于5月1日停止营业"
        structure = self.structure("事实与理由", text + "。", online=True)
        first = [(text, "E-FACT", "NEGATE", "ASSERTED", FACT_SOURCES)]
        second = [(text, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)]
        marker = FixedReview(second, first=first)
        plan = review_decomposition(structure, extract_decomposition(structure, marker), marker)
        self.assertEqual([row["polarity"] for row in plan["checks"] if row["state"] == "VERIFIED"], ["AFFIRM"])
        negative = "张某未停止营业"
        structure = self.structure("事实与理由", negative + "。", online=True)
        wrong = FixedReview([(negative, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)])
        plan = review_decomposition(structure, extract_decomposition(structure, wrong), wrong)
        self.assertFalse(plan["review"]["released_check_ids"])

    def test_review_reuse_rebinds_approval_but_rejects_changed_dependencies(self):
        quote = "甲于5月1日实际交付100元"
        structure = self.structure("事实与理由", quote + "。", online=True)
        marker = FixedReview([(quote, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)])
        reviewed = review_decomposition(structure, extract_decomposition(structure, marker), marker)
        current = deepcopy(structure)
        current["snapshot"]["snapshot_id"] = "app-2"
        current["input_identity"].update(snapshot_id="app-2", save_revision=2, confirmed_context_digest="approval-changed")
        current["run_key"] = fingerprint(current["input_identity"])
        resign(current)
        reused = reuse_reviewed(current, reviewed)
        self.assertIsNotNone(reused)
        self.assertEqual(reused["review"]["released_check_ids"], reviewed["review"]["released_check_ids"])
        self.assertEqual(reused["review"]["bound_snapshot"], current["snapshot"])
        self.assertEqual(reused["review"]["run_id"], reviewed["review"]["run_id"])
        changed = deepcopy(current)
        changed["input_identity"]["legal_permissions"]["statutes"] = True
        changed["run_key"] = fingerprint(changed["input_identity"])
        resign(changed)
        self.assertIsNone(reuse_reviewed(changed, reviewed))
        corrupted = deepcopy(reviewed); corrupted["plan_digest"] = "invalid"
        self.assertIsNone(reuse_reviewed(current, corrupted))

    def structure(self, *texts, title="民事起诉状", online=False, context=None, stage="first_instance", contents=None):
        self.count += 1
        path = self.root / f"draft-{self.count}.docx"
        docx(path, contents if contents is not None else "".join(paragraph(text) for text in (title, *texts)))
        report = read_document(path, include_structure=True)
        scope = {"case_id": "case", "snapshot_id": "app-1", "index_generation": "generation"}
        return build_decomposition(report, scope, snapshot_identity(scope, report), {"track": "litigation", "stage": stage}, {},
                                   context={"filename": title + ".docx", "confirmed_type": title, "model_transfer_allowed": online,
                                            **(context or {})})

    def reviewed(self, structure, marker=None):
        return review_decomposition(structure, extract_decomposition(structure, marker), marker)

    def test_repeated_annotation_is_bound_to_its_claim_and_document_role_is_not_fabricated(self):
        first = "2025年5月10日甲公司向乙公司支付货款100元，流水号为SYN-A-001"
        second = "2025年5月11日甲公司向乙公司支付货款200元，流水号为SYN-A-002"
        structure = self.structure("事实与理由", first + "。" + second + "。", online=True)

        class Marker(FixedReview):
            def __init__(self, speaker="原告", sources=FACT_SOURCES):
                super().__init__([])
                self.speaker = speaker
                self.sources = sources

            def response(self, batch, specifications):
                checks = []
                for item in batch:
                    for quote in (first, second):
                        if quote not in item["text"]:
                            continue
                        ref = {"id": item["id"], "quote": quote}
                        annotations = [{"field": field, "value": value, "anchor": {"id": item["id"], "quote": word}}
                                       for field, value, word in (("speaker", self.speaker, self.speaker),
                                                                  ("subject", "甲公司", "甲公司"),
                                                                  ("object", "乙公司", "乙公司"),
                                                                  ("polarity", "AFFIRM", "支付"),
                                                                  ("modality", "ASSERTED", "支付"))]
                        checks.append({"element_type": "E-FACT", "anchors": [ref], "annotations": annotations,
                                       "source_kinds": self.sources, "relation_hints": []})
                return {"blocks": [{"id": item["id"], "unresolved": []} for item in batch], "checks": checks}

        plan = self.reviewed(structure, Marker())
        payments = [row for row in plan["checks"] if row["statement"] in (first, second)]
        self.assertEqual(len(payments), 2)
        self.assertTrue(all(row["state"] == "VERIFIED" for row in payments))
        self.assertTrue(all(row["speaker"] == "原告" and row["speaker_basis"] == "DOCUMENT_ROLE" for row in payments))
        independent = plan["review"]["independent_pass"]["checks"]
        for row in independent:
            if row["statement"] not in (first, second):
                continue
            annotations = row["model_annotations"]
            self.assertFalse(any(a["field"] == "speaker" for a in annotations))
            self.assertTrue(all(row["anchors"][0]["start"] <= a["anchor"]["start"] < a["anchor"]["end"] <= row["anchors"][0]["end"]
                                for a in annotations))
        conflicting = self.reviewed(structure, Marker("被告"))
        self.assertFalse(any(row["state"] == "VERIFIED" for row in conflicting["checks"] if row["statement"] in (first, second)))
        missing_sources = self.reviewed(structure, Marker(sources=["DOCUMENT"]))
        self.assertFalse(any(row["state"] == "VERIFIED" for row in missing_sources["checks"] if row["statement"] in (first, second)))
        self.integrity(plan)

    def integrity(self, plan):
        self.assertEqual(plan["plan_digest"], fingerprint({k: v for k, v in plan.items() if k != "plan_digest"}))
        self.assertEqual(plan["dispatch_mapping"], [])
        ids = {row["check_id"] for row in plan["checks"]}
        self.assertEqual(len(ids), len(plan["checks"]))
        released = {row["check_id"] for row in plan["checks"] if row["state"] == "VERIFIED"}
        self.assertEqual(set(plan["review"]["released_check_ids"]), released)
        blocks = {row["block_id"]: row for row in plan["blocks"]}
        for row in plan["checks"]:
            for a in row["anchors"]:
                if a["origin"] != "WORKING_DOCUMENT":
                    continue
                block = blocks[a["block_id"]]
                offset = block["snapshot_anchor"]["start"]
                self.assertEqual(block["text"].encode("utf-16-le")[(a["start"]-offset)*2:(a["end"]-offset)*2].decode("utf-16-le"), a["quote"])
        for relation in plan["relations"]:
            self.assertIn(relation["source_check_id"], ids)
            self.assertIn(relation["target_check_id"], ids)
        for requirement in plan["source_requirements"]:
            self.assertIn(requirement["check_id"], ids)
        self.assertTrue(all(r["attempts"] <= 2 for r in plan["review"].get("repair_budget", [])))
        if plan["review"]["state"] == "UNAVAILABLE":
            self.assertFalse(released)

    def test_offline_mechanical_release_and_semantic_pending(self):
        marker = FixedReview([])
        structure = self.structure("原告：甲。", "诉讼请求", "判令被告付款100元。", "事实与理由", "甲于5月1日实际交付100元。")
        plan = self.reviewed(structure, marker)
        self.assertEqual(marker.events, [])
        self.assertEqual(plan["review"]["state"], "PARTIAL")
        self.assertEqual({row["element_type"] for row in plan["checks"] if row["state"] == "VERIFIED"}, {"E-CLAIM", "E-SUBJ"})
        self.assertEqual([row["state"] for row in plan["checks"] if row["element_type"] == "E-FACT"], ["UNRESOLVED"])
        self.assertEqual(plan["review"]["model_status"], "NOT_AUTHORIZED")
        self.integrity(plan)

    def test_missing_second_request_mechanically_repaired(self):
        structure = self.structure("诉讼请求", "请求返还本金50万元并支付利息3万元。")
        first = extract_decomposition(structure)
        self.assertEqual(len(first["checks"]), 2)
        first["checks"] = first["checks"][:1]
        plan = review_decomposition(structure, resign(first))
        self.assertEqual(len(plan["review"]["released_check_ids"]), 2)
        self.assertTrue(any(row["kind"] == "MISSING_FIRST_PASS_ITEM" and row["state"] == "REPAIRED" for row in plan["review"]["differences"]))
        self.assertTrue(any(row["method"] == "LOCAL_ORIGINAL_RECHECK" for row in plan["review"]["repair_history"]))
        self.integrity(plan)

    def test_independent_online_before_comparison_repairs_injected_role_negation_anchor_and_missing(self):
        specs = [("原告称甲未收到付款", "E-CROSS", "NEGATE", "REPORTED", CROSS_SOURCES, {"speaker": "原告"}),
                 ("答辩人主张已付3万元", "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)]
        marker = FixedReview(specs)
        structure = self.structure("原告称甲未收到付款。", "答辩人主张已付3万元。", title="答辩状", online=True)
        first = extract_decomposition(structure, marker)
        old = deepcopy(first["checks"][0])
        first["checks"][0]["speaker"] = "答辩人"
        first["checks"][0]["polarity"] = "AFFIRM"
        malformed = deepcopy(old)
        malformed["check_id"] = "invalid-fabricated-anchor"
        malformed["anchors"][0]["quote"] = "伪造原文"
        merged = deepcopy(old)
        merged["check_id"] = "invalid-merged-claim"
        merged["anchors"].extend(deepcopy(first["checks"][1]["anchors"]))
        first["checks"] = [first["checks"][0], malformed, merged]
        first["source_requirements"][0]["source_kind"] = "INVALID_EXTERNAL_SOURCE"
        plan = review_decomposition(structure, resign(first), marker)
        self.assertEqual([event[0] for event in marker.events][:2], ["extract", "review"])
        review_input = marker.events[1][1]
        self.assertTrue(all("checks" not in item and "check_id" not in item and "first_pass" not in item for item in review_input))
        self.assertIn("repair", [event[0] for event in marker.events])
        self.assertEqual({row["element_type"] for row in plan["checks"] if row["state"] == "VERIFIED"}, {"E-CROSS", "E-FACT"})
        cross = next(row for row in plan["checks"] if row["element_type"] == "E-CROSS")
        self.assertEqual((cross["speaker"], cross["polarity"]), ("原告", "NEGATE"))
        self.assertNotIn("invalid-fabricated-anchor", plan["review"]["released_check_ids"])
        self.assertTrue(any(row["kind"] == "GRAPH_INTEGRITY_DIFFERENCE" and row["state"] == "REBUILT" for row in plan["review"]["differences"]))
        self.assertTrue(plan["review"]["first_pass"]["checks"] and plan["review"]["independent_pass"]["checks"])
        self.integrity(plan)

    def test_timeout_two_attempts_preserves_mechanical_and_no_false_semantic_release(self):
        marker = FixedReview([], failed_review=True, repair="TIMEOUT")
        structure = self.structure("诉讼请求", "请求支付100元。", "事实与理由", "甲实际交付100元。", online=True)
        plan = self.reviewed(structure, marker)
        self.assertEqual([row["element_type"] for row in plan["checks"] if row["state"] == "VERIFIED"], ["E-CLAIM"])
        self.assertEqual([row["state"] for row in plan["checks"] if row["element_type"] == "E-FACT"], ["UNRESOLVED"])
        records = [r for r in plan["review"]["repair_history"] if r["method"] == "MODEL_LOCAL_REEXTRACTION"]
        self.assertEqual(len(records), 2)
        self.assertTrue(all(call["reason"] == "MODEL_TIMEOUT" for r in records for call in r["calls"]))
        self.assertTrue(any(r["reason"] == "MODEL_TIMEOUT" for r in plan["review"]["unresolved_ranges"]))
        self.integrity(plan)

    def test_agreeing_models_omit_negation_or_condition_are_not_released(self):
        for text, quote in (("甲未支付3万元。", "支付3万元"), ("即使甲支付3万元。", "甲支付3万元"),
                            ("甲于5月1日支付3万元。", "甲于5月1日支付")):
            with self.subTest(text=text):
                marker = FixedReview([(quote, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)])
                structure = self.structure(text, online=True)
                first = extract_decomposition(structure, marker)
                plan = review_decomposition(structure, first, marker)
                self.assertEqual(plan["review"]["released_check_ids"], [])
                self.assertTrue(plan["review"]["unresolved_ranges"])
                self.integrity(plan)

    def test_independent_atoms_with_distinct_actions_and_explicit_negation_are_released(self):
        clauses = ("工程原合同价500万元", "增项30万元", "合计530万元", "已经支付400万元")
        text = "，".join(clauses) + "。"
        specs = [(s, "E-CALC" if i == 2 else "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)
                 for i, s in enumerate(clauses)]
        specs.extend([("申请人没有确认免责条款", "E-FACT", "NEGATE", "ASSERTED", FACT_SOURCES),
                      ("保险人没有明确说明", "E-FACT", "NEGATE", "ASSERTED", FACT_SOURCES)])
        structure = self.structure("事实与理由", text, "申请人没有确认免责条款，保险人没有明确说明。", online=True)
        plan = self.reviewed(structure, FixedReview(specs))
        self.assertEqual({r["statement"] for r in plan["checks"] if r["state"] == "VERIFIED"}, {s[0] for s in specs})
        self.integrity(plan)

    def test_reported_award_is_not_a_request_and_mixed_polarity_is_not_released_whole(self):
        quote = "仲裁庭最终判令返还3000元维修费用"
        structure = self.structure("事实与理由", quote + "。", online=True)
        marker = FixedReview([(quote, "E-FACT", "AFFIRM", "REPORTED", FACT_SOURCES, {"speaker": "仲裁庭"})])
        plan = self.reviewed(structure, marker)
        released = [r for r in plan["checks"] if r["state"] == "VERIFIED"]
        self.assertEqual([(r["statement"], r["speaker"], r["modality"]) for r in released], [(quote, "仲裁庭", "REPORTED")])
        text = "车辆甲驾驶人承担全部责任，车辆乙驾驶人无责"
        model = FixedReview([(text, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)])
        plan = self.reviewed(self.structure("事实与理由", text + "。", online=True), model)
        self.assertFalse(plan["review"]["released_check_ids"])

    def test_relative_date_keeps_verified_preceding_fact_as_context(self):
        first = "学员于2024年4月1日实际缴费"
        second = "于当日开课"
        structure = self.structure("事实与理由", first + "并" + second + "。", online=True)
        plan = self.reviewed(structure, FixedReview([(first, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES),
                                                   (second, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)]))
        released = {r["check_id"]: r for r in plan["checks"] if r["state"] == "VERIFIED"}
        self.assertEqual(len(released), 2)
        following = next(r for r in released.values() if r["statement"] == second)
        from document_review.decomposition_queries import related_context
        context = related_context(plan, following, released)
        self.assertEqual([(kind, row["statement"]) for kind, row in context], [("CLAIM_CONTEXT", first)])

    def test_fully_verified_document_is_possible_with_original_and_independent_checks(self):
        specifications = [("请求判令乙支付100元", "E-CLAIM", "AFFIRM", "REQUEST", CLAIM_SOURCES),
                          ("甲于5月1日实际交付100元", "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)]
        structure = self.structure("原告：甲。", "被告：乙。", "诉讼请求", "请求判令乙支付100元。",
                                   "事实与理由", "甲于5月1日实际交付100元。", "此致：某人民法院", online=True)
        plan = self.reviewed(structure, FixedReview(specifications))
        self.assertEqual(plan["review"]["state"], "VERIFIED", (plan["review"]["unresolved_ranges"], plan["coverage"]["field_review_pending"]))
        self.assertEqual(len(plan["review"]["released_check_ids"]), len(plan["checks"]))
        self.integrity(plan)

    def test_contract_terms_dates_and_derived_payment_totals_release_independently(self):
        rows = [
            ("甲乙于2024年1月5日签订设备采购合同", "E-FACT", "AFFIRM"),
            ("该合同附件载明的设备包括两台机床", "E-FACT", "AFFIRM"),
            ("设备总价款为20万元", "E-FACT", "AFFIRM"),
            ("2024年2月1日，申请人向被申请人发出催款函，要求支付价款20万元", "E-FACT", "AFFIRM"),
            ("甲于2024年3月1日至2024年5月1日期间，按月支付利息300元", "E-FACT", "AFFIRM"),
            ("合计支付利息900元", "E-CALC", "AFFIRM"),
            ("自2024年6月1日起，甲停止向乙支付利息", "E-FACT", "NEGATE"),
            ("亦没有清偿借款本金", "E-FACT", "NEGATE"),
        ]
        text = "，".join(r[0] for r in rows[:3]) + "。" + rows[3][0] + "。" + "，".join(r[0] for r in rows[4:6]) + "。" + "，".join(r[0] for r in rows[6:]) + "。"
        structure = self.structure("事实与理由", text, online=True)
        class MarkerWithCalculationHint(FixedReview):
            @staticmethod
            def response(batch, specifications):
                result = FixedReview.response(batch, specifications)
                for item in result["checks"]:
                    if item["element_type"] == "E-CALC":
                        item["relation_hints"] = [{"type": "CALC_INPUT", "target": {"id": item["anchors"][0]["id"], "quote": rows[4][0]}}]
                return result
        marker = MarkerWithCalculationHint([(quote, kind, polarity, "ASSERTED", FACT_SOURCES) for quote, kind, polarity in rows])
        plan = self.reviewed(structure, marker)
        released = {(row["statement"], row["element_type"], row["polarity"]) for row in plan["checks"] if row["state"] == "VERIFIED"}
        self.assertEqual(released, set(rows))
        checks = {row["statement"]: row["check_id"] for row in plan["checks"]}
        directions = {(row["source_check_id"], row["target_check_id"]) for row in plan["relations"] if row["relation_type"] == "CALC_INPUT"}
        self.assertIn((checks[rows[4][0]], checks[rows[5][0]]), directions)
        self.assertNotIn((checks[rows[5][0]], checks[rows[4][0]]), directions)
        self.assertNotIn((checks[rows[6][0]], checks[rows[5][0]]), directions)
        self.integrity(plan)

    def test_concrete_negative_state_and_positive_counterpart_release(self):
        rows = [
            ("王某及其家人在本市没有其他住宅", "NEGATE"),
            ("甲公司拥有两套房屋", "AFFIRM"),
            ("双方没有承包地", "NEGATE"),
            ("甲公司未开设店铺", "NEGATE"),
            ("甲公司未提供实际操作培训", "NEGATE"),
            ("双方未生育子女", "NEGATE"),
        ]
        structure = self.structure("事实与理由", *(quote + "。" for quote, _ in rows), online=True)
        marker = FixedReview([(quote, "E-FACT", polarity, "ASSERTED", FACT_SOURCES) for quote, polarity in rows])
        plan = self.reviewed(structure, marker)
        self.assertEqual({(row["statement"], row["polarity"]) for row in plan["checks"] if row["state"] == "VERIFIED"}, set(rows))
        self.integrity(plan)

    def test_local_repair_receives_only_original_boundary_hints_for_overmerged_inventory_and_price(self):
        inventory = "合同附件载明服务器2台、交换机3台"
        total = "设备总价款为20万元"
        merged = inventory + "，" + total
        separate = [(quote, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES) for quote in (inventory, total)]
        wide = [(merged, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)]

        class BoundaryMarker(FixedReview):
            def __init__(self, accepts_hints):
                super().__init__(wide)
                self.accepts_hints = accepts_hints
                self.issues = []

            def repair_claims(self, batch, issues):
                self.issues.append(deepcopy(issues))
                available = {item["id"]: item["text"] for item in batch}
                for issue in issues:
                    for group in issue.get("boundary_groups", []):
                        self.assert_scoped(group, available[issue["input_id"]])
                correct = any([inventory, total] in issue.get("boundary_groups", []) for issue in issues)
                return self.response(batch, separate if self.accepts_hints and correct else wide)

            @staticmethod
            def assert_scoped(group, text):
                assert all(text.count(quote) == 1 for quote in group)

        for accepts_hints in (True, False):
            with self.subTest(accepts_hints=accepts_hints):
                structure = self.structure("事实与理由", merged + "。", online=True)
                marker = BoundaryMarker(accepts_hints)
                plan = self.reviewed(structure, marker)
                released = {row["statement"] for row in plan["checks"] if row["state"] == "VERIFIED"}
                self.assertEqual(released, {inventory, total} if accepts_hints else set())
                self.assertTrue(marker.issues)
                self.assertTrue(any([inventory, total] in issue.get("boundary_groups", []) for issue in marker.issues[0]))
                self.assertLessEqual(len(marker.issues), 2)
                self.assertTrue(all("boundary_groups" not in item for phase, batch in marker.events for item in batch))
                self.integrity(plan)

    def test_sentence_initial_contrast_connector_preserves_one_fact_and_its_dependent_claim(self):
        full = "但自2024年6月1日起，乙停止向甲支付利息"
        short = full[1:]
        dependent = "亦没有清偿借款本金"
        specs = [(full, "E-FACT", "NEGATE", "ASSERTED", FACT_SOURCES),
                 (dependent, "E-FACT", "NEGATE", "ASSERTED", FACT_SOURCES)]
        shorter = [(short, *specs[0][1:]), specs[1]]
        structure = self.structure("事实与理由", "甲于2024年5月1日完成交付。" + full + "，" + dependent + "。", online=True)
        plan = self.reviewed(structure, FixedReview(shorter, first=shorter, repair=specs))
        released = [row for row in plan["checks"] if row["state"] == "VERIFIED"]
        self.assertEqual({row["statement"] for row in released}, {full, dependent})
        self.assertFalse(any(row["statement"] == short for row in plan["checks"]))
        self.assertTrue(all(row["polarity"] == "NEGATE" for row in released))
        self.integrity(plan)

    def test_partial_failed_batch_keeps_independent_results(self):
        quotes = [f"甲于5月1日实际交付{i}元" for i in range(1, 14)]
        specs = [(quote, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES) for quote in quotes]
        class PartialMarker(FixedReview):
            def review_claims(self, batch):
                self.events.append(("review", deepcopy(batch)))
                if any(quotes[-1] in item["text"] for item in batch):
                    return {"blocks": [], "checks": []}
                return self.response(batch, list(reversed(self.specifications)) + self.specifications)
        marker = PartialMarker(specs, repair="TIMEOUT")
        structure = self.structure("事实与理由", *[quote + "。" for quote in quotes], online=True)
        plan = self.reviewed(structure, marker)
        self.assertEqual(len(plan["checks"]), 13)
        self.assertEqual(len(plan["review"]["released_check_ids"]), 12)
        self.assertEqual([row["statement"] for row in plan["checks"] if row["state"] == "UNRESOLVED"], [quotes[-1]])
        self.assertTrue(all(len(batch) <= 12 and sum(len(item["text"]) for item in batch) <= 12000 for _, batch in marker.events))
        repairs = [batch for event, batch in marker.events if event == "repair"]
        self.assertEqual(len(repairs), 2)
        self.assertTrue(all(len(batch) == 1 and quotes[-1] in batch[0]["text"] for batch in repairs))
        self.integrity(plan)

    def test_new_item_needs_two_local_independent_reads_when_both_passes_missed(self):
        quote = "甲于5月1日实际交付100元"
        specs = [(quote, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)]
        marker = FixedReview([], repair=specs)
        structure = self.structure(quote + "。", online=True)
        first = extract_decomposition(structure, marker)
        first["checks"] = []
        plan = review_decomposition(structure, resign(first), marker)
        self.assertEqual(len([event for event, _ in marker.events if event == "repair"]), 2)
        self.assertEqual(len(plan["review"]["released_check_ids"]), 1)
        self.assertEqual(plan["checks"][0]["statement"], quote)
        self.integrity(plan)

    def test_invalid_first_semantics_and_two_failed_repairs_do_not_release(self):
        quote = "甲于5月1日未付款100元"
        specs = [(quote, "E-FACT", "NEGATE", "ASSERTED", FACT_SOURCES)]
        marker = FixedReview(specs, repair="TIMEOUT")
        structure = self.structure(quote + "。", online=True)
        first = extract_decomposition(structure, marker)
        first["checks"][0]["polarity"] = "AFFIRM"
        first["checks"][0]["fields"][0]["value"] = "999"
        plan = review_decomposition(structure, resign(first), marker)
        self.assertFalse(plan["review"]["released_check_ids"])
        self.assertEqual(plan["checks"][0]["polarity"], "NEGATE")
        self.assertTrue(any("FIELD_OR_VALUE_MISMATCH" in row.get("reasons", []) for row in plan["review"]["differences"]))
        self.integrity(plan)

    def test_independent_field_observation_conflict_is_pending(self):
        class FieldMarker(FixedReview):
            def review_claims(self, batch):
                result = super().review_claims(batch)
                result["field_observations"] = [{"region_id": batch[0]["region_id"], "rule_id": "product-claim",
                                                 "state": "PRESENT", "input_ids": [batch[0]["id"]]}]
                return result
        structure = self.structure("事实与理由：原告进行了交付。", online=True)
        plan = self.reviewed(structure, FieldMarker([]))
        self.assertFalse(any(row["rule_id"] == "product-claim" for row in plan["missing_fields"]))
        self.assertTrue(any(row["reason"] == "INDEPENDENT_FIELD_OBSERVATION_CONFLICT" for row in plan["coverage"]["field_review_pending"]))
        self.assertTrue(plan["review"]["independent_pass"]["field_observations"])
        self.integrity(plan)

    def test_empty_field_rule_scope_ignores_placeholder_but_configured_scope_stays_strict(self):
        from document_review.decomposition_review import read_field_observations
        source = {"id": "b1:0", "region_id": "region-1", "field_rules": []}
        observation = {"region_id": "region-1", "rule_id": "N/A", "state": "PRESENT", "input_ids": ["b1:0"]}
        response = {"field_observations": [observation]}
        self.assertEqual(read_field_observations(response, [source]), [])
        with self.assertRaisesRegex(ValueError, "MODEL_FIELD_SCOPE_INVALID"):
            read_field_observations(response, [{**source, "field_rules": [{"rule_id": "product-claim"}]}])
        with self.assertRaisesRegex(ValueError, "MODEL_FIELD_SCOPE_INVALID"):
            read_field_observations(response, [{**source, "region_id": "region-2"}])

    def test_competing_law_evaluation_with_unresolved_fact_is_not_released(self):
        spec = [("构成违约", "E-LAW", "AFFIRM", "LEGAL_EVALUATION", ["DOCUMENT", "STATUTE", "CASE_EVIDENCE"])]
        structure = self.structure("甲未付款，构成违约。", online=True)
        plan = self.reviewed(structure, FixedReview(spec, repair="TIMEOUT"))
        self.assertTrue(any(row["element_type"] == "E-LAW" for row in plan["checks"]))
        self.assertFalse(plan["review"]["released_check_ids"])
        self.integrity(plan)

    def test_proof_purpose_is_not_author_admission_and_permissions_remain_limited(self):
        table = (paragraph("证据清单") + '<w:tbl><w:tr><w:trPr><w:tblHeader/></w:trPr>'
                 + ''.join(f'<w:tc>{paragraph(t)}</w:tc>' for t in ("证据编号", "证据名称", "证明目的")) + '</w:tr><w:tr>'
                 + ''.join(f'<w:tc>{paragraph(t)}</w:tc>' for t in ("02", "微信聊天记录", "承认欠款并构成欺诈")) + '</w:tr></w:tbl>')
        structure = self.structure(title="证据清单", contents=table, online=True)
        marker = FixedReview([("承认欠款", "E-PURP", "AFFIRM", "ASSERTED", FACT_SOURCES),
                              ("构成欺诈", "E-PURP", "AFFIRM", "ASSERTED", FACT_SOURCES)])
        plan = self.reviewed(structure, marker)
        self.assertEqual(len(plan["checks"]), 3)
        self.assertTrue(all(row["stance"] == "UNKNOWN" for row in plan["checks"] if row["element_type"] == "E-PURP"))
        self.assertEqual(len(plan["review"]["released_check_ids"]), 3)
        plan = self.reviewed(self.structure("《测试法》第一条。"))
        statute, = [source for source in plan["source_requirements"] if source["source_kind"] == "STATUTE"]
        self.assertEqual(statute["state"], "PERMISSION_REQUIRED")
        self.assertEqual(len(plan["review"]["released_check_ids"]), 1)
        self.integrity(plan)

    def test_attachment_wrong_version_is_rejected_and_separate_source_retained(self):
        path = self.root / "attached-draft.docx"
        docx(path, paragraph("民事起诉状") + paragraph("请求支付100元。"))
        report = read_document(path, include_structure=True)
        scope = {"case_id": "case", "snapshot_id": "app-1", "index_generation": "generation"}
        material = {"document_id": "a", "document_version": "v2", "sha256": "ab" * 32, "path": "a.pdf"}
        context = {"confirmed_type": "民事起诉状", "attachments": [{**material, "pages": [1],
                   "regions": [{"region_id": "r1", "locator": {"page": 1}, "text": "甲于5月1日付款100元。"}]}]}
        structure = build_decomposition(report, scope, snapshot_identity(scope, report), {"track": "litigation", "stage": "first_instance"},
                                        {"a.pdf": material}, context=context)
        first = extract_decomposition(structure)
        item = next(row for row in first["checks"] if row["anchors"][0]["origin"] == "ATTACHMENT")
        item["anchors"][0]["document_version"] = "stale"
        plan = review_decomposition(structure, resign(first))
        self.assertEqual(len(plan["review"]["released_check_ids"]), 1)
        self.assertFalse(any(row["state"] == "VERIFIED" and row["anchors"][0]["origin"] == "ATTACHMENT" for row in plan["checks"]))
        self.assertTrue(any(row["kind"] == "INVALID_FIRST_PASS_ITEM" for row in plan["review"]["differences"]))
        self.integrity(plan)

    def test_duplicate_non_bmp_and_exact_semantic_replay(self):
        quote = "📄 2025年5月10日甲向乙转账1万元"
        marker = FixedReview([(quote, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)])
        structure = self.structure("事实与理由", quote + "。", quote + "。", online=True)
        plan = self.reviewed(structure, marker)
        check, = plan["checks"]
        self.assertEqual(len(check["anchors"]), 2)
        self.assertEqual(check["state"], "VERIFIED")
        self.assertEqual(len(plan["review"]["released_check_ids"]), 1)
        self.assertEqual(plan, self.reviewed(structure, FixedReview([(quote, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)])))
        self.integrity(plan)

    def test_missing_field_observation_and_unread_restriction(self):
        structure = self.structure("事实与理由：原告进行了交付。")
        plan = self.reviewed(structure)
        missing = next(row for row in plan["missing_fields"] if row["field"] == "独立诉请")
        self.assertEqual(missing["review_state"], "ABSENCE_OF_EXPLICIT_FIELD_SIGNAL")
        self.assertEqual(missing["applicability"], "CANDIDATE")
        self.assertTrue(missing["requires_professional_confirmation"])
        blocked = deepcopy(structure)
        block = blocked["blocks"][-1]
        block["quality"] = "LIMITED"
        block["limitations"] = ["fixture unread"]
        blocked["coverage"]["limitations"] = [{"reason": "fixture unread"}]
        plan = self.reviewed(resign(blocked))
        self.assertFalse(plan["review"]["released_check_ids"])
        self.assertFalse(plan["missing_fields"])
        self.assertTrue(plan["coverage"]["field_review_pending"])
        self.integrity(plan)

    def test_stale_snapshot_and_injected_permission_never_send(self):
        marker = FixedReview([])
        structure = self.structure("请求支付30万元。", online=False)
        old = self.structure("请求支付50万元。", online=True)
        first = extract_decomposition(old)
        plan = review_decomposition(structure, first, marker)
        self.assertEqual(plan["review"]["state"], "UNAVAILABLE")
        self.assertEqual(plan["review"]["reason"], "FIRST_PASS_IDENTITY_OR_SCOPE_MISMATCH")
        self.assertFalse(marker.events)
        first = extract_decomposition(structure)
        first["input_identity"]["model_transfer_allowed"] = True
        first["run_key"] = fingerprint(first["input_identity"])
        plan = review_decomposition(structure, resign(first), marker)
        self.assertFalse(marker.events)
        self.assertFalse(plan["review"]["released_check_ids"])

    def test_rebind_and_forged_release(self):
        structure = self.structure("诉讼请求", "请求支付100元。")
        plan = self.reviewed(structure)
        previous = plan["snapshot"]
        scope = {"case_id": previous["case_id"], "index_generation": plan["input_identity"]["index_generation"], "snapshot_id": "app-2"}
        rebound = rebind_decomposition(plan, previous, {**previous, "snapshot_id": "app-2"}, scope)
        self.assertEqual(rebound["review"]["bound_run_key"], rebound["run_key"])
        self.assertEqual(rebound["review"]["bound_snapshot"], rebound["snapshot"])
        forged = deepcopy(plan)
        forged["review"]["released_check_ids"].append("fabricated")
        with self.assertRaises(ValueError):
            rebind_decomposition(resign(forged), previous, {**previous, "snapshot_id": "app-2"}, scope)

    def test_review_prompt_and_repair_transport_are_separate(self):
        from document_review.paragraph_marker import QwenParagraphMarker
        calls = []
        def response(path, auth, payload):
            user = json.loads(payload["messages"][1]["content"])
            calls.append((path, payload["messages"][0]["content"], user))
            return 200, {"choices": [{"message": {"content": json.dumps({"blocks": [{"id": r["id"], "unresolved": []} for r in user["blocks"]], "checks": []})}, "finish_reason": "stop"}]}
        with http_responder(response) as port, patch("desktop_backend.gateway.desktop_gateway", return_value=False):
            marker = QwenParagraphMarker(f"http://127.0.0.1:{port}", "fixture-token")
            batch = [{"id": "b1", "text": "甲支付100元。"}]
            marker.review_claims(batch)
            marker.repair_claims(batch, [{"block_id": "b1", "reason": "MISSING"}])
        self.assertEqual(set(calls[0][2]), {"blocks"})
        self.assertEqual(set(calls[1][2]), {"blocks", "issues"})
        self.assertIn("独立", calls[0][1])
        self.assertIn("局部重读", calls[1][1])

    def test_output_budget_explicit_unavailable(self):
        structure = self.structure("诉讼请求", *[f"请求支付{i}元。" for i in range(1, 20)])
        first = extract_decomposition(structure)
        full = review_decomposition(structure, first)
        limit = (len(json_bytes(first)) + len(json_bytes(full))) // 2
        with patch("desktop_backend.files.MAX_MESSAGE", limit):
            plan = review_decomposition(structure, first)
        self.assertLessEqual(len(json_bytes(plan)), limit)
        self.assertEqual(plan["review"]["state"], "UNAVAILABLE")
        self.assertEqual(plan["review"]["reason"], "D5_REVIEW_OUTPUT_LIMIT")
        self.assertFalse(plan["review"]["released_check_ids"])


if __name__ == "__main__":
    unittest.main()
