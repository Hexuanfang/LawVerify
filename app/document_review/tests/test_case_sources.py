import sqlite3
import unittest
from array import array
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from document_review.association import (PreparationCacheMiss, attach_evidence, candidate, indexed_evidence,
                                         payment_candidates, source_catalog)
from document_review.case_sources import current_sources
from retrieval.doclingrag.evidence_v2 import Cell, Record
from retrieval.doclingrag.index import STRUCTURED_INDEX_VERSION, Evidence, add_evidence, initialize
from retrieval.doclingrag.provenance import store_provenance
from retrieval.doclingrag import rag, neural
from retrieval.doclingrag.http_search import search_document_index


class CurrentSourcesTests(unittest.TestCase):
    def test_payment_retrieval_routes_only_unique_complete_authorized_records(self):
        from document_review.payment_tasks import payment_retrieval

        text = "甲公司于2026年3月1日支付回单编号A-101的货款人民币1200元。"
        competing = text.replace("A-101", "A-102")
        missing = text.replace("A-101", "A-103")
        rows = [text.replace("1200", "1500"), competing, "回单 A-102 另有退款说明。"]
        path = Path(self.enterContext(TemporaryDirectory())) / "case.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            initialize(db)
            add_evidence(db, [Evidence("bank.docx", str(i), (), row) for i, row in enumerate(rows)])
            store_provenance(db, {"case_id": "case", "snapshot_id": "app-1"},
                             {"bank.docx": ("doc", "1", "f" * 64)})
        scope, documents = source_catalog(path)
        material = {"kind": "未分类", "document_id": "doc", "document_version": "1"}
        authority = {"materials": [material]}
        blocks = [{"id": f"b{i}", "kind": "fact", "text": value}
                  for i, value in enumerate((text, competing, missing), 1)]
        identity = {"material_restrictions": []}
        found = payment_retrieval(blocks, path, scope, documents, authority, identity)
        self.assertEqual(list(found), [text])
        self.assertEqual(found[text][0]["text"], rows[0])
        with patch("document_review.association.retrieve_candidates", return_value={competing: [], missing: []}) as retrieve:
            attach_evidence(blocks, path, scope, documents, 1, None, None, materials=[material], payment_matches=found)
        self.assertEqual(retrieve.call_args.args[0], blocks[1:])
        self.assertEqual(blocks[0]["citations"]["evidence"], found[text])
        for restriction in ({"subject": "乙公司"}, {"kind": "裁判文书"}, {"account": "888"}):
            limited = {"materials": [{**material, **restriction}]}
            self.assertFalse(payment_retrieval(blocks, path, scope, documents, limited, identity))
        with self.assertRaises(ValueError):
            payment_retrieval(blocks, path, {**scope, "index_generation": "stale"}, documents, authority, identity)

    def test_payment_lookup_requires_complete_unique_bank_records(self):
        text = "甲公司于2026年3月1日支付回单编号A-101的货款人民币1200元。"
        other = text.replace("A-101", "A-102")
        materials = [{"kind": "银行回单", "document_id": "doc", "document_version": "1"}]
        blocks = [{"id": "b1", "kind": "fact", "text": text}]
        for rows, expected in (([text, other], True), ([text, text], False),
                               ([text, text.replace("1200", "1500")], False),
                               ([text, "该笔款项已经退还。"], False), ([other], False)):
            with self.subTest(rows=rows), TemporaryDirectory() as folder:
                path = Path(folder) / "case.sqlite"
                with closing(sqlite3.connect(path)) as db, db:
                    initialize(db)
                    add_evidence(db, [Evidence("bank.docx", str(i), (), row) for i, row in enumerate(rows)])
                    store_provenance(db, {"case_id": "case", "snapshot_id": "app-1"},
                                     {"bank.docx": ("doc", "1", "f" * 64)})
                scope, documents = source_catalog(path)
                found = payment_candidates(blocks, path, scope, documents, materials)
                self.assertEqual(found is not None, expected)
                if expected:
                    ref, = found[text]
                    self.assertEqual(ref["text"], text)
                    self.assertEqual(indexed_evidence(path, scope, documents, [ref["evidence_id"]], 1),
                                     {ref["evidence_id"]: ref})
                    self.assertIsNone(payment_candidates(blocks, path, scope, documents, [{"kind": "未分类"}]))
                    with self.assertRaises(ValueError):
                        payment_candidates(blocks, path, {**scope, "index_generation": "stale"}, documents, materials)
                else:
                    with patch("document_review.association.retrieve_candidates") as retrieve:
                        with self.assertRaises(PreparationCacheMiss):
                            attach_evidence(blocks, path, scope, documents, 1, None, None, materials=materials,
                                            cache_only=True)
                        retrieve.assert_not_called()

    def test_cached_single_payment_requires_current_unique_proof(self):
        text = "甲公司于2026年3月1日支付回单编号A-101的货款人民币1200元。"
        other = text.replace("A-101", "A-102")
        blocks = [{"id": "b1", "kind": "fact", "text": text}, {"id": "b2", "kind": "fact", "text": other}]
        path = Path(self.enterContext(TemporaryDirectory())) / "case.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            initialize(db)
            add_evidence(db, [Evidence("bank.docx", str(i), (), text if i == 0 else f"原件第{i}项")
                              for i in range(12)])
            store_provenance(db, {"case_id": "case", "snapshot_id": "app-1"},
                             {"bank.docx": ("doc", "1", "f" * 64)})
        scope, documents = source_catalog(path)
        rows = [candidate({"case_id": "case", "path": "bank.docx", "document_id": "doc", "document_version": "1",
                           "location": {"position": str(i), "pages": []},
                           "text": text if i == 0 else f"原件第{i}项"}, documents, "case") for i in range(12)]
        cached = {text: rows[:1], other: rows[1:11]}
        with patch("document_review.association.cached_candidates", return_value=cached), \
                patch("document_review.association.retrieve_candidates") as retrieve:
            attach_evidence(blocks, path, scope, documents, 1, None, None, cache_only=True,
                            previous_connections={"scope": scope}, payment_matches={text: rows[:1]})
            self.assertEqual([len(row["checks"][0]["evidence_ids"]) for row in blocks], [1, 10])
            for proof in ({}, {text: rows[1:2]}):
                with self.assertRaises(PreparationCacheMiss):
                    attach_evidence(blocks, path, scope, documents, 1, None, None, cache_only=True,
                                    previous_connections={"scope": scope}, payment_matches=proof)
            cached[other] = rows[1:10]
            with self.assertRaises(PreparationCacheMiss):
                attach_evidence(blocks, path, scope, documents, 1, None, None, cache_only=True,
                                previous_connections={"scope": scope}, payment_matches={text: rows[:1]})
            retrieve.assert_not_called()

    def test_desktop_adaptive_ordinary_budget_preserves_simple_query_and_expands_complex_query(self):
        simple = "双方已经签订设备合同。"
        complex_text = "双方签订设备采购合同，约定总价10000元，已支付5000元，尚欠货款5000元。"
        blocks = [{"id": "simple", "kind": "fact", "text": simple},
                  {"id": "complex", "kind": "fact", "text": complex_text}]
        scope = {"case_id": "scope-1", "snapshot_id": "snap-1", "index_generation": "generation"}
        documents = {"source.pdf": {"document_id": "doc", "document_version": "1"}}
        rows = [candidate({"case_id": scope["case_id"], "path": "source.pdf",
                           "document_id": "doc", "document_version": "1", "text": f"原件第{n}项",
                           "location": {"position": f"第 {n} 页", "pages": [n]}}, documents, scope["case_id"])
                for n in range(1, 11)]
        old = {simple: rows[:5], complex_text: rows[:5]}
        # 旧的固定五条结果不能阻止复杂原段补检到十条。
        with patch("document_review.association.cached_candidates", return_value=old), \
                patch("document_review.association.retrieve_candidates", return_value={simple: rows, complex_text: rows}) as retrieve:
            initial = attach_evidence(blocks, Path("unused.sqlite"), scope, documents, 1, None, {})
        self.assertEqual(retrieve.call_args.args[5], 10)
        self.assertEqual([len(block["checks"][0]["evidence_ids"]) for block in blocks], [5, 10])
        self.assertEqual([len(block["initial_evidence_ids"]) for block in blocks], [5, 10])
        self.assertEqual(len(initial), 10)
        with patch("document_review.association.retrieve_candidates", return_value={simple: rows, complex_text: rows}):
            attach_evidence(blocks, Path("unused.sqlite"), scope, documents, 1, 5, {})
        self.assertEqual([len(block["checks"][0]["evidence_ids"]) for block in blocks], [5, 5])

    def test_adaptive_expansion_does_not_take_later_blocks_base_catalog_budget(self):
        complex_text = "双方签订购销合同，约定总价10000元，已支付5000元，尚欠货款5000元。"
        simple = "货物已经交付。"
        blocks = [{"id": "first", "kind": "fact", "text": complex_text},
                  {"id": "later", "kind": "fact", "text": simple}]
        scope = {"case_id": "scope-1", "snapshot_id": "snap-1", "index_generation": "generation"}
        documents = {"source.pdf": {"document_id": "doc", "document_version": "1"}}
        rows = [candidate({"case_id": scope["case_id"], "path": "source.pdf",
                           "document_id": "doc", "document_version": "1", "text": f"原件第{n}项",
                           "location": {"position": f"第 {n} 页", "pages": [n]}}, documents, scope["case_id"])
                for n in range(1, 16)]
        with patch("document_review.association.MAX_CATALOG", 10), \
                patch("document_review.association.retrieve_candidates", return_value={complex_text: rows[:10], simple: rows[10:]}):
            initial = attach_evidence(blocks, Path("unused.sqlite"), scope, documents, 1, None, {})
        self.assertEqual([len(block["initial_evidence_ids"]) for block in blocks], [5, 5])
        self.assertEqual([block["initial_evidence_omitted"] for block in blocks], [5, 0])
        self.assertEqual({row["evidence_id"] for row in initial}, {row["evidence_id"] for row in rows[:5]+rows[10:]})

    def test_adaptive_expansion_keeps_new_anchored_material_and_discards_unrelated_tail(self):
        query = "合同编号HT-01，工程合同暂定价款10000元，主体工程结算15000元、增项结算2000元。"
        texts = ["合同编号HT-01，工程合同暂定价款10000元，主体工程结算15000元，增项结算2000元。",
                 "工程相关材料。", "施工人员名单。", "项目报批。", "验收准备。",
                 "增项结算2000元的签字单。", "合同编号HT-02，主体工程结算15000元。", "会议签到名单。",
                 "诉讼代理人授权。", "施工工人培训通知。"]
        scope = {"case_id": "case", "snapshot_id": "snap", "index_generation": "v1"}
        documents = {"source.pdf": {"document_id": "doc", "document_version": "1"}}
        rows = [candidate({"case_id": scope["case_id"], "path": "source.pdf", "document_id": "doc",
                           "document_version": "1", "text": text,
                           "location": {"position": str(n), "pages": [n]}}, documents, scope["case_id"])
                for n, text in enumerate(texts, 1)]
        blocks = [{"id": "b1", "kind": "fact", "text": query}]
        with patch("document_review.association.retrieve_candidates", return_value={query: rows}):
            actual = attach_evidence(blocks, Path("unused.sqlite"), scope, documents, 1, None, {})
        self.assertEqual(actual, rows[:6])
        with patch("document_review.association.retrieve_candidates", return_value={query: rows}):
            fixed = attach_evidence(blocks, Path("unused.sqlite"), scope, documents, 1, 10, {})
        self.assertEqual(fixed, rows)

    def test_expanded_quote_is_revalidated_by_current_index(self):
        class Encoder:
            fingerprint = "citation-test"

            def encode(self, texts, *, query=False):
                return [array("f", [1, 0]) for _ in texts]

        path = Path(self.enterContext(TemporaryDirectory())) / "case.sqlite"
        encoder = Encoder()
        with closing(sqlite3.connect(path)) as db, db:
            initialize(db, version=STRUCTURED_INDEX_VERSION)
            add_evidence(db, [(Evidence("source.pdf", "第 1 页 · #/texts/0", (1,), "项目合同签订。"), Record("record-a", "")),
                              (Evidence("source.pdf", "第 1 页 · #/texts/1", (1,), "项目货款已支付。"), Record("record-b", ""))], structured=True)
            neural.add_vectors(db, encoder)
            rag.build_projection(db, encoder)
            store_provenance(db, {"case_id": "scope-1", "snapshot_id": "snap-1"}, {"source.pdf": ("source-1", "v1", "f" * 64)})
        scope, documents = source_catalog(path)
        result = search_document_index(path, "项目合同签订，项目货款已支付。", 5, {})
        ref = candidate(result["results"][0], documents, scope["case_id"])
        self.assertEqual(ref["text"], "项目合同签订。\n项目货款已支付。")
        key = ref["evidence_id"]
        self.assertEqual(indexed_evidence(path, scope, documents, {key}, 1)[key], ref)
        self.assertEqual(current_sources(path, scope, [ref])[key], {"evidence": ref, "structure": {}})
        blocks = [{"id": "b1", "kind": "fact", "text": "项目合同签订，项目货款已支付。"}]
        initial = attach_evidence(blocks, path, scope, documents, 1, 5, {})
        self.assertIn(key, blocks[0]["initial_evidence_ids"])
        self.assertIn(ref, initial)

    def test_association_sends_original_text_once_without_identifier_filter(self):
        text = '被告否认“5000元止损线”，流水号0612-0831。' + '原文内容。' * 120
        blocks = [{"id": name, "kind": "fact", "text": text} for name in ("b1", "b2")]
        scope = {"case_id": "scope-1", "snapshot_id": "snap-1", "index_generation": "generation"}
        documents = {"source.pdf": {"document_id": "doc", "document_version": "1"}}
        result = {"scope": scope, "results": [{"case_id": scope["case_id"], "path": "source.pdf",
                  "document_id": "doc", "document_version": "1", "text": "双方聊天原文。",
                  "location": {"position": "第 1 页", "pages": [1]}}]}
        with patch("document_review.association.search_document_index", return_value=result) as retrieve:
            initial = attach_evidence(blocks, Path("unused.sqlite"), scope, documents, 1, 5, {})
        retrieve.assert_called_once_with(Path("unused.sqlite"), text, 5, {})
        self.assertGreater(len(text), 512)
        self.assertEqual(len(initial), 1)
        for block in blocks:
            check, = block["checks"]
            self.assertEqual((check["query"], check["quote"], check["status"]), (text, text, "candidates"))
            self.assertEqual(block["initial_evidence_ids"], [initial[0]["evidence_id"]])

    def test_reads_exact_scope_position_and_structure(self):
        index = Path(self.enterContext(TemporaryDirectory())) / "case.sqlite"
        body = "合同号A-001\t100.00元"
        row = Evidence("source.docx", "#/tables/0/row/1", (), body)
        with closing(sqlite3.connect(index)) as db, db:
            initialize(db, version=STRUCTURED_INDEX_VERSION)
            add_evidence(db, [(row, Record("record-a", "货款", "table", (Cell(1, "金额", body.index("100.00元"), len(body)),)))], structured=True)
            store_provenance(db, {"case_id": "scope-1", "snapshot_id": "snap-1"},
                             {"source.docx": ("source-1", "v1", "f" * 64)})
        scope, documents = source_catalog(index)
        # 通过与普通搜索相同的候选身份构建路径得到实际证据 ID。
        ref = candidate({"case_id": scope["case_id"], "path": row.source, "document_id": "source-1", "document_version": "v1",
                         "location": {"position": row.position, "pages": []}, "text": body}, documents, scope["case_id"])
        key = ref["evidence_id"]
        self.assertIn(key, indexed_evidence(index, scope, documents, {key}, 1))
        self.assertEqual(current_sources(index, scope, [ref | {"document_version": "stale"}]), {})
        found = current_sources(index, scope, [ref, ref])
        self.assertEqual(list(found), [key])
        self.assertEqual(found[key]["evidence"]["text"], body)
        self.assertEqual(found[key]["structure"]["record"]["record_key"], "record-a")
        cell, = found[key]["structure"]["cells"]
        self.assertEqual(cell["quote"], "100.00元")
        self.assertEqual(cell["quote"], body[cell["start"]:cell["end"]])
        with self.assertRaisesRegex(ValueError, "索引代次"):
            current_sources(index, scope | {"index_generation": "stale"}, [ref])
