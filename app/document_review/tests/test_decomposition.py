import hashlib
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from document_review.association import associate, authority_snapshot, get_json, put_json, source_catalog
from document_review.decomposition import (PLAN_FILE, build_decomposition, fingerprint,
                                           rebind_decomposition, utf16_size)
from document_review.decomposition_types import CONSERVATIVE, classify_document, profile_levels
from document_review.desktop import LocalParagraphMarker
from document_review.docx import read_document
from desktop_backend.preparation import bind_document
from desktop_backend.files import RequestError
from retrieval.doclingrag.index import initialize
from retrieval.doclingrag.provenance import store_provenance
from test_screening import docx, paragraph


CORE = (
    ("qs", ["民事起诉状", "起诉状", "起诉书"], "原告：甲。", "诉讼请求：判令被告付款。", "first_instance"),
    ("db", ["民事答辩状", "答辩状", "答辩书"], "答辩人：乙。", "答辩请求：驳回原告诉讼请求。", "first_instance"),
    ("zj", ["证据清单", "证据目录", "举证清单"], "证据1：收据。", "证明目的：已付款。", "first_instance"),
    ("zz", ["质证意见", "质证词", "对证据的质证"], "对证据1不予认可。", "真实性存在瑕疵。", "first_instance"),
    ("dlc", ["代理词", "代理意见", "代理词庭审"], "尊敬的审判长：", "代理人认为，交付时间是争议焦点。", "first_instance"),
    ("ss", ["民事上诉状", "上诉状", "民事 上诉状"], "上诉人：甲。", "上诉请求：撤销原判、改判。", "second_instance"),
    ("zs", ["再审申请书", "民事再审申请书", "再审申请"], "再审申请人：甲。", "再审事由：原判存在错误。", "second_instance"),
    ("lsh", ["律师函", "催告函", "敦促函"], "致贵司：", "请于五日内付款。", "first_instance"),
    ("flyj", ["法律意见书", "法律分析报告", "法律 意见书"], "受贵司委托分析法律问题。", "法律分析：存在以下风险。", "first_instance"),
    ("proc", ["管辖权异议申请书", "财产保全申请书", "回避申请书"], "申请人：甲。", "申请管辖权异议；申请保全；申请回避。", "first_instance"),
)


class DecompositionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.document = self.root / "draft.docx"

    def report(self, *texts, filename="draft.docx"):
        self.document = self.root / filename
        docx(self.document, "".join(paragraph(text) for text in texts))
        return read_document(self.document, include_structure=True)

    def plan(self, report, *, context=None, upstream=None, stage="first_instance", mode="full", blocked=None):
        scope = {"case_id": "case-1", "snapshot_id": "app-3", "index_generation": "generation-1"}
        snapshot = {"case_id": "case-1", "snapshot_id": "app-3", "document_version": report["sha256"],
                    "parse_version": "docx-body-v1", "rule_version": "document-chunking-v1"}
        procedure = {"track": "arbitration" if stage == "final_award" else "litigation", "stage": stage}
        return build_decomposition(report, scope, snapshot, procedure, {},
                                   context=context, upstream=upstream, scope_mode=mode,
                                   included_kinds={"request"} if mode == "requests" else None,
                                   blocked_reason=blocked)

    def test_profiles_match_canonical_configuration(self):
        path = Path(__file__).resolve().parents[3] / "docs/design/verification/doc-element-profile.json"
        canonical = json.loads(path.read_text(encoding="utf-8"))
        for key, profile in canonical["profiles"].items():
            self.assertEqual(profile_levels(key), {element: rule["level"] for element, rule in profile["elements"].items()})

    def test_core_types_three_documents_each(self):
        matched = high = wrong_high = 0
        for expected, titles, first, second, stage in CORE:
            for title in titles:
                with self.subTest(title=title):
                    # 程序申请专属子类型使用对应的实际请求。
                    detail = ({"管辖权异议申请书": "申请管辖权异议，请求移送。",
                               "财产保全申请书": "申请财产保全，保全标的10万元。",
                               "回避申请书": "申请审判员回避，回避对象为某审判员。"}[title]
                              if expected == "proc" else second)
                    region, = classify_document(self.report(title, first, detail), stage=stage)["regions"]
                    correct = region["profile_key"] == expected
                    matched += correct
                    high += region["confidence"] == "HIGH"
                    wrong_high += region["confidence"] == "HIGH" and not correct
        self.assertGreaterEqual(matched / 30, .95)
        self.assertEqual(wrong_high, 0)
        self.assertGreater(high, 20)
        print(f"DE-1 核心文书识别 {matched}/30，高置信 {high}，高置信误型 {wrong_high}")

    def test_subtypes_with_actual_requests(self):
        samples = (
            ("counterclaim", ("反诉状", "民事反诉状", "反诉 状"), "反诉原告：甲。", "反诉请求：判令乙付款。", "first_instance"),
            ("appeal_response", ("二审答辩状", "上诉答辩状", "民事二审答辩状"), "被上诉人：乙。", "针对上诉理由，答辩人请求驳回上诉。", "second_instance"),
            ("arbitration_claim", ("仲裁申请书", "商事仲裁申请书", "仲裁 申请书"), "仲裁申请人：甲。", "仲裁请求：请仲裁委员会判令付款。", "final_award"),
            ("arbitration_defense", ("仲裁答辩书", "仲裁答辩状", "仲裁 答辩书"), "答辩人：乙。", "仲裁答辩：请求驳回仲裁请求。", "final_award"),
            ("arbitration_counterclaim", ("仲裁反请求申请书", "仲裁反请求书", "仲裁反请求 申请书"), "反请求申请人：乙。", "仲裁反请求：请仲裁委员会判令付款。", "final_award"),
            ("jurisdiction", ("管辖权异议申请书", "管辖异议申请书", "管辖权 异议申请书"), "申请人：甲。", "申请管辖权异议，请求移送。", "first_instance"),
            ("preservation", ("财产保全申请书", "保全申请书", "行为保全申请书"), "申请人：甲。", "申请财产保全，保全标的10万元。", "first_instance"),
            ("recusal", ("回避申请书", "回避 申请书", "回避申请 书"), "申请人：甲。", "申请审判员回避，回避对象为某审判员。", "first_instance"),
            ("enforcement", ("执行申请书", "强制执行申请书", "执行 申请书"), "申请执行人：甲。", "申请强制执行，执行依据为本案判决。", "first_instance"),
        )
        for subtype, titles, first, second, stage in samples:
            for title in titles:
                with self.subTest(title=title):
                    region, = classify_document(self.report(title, first, second), stage=stage)["regions"]
                    self.assertEqual(region["subtype"], subtype)
                    if subtype == "enforcement":
                        self.assertFalse(region["procedure_checks_allowed"])

    def test_mixed_defense_counterclaim_and_evidence_cross(self):
        plan = self.plan(self.report("答辩状", "答辩人：乙。", "答辩意见：请求驳回原告诉请。",
                                     "反诉请求：判令原告支付200元。", "反诉原告：乙。"))
        self.assertEqual(plan["classification"], "MIXED")
        self.assertEqual([region["subtype"] for region in plan["regions"]], ["defense", "counterclaim"])
        self.assertEqual([region["block_ids"] for region in plan["regions"]], [["b1", "b2", "b3"], ["b4", "b5"]])
        plan = self.plan(self.report("证据清单", "证据1：聊天记录。证明目的：确认欠款。",
                                     "质证意见", "对证据2的真实性不予认可。"))
        self.assertEqual([region["profile_key"] for region in plan["regions"]], ["zj", "zz"])
        plan = self.plan(self.report("答辩人：乙。", "答辩请求：驳回原告全部诉讼请求。",
                                     "反诉请求：判令原告支付200元。", "反诉原告：乙。"))
        self.assertEqual([region["subtype"] for region in plan["regions"]], ["defense", "counterclaim"])

    def test_pure_evidence_table_and_generic_heading_within_appeal_response(self):
        table = ("<w:tbl><w:tr><w:trPr><w:tblHeader/></w:trPr>"
                 f"<w:tc>{paragraph('证据名称')}</w:tc><w:tc>{paragraph('证明目的')}</w:tc></w:tr>"
                 f"<w:tr><w:tc>{paragraph('借条')}</w:tc><w:tc>{paragraph('证明借款约定')}</w:tc></w:tr></w:tbl>")
        docx(self.document, table)
        region, = classify_document(read_document(self.document))["regions"]
        self.assertEqual(region["profile_key"], "zj")
        self.assertEqual(region["confidence"], "HIGH")
        region, = classify_document(self.report("二审答辩状", "被上诉人：乙。", "针对上诉理由，驳回上诉。",
                                                 "答辩意见", "答辩人认为原审事实明确。"),
                                    stage="second_instance")["regions"]
        self.assertEqual(region["subtype"], "appeal_response")
        self.assertEqual(region["confidence"], "HIGH")
        result = classify_document(self.report("📄", "民事起诉状", "原告：甲。", "诉讼请求：判令乙付款。"))
        region, = result["regions"]
        self.assertEqual(region["profile_key"], "qs")
        self.assertEqual(result["confidence"], "HIGH")

    def test_conflicting_title_filename_and_unknown_are_conservative(self):
        report = self.report("对证据1的质证意见：真实性、关联性均不予认可，该证据不予采信。", filename="起诉状.docx")
        region, = classify_document(report)["regions"]
        self.assertIsNone(region["profile_key"])
        self.assertEqual(region["confidence"], "LOW")
        self.assertEqual({row["profile_key"] for row in region["candidates"]}, {"qs", "zz"})
        self.assertFalse(region["procedure_checks_allowed"])

        report = self.report("民事起诉状", "对证据1真实性、关联性均不予认可。")
        region, = classify_document(report)["regions"]
        self.assertEqual(region["confidence"], "LOW")
        self.assertIsNone(region["profile_key"])
        self.assertEqual(set(region["allowed_elements"]), set(CONSERVATIVE))
        report = self.report("质证意见", "对证据1的真实性不予认可。", filename="民事起诉状.docx")
        region, = classify_document(report)["regions"]
        self.assertEqual(region["profile_key"], "zz")
        self.assertEqual(region["confidence"], "MEDIUM")
        self.assertFalse(region["procedure_checks_allowed"])
        report = self.report("没有标题。有关事项需要确认。")
        plan = self.plan(report)
        self.assertEqual(plan["classification"], "LOW")
        self.assertEqual(plan["checks"], [])
        self.assertEqual(plan["review"]["released_check_ids"], [])
        self.assertTrue(plan["coverage"]["unresolved_block_ids"])
        plan = self.plan(report, context={"import_type": "民事起诉状"})
        self.assertEqual(plan["classification"], "LOW")
        self.assertEqual(plan["regions"][0]["candidates"][0]["profile_key"], "qs")

    def test_confirmed_type_and_stage_are_not_derived_from_guess(self):
        report = self.report("上诉状", "上诉人：甲。", "上诉请求：撤销原判。")
        plan = self.plan(report, stage="first_instance")
        region, = plan["regions"]
        self.assertEqual(region["suggested_stage"], "second_instance")
        self.assertFalse(region["stage_matches"])
        self.assertFalse(region["procedure_checks_allowed"])
        plan = self.plan(report, upstream={"confirmed": {"documentType": "答辩状"}})
        self.assertEqual(plan["classification"], "LOW")
        self.assertFalse(plan["regions"][0]["procedure_checks_allowed"])

    def test_raw_coverage_empty_cells_pages_repeat_and_utf16(self):
        table = ("<w:tbl><w:tr><w:trPr><w:tblHeader/></w:trPr>"
                 f"<w:tc>{paragraph('证据名称')}</w:tc><w:tc>{paragraph('证明目的')}</w:tc></w:tr>"
                 "<w:tr><w:tc><w:p><w:r><w:t>证据📄</w:t><w:lastRenderedPageBreak/><w:t>1</w:t></w:r></w:p></w:tc>"
                 f"<w:tc>{paragraph('')}</w:tc></w:tr></w:tbl>")
        revise = '<w:p><w:ins><w:r><w:t>修订</w:t></w:r></w:ins><w:r><w:t>可读部分</w:t></w:r></w:p>'
        docx(self.document, paragraph("证据清单") + paragraph("") + table
             + paragraph("证据📄1") + paragraph("证据📄1") + revise)
        with ZipFile(self.document, "a") as package:
            package.writestr("word/footnotes.xml", "<w:footnotes/>")
        report = read_document(self.document, include_structure=True)
        plan = self.plan(report)
        text = "\n".join(block["text"] for block in report["blocks"]).encode("utf-16-le")
        for source in plan["blocks"]:
            anchor = source["snapshot_anchor"]
            self.assertEqual(text[anchor["start"] * 2:anchor["end"] * 2].decode("utf-16-le"), source["text"])
            self.assertEqual(source["dispositions"][0]["start"], anchor["start"])
            self.assertEqual(source["dispositions"][-1]["end"], anchor["end"])
        structures = plan["structure"]
        self.assertTrue(any(row["kind"] == "empty_paragraph" and row["position"].get("cell") == 2 for row in structures))
        self.assertTrue(any(row["kind"] == "empty_paragraph" and row["position"].get("body_index") == 2 for row in structures))
        self.assertTrue(any(row["kind"] == "page_break" and "snapshot_offset" in row for row in structures))
        self.assertTrue(any(row["kind"] == "unread_part" and row["position"]["part"] == "word/footnotes.xml" for row in structures))
        repeats = [row for row in plan["blocks"] if row.get("text") == "证据📄1"]
        self.assertEqual(len(repeats), 3)
        self.assertEqual(len({row["snapshot_anchor"]["start"] for row in repeats}), 3)
        self.assertEqual(plan["blocks"][-1]["quality"], "LIMITED")
        self.assertEqual(plan["blocks"][-1]["dispositions"][0]["disposition"], "UNRESOLVED")

    def test_structure_headings_and_argument_units(self):
        report = self.report("民事起诉状", "诉讼请求：判令付100元。", "事实与理由：" + "甲交付货物。" * 8)
        plan = self.plan(report, mode="requests")
        request = plan["blocks"][1]
        self.assertEqual([span["disposition"] for span in request["dispositions"]], ["STRUCTURE", "SUBSTANTIVE"])
        self.assertTrue(request["in_scope"])
        self.assertFalse(plan["blocks"][-1]["in_scope"])
        self.assertGreaterEqual(len([unit for unit in plan["argument_units"] if unit["block_id"] == "b3"]), 2)
        self.assertIn("b3", plan["coverage"]["unresolved_block_ids"])

    def test_snapshot_identity_rebind_and_permissions(self):
        report = self.report("民事起诉状", "诉讼请求：判令付款。")
        context = {"case_id": "case-1", "document_id": "draft", "document_version": report["sha256"],
                   "model_transfer_allowed": False, "filename": "起诉状.docx", "block_revision": 2}
        first = self.plan(report, context=context)
        self.assertEqual(first, self.plan(report, context=context))
        with self.assertRaisesRegex(ValueError, "元数据"):
            self.plan(report, context={**context, "document_version": "a" * 64})
        self.assertFalse(first["input_identity"]["model_transfer_allowed"])
        self.assertFalse(first["input_identity"]["legal_permissions"]["statutes"])
        old = first["snapshot"]
        new = old | {"snapshot_id": "app-4"}
        rebound = rebind_decomposition(first, old, new, {"case_id": "case-1", "index_generation": "generation-1"})
        self.assertEqual(rebound["input_identity"]["save_revision"], 4)
        self.assertEqual(rebound["run_key"], fingerprint(rebound["input_identity"]))
        self.assertNotEqual(rebound["run_key"], first["run_key"])
        with self.assertRaises(ValueError):
            rebind_decomposition(first | {"run_key": "forged"}, old, new, {"case_id": "case-1", "index_generation": "generation-1"})
        scope = {"case_id": "case-1", "snapshot_id": "app-3"}
        approved = authority_snapshot(scope, {}, report, None)
        approved["snapshot"]["document_version"] = "f" * 64
        path = self.root / "old-approved.json"
        put_json(path, approved)
        with self.assertRaisesRegex(ValueError, "工作稿哈希"):
            authority_snapshot(scope, {}, report, path)

    def test_declared_attachment_identity_pages_and_partial_read(self):
        report = self.report("民事起诉状", "诉讼请求：判令付款。")
        scope = {"case_id": "case-1", "snapshot_id": "app-3", "index_generation": "generation-1"}
        snapshot = {"case_id": "case-1", "snapshot_id": "app-3", "document_version": report["sha256"]}
        material = {"document_id": "m1", "document_version": "v2", "sha256": "b" * 64, "path": "a.pdf"}
        attachment = {**material, "pages": [1, 2, 3], "regions": [
            {"region_id": "r1", "text": "附件📄原文", "locator": {"page": 1, "box": [.1, .1, .8, .2]}},
            {"region_id": "r2", "text": "部分可读", "locator": {"page": 2}, "quality": "LIMITED"},
            {"region_id": "r3", "text": "排除页", "locator": {"page": 3}},
        ]}
        context = {"attachments": [attachment], "material_restrictions": [{"materialId": "m1", "pages": [3]}]}
        plan = build_decomposition(report, scope, snapshot, {"track": "litigation", "stage": "first_instance"},
                                   {"a.pdf": material}, context=context)
        self.assertEqual(plan["input_identity"]["attachment_scope"], "DECLARED")
        self.assertEqual([row["region_id"] for row in plan["attachment_blocks"]], ["r1", "r2"])
        self.assertEqual(plan["attachment_blocks"][0]["snapshot_anchor"]["end"], utf16_size("附件📄原文"))
        self.assertEqual(plan["attachment_blocks"][1]["disposition"], "UNRESOLVED")
        self.assertTrue(any(row.get("pages") == [3] for row in plan["coverage"]["attachment_limitations"]))
        with self.assertRaisesRegex(ValueError, "组成附件"):
            build_decomposition(report, scope, snapshot, {"track": "litigation", "stage": "first_instance"},
                                {"a.pdf": material}, context={"attachments": [attachment | {"document_version": "old"}]})
        missing = build_decomposition(report, scope, snapshot, {"track": "litigation", "stage": "first_instance"},
                                      {}, context={"attachments": [attachment]})
        self.assertEqual(missing["attachment_blocks"], [])
        self.assertTrue(missing["coverage"]["attachment_limitations"])

    def test_real_association_entry_publishes_sidecar_and_preserves_old_files(self):
        report = self.report("民事起诉状", "诉讼请求：判令被告付款100元。")
        work, corpus = self.root / "work", self.root / "materials"
        work.mkdir()
        corpus.mkdir()
        with closing(sqlite3.connect(work / "index.sqlite")) as db, db:
            initialize(db)
            store_provenance(db, {"case_id": "case-1", "snapshot_id": "app-3"}, {})
        scope, _ = source_catalog(work / "index.sqlite")
        put_json(work / "build.json", {"scope": scope, "corpus": str(corpus)})
        events = []
        class FixedMarker(LocalParagraphMarker):
            def extract_claims(self, batch):
                events.append("extract")
                return {"blocks": [{"id": row["id"], "unresolved": []} for row in batch], "checks": []}

            def review_claims(self, batch):
                events.append("review")
                return {"blocks": [{"id": row["id"], "unresolved": []} for row in batch], "checks": []}

            def mark(self, report):
                events.append("mark")
                return super().mark(report)

        associate(work, self.document, FixedMarker(), {"track": "litigation", "stage": "first_instance"},
                  models={}, decomposition_context={"case_id": "case-1", "document_id": "draft",
                                                    "document_version": report["sha256"], "model_transfer_allowed": True})
        self.assertEqual(events, ["extract", "review", "mark"])
        associated = work / "associated"
        plan = get_json(associated / PLAN_FILE)
        connections = get_json(associated / "connections.json")
        self.assertEqual(plan["snapshot"], connections["snapshot"])
        self.assertNotIn("structure_inventory", connections)
        self.assertNotIn("regions", connections)
        self.assertEqual(plan["input_identity"]["document_id"], "draft")
        self.assertTrue((associated / "review-plan.json").is_file())
        self.assertEqual(plan["regions"][0]["profile_key"], "qs")
        self.assertEqual([row["element_type"] for row in plan["checks"]], ["E-CLAIM"])
        self.assertIn(plan["review"]["state"], {"VERIFIED", "PARTIAL"})
        self.assertEqual(plan["review"]["released_check_ids"], [plan["checks"][0]["check_id"]])
        rebound = self.root / "rebound"
        rebound.mkdir()
        bind_document(work, rebound, {**scope, "snapshot_id": "app-4"}, {"hash": report["sha256"]})
        new_plan = get_json(rebound / "associated" / PLAN_FILE)
        self.assertEqual(new_plan["snapshot"]["snapshot_id"], "app-4")
        self.assertEqual(new_plan["input_identity"]["save_revision"], 4)
        self.assertEqual(new_plan["blocks"], plan["blocks"])
        self.assertEqual(new_plan["checks"], plan["checks"])
        self.assertEqual(new_plan["review"]["bound_snapshot"], new_plan["snapshot"])
        self.assertEqual(new_plan["review"]["bound_run_key"], new_plan["run_key"])
        (associated / PLAN_FILE).write_text(json.dumps({**plan, "run_key": "tampered"}, ensure_ascii=False),
                                            encoding="utf-8")
        invalid = self.root / "invalid"
        invalid.mkdir()
        with self.assertRaisesRegex(RequestError, "拆解准备产物"):
            bind_document(work, invalid, {**scope, "snapshot_id": "app-5"}, {"hash": report["sha256"]})

    def test_blocked_document_still_has_complete_structure(self):
        docx(self.document, paragraph("甲" * 100_001))
        report = read_document(self.document, include_structure=True)
        plan = self.plan(report, blocked="SNAPSHOT_TEXT_LIMIT")
        self.assertEqual(plan["review"]["state"], "UNAVAILABLE")
        self.assertEqual(plan["coverage"]["block_count"], 1)
        self.assertEqual(plan["blocks"][0]["snapshot_anchor"]["end"], 100001)
        self.assertEqual(plan["blocks"][0]["text_sha256"], hashlib.sha256(("甲" * 100001).encode()).hexdigest())
        self.assertNotIn("text", plan["blocks"][0])
        self.assertEqual(plan["blocks"][0]["dispositions"][0]["disposition"], "UNRESOLVED")
