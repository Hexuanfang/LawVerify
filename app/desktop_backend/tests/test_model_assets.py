import hashlib
import json
import os
from contextlib import closing
from pathlib import Path
import runpy
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import unittest
from unittest.mock import patch

from desktop_backend import model_assets
from desktop_backend.files import RequestError


class ModelAssetsTest(unittest.TestCase):
    def test_stage_only_inference_files(self):
        script = Path(__file__).resolve().parents[3] / "scripts/desktop/stage-model-assets.py"
        stage = runpy.run_path(str(script))["stage"]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            expected = {f"retrieval/models/{model}/{file}"
                        for model in ("e5", "rerank") for file in ("model.onnx", "tokenizer.json")}
            for name in expected | {"retrieval/models/本地模型来源.md",
                                    "parsing/docling-cpu/models/RapidOcr/old.onnx"}:
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name, encoding="utf8")
            manifest = root / "manifest.json"
            stage(source, root / "release", manifest)
            entries = json.loads(manifest.read_text())["files"]
            self.assertEqual({entry["path"] for entry in entries}, expected)
            self.assertEqual(len(list((root / "release").glob("*/*"))), 4)

    def test_empty_index_uses_prepared_model_root(self):
        from document_review.desktop import build_empty
        from retrieval.doclingrag.neural import Encoder

        with TemporaryDirectory() as directory:
            root = Path(directory)
            model = root / "retrieval/models/e5"
            model.mkdir(parents=True)
            for name in ("model.onnx", "tokenizer.json"):
                (model / name).write_bytes(name.encode())
            work = root / "review"
            with patch.dict(os.environ, {"LAWVERIFY_MODEL_ROOT": str(root)}):
                build_empty(work, {"case_id": "case", "snapshot_id": "snapshot"}, root)
            with closing(sqlite3.connect(work / "index.sqlite")) as db:
                self.assertEqual(db.execute("SELECT fingerprint FROM e5_meta").fetchone()[0],
                                 Encoder(model).fingerprint)

    def test_download_resume_reuse_and_checksum(self):
        body = b"model" * 300000
        digest = hashlib.sha256(body).hexdigest()
        requested = []
        corrupt = False

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requested.append(self.headers.get("Range"))
                start, end = map(int, self.headers["Range"][6:].split("-"))
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
                self.send_header("Content-Length", str(end - start + 1))
                self.end_headers()
                if len(requested) == 1:
                    self.wfile.write(body[:500000])
                    self.close_connection = True
                    return
                self.wfile.write((b"!" + body[1:] if corrupt else body)[start:end + 1])

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with TemporaryDirectory() as directory:
                root = Path(directory)
                cache = root / "cache"
                manifest = root / "manifest.json"
                entry = {"path": "retrieval/models/e5/model.onnx", "size": len(body), "sha256": digest}
                manifest.write_text(json.dumps({"schemaVersion": 1, "files": [entry]}))
                with patch.object(model_assets, "ROOT", root), patch.object(model_assets, "MANIFEST", manifest), patch.dict(os.environ, {
                    "LAWVERIFY_MODEL_CACHE_DIR": str(cache),
                    "LAWVERIFY_ACCOUNT_URL": f"http://127.0.0.1:{server.server_port}",
                }):
                    with self.assertRaises(RequestError):
                        model_assets.require_models()
                    progress = []
                    model_assets.prepare_models(progress.append)
                    self.assertEqual(progress[-1]["state"], "error")
                    self.assertEqual((cache / "objects" / f"{digest}.part").stat().st_size, 500000)
                    model_assets.prepare_models(progress.append)
                    self.assertEqual(progress[-1]["state"], "ready")
                    self.assertEqual(requested, [f"bytes=0-{len(body)-1}", f"bytes=500000-{len(body)-1}"])
                    model_assets.require_models()
                    model_assets.prepare_models(progress.append)
                    self.assertEqual(len(requested), 2)
                    # A new manifest naming a different path can reuse the same content.
                    entry["path"] = "retrieval/models/rerank/model.onnx"
                    manifest.write_text(json.dumps({"schemaVersion": 1, "files": [entry]}))
                    model_assets.prepare_models(progress.append)
                    self.assertEqual(progress[-1]["state"], "ready")
                    self.assertEqual(len(requested), 2)
                    # A new digest served with wrong bytes may never become ready.
                    entry["sha256"] = "a" * 64
                    manifest.write_text(json.dumps({"schemaVersion": 1, "files": [entry]}))
                    corrupt = True
                    model_assets.prepare_models(progress.append)
                    self.assertEqual(progress[-1]["state"], "error")
                    with self.assertRaises(RequestError):
                        model_assets.require_models()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_bundled_or_legacy_runtime(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / "manifest.json"
            progress = []
            with patch.object(model_assets, "MANIFEST", manifest):
                model_assets.prepare_models(progress.append)
                self.assertEqual(progress[-1]["state"], "ready")
            legacy = root / "retrieval/models/e5/model.onnx"
            legacy.parent.mkdir(parents=True)
            legacy.write_bytes(b"legacy-model")
            entry = {"path": "retrieval/models/e5/model.onnx", "size": legacy.stat().st_size,
                     "sha256": hashlib.sha256(legacy.read_bytes()).hexdigest()}
            manifest.write_text(json.dumps({"schemaVersion": 1, "files": [entry]}))
            with patch.object(model_assets, "ROOT", root), patch.object(model_assets, "MANIFEST", manifest), patch.dict(os.environ, {
                "LAWVERIFY_MODEL_CACHE_DIR": str(root / "cache"),
                "LAWVERIFY_ACCOUNT_URL": "http://127.0.0.1:1",
            }):
                model_assets.prepare_models(progress.append)
                self.assertEqual(progress[-1]["state"], "ready")
                model_assets.require_models()
