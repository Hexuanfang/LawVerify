import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from document_review.association import associate, fragment_blocks, get_json, put_json, source_catalog
from document_review.coverage import coverage_report
from document_review.docx import read_document
from document_review.review import finish
from document_review.run_local import verify
from retrieval.doclingrag.index import initialize
from retrieval.doclingrag.provenance import store_provenance
from test_screening import TOKEN, docx, paragraph


class SkippingMarker:
    def mark(self, report):
        return {**report, "blocks": [], "paragraph_selection": {"model": "fixture", "examined": len(report["blocks"]), "marked": 0}}


FACT = "被告未支付货款1000元。"


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.work = self.root / "review"
        self.work.mkdir()
        self.corpus = self.root / "materials"
        self.corpus.mkdir()
        self.document = self.root / "draft.docx"
        index = self.work / "index.sqlite"
        with closing(sqlite3.connect(index)) as db, db:
            initialize(db)
            store_provenance(db, {"case_id": "coverage", "snapshot_id": "snapshot"}, {})
        scope, _ = source_catalog(index)
        put_json(self.work / "build.json", {"scope": scope, "corpus": str(self.corpus)})

    def link(self):
        associate(self.work, self.document, SkippingMarker(), {"track": "litigation", "stage": "first_instance"}, models={})
        return get_json(self.work / "associated" / "coverage-inventory.json")

    def test_only_standalone_filing_closing_metadata_is_structural(self):
        from document_review.coverage import confirmed_skip
        for text in ("此致：甲市人民法院", "具状人：乙", "2025年3月2日"):
            self.assertTrue(confirmed_skip({"text": text, "kind": "metadata", "limitations": []}))
            self.assertFalse(confirmed_skip({"text": text, "kind": "fact", "limitations": []}))
        for text in ("2025年2月30日", "具状人：乙，仍欠货款60元", "此致：甲市人民法院，请求判令支付货款"):
            self.assertFalse(confirmed_skip({"text": text, "kind": "metadata", "limitations": []}))

    def test_desktop_selection_keeps_facts_but_not_confirmed_closing(self):
        from document_review.coverage import include_required
        from document_review.desktop import LocalParagraphMarker
        docx(self.document, "".join(paragraph(line) for line in (
            "仲裁申请书", "事实与理由", "2026年4月1日收到通知", "此致：甲市仲裁委员会", "具状人：乙", "2026年4月3日")))
        report = read_document(self.document)
        selected = include_required(report, LocalParagraphMarker().mark(report))
        self.assertEqual([row["text"] for row in selected], ["2026年4月1日收到通知"])

    def test_p0_b01_b02_b03_repeated_title_table_and_unreadable_parts(self):
        heading = ('<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
                   '<w:r><w:t>诉请支付800元</w:t></w:r></w:p>')
        table = ('<w:tbl><w:tr><w:trPr><w:tblHeader/></w:trPr>'
                 f'<w:tc>{paragraph("证据编号")}</w:tc><w:tc>{paragraph("金额")}</w:tc></w:tr>'
                 f'<w:tr><w:tc>{paragraph("A-10")}</w:tc><w:tc>{paragraph("货款500元")}</w:tc></w:tr></w:tbl>')
        revise = '<w:p><w:ins><w:r><w:t>修订</w:t></w:r></w:ins><w:r><w:t>未读全</w:t></w:r></w:p>'
        docx(self.document, paragraph("民事起诉状") + paragraph("📎") + paragraph(FACT) + paragraph(FACT)
             + heading + table + revise)
        with ZipFile(self.document, "a") as archive:
            archive.writestr("word/footnotes.xml", "<w:footnotes/>")
        inventory = self.link()
        connections = get_json(self.work / "associated" / "connections.json")
        authority = get_json(self.work / "associated" / "case.snapshot.json")
        self.assertEqual([block["id"] for block in connections["blocks"]], ["b3", "b4", "b5", "b7"])
        first, second = (inventory["fragments"][key] for key in ("b3", "b4"))
        self.assertNotEqual(first, second)
        for block in connections["blocks"]:
            anchor = inventory["fragments"][block["id"]]
            self.assertEqual(authority["text"][anchor["start"]:anchor["end"]], block["text"])
        units = {row["unit_id"]: row for row in inventory["units"]}
        self.assertEqual(len(units["b7"]["positions"]), 2)
        self.assertTrue(any(row.get("part") == "word/footnotes.xml" for row in inventory["limitations"]))

        def transport(port, token, timeout, payload):
            answer = []
            for row in payload["items"]:
                key, text = row["fragment_id"], row["fragment"]
                self.assertEqual(row["fragment_anchor"], inventory["fragments"][key])
                claims = ([{"start": 0, "end": len(text), "quote": text, "assessment_complete": True,
                            "verdict": "CONTRADICTED"}] if key == "b3" else [])
                answer.append({"fragment_id": key, "conclusion": {"status": "REVIEW_REQUIRED"},
                               "evidence": {"claims": claims}})
            return {"schema_version": 2, "snapshot": payload["snapshot"], "run_id": "test", "items": answer}

        _, output, incomplete = finish(self.work, 8766, TOKEN, 5, transport=transport)
        self.assertFalse(incomplete)
        coverage = get_json(output)["coverage"]
        rows = {row["unit_id"]: row for row in coverage["units"]}
        self.assertEqual(coverage["status"], "PARTIAL")
        self.assertEqual(rows["b1"]["status"], "SKIPPED_CONFIRMED")
        self.assertEqual(rows["b3"]["status"], "CHECKED")
        self.assertEqual(rows["b4"]["status"], "NEEDS_REVIEW")
        self.assertEqual(rows["b8"]["status"], "UNSUPPORTED")

    def test_pending_checks_only_block_their_fragments_and_keep_order(self):
        text = "甲，乙。"
        inventory = {
            "units": [{"fragment_ids": ["a", "b"], "snapshot_anchor": {"start": 0, "end": 4},
                       "confirmed_skip": False}],
            "fragments": {"a": {"start": 0, "end": 2}, "b": {"start": 2, "end": 4}},
            "limitations": [],
        }
        results = {key: {"conclusion": {"status": "ALL_CHECKED_SUPPORTED"},
                         "evidence": {"claims": [{"start": 0, "end": 1, "quote": char, "assessment_complete": True}]}}
                   for key, char in (("a", "甲"), ("b", "乙"))}
        pending = [{"fragment_id": None, "status": "INVALID"}, {"fragment_id": "b", "status": "NOT_EXECUTED"}]
        report = coverage_report(inventory, text, results, {"checks": pending})
        self.assertEqual(report["units"][0]["status"], "PARTIAL")
        self.assertEqual(report["limitations"], pending)
        pending[1]["status"] = "EXECUTED"
        report = coverage_report(inventory, text, results, {"checks": pending})
        self.assertEqual(report["units"][0]["status"], "CHECKED")
        self.assertEqual(report["status"], "PARTIAL")
        self.assertEqual(report["limitations"], pending[:1])
        results["b"]["evidence"]["claims"][0].update(start=1, end=2, quote="。")
        self.assertEqual(coverage_report(inventory, text, results, None)["units"][0]["status"], "PARTIAL")

    def test_p0_b01_long_table_row_mapping(self):
        cell1, cell2 = "甲" * 3900, "乙" * 800
        docx(self.document, f"<w:tbl><w:tr><w:tc>{paragraph(cell1)}</w:tc><w:tc>{paragraph(cell2)}</w:tc></w:tr></w:tbl>")
        block, = read_document(self.document)["blocks"]
        slices = list(fragment_blocks(block))
        self.assertEqual("".join(part["text"] for part in slices), block["text"])
        self.assertEqual([segment["cell"] for segment in slices[0]["segments"]], [1, 2])
        self.assertEqual(slices[1]["segments"][0]["cell"], 2)
        self.assertEqual(slices[1]["segments"][0]["start"], 4000)
        inventory = self.link()
        self.assertEqual(len(inventory["fragments"]), 2)

    def test_p0_b04_oversize_document_produces_scope_report_without_service(self):
        docx(self.document, paragraph("甲" * 100_001))
        inventory = self.link()
        self.assertEqual(inventory["blocked_reason"], "SNAPSHOT_TEXT_LIMIT")
        self.assertFalse((self.work / "associated" / "case.snapshot.json").exists())
        summary, output, incomplete = verify(self.work, None, 5, None)
        result = get_json(output)
        self.assertTrue(incomplete)
        self.assertFalse(summary["complete"])
        self.assertEqual(result["coverage"]["status"], "PARTIAL")
        self.assertEqual(result["coverage"]["units"][0]["status"], "UNPROCESSED")

    def test_p0_b04_expired_budget_preserves_unprocessed_items(self):
        docx(self.document, paragraph(FACT))
        self.link()
        def no_call(*_args, **_kwargs):
            self.fail("文书预算用尽后不应发起新批次")
        _, output, incomplete = finish(self.work, 8766, TOKEN, 5, transport=no_call, document_timeout=0)
        result = get_json(output)
        self.assertTrue(incomplete)
        self.assertEqual(result["items"][0]["result"]["error"], "DOCUMENT_REVIEW_DEADLINE")
        self.assertEqual(result["coverage"]["units"][0]["status"], "UNPROCESSED")

    def test_p0_b04_interrupted_after_one_batch_keeps_checkpoint(self):
        docx(self.document, "".join(paragraph(FACT) for _ in range(5)))
        self.link()
        calls = []
        def transport(port, token, timeout, payload):
            calls.append(payload)
            if len(calls) == 2:
                raise RuntimeError("synthetic process interruption")
            return {"schema_version": 2, "snapshot": payload["snapshot"], "run_id": "done",
                    "items": [{"fragment_id": row["fragment_id"], "conclusion": {"status": "REVIEW_REQUIRED"}}
                              for row in payload["items"]]}
        committed = []
        with self.assertRaisesRegex(RuntimeError, "process interruption"):
            finish(self.work, 8766, TOKEN, 5, transport=transport, document_timeout=10, on_checkpoint=committed.append)
        checkpoint = get_json(self.work / ".verification-partial.json")
        self.assertEqual(committed, [checkpoint])
        self.assertFalse(checkpoint["summary"]["complete"])
        self.assertEqual(checkpoint["summary"]["counts"], {"REVIEW_REQUIRED": 4, "INCOMPLETE": 1})
        self.assertEqual(checkpoint["items"][-1]["result"]["error"], "DOCUMENT_REVIEW_INTERRUPTED")

    def test_parallel_interruption_preserves_the_other_inflight_batch(self):
        from threading import Barrier

        docx(self.document, "".join(paragraph(FACT) for _ in range(8)))
        self.link()
        barrier = Barrier(2)
        calls = []

        def transport(port, token, timeout, payload):
            ids = [row["fragment_id"] for row in payload["items"]]
            calls.append(ids)
            barrier.wait(5)
            if ids[0] == "b1":
                raise RuntimeError("synthetic process interruption")
            return {"schema_version": 2, "snapshot": payload["snapshot"], "run_id": "done",
                    "items": [{"fragment_id": key, "conclusion": {"status": "REVIEW_REQUIRED"}} for key in ids]}

        with self.assertRaisesRegex(RuntimeError, "process interruption"):
            finish(self.work, 8766, TOKEN, 5, transport=transport, document_timeout=10, batch_workers=2)
        checkpoint = get_json(self.work / ".verification-partial.json")
        self.assertFalse(checkpoint["summary"]["complete"])
        self.assertEqual(checkpoint["summary"]["counts"], {"REVIEW_REQUIRED": 4, "INCOMPLETE": 4})
        self.assertEqual(len(calls), 2)

    def test_p0_b05_old_report_and_wrong_inventory(self):
        docx(self.document, paragraph(FACT))
        self.link()
        path = self.work / "associated" / "coverage-inventory.json"
        inventory = get_json(path)
        inventory["fragments"]["b1"]["end"] -= 1
        path.unlink()
        put_json(path, inventory)
        with self.assertRaisesRegex(ValueError, "覆盖清单原文坐标"):
            finish(self.work, 8766, TOKEN, 5)
        path.unlink()
        def transport(port, token, timeout, payload):
            self.assertNotIn("fragment_anchor", payload["items"][0])
            return {"schema_version": 2, "snapshot": payload["snapshot"], "run_id": "old",
                    "items": [{"fragment_id": "b1", "conclusion": {"status": "REVIEW_REQUIRED"}}]}
        _, output, _ = finish(self.work, 8766, TOKEN, 5, transport=transport)
        self.assertEqual(get_json(output)["coverage"]["status"], "UNAVAILABLE")
