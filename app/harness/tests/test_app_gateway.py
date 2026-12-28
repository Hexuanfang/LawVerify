import json
import os
import sys
import unittest
from contextlib import contextmanager
from io import BytesIO
from urllib.error import HTTPError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import monotonic
from unittest.mock import patch
from uuid import UUID

from evidence_harness.adapters.http import post_json
from evidence_harness.core.contracts import HarnessError
from evidence_harness.runtime.plugins import meter_scope
from evidence_harness.legal.legal_mcp import LegalMCP, PKULAW_STATUTE_HISTORY
from evidence_harness.runtime.config import Endpoint


class AppGatewayTests(unittest.TestCase):
    def test_pkulaw_only_excludes_yuandian_from_statutes_cases_and_revision_fallback(self):
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2]), *sys.path]), \
                patch.dict(os.environ, {"LAWVERIFY_DESKTOP_GATEWAY": "1", "LAWVERIFY_MCP_PROVIDERS": "pkulaw"}):
            legal = LegalMCP({"primary": "yuandian"})
            self.assertEqual(legal.order, ("pkulaw",))
            with patch.object(legal, "_attempt", return_value=("NOT_FOUND", [])) as attempt:
                legal.statute("测试法", "第一条")
                legal.search_cases("争点")
                with patch("evidence_harness.legal.legal_mcp.monotonic", return_value=100):
                    legal._case("测试案号", None, None, "reasoning", timeout=5, order=("pkulaw", "yuandian"))
                self.assertEqual(attempt.call_args[0][2], 105)
                self.assertEqual([call.args[0] for call in attempt.call_args_list], ["pkulaw"] * 3)
            with self.assertRaisesRegex(HarnessError, "NOT_CONFIGURED"):
                legal.connect("https://open.chineselaw.com/mcp", "test-token", monotonic() + 5)

    def test_only_admission_limit_retries_same_request_for_model_and_mcp(self):
        origin = "http://127.0.0.1:8788"
        endpoint = Endpoint(origin + "/api/ai/chat/completions", "LAWVERIFY_CLOUD_TOKEN", 5)
        attempts = []

        @contextmanager
        def meter(kind, request_id):
            try:
                yield
            except HarnessError as error:
                attempts.append((kind, request_id, getattr(error, "before_send", False)))
                raise
            attempts.append((kind, request_id, "completed"))

        def rejected(code):
            body = json.dumps({"error": {"code": code}}).encode()
            return HTTPError(origin, 429, "busy", {}, BytesIO(body))

        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2]), *sys.path]), \
                patch.dict(os.environ, {"LAWVERIFY_DESKTOP_GATEWAY": "1", "LAWVERIFY_CLOUD_URL": origin,
                                     "LAWVERIFY_CLOUD_TOKEN": "account-token"}), meter_scope(meter), \
                patch("evidence_harness.adapters.http.sleep") as wait:
            for kind in ("evidence_summary", "case_reference"):
                with self.subTest(kind=kind), patch("evidence_harness.adapters.http.build_opener") as opener, \
                        patch("evidence_harness.adapters.mcp.build_opener", opener):
                    attempts.clear()
                    response = opener.return_value.open.return_value.__enter__.return_value
                    response.headers.get.return_value = None
                    response.headers.get_content_type.return_value = "application/json"
                    response.read.return_value = b'{"jsonrpc":"2.0","id":1,"result":{}}'
                    send = opener.return_value.open
                    send.side_effect = [rejected("AI_CONCURRENCY_LIMIT"), send.return_value]
                    conn = LegalMCP().connect(PKULAW_STATUTE_HISTORY, "account-token", monotonic() + 5)
                    call = (lambda: post_json(endpoint, {}, 5)) if kind == "evidence_summary" else (
                        lambda: conn.transport(conn.url, conn.headers, {"id": 1, "method": "tools/call"}, conn.deadline))
                    call()
                    self.assertEqual([row[2] for row in attempts], [True, "completed"])
                    self.assertEqual(len({row[1] for row in attempts}), 1)
                    self.assertEqual(len({c.args[0].get_header("X-ai-request-id") for c in send.call_args_list}), 1)
                    self.assertEqual(attempts[0][0], kind)
                    send.reset_mock()
                    send.side_effect = rejected("OTHER_LIMIT")
                    with self.assertRaises(HarnessError):
                        call()
                    self.assertEqual(send.call_count, 1)
                    self.assertFalse(attempts[-1][2])
            self.assertEqual(wait.call_count, 2)

    def test_schema_and_specialized_mcp_use_account_gateway(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, self.headers["Authorization"], self.headers["X-Ai-Request-Id"],
                              self.headers.get("Mcp-Session-Id"), body))
                if self.path.endswith("/chat/completions"):
                    response = {"choices": [{"message": {"content": "{}"}}]}
                elif body["method"] == "initialize":
                    response = {"jsonrpc": "2.0", "id": body["id"],
                                "result": {"protocolVersion": "2024-11-05", "capabilities": {}}}
                elif body["method"] == "notifications/initialized":
                    response = {}
                else:
                    response = {"jsonrpc": "2.0", "id": body["id"],
                                "result": {"structuredContent": {"rows": []}}}
                raw = json.dumps(response).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                if body.get("method") == "initialize":
                    self.send_header("Mcp-Session-Id", "test-session")
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}"
            self.enterContext(patch.object(sys, "path", [str(Path(__file__).resolve().parents[2]), *sys.path]))
            try:
                with patch.dict(os.environ, {"LAWVERIFY_DESKTOP_GATEWAY": "1", "LAWVERIFY_CLOUD_URL": origin,
                                             "LAWVERIFY_CLOUD_TOKEN": "account-token"}):
                    schema = {"type": "json_schema", "json_schema": {"name": "test", "schema": {"type": "object"}}}
                    post_json(Endpoint(origin + "/api/ai/chat/completions", "LAWVERIFY_CLOUD_TOKEN", 5),
                              {"messages": [], "response_format": schema}, 5)
                    legal = LegalMCP()
                    with legal.connect(PKULAW_STATUTE_HISTORY, "account-token", monotonic() + 10) as conn:
                        conn.tool("list_law_versions", {"law_title": "测试法"})
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[0][0], "/api/ai/chat/completions")
        self.assertEqual(calls[0][4]["response_format"], schema)
        for path, token, request_id, session, body in calls[1:]:
            self.assertEqual(path, "/api/ai/mcp/pkulaw")
            self.assertEqual(token, "Bearer account-token")
            UUID(request_id)
            self.assertEqual(body["params"]["_meta"]["lawverify/source"], "statute-history")
        self.assertEqual(calls[-1][3], "test-session")
