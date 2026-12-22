import json
import os
import sys
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import monotonic
from unittest.mock import patch
from uuid import UUID

from evidence_harness.adapters.http import post_json
from evidence_harness.legal.legal_mcp import LegalMCP, PKULAW_STATUTE_HISTORY
from evidence_harness.runtime.config import Endpoint


class AppGatewayTests(unittest.TestCase):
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
