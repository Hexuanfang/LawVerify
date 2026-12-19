from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from doclingrag.build import build_index
from doclingrag.http_search import create_server
from doclingrag.index import Evidence, add_evidence, initialize
from doclingrag.provenance import store_provenance


class VersionedSearchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.scope = {"case_id": "synthetic-case", "snapshot_id": "draft-1"}
        self.material = "receipt.docx"
        self.text = "2025年5月12日支付B-420设备货款8000元。"
        self.token = "test-" + "a" * 28

    def fixture_index(self, name, version=None):
        index = self.root / f"{name}.sqlite"
        with closing(sqlite3.connect(index)) as db, db:
            initialize(db)
            add_evidence(db, [Evidence(self.material, "#/texts/0", (), self.text)])
            if version:
                store_provenance(db, self.scope, {self.material: ("receipt-id", version, "a" * 64)})
        return index

    def start_search(self, index):
        server = self.enterContext(create_server(index, self.token, 0, models={}))
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(server.shutdown)
        return server.server_port

    def request(self, port, query, token=None):
        with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as client:
            body = json.dumps({"query": query, "top_k": 3})
            client.request("POST", "/search", body, headers={
                "Authorization": "Bearer " + (self.token if token is None else token),
                "Content-Type": "application/json",
            })
            reply = client.getresponse()
            return reply.status, json.loads(reply.read())

    def test_real_http_publishes_version_location_and_empty_scope(self):
        port = self.start_search(self.fixture_index("first", "v1"))
        status, first = self.request(port, "B-420")
        self.assertEqual(status, 200)
        self.assertEqual(first["scope"]["case_id"], self.scope["case_id"])
        self.assertEqual(first["scope"]["snapshot_id"], self.scope["snapshot_id"])
        self.assertEqual(first["results"], [{
            "case_id": self.scope["case_id"], "document_id": "receipt-id", "document_version": "v1",
            "path": self.material, "text": self.text, "location": {"position": "#/texts/0", "pages": []},
        }])
        self.assertEqual(self.request(port, "X-900"), (200, {"scope": first["scope"], "results": []}))
        self.assertEqual(self.request(port, "B-420", token="wrong"), (401, {"error": "UNAUTHORIZED"}))
        other_port = self.start_search(self.fixture_index("second", "v2"))
        _, second = self.request(other_port, "B-420")
        self.assertNotEqual(second["scope"]["index_generation"], first["scope"]["index_generation"])
        self.assertEqual(second["results"][0]["document_version"], "v2")

    def test_legacy_index_refuses_http_service(self):
        with self.assertRaisesRegex(ValueError, "--manifest"):
            create_server(self.fixture_index("legacy"), self.token, 0, models={})

    def test_bad_digest_and_extra_document_stop_before_publish(self):
        corpus = self.root / "materials"
        corpus.mkdir()
        material = corpus / self.material
        material.write_bytes(b"contents")
        index = self.root / "new.sqlite"
        manifest = self.root / "manifest.json"
        documents = [{"path": self.material, "document_id": "receipt-id",
                      "document_version": "v1", "sha256": "a" * 64}]
        manifest.write_text(json.dumps(self.scope | {"documents": documents}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "哈希"):
            build_index(corpus, index, 4, manifest=manifest)
        self.assertFalse(index.exists())
        documents[0]["sha256"] = sha256(material.read_bytes()).hexdigest()
        (corpus / "extra.docx").write_bytes(b"another")
        manifest.write_text(json.dumps(self.scope | {"documents": documents}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "实际入库"):
            build_index(corpus, index, 4, manifest=manifest)
        self.assertFalse(index.exists())

    def test_pending_pdf_preserves_text_and_empty_pending_pdf_does_not_block(self):
        corpus = self.root / "pending"
        corpus.mkdir()
        readable = corpus / "readable.pdf"
        empty = corpus / "empty.pdf"
        for source in (readable, empty):
            source.write_bytes(b"test pdf")
        conversion = SimpleNamespace(document=object())
        pending = SimpleNamespace(status="needs_review", pending=[{"page": 1}], conversion=conversion)
        with patch("doclingrag.parsing.cache.parse_cached_visual", return_value=pending), \
                patch("doclingrag.parsing.evidence.extract_conversion",
                      side_effect=lambda result, path, relative, **kwargs: iter([
                          Evidence(relative, "第 1 页 · #/texts/0", (1,), self.text)
                      ] if path == readable else [])), \
                patch("doclingrag.neural.Encoder"), patch("doclingrag.neural.add_vectors"):
            output = self.root / "pending.sqlite"
            self.assertEqual(build_index(corpus, output, 4), (2, 1))
        with closing(sqlite3.connect(output)) as db:
            self.assertEqual(db.execute("SELECT source, body FROM evidence").fetchall(),
                             [("readable.pdf", self.text)])

    def test_build_reports_actual_pdf_pages_and_keeps_material_progress(self):
        corpus = self.root / "paged"
        corpus.mkdir()
        for name in ("a.pdf", "b.pdf", "cached.pdf"):
            (corpus / name).write_bytes(b"test pdf")
        totals = {"a.pdf": 3, "b.pdf": 2}
        result = SimpleNamespace(document=object())
        parsed = SimpleNamespace(status="ready", pending=[], conversion=result)

        def convert(path, *, progress_callback, **_):
            total = totals[path.name]
            for completed in range(1, total + 1):
                progress_callback(SimpleNamespace(kind="page_completed", page_no=total-completed+1,
                                                  completed_pages=completed, total_pages=total))
            return result

        def get_cached(path, digest, convert, audit, **_):
            if path.name != "cached.pdf":
                convert()
            return parsed

        with patch("pypdfium2.PdfDocument") as pdf, \
                patch("doclingrag.parsing.engine.make_converter") as converter, \
                patch("doclingrag.parsing.cache.parse_cached_visual", side_effect=get_cached), \
                patch("doclingrag.parsing.evidence.extract_conversion",
                      side_effect=lambda result, path, relative, **kwargs: iter([
                          Evidence(relative, "第 1 页", (1,), self.text)
                      ])), patch("doclingrag.neural.Encoder"), patch("doclingrag.neural.add_vectors"):
            pdf.return_value.__len__.side_effect = [3, 2]
            converter.return_value.convert.side_effect = convert
            rows = []
            self.assertEqual(build_index(corpus, self.root / "paged.sqlite", 4,
                                         progress=lambda *event: rows.append(event)), (3, 3))
        self.assertEqual(rows, [
            ("index_materials", 0, 3),
            ("index_material_pages", 0, 3), ("index_material_pages", 1, 3),
            ("index_material_pages", 2, 3), ("index_material_pages", 3, 3),
            ("index_materials", 1, 3),
            ("index_material_pages", 0, 2), ("index_material_pages", 1, 2), ("index_material_pages", 2, 2),
            ("index_materials", 2, 3), ("index_materials", 3, 3), ("index_vectors", 0, 0),
        ])
        self.assertEqual(pdf.call_count, 2)
