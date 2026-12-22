import sqlite3
import unittest
from array import array
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from document_review.association import attach_evidence, candidate, indexed_evidence, source_catalog
from document_review.case_sources import current_sources
from retrieval.doclingrag.evidence_v2 import Cell, Record
from retrieval.doclingrag.index import STRUCTURED_INDEX_VERSION, Evidence, add_evidence, initialize
from retrieval.doclingrag.provenance import store_provenance
from retrieval.doclingrag import rag, neural
from retrieval.doclingrag.http_search import search_document_index


class CurrentSourcesTests(unittest.TestCase):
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
