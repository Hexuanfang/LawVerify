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
