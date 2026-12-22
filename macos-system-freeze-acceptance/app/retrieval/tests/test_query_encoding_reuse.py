import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

import numpy as np

from doclingrag import rag
from doclingrag.index import Evidence, add_evidence, initialize
from doclingrag.neural import add_vectors


class CountingEncoder:
    fingerprint = "query-reuse-test"

    def __init__(self):
        self.calls = []

    def encode(self, texts, *, query=False):
        self.calls.append((tuple(texts), query))
        # 允许批次位置影响输出，以防止将不同批次误拼成相同查询。
        return np.asarray([(len(text) + position, len(texts))
                           for position, text in enumerate(texts)], dtype="<f4")


class QueryEncodingReuseTests(unittest.TestCase):
    def test_only_identical_ordered_small_query_batches_are_reused(self):
        encoder = CountingEncoder()
        cached = rag._DocumentQueryEncoder(encoder)
        first = cached.encode(["甲", "乙"], query=True)
        np.testing.assert_array_equal(cached.encode(["甲", "乙"], query=True), first)
        cached.encode(["乙", "甲"], query=True)
        cached.encode(["甲"], query=True)
        cached.encode(["甲", "乙"])
        cached.encode(["甲", "乙"])
        large = [str(i) for i in range(33)]
        cached.encode(large, query=True)
        cached.encode(large, query=True)
        self.assertEqual(len(encoder.calls), 7)
        self.assertEqual(encoder.calls[1], (("乙", "甲"), True))
        self.assertEqual(encoder.calls[-2:], [(tuple(large), True)] * 2)

    def test_cache_is_bounded_and_scoped_to_one_document_search(self):
        encoder = CountingEncoder()
        cache = rag._DocumentQueryEncoder(encoder)
        for i in range(1025):
            cache.encode([str(i)], query=True)
        cache.encode(["0"], query=True)
        self.assertEqual(len(encoder.calls), 1026)
        rag._DocumentQueryEncoder(encoder).encode(["0"], query=True)
        self.assertEqual(len(encoder.calls), 1027)

    def test_actual_batch_search_matches_uncached_recall(self):
        encoder = CountingEncoder()
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            initialize(db)
            add_evidence(db, [Evidence("合同.txt", "第 1 页", (1,), "合同金额为100元。"),
                              Evidence("回单.txt", "第 1 页", (1,), "合同货款已经支付。")])
            add_vectors(db, encoder)
            queries = ["合同货款已经支付。", "合同金额为100元。", "合同货款已经支付。"]
            encoder.calls.clear()
            with patch.object(rag, "_DocumentQueryEncoder", side_effect=lambda value: value):
                prior = rag.search_documents(db, queries, 5, None, encoder, None)
            prior_count = len(encoder.calls)
            encoder.calls.clear()
            result = rag.search_documents(db, queries, 5, None, encoder, None)
            self.assertEqual(result, prior)
            self.assertLess(len(encoder.calls), prior_count)
            previous_count = len(encoder.calls)
            self.assertEqual(rag.search_documents(db, queries, 5, None, encoder, None), result)
            self.assertEqual(len(encoder.calls), 2 * previous_count)
