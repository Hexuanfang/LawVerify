import json
import sqlite3
import unittest
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from doclingrag import rag
from doclingrag.build import build_index
from doclingrag.evidence_v2 import Record
from doclingrag.http_search import search_document_index
from doclingrag.index import STRUCTURED_INDEX_VERSION, Evidence, add_evidence, initialize, open_index, search, search_document
from doclingrag.neural import add_vectors, bundled_models
from doclingrag.rag_allocation import support_swaps
from doclingrag.rag_rank import prepare_views, score_pairs


class FixtureEncoder:
    fingerprint = "rag-test-encoder"

    def encode(self, texts, *, query=False):
        return np.tile(np.array([1, 0, 0, 0], dtype="<f4"), (len(texts), 1))


class DocumentRagTests(unittest.TestCase):
    def test_rerank_budget_preserves_whole_views_and_full_recall_pool(self):
        order = list(range(1, 61))
        candidate = {"parent": order, "parts": [{
            "views": [{"text": "完整子段"}, {"text": "第一句"}, {"text": "第二句"}],
            "view_rrf": [order, order[::-1], order],
        }]}
        rows = {str(key): {"context": f"证据{key}"} for key in order}
        pairs = {}
        views = prepare_views(candidate, rows, pairs)["views"]
        self.assertEqual([len(view["entries"]) for view in views], [40, 20, 20])
        self.assertEqual([entry["candidate"] for entry in views[1]["entries"]], order[::-1][:20])
        self.assertEqual(len(pairs), 80)
        self.assertEqual(candidate["parent"], list(range(1, 61)))

    def test_parallel_rerank_preserves_exact_batch_scores(self):
        from doclingrag.neural import Reranker, MODEL_DIR

        pairs = [(f"交易记录{i}号", f"项目{i}付款金额为{i * 10}元。") for i in range(256)]
        serial, parallel = dict.fromkeys(pairs), dict.fromkeys(pairs)
        model = Reranker(MODEL_DIR / "rerank", threads=2, batch_workers=2)
        score_pairs(model, serial)
        score_pairs(model, parallel, parallel=True)
        self.assertEqual(serial, parallel)

    def test_new_build_uses_projection_and_preserves_native_citations(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        corpus = root / "corpus"
        corpus.mkdir()
        source = corpus / "交易.pdf"
        source.write_bytes(b"fixture projection")
        manifest = root / "manifest.json"
        manifest.write_text(json.dumps({"case_id": "case", "snapshot_id": "snapshot", "documents": [
            {"path": source.name, "document_id": "doc", "document_version": "1", "sha256": sha256(source.read_bytes()).hexdigest()}
        ]}), encoding="utf8")
        native = [
            (Evidence(source.name, "第 1 页 · #/texts/0", (1,), "项目乙的原始交易说明。"), Record("record-a", "")),
            (Evidence(source.name, "第 1 页 · #/tables/0 · 表内第 1 行", (1,), "买入价格\t0.875"), Record("table/0", "", "table")),
            (Evidence(source.name, "第 1 页 · #/tables/0 · 表内第 2 行", (1,), "卖出价格\t0.220"), Record("table/1", "", "table")),
            (Evidence(source.name, "第 2 页 · #/texts/1", (2,), "另一页无关文字。"), Record("record-b", "")),
            (Evidence(source.name, "第 3 页 · #/texts/2", (3,), "原文" * 90 + "。"), Record("record-c", "")),
        ]
        output = root / "index.sqlite"
        encoder = FixtureEncoder()
        with patch("doclingrag.neural.Encoder", return_value=encoder):
            self.assertEqual(build_index(corpus, output, 4, version=STRUCTURED_INDEX_VERSION,
                                         manifest=manifest, projected_sources={source.name: native}), (1, 5))
        with open_index(output) as db:
            self.assertTrue(rag.available(db))
            self.assertEqual(db.execute("SELECT count(*) FROM evidence").fetchone()[0], 5)
            projected = db.execute("SELECT body,quote,pages FROM rag_fragment ORDER BY id").fetchall()
            self.assertTrue(all(len(row["body"]) <= 180 for row in projected))
            self.assertTrue(all(len(row["quote"]) <= 360 for row in projected))
            self.assertTrue(all("另一页" not in row["quote"] for row in projected if row["pages"] == "[1]"))
            candidate = rag.candidate_ids(db, "项目乙买入价格0.875，卖出价格0.220。", encoder, source.name)
            self.assertGreater(len(candidate["parent"]), len(candidate["dedup"]))
        result = search_document_index(output, "项目乙买入价格0.875，卖出价格0.220。", 5, {"encoder": encoder})
        quote = next(r for r in result["results"] if "0.875" in r["text"] and "0.220" in r["text"])
        self.assertEqual(quote["location"]["pages"], [1])
        self.assertIn("#/tables/0", quote["location"]["position"])
        self.assertEqual(quote["text"], "\n".join(row.text for row, _ in native[:3]))
        with open_index(output) as db:
            rows = list(rag.citation_rows(db, source.name, quote["location"]["position"]))
            self.assertIn(quote["text"], [row["body"] for row in rows])
        self.assertEqual(search_document_index(output, "。！？", 5, {"encoder": encoder})["results"], [])

    def test_adaptive_budget_is_based_on_union(self):
        self.assertEqual(rag._budget(list(range(120)), list(range(48, 168))), 80)
        self.assertEqual(rag._budget(list(range(120)), list(range(20, 140))), 40)
        self.assertEqual(rag._distinct([1, 2, 3], {1: "same", 2: "same", 3: "different"}), [1, 3])

    def test_legacy_index_accepts_unmodified_long_document_query(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db)
            evidence = Evidence("材料.pdf", "第 1 页", (1,), "原告曾支付设备货款5000元。")
            add_evidence(db, [evidence])
            query = '被告否认“设备货款5000元”已支付。' + "原文内容。" * 120
            self.assertGreater(len(query), 512)
            result = search_document(db, query)
            self.assertEqual(result.matches, [evidence])

    def test_transaction_queries_exclude_unrelated_procedure_sources(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db)
            agency = Evidence("委托代理合同.docx", "第 1 段", (), "本案合伙投资纠纷，代理费为5000元。")
            notice = Evidence("民事诉讼风险提示书.pdf", "第 1 页", (1,), "合伙投资损失请求赔偿有诉讼风险。")
            receipt = Evidence("证券交易流水.pdf", "第 1 页", (1,), "股票投资亏损5000元。实际交易发生后卖出。")
            add_evidence(db, [agency, notice, receipt])
            query = "股票投资亏损5000元。"
            for retrieve in (search_document, search):
                result = retrieve(db, query, 5)
                self.assertIn(receipt, result.matches)
                self.assertNotIn(agency, result.candidates)
                self.assertNotIn(notice, result.candidates)
            self.assertIn(agency, search_document(db, "本案投资纠纷的律师代理费5000元。").matches)
            self.assertIn(notice, search_document(db, "投资损失请求赔偿的诉讼风险提示。").matches)
            self.assertIn(agency, search_document(db, query, source=agency.source).matches)

    def test_batch_neural_ranking_only_reorders_frozen_candidates(self):
        models = bundled_models()
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db, version=STRUCTURED_INDEX_VERSION)
            evidence = [
                (Evidence("材料.pdf", f"第 {n} 页 · #/texts/{n}", (n,), f"项目{n}的设备付款金额为{n * 1000}元。"),
                 Record(f"record-{n}", ""))
                for n in range(1, 13)
            ]
            add_evidence(db, evidence, structured=True)
            add_vectors(db, models["encoder"])
            rag.build_projection(db, models["encoder"])
            queries = ["项目12的付款金额为12000元。", "项目3的付款金额为3000元。", "。！？"]
            results = rag.search_documents(db, queries, 5, None, **models)
            for query in queries[:2]:
                pool = rag.candidate_ids(db, query, models["encoder"])
                rows = {row["id"]: row["quote"] for row in db.execute("SELECT id,quote FROM rag_fragment")}
                self.assertEqual({item.text for item in results[query].candidates}, {rows[k] for k in pool["dedup"]})
                self.assertEqual(len(results[query].matches), 5)
                self.assertEqual(len(results[query].candidates), len(pool["dedup"]))
                self.assertEqual(results[query].matches, results[query].candidates[:5])
            self.assertEqual(results[queries[-1]].matches, [])

    def test_fact_swap_keeps_protected_positions_and_existing_support(self):
        matrix = np.zeros((11, 2))
        matrix[0, 0] = 1.
        matrix[10, 1] = 1.
        initial = list(range(10))
        selected = support_swaps(matrix, np.ones(2), initial, np.ones(11), protected=8)
        self.assertEqual(selected[:8], initial[:8])
        self.assertIn(10, selected)
        self.assertEqual(len(set(selected)), 10)
        np.testing.assert_array_equal(matrix[selected].max(axis=0), [1., 1.])


if __name__ == "__main__":
    unittest.main()
