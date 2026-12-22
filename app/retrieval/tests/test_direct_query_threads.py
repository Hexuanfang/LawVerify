import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from doclingrag.__main__ import _query_models
from doclingrag.http_search import create_server
from doclingrag.index import INDEX_VERSION, STRUCTURED_INDEX_VERSION, Evidence, add_evidence, initialize
from doclingrag.provenance import store_provenance


class DirectQueryThreadsTests(unittest.TestCase):
    def test_direct_query_uses_one_encoder_thread_and_keeps_reranker_two(self):
        from doclingrag.neural import bundled_models
        models=bundled_models(direct_query=True)
        self.assertEqual(models['encoder'].threads,1)
        self.assertEqual(models['reranker'].threads,2)
        self.assertEqual(bundled_models(threads=4)['encoder'].threads,4)

    def test_structured_cli_uses_direct_query_and_keeps_no_reranking(self):
        with closing(sqlite3.connect(':memory:')) as db:
            initialize(db,version=STRUCTURED_INDEX_VERSION)
            encoder, reranker = object(), object()
            with patch('doclingrag.neural.bundled_models',return_value={'encoder':encoder,'reranker':reranker}) as factory:
                self.assertEqual(_query_models(db),{'encoder':encoder,'reranker':None})
                factory.assert_called_once_with(direct_query=True)

    def test_legacy_cli_keeps_existing_adaptive_models(self):
        with closing(sqlite3.connect(':memory:')) as db:
            initialize(db,version=INDEX_VERSION)
            models={'encoder':object(),'reranker':object()}
            with patch('doclingrag.neural.bundled_models',return_value=models) as factory:
                self.assertEqual(_query_models(db),models)
                factory.assert_called_once_with()

    def test_http_structured_default_only_sets_encoder_thread_budget(self):
        token='test-'+'a'*28
        for version in (STRUCTURED_INDEX_VERSION,INDEX_VERSION):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as directory:
                index=Path(directory)/'case.sqlite'
                with closing(sqlite3.connect(index)) as db, db:
                    initialize(db,version=version)
                    add_evidence(db,[Evidence('source.docx','#/texts/0',(),'甲向乙付款500元。')])
                    store_provenance(db,{'case_id':'synthetic','snapshot_id':'draft'},{'source.docx':('doc','v1','a'*64)})
                models={'encoder':object(),'reranker':object()}
                with patch('doclingrag.neural.bundled_models',return_value=models) as factory:
                    with create_server(index,token,0):pass
                    if version==STRUCTURED_INDEX_VERSION:factory.assert_called_once_with(direct_query=True)
                    else:factory.assert_called_once_with()
                with patch('doclingrag.neural.bundled_models') as factory:
                    with create_server(index,token,0,models={}):pass
                    factory.assert_not_called()
