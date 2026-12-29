import json
import os
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from uuid import UUID

from parsing.adapter.glm_ocr import Crop, GlmOcr


class GatewayOCRTests(unittest.TestCase):
    def test_preflight_rejection_does_not_create_an_unknown_ocr_receipt(self):
        from desktop_backend.task_cost import DispatchError

        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                "LAWVERIFY_DESKTOP_GATEWAY": "1", "LAWVERIFY_CLOUD_URL": "https://gateway.invalid"}), \
                patch("desktop_backend.task_cost.paid_request", side_effect=DispatchError("MODEL_REQUEST_UNCONFIRMED")), \
                patch("parsing.adapter.glm_ocr.build_opener") as opener:
            result = GlmOcr("account-token", Path(folder)).request_document(
                Crop(1, (0., 0., 1., 1.), b"%PDF-synthetic", "application/pdf", 100, 200),
                expected_pages=2, source_sha256="b" * 64, authorized=True)
            self.assertEqual(result["status"], "not_sent")
            self.assertIsNone(result["request_id"])
            self.assertEqual(list(Path(folder).iterdir()), [])
            opener.assert_not_called()

    def test_full_document_uses_versioned_gateway_and_one_request_for_multiple_pages(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, self.headers["Authorization"], self.headers["X-Ai-Request-Id"], body))
                response = json.dumps({"layout_details": [[], []], "data_info": {"num_pages": 2, "pages": [{}, {}]}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

            def log_message(self, *_):
                pass

        with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {"LAWVERIFY_DESKTOP_GATEWAY": "1",
                                             "LAWVERIFY_CLOUD_URL": f"http://127.0.0.1:{server.server_port}"}):
                    result = GlmOcr("account-token", Path(folder)).request_document(
                        Crop(1, (0., 0., 1., 1.), b"%PDF-synthetic", "application/pdf", 100, 200),
                        expected_pages=2, source_sha256="b" * 64, authorized=True)
            finally:
                server.shutdown()
                thread.join()
        (path, token, request_id, body), = calls
        self.assertEqual(path, "/api/ai/ocr/document-parsing")
        self.assertEqual(token, "Bearer account-token")
        self.assertEqual(body["expectedPages"], 2)
        self.assertTrue(body["file"].startswith("data:application/pdf;base64,"))
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["page_count"], 2)
        self.assertEqual(result["gateway_request_id"], request_id)

    def test_region_is_sent_to_account_gateway_and_receipt_is_bound_to_request(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, self.headers["Authorization"], self.headers["X-Ai-Request-Id"], body))
                response = json.dumps({"layout_details": [[]], "data_info": {"pages": [{}]}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

            def log_message(self, *_):
                pass

        with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {"LAWVERIFY_DESKTOP_GATEWAY": "1",
                                             "LAWVERIFY_CLOUD_URL": f"http://127.0.0.1:{server.server_port}"}):
                    result = GlmOcr("account-token", Path(folder)).request(
                        Crop(1, (0., 0., 1., 1.), b"synthetic-image", "image/png", 1, 1),
                        source_sha256="a" * 64, authorized=True)
            finally:
                server.shutdown()
                thread.join()
            (path, token, request_id, body), = calls
            self.assertEqual(path, "/api/ai/ocr/layout-parsing")
            self.assertEqual(token, "Bearer account-token")
            self.assertEqual(set(body), {"file"})
            self.assertEqual(result["status"], "success")
            self.assertEqual(result["gateway_request_id"], request_id)
            self.assertEqual(result["request_id"], "hybrid-" + UUID(request_id).hex)
