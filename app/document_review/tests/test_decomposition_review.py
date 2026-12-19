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

    def test_fully_verified_document_is_possible_with_original_and_independent_checks(self):
        specifications = [("请求判令乙支付100元", "E-CLAIM", "AFFIRM", "REQUEST", CLAIM_SOURCES),
                          ("甲于5月1日实际交付100元", "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES)]
        structure = self.structure("原告：甲。", "被告：乙。", "诉讼请求", "请求判令乙支付100元。",
                                   "事实与理由", "甲于5月1日实际交付100元。", "此致：某人民法院", online=True)
        plan = self.reviewed(structure, FixedReview(specifications))
        self.assertEqual(plan["review"]["state"], "VERIFIED", (plan["review"]["unresolved_ranges"], plan["coverage"]["field_review_pending"]))
        self.assertEqual(len(plan["review"]["released_check_ids"]), len(plan["checks"]))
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
