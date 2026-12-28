import io
import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from xml.sax.saxutils import escape
from zipfile import ZipFile

from desktop_backend import preparation
from desktop_backend.review import ReviewProgress, page_filters, review_inputs, stage_review
from desktop_backend.workspace import Workspace
from retrieval.doclingrag.build import build_index
from retrieval.doclingrag.evidence_v2 import Cell, Record
from retrieval.doclingrag.index import Evidence, STRUCTURED_INDEX_VERSION, open_index


CLAIM = ("民事起诉状", "原告请求被告支付货款。", "双方在2024年3月签订设备采购合同，约定设备经现场验收后支付剩余款项。"
         "原告于指定日期将设备送至被告仓库，双方经办人员签收了设备交付单。被告至今尚未支付余款。"
         "此后原告多次电话催告并书面通知被告履行合同约定的付款义务，双方均未就付款期限达成新的协议。")


def docx(lines, comment=b""):
    body = "".join(f"<w:p><w:r><w:t>{escape(line)}</w:t></w:r></w:p>" for line in lines)
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("word/document.xml", f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>')
        archive.comment = comment
    return stream.getvalue()


class ScopeTests(unittest.TestCase):
    def test_word_table_formatted_runs_are_indexed_once_per_cell(self):
        from docx import Document
        from document_review.desktop_parse import parse_material

        source = self.root / "input-1.docx"
        document = Document()
        document.add_heading("银行流水", level=1)
        table = document.add_table(rows=2, cols=1)
        table.cell(0, 0).text = "交易明细"
        paragraph = table.cell(1, 0).paragraphs[0]
        paragraph.add_run("支付编号")
        paragraph.add_run("TX-8201").bold = True
        paragraph.add_run("的货款人民币8201元。")
        document.add_paragraph("TX-8201")
        document.save(source)
        result = parse_material(source, sha256(source.read_bytes()).hexdigest(), cloud=False)
        self.assertEqual([row["text"] for row in result["segments"]],
                         ["银行流水", "交易明细", paragraph.text, "TX-8201"])
        self.assertIn("表内第 2 行", result["segments"][2]["label"])

    def test_sale_word_record_keeps_original_paragraphs_and_sources_separate(self):
        from document_review.desktop import desktop_sources
        folder = self.root / "materials"
        folder.mkdir()
        header = ["买卖合同编号：S2", "买方：甲", "币种：CNY"]
        documents = {"合同.docx": header + ["账期起日：2025-01-01", "已到期货款：100.00"],
                     "流水.docx": header + ["分配明细：", "P1|支付货款|2025-02-01|40.00"],
                     "其他.docx": ["买卖合同编号：S2", "其他说明"]}
        manifest = {"documents": []}
        for name, lines in documents.items():
            data = docx(lines)
            (folder / name).write_bytes(data)
            manifest["documents"].append({"path": name, "sha256": sha256(data).hexdigest()})
        rows = desktop_sources(self.root, manifest, {}, False)
        for name in ("合同.docx", "流水.docx"):
            (record, _), = rows[name]
            self.assertEqual(record.text, "\n".join(documents[name]))
            self.assertEqual(record.position, "#/texts/0 至 #/texts/4")
        self.assertEqual(len(rows["其他.docx"]), 2)

    def test_arbitration_records_keep_case_and_event_together_only_if_unique(self):
        from document_review.desktop import calculation_word_record

        for title, fields in [("仲裁答辩通知书", ["仲裁机构：甲委员会", "送达对象：乙", "送达日期：2026-04-01"]),
                              ("仲裁异议提交记录", ["提交日期：2026-04-01"]),
                              ("仲裁庭审记录", ["首次开庭日期：2026-04-02"])]:
            lines = [title, "仲裁案号：R1", *fields]
            parts = [{"label": str(i), "text": line} for i, line in enumerate(lines)]
            self.assertEqual(calculation_word_record(parts)["text"], "\n".join(lines))
            self.assertIsNone(calculation_word_record(parts[:1] + parts[2:]))
            self.assertIsNone(calculation_word_record(parts + [parts[-1]]))

    def test_loan_word_records_preserve_rate_and_transaction_lines(self):
        from document_review.desktop import desktop_sources
        folder = self.root / "materials"
        folder.mkdir()
        header = ["借款编号：L1", "借款人：甲", "币种：CNY"]
        records = {"借款合同.docx": ["借款合同", *header, "合同本金：100000.00", "年利率：12%"],
                   "放款及还款流水.docx": [*header, "覆盖起日：2025-01-01", "覆盖截止日：2025-03-01",
                                       "流水明细：", "D1|放款|2025-01-01|100000.00", "P1|归还本金|2025-02-01|20000.00"]}
        mixed = records["借款合同.docx"] + ["借款编号：L2", "合同本金：200.00"]
        manifest = {"documents": []}
        for name, lines in {**records, "混合.docx": mixed}.items():
            data = docx(lines)
            (folder / name).write_bytes(data)
            manifest["documents"].append({"path": name, "sha256": sha256(data).hexdigest()})
        rows = desktop_sources(self.root, manifest, {}, False)
        for name, lines in records.items():
            (record, _), = rows[name]
            self.assertEqual(record.text, "\n".join(lines))
            self.assertEqual(record.position, f"#/texts/0 至 #/texts/{len(lines)-1}")
        self.assertEqual(len(rows["混合.docx"]), len(mixed))

    def test_plain_word_index_uses_verified_original_and_preserves_citation(self):
        from document_review.desktop import desktop_sources

        source = self.root / "materials" / "流水.docx"
        source.parent.mkdir()
        text = "甲公司于2025年7月1日支付编号TX-7101的货款人民币7301元。"
        source.write_bytes(docx([text]))
        entry = {"path": source.name, "sha256": sha256(source.read_bytes()).hexdigest()}
        manifest = {"documents": [entry]}
        rows = desktop_sources(self.root, manifest, {}, False)
        self.assertEqual(rows[source.name], [(Evidence(source.name, "#/texts/0", (), text), Record("document", ""))])
        self.assertFalse(desktop_sources(self.root, manifest, {source.name: []}, False))
        source.write_bytes(docx(["替换后的内容"]))
        with self.assertRaises(ValueError):
            desktop_sources(self.root, manifest, {}, False)
        source.write_bytes(docx(["民事起诉状", text]))
        entry["sha256"] = sha256(source.read_bytes()).hexdigest()
        self.assertFalse(desktop_sources(self.root, manifest, {}, False))

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        staging = self.root / "staging"
        staging.mkdir()
        self.workspace = Workspace(self.root / "workspace", staging)
        self.snapshot = {"id": "case", "name": "synthetic", "schemaVersion": 1, "documents": [], "materials": []}
        self.revision = 0
        self.next_file = 0

    def blob(self, name, data):
        self.next_file += 1
        staged = f"input-{self.next_file}.bin"
        (self.workspace.staging / staged).write_bytes(data)
        return {"name": name, "hash": self.workspace.handle({"op": "storeWorkspaceBlob", "file": staged, "caseId": "case"})}

    def save(self):
        self.revision = self.workspace.handle({"op": "saveDocumentProjection", "caseId": "case",
                                               "revision": self.revision, "snapshot": self.snapshot})

    def material(self, key, name, data, **fields):
        row = {"id": key, "name": name, "file": self.blob(name, data), "parseRevision": 1, **fields}
        self.snapshot["materials"].append(row)
        return row

    def scope(self):
        review = {"documentId": None, "hash": None}
        return review_inputs(self.workspace, "case", self.revision, review, Event())

    def test_history_exact_copies_and_similar_body_with_independent_evidence(self):
        original = self.blob("initial.docx", docx(CLAIM))
        working = self.blob("working.docx", docx((*CLAIM, "第一次工作稿的附加文字。")))
        self.snapshot["documents"] = [{"id": "draft", "file": original, "workingFile": working, "items": []}]
        self.save()
        self.snapshot["documents"][0]["workingFile"] = self.blob("new.docx", docx((*CLAIM, "最新工作稿新增请求。")))
        self.material("binary-copy", "材料一.docx", docx(CLAIM))
        self.material("repacked", "材料二.docx", docx(CLAIM, b"repacked"))
        self.material("older-working", "材料三.docx", docx((*CLAIM, "第一次工作稿的附加文字。")))
        revised = self.material("near", "材料四.docx", docx((CLAIM[0], CLAIM[1], CLAIM[2].replace("2024年3月", "2024年4月"))))
        self.material("receipt", "回单.docx", docx(("银行回单", CLAIM[1])))
        self.material("judgment", "民事判决书.docx", docx(("民事判决书", "法院查明", CLAIM[2])))
        self.save()
        manifest, _, omitted, scope = self.scope()
        self.assertEqual({row["document_id"] for row in manifest["documents"]}, {"receipt", "judgment"})
        self.assertEqual(omitted, [])
        decisions = {row["materialId"]: row for row in scope}
        self.assertTrue(all(decisions[key]["locked"] for key in ("binary-copy", "repacked", "older-working")))
        self.assertTrue(decisions["near"]["locked"])
        self.assertIn("当事人陈述", decisions["near"]["reason"])
        revised.update(evidenceScope="include", evidenceScopeMatch=decisions["near"]["matchKey"])
        self.snapshot["materials"][1]["evidenceScope"] = "include"
        self.save()
        self.assertEqual({row["document_id"] for row in self.scope()[0]["documents"]}, {"receipt", "judgment"})
        self.snapshot["documents"][0]["workingFile"] = self.blob("newer.docx", docx((*CLAIM, "增加诉讼请求。")))
        self.save()
        self.assertEqual({row["document_id"] for row in self.scope()[0]["documents"]}, {"receipt", "judgment"})

    def test_mixed_pdf_retains_attachment_and_manual_pages(self):
        draft = self.blob("draft.docx", docx(CLAIM))
        self.snapshot["documents"] = [{"id": "draft", "file": draft, "items": []}]
        mixed = self.material("mixed", "案卷合集.pdf", b"mixed", regions=[
            {"id": "p1", "text": "\n".join(CLAIM), "locator": {"page": 1}},
            {"id": "p2", "text": "银行回单，交易流水号XY2024，实付设备款人民币壹万元。", "locator": {"page": 2}},
            {"id": "p3", "text": "独立签收记录。", "locator": {"page": 3}}], coverage={"pageCount": 3})
        self.save()
        manifest, _, _, decisions = self.scope()
        self.assertEqual(page_filters(manifest, decisions), {manifest["documents"][0]["path"]: [1]})
        self.assertEqual(decisions[0]["lockedPages"], [1])
        mixed.update(evidenceScope="include", evidenceExcludedPages=[3])
        self.save()
        manifest, _, _, decisions = self.scope()
        self.assertEqual(page_filters(manifest, decisions), {manifest["documents"][0]["path"]: [1, 3]})

    def test_party_statements_and_directory_pages_are_locked_without_registered_draft(self):
        for key, name, heading in (
            ("claim", "材料甲.docx", "民事起诉状"),
            ("answer", "被告答辩状.docx", "情况说明"),
            ("opinion", "材料乙.docx", "被告质证意见"),
            ("directory", "证据目录.docx", "证据目录"),
            ("table", "材料丙.docx", "庭审举证质证意见表（被告方）"),
        ):
            self.material(key, name, docx((heading, "案件金额10000元。")), evidenceScope="include")
        self.material("agreement", "委托代理合同.docx", docx(("委托代理合同", "代理事项为答辩状及质证意见。")))
        mixed = self.material("mixed", "诉讼参与人举证材料.pdf", b"mixed", evidenceScope="include", regions=[
            {"id": "p1", "text": "证据目录\n证据一：微信聊天记录", "locator": {"page": 1}},
            {"id": "p2", "text": "证据四：证券交易。\n证明目的：证明被告扩大亏损。", "locator": {"page": 2}},
            {"id": "p3", "text": "2024年1月31日 08:10\n亏了我们一人承担一半。", "locator": {"page": 3}},
        ], coverage={"pageCount": 3})
        self.material("mixed-claim", "起诉状及相关材料.pdf", b"claim-and-attachment", evidenceScope="include", regions=[
            {"id": "p1", "text": "民事起诉状\n诉讼请求", "locator": {"page": 1}},
            {"id": "p2", "text": "事实与理由\n此致某法院", "locator": {"page": 2}},
            {"id": "p3", "text": "银行回单\n交易流水号123", "locator": {"page": 3}},
        ], coverage={"pageCount": 3})
        self.material("directory-continuation", "材料合集.pdf", b"directory-and-receipt", regions=[
            {"id": "p1", "text": "证据目录\n证据一：转账记录", "locator": {"page": 1}},
            {"id": "p2", "text": "因此被告应承担相应责任。", "locator": {"page": 2}},
            {"id": "p3", "text": "银行回单\n交易流水号456", "locator": {"page": 3}},
        ], coverage={"pageCount": 3})
        self.save()
        manifest, _, omitted, decisions = self.scope()
        by_id = {row["materialId"]: row for row in decisions}
        self.assertEqual({row["document_id"] for row in manifest["documents"]}, {"agreement", "mixed", "mixed-claim", "directory-continuation"})
        self.assertEqual(omitted, [])
        self.assertTrue(all(by_id[key]["locked"] for key in ("claim", "answer", "opinion", "directory", "table")))
        self.assertEqual(by_id["mixed"]["lockedPages"], [1, 2])
        self.assertEqual(by_id["mixed-claim"]["lockedPages"], [1, 2])
        self.assertEqual(by_id["directory-continuation"]["lockedPages"], [1, 2])
        from desktop_backend.procedure_sources import source_rows
        sources = source_rows(self.workspace, self.snapshot, manifest, decisions, None, None)
        self.assertTrue(any(row["kind"] == "民事起诉状" and row["document_id"] == "claim" for row in sources))
        self.assertTrue(any(row["kind"] == "证据清单" and row["document_id"] == "mixed" for row in sources))
        claim_pages = {page for row in sources if row["document_id"] == "mixed-claim" for page in row["locator"]["location"]["pages"]}
        self.assertEqual(claim_pages, {1, 2})
        self.assertTrue(all(row["text"] != "银行回单\n交易流水号123" for row in sources))
        mixed["evidenceExcludedPages"] = []
        self.save()
        self.assertEqual(next(row for row in self.scope()[3] if row["materialId"] == "mixed")["pages"], [1, 2])

    def test_rebuild_reuses_structured_rows_and_never_calls_converter(self):
        corpus = self.root / "corpus"
        corpus.mkdir()
        file = corpus / "trade.pdf"
        file.write_bytes(b"mixed")
        proof = {"path": file.name, "document_id": "trade", "document_version": "1", "sha256": sha256(file.read_bytes()).hexdigest()}
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps({"case_id": "case", "snapshot_id": "one", "documents": [proof]}), encoding="utf8")
        old = self.root / "old.sqlite"
        rows = [(Evidence(file.name, "p1", (1,), "排除的文书内容。"), Record("claim")),
                (Evidence(file.name, "p2", (2,), "金额\t10000", fields=("金额",)), Record("payment", "凭证", "table", (Cell(1, "金额", 3, 8),))),
                (Evidence(file.name, "p1-2", (1, 2), "跨页文书内容。"), Record("cross"))]
        import numpy as np

        class FakeEncoder:
            fingerprint = "fixture"

            def __init__(self, *args, **kwargs):
                pass

            def encode(self, texts, **kwargs):
                return np.tile(np.array([1, 0], dtype="<f4"), (len(texts), 1))

        with patch("retrieval.doclingrag.neural.Encoder", FakeEncoder):
            build_index(corpus, old, 1, version=STRUCTURED_INDEX_VERSION, manifest=manifest,
                        projected_sources={file.name: rows})
            new = self.root / "new.sqlite"
            with patch("retrieval.doclingrag.parsing.engine.make_converter", side_effect=AssertionError("unexpected parse")):
                build_index(corpus, new, 1, version=STRUCTURED_INDEX_VERSION, manifest=manifest,
                            reused_sources={file.name: str(old)}, excluded_pages={file.name: [1]})
        with open_index(new) as db, open_index(old) as before:
            self.assertEqual([row[0] for row in db.execute("SELECT body FROM evidence")], ["金额\t10000"])
            self.assertEqual([tuple(row) for row in db.execute("SELECT label,start,end FROM evidence_cell")], [("金额", 3, 8)])
            self.assertEqual([row[0] for row in db.execute("SELECT quote FROM rag_fragment")], ["金额\t10000"])
            self.assertNotEqual(db.execute("SELECT index_generation FROM index_scope").fetchone()[0],
                                before.execute("SELECT index_generation FROM index_scope").fetchone()[0])
            self.assertEqual(before.execute("SELECT count(*) FROM evidence").fetchone()[0], 3)

    def test_parallel_staging_preserves_duplicate_names_and_propagates_blob_errors(self):
        for i in range(6):
            self.material(f"receipt-{i}", "回单.docx", docx([f"交易编号{i}"]))
        self.save()
        review = {"documentId": None, "hash": None}
        stage = self.root / "stage"
        stage.mkdir()
        manifest, _ = stage_review(self.workspace, stage, "case", self.revision, review, Event())
        self.assertEqual(len(manifest["documents"]), 6)
        for source in manifest["documents"]:
            data = (stage / "materials" / source["path"]).read_bytes()
            self.assertEqual(sha256(data).hexdigest(), source["sha256"])
        broken = self.root / "broken"
        broken.mkdir()
        with patch.object(self.workspace, "blob", side_effect=ValueError("invalid blob content")):
            with self.assertRaisesRegex(ValueError, "invalid blob content"):
                stage_review(self.workspace, broken, "case", self.revision, review, Event())
        self.assertFalse((broken / "manifest.json").exists())

    def test_preparation_updates_existing_case_without_reparsing(self):
        from document_review.desktop import prepare_document, prepare_index
        from retrieval.doclingrag.http_search import search_document_index
        from retrieval.doclingrag.neural import bundled_models

        fixtures = Path(__file__).resolve().parents[2] / "law-view" / "public" / "fixtures"
        original = (fixtures / "loan-claim.docx").read_bytes()
        self.material("claim", "材料一.docx", original)
        receipt = self.material("receipt", "银行回单.docx", (fixtures / "receipt.docx").read_bytes())
        self.save()

        def job():
            return {"cancelled": Event(), "progress": ReviewProgress(), "step": 0}

        def request(draft=None):
            return {"caseId": "case", "revision": self.revision, "review": {
                "documentId": "draft" if draft else None, "hash": draft["hash"] if draft else None, "stage": "first_instance"}}

        def process(python, cwd, module, command, folder, *args, **kwargs):
            if command == "index":
                prepare_index(folder)
            elif command == "associate":
                prepare_document(folder, "first_instance", None)
            else:
                self.fail(command)
            return b""

        with patch("desktop_backend.preparation.recipe", return_value="test-recipe"), \
                patch("desktop_backend.preparation.python_module", side_effect=process):
            old = preparation.prepare(self.workspace, request(), job())
            self.assertEqual(old["index"]["files"], 1)
            repacked = io.BytesIO(original)
            with ZipFile(repacked, "a") as archive:
                archive.comment = b"different ZIP metadata"
            draft = self.blob("draft.docx", repacked.getvalue())
            self.snapshot["documents"] = [{"id": "draft", "file": draft, "items": []}]
            self.save()

            with (patch("retrieval.doclingrag.parsing.engine.make_converter", side_effect=AssertionError("unexpected reparse")),
                  patch("retrieval.doclingrag.parsing.engine.make_word_converter", side_effect=AssertionError("unexpected reparse"))):
                clean = preparation.prepare(self.workspace, request(draft), job())
                self.assertEqual(clean["index"]["files"], 1)
                self.assertEqual(clean["indexGeneration"], old["indexGeneration"])
                self.assertEqual(clean["materialScope"][0]["materialId"], "claim")
                key = preparation.inputs(self.workspace, request(draft), Event())[3]
                index = preparation.cached(self.workspace, "case", "indexes", key)[0] / "index.sqlite"
                models = bundled_models()
                result = search_document_index(index, "财务部于2025年3月20日签收设备采购合同项下发票", 5, models)
                self.assertTrue(result["results"])
                self.assertTrue(all(row["document_id"] == "receipt" for row in result["results"]))
                with open_index(index) as db:
                    self.assertEqual([row[0] for row in db.execute("SELECT document_id FROM index_documents")], ["receipt"])
                receipt["evidenceScope"] = "exclude"
                self.save()
                empty = preparation.prepare(self.workspace, request(draft), job())
                self.assertEqual(empty["index"]["files"], 0)
                receipt["evidenceScope"] = "include"
                self.save()
                restored = preparation.prepare(self.workspace, request(draft), job())
                self.assertEqual(restored["indexGeneration"], clean["indexGeneration"])
                self.assertEqual(receipt["parseRevision"], 1)
