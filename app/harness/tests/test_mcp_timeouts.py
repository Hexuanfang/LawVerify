
import unittest
from datetime import date
from urllib.error import URLError
from unittest.mock import patch

from evidence_harness.adapters.mcp import MCPConnection, QUOTA_EXHAUSTED, exchange
from evidence_harness.core.contracts import HarnessError
from evidence_harness.legal.legal_mcp import LegalMCP, URLS


class Clock:
    now = 100

    def __call__(self):
        return self.now


def ok(payload, result, session=None):
    return {"jsonrpc": "2.0", "id": payload["id"], "result": result}, session


class MCPBudgetTests(unittest.TestCase):
    def test_provider_quota_error_forms_and_other_errors_remain_distinct(self):
        errors = [
            ({"error": {"code": 900001, "message": "积分余额不足"}}, QUOTA_EXHAUSTED),
            ({"result": {"isError": True, "content": [{"type": "text", "text": "账户积分已用完"}]}}, QUOTA_EXHAUSTED),
            ({"result": {"structuredContent": {"success": False, "message": "Insufficient credits"}}}, QUOTA_EXHAUSTED),
            ({"result": {"isError": True, "content": [{"type": "text", "text": "rate limit"}]}}, "MCP_TOOL_ERROR"),
            ({"error": {"code": 900001, "message": "服务不可用"}}, "MCP_RPC_ERROR"),
        ]
        for body, code in errors:
            with self.subTest(code=code):
                def wire(url, headers, payload, deadline):
                    return {"jsonrpc": "2.0", "id": payload["id"], **body}, None

                connection = MCPConnection("https://example.invalid", "synthetic-token", 130, transport=wire)
                with self.assertRaisesRegex(HarnessError, code):
                    connection.tool("lookup", {})

    def test_pkulaw_quota_skips_history_falls_back_and_recovers_by_key_or_time(self):
        clock = Clock()
        tools = []
        credentials = {"PKULAW_MCP_TOKEN": "old", "YUANDIAN_MCP_TOKEN": "independent"}

        def wire(url, headers, payload, deadline):
            if payload["method"] == "initialize":
                return ok(payload, {"protocolVersion": "2025-03-26"})
            if payload["method"] == "notifications/initialized":
                return None, None
            tool = payload["params"]["name"]
            token = headers["Authorization"]
            tools.append((tool, token))
            if token == "Bearer old":
                return {"jsonrpc": "2.0", "id": payload["id"],
                        "error": {"code": 900001, "message": "积分不足"}}, None
            record = {"article_id": "fixture-1", "regulation_name": "测试条例", "article_number": "第一条",
                      "article_content": "测试规则", "effective_date": "2020-01-01", "validity_status": "现行有效",
                      "url": "https://example.invalid/1"}
            return ok(payload, {"structuredContent": {"data": [record]}})

        sources = LegalMCP({"primary": "pkulaw"}, get_key=credentials.__getitem__,
                           connect=lambda url, token, deadline: MCPConnection(url, token, deadline, transport=wire))

        def query():
            return sources.statute("测试条例", "第一条", event=date(2023, 1, 1))

        with patch("evidence_harness.legal.source_queries.monotonic", clock):
            attempts, records = query()
            self.assertEqual([row["status"] for row in attempts], ["RATE_LIMITED", "LOCATED"])
            self.assertEqual(records[0]["effective_from"], "2020-01-01")
            self.assertEqual(query(), (attempts, records))
            self.assertEqual([tool for tool, _ in tools], ["search_law_articles", "yuandian_get_legal_article_detail",
                                                           "yuandian_get_legal_article_detail"])
            credentials["PKULAW_MCP_TOKEN"] = "new"
            self.assertEqual(query()[0], [{"provider": "pkulaw", "status": "LOCATED"}])
            credentials["PKULAW_MCP_TOKEN"] = "old"
            clock.now += 60
            query()
            self.assertEqual(tools.count(("search_law_articles", "Bearer old")), 2)

    def test_handshake_separates_initialize_and_notification_from_tool_budget(self):
        clock = Clock()
        deadlines = {}

        def wire(url, headers, payload, deadline, method="POST"):
            if method == "DELETE":
                return None, None
            operation = payload["method"]
            deadlines[operation] = deadline
            if operation == "initialize":
                clock.now += 2
                return ok(payload, {"protocolVersion": "2025-03-26"}, "test-session")
            if operation == "notifications/initialized":
                clock.now += 1
                return None, None
            return ok(payload, {"structuredContent": {"rows": []}})

        with patch("evidence_harness.adapters.mcp.monotonic", clock):
            with MCPConnection("https://example.invalid", "synthetic-token", 130, transport=wire) as connection:
                self.assertEqual(connection.tool("lookup", {}), {"rows": []})
        self.assertEqual(deadlines, {"initialize": 108, "notifications/initialized": 107, "tools/call": 130})

    def test_transient_initialize_failure_is_retried_once_within_same_window(self):
        clock = Clock()
        attempts = []

        def wire(url, headers, payload, deadline):
            if payload["method"] == "initialize":
                attempts.append(deadline)
                if len(attempts) == 1:
                    clock.now += 2
                    raise HarnessError("MCP_UNAVAILABLE")
                return ok(payload, {"protocolVersion": "2025-03-26"})
            return None, None

        with patch("evidence_harness.adapters.mcp.monotonic", clock):
            with MCPConnection("https://example.invalid", "synthetic-token", 130, transport=wire):
                pass
        self.assertEqual(attempts, [108, 108])

    def test_expired_initialize_falls_back_without_spending_primary_half(self):
        clock = Clock()
        saved = []

        def wire(url, headers, payload, deadline):
            if payload["method"] == "initialize":
                saved.append((url, clock.now, deadline))
                if url == URLS["yuandian"]["law"]:
                    clock.now = deadline
                    raise HarnessError("MCP_TIMEOUT")
                return ok(payload, {"protocolVersion": "2025-03-26"})
            return None, None

        adapter = LegalMCP({"timeout_seconds": 30}, get_key=lambda _: "synthetic-token",
                           connect=lambda url, token, deadline: MCPConnection(url, token, deadline, transport=wire))
        with (patch("evidence_harness.adapters.mcp.monotonic", clock),
              patch("evidence_harness.legal.legal_mcp.monotonic", clock)):
            attempts, results = adapter._iterate("law", lambda provider, _: ("LOCATED", [provider]))
        self.assertEqual(attempts, [{"provider": "yuandian", "status": "TIMEOUT"},
                                    {"provider": "pkulaw", "status": "LOCATED"}])
        self.assertEqual(results, ["pkulaw"])
        self.assertEqual(saved, [(URLS["yuandian"]["law"], 100, 108), (URLS["pkulaw"]["law"], 108, 116)])

    def test_semantic_search_waits_for_both_providers_within_shorter_budget(self):
        clock = Clock()
        deadlines = {}

        def connect(url, token, deadline):
            deadlines[url] = deadline

            def wire(target, headers, payload, until):
                if payload["method"] == "initialize":
                    return ok(payload, {"protocolVersion": "2025-03-26"})
                if payload["method"] == "notifications/initialized":
                    return None, None
                if target == URLS["pkulaw"]["case"]:
                    raise HarnessError("MCP_TIMEOUT")
                return ok(payload, {"structuredContent": {"results": [{"case_number": "(2023)沪0101民初51号"}]}})

            return MCPConnection(url, token, deadline, transport=wire)

        adapter = LegalMCP({"timeout_seconds": 30}, get_key=lambda _: "synthetic-token", connect=connect)
        with (patch("evidence_harness.adapters.mcp.monotonic", clock),
              patch("evidence_harness.legal.legal_mcp.monotonic", clock)):
            attempts, candidates = adapter.search_cases("合成公开检索")
        self.assertEqual(deadlines, {URLS["yuandian"]["case"]: 115, URLS["pkulaw"]["case"]: 118})
        self.assertEqual(attempts, [{"provider": "yuandian", "status": "LOCATED"},
                                    {"provider": "pkulaw", "status": "TIMEOUT"}])
        self.assertEqual([candidate["provider"] for candidate in candidates], ["yuandian"])

    def test_urllib_wrapped_timeout_reports_timeout(self):
        with patch("evidence_harness.adapters.mcp.build_opener") as builder:
            builder.return_value.open.side_effect = URLError(TimeoutError())
            with self.assertRaisesRegex(HarnessError, "MCP_TIMEOUT"):
                exchange("https://example.invalid", {}, {"id": 1}, float("inf"))

