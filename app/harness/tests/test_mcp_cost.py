import sqlite3
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from evidence_harness.adapters.mcp import MCPConnection
from evidence_harness.core.contracts import HarnessError
from evidence_harness.legal.legal_mcp import LegalMCP
from evidence_harness.legal.legal_references import references_in, schedule_references
from evidence_harness.verification.case_legal import CaseLegalResults
from evidence_harness.verification.review_services import ReviewServices
from test_legal_mcp import Script, local_token, pkulaw_history_fixture
import test_service as service_fixtures


class Wire:
    def __init__(self, *, exhausted=False, text="第一款原文。\n第二款原文。"):
        self.exhausted = exhausted
        self.text = text
        self.calls = Counter()

    def adapter(self, token="fixture-token"):
        return LegalMCP(connect=lambda url, key, deadline: MCPConnection(url, key, deadline, transport=self),
                        get_key=lambda _: token)

    def __call__(self, url, headers, payload, deadline, method="POST"):
        provider = "pkulaw" if "pkulaw" in url else "yuandian"
        operation = payload["method"] if payload is not None else method
        self.calls[provider, operation] += 1
        if operation == "DELETE" or operation == "notifications/initialized":
            return None, None
        if operation == "initialize":
            return self.ok(payload, {"protocolVersion": "2025-03-26"}), provider + "-session"
        if self.exhausted:
            return {"jsonrpc": "2.0", "id": payload["id"], "error": {"message": "积分不足"}}, None
        tool = payload["params"]["name"]
        arguments = payload["params"]["arguments"]
        if tool == "yuandian_get_legal_article_detail":
            name, provision = arguments["regulation_name"], arguments["article_number"]
            record = {"article_id": name + provision, "regulation_id": "v1", "regulation_name": name,
                      "article_number": provision, "article_content": self.text, "effective_date": "2020-01-01",
                      "validity_status": "现行有效", "url": "https://example.invalid/law"}
            result = {"data": record}
        elif tool == "search_law_articles":
            name, provision = arguments["query_text"].strip("《").split("》", 1)
            result = {"result": [{"gid": name + provision, "doc_no": "v1", "law_title": name,
                                 "article_number": provision, "article_content": self.text,
                                 "effective_date": "2020-01-01", "validity_status": "现行有效",
                                 "citation": "https://example.invalid/law"}]}
        else:
            raise AssertionError(f"unexpected tool {tool}")
        return self.ok(payload, {"structuredContent": result}), None

    @staticmethod
    def ok(payload, result):
        return {"jsonrpc": "2.0", "id": payload["id"], "result": result}


class TimelineWire(Wire):
    def __init__(self, revisions):
        super().__init__()
        self.revisions = revisions

    def __call__(self, url, headers, payload, deadline, method="POST"):
        if (payload is None or payload["method"] != "tools/call"
                or payload["params"]["name"] != "yuandian_get_legal_article_detail"):
            return super().__call__(url, headers, payload, deadline, method)
        self.calls["yuandian", "tools/call"] += 1
        args = payload["params"]["arguments"]
        event = args.get("reference_date", date.today().isoformat())
        start, end, revision = next(row for row in reversed(self.revisions)
                                    if (row[0] is None or row[0] <= event) and (row[1] is None or event < row[1]))
        name, provision = args["regulation_name"], args["article_number"]
        record = {"article_id": name + provision + revision, "regulation_id": revision,
                  "regulation_name": name, "article_number": provision,
                  "article_content": f"{revision}第一款原文。\n{revision}第二款原文。",
                  "effective_date": start, "expiry_date": end, "validity_status": "失效" if end else "现行有效",
                  "url": "https://example.invalid/law"}
        return self.ok(payload, {"structuredContent": {"data": record}}), None


def lookup(source, scope, provision="第十二条", event=None):
    return source.lookup(scope, "statute", ("测试条例", provision, None, event), timeout=30)


class MCPCostTests(unittest.TestCase):
    def test_article_and_paragraph_share_source_in_both_orders_and_reuse_connection(self):
        for first, second in (("第十二条", "第十二条第二款"), ("第十二条第二款", "第十二条")):
            with self.subTest(first=first):
                wire = Wire()
                source, scope = wire.adapter(), object()
                with source.document_sources():
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        one = pool.submit(lookup, source, scope, first)
                        two = pool.submit(lookup, source, scope, second)
                        records = {first: one.result()[1][0], second: two.result()[1][0]}
                    self.assertEqual(records["第十二条"]["text"], wire.text)
                    self.assertEqual(records["第十二条第二款"]["text"], "第二款原文。")
                    self.assertEqual(records["第十二条第二款"]["locator"], "第十二条第二款")
                    self.assertEqual(wire.calls["yuandian", "tools/call"], 1)
                    lookup(source, scope, "第十三条")
                self.assertEqual(wire.calls["yuandian", "tools/call"], 2)
                self.assertEqual(wire.calls["yuandian", "initialize"], 1)
                self.assertEqual(wire.calls["yuandian", "notifications/initialized"], 1)

    def test_persistent_cache_uses_same_snapshot_and_respects_scope_expiry_refresh_and_integrity(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "sources.sqlite"
            first = Wire()
            source = first.adapter()
            with source.document_sources(path):
                original = lookup(source, object())
            self.assertEqual(first.calls["yuandian", "tools/call"], 1)

            repeated = Wire(text="后续不同原文。\n其他第二款。")
            source = repeated.adapter()
            with source.document_sources(path):
                scope = object()
                self.assertEqual(lookup(source, scope), original)
                self.assertEqual(lookup(source, scope, "第十二条第二款")[1][0]["text"], "第二款原文。")
            self.assertFalse(repeated.calls)

            source = repeated.adapter(token="another-credential")
            with source.document_sources(path):
                self.assertEqual(lookup(source, object())[1][0]["text"], repeated.text)
            self.assertEqual(repeated.calls["yuandian", "tools/call"], 1)

            source = repeated.adapter()
            with source.document_sources(path):
                self.assertEqual(lookup(source, object(), event=date(2023, 1, 1))[1][0]["text"], first.text)
            self.assertEqual(repeated.calls["yuandian", "tools/call"], 1)

            source = repeated.adapter()
            with source.document_sources(path, refresh=True):
                scope = object()
                updated = lookup(source, scope)
                self.assertEqual(updated[1][0]["text"], repeated.text)
                self.assertEqual(lookup(source, scope), updated)
            self.assertEqual(repeated.calls["yuandian", "tools/call"], 2)
            source = repeated.adapter()
            with source.document_sources(path):
                self.assertEqual(lookup(source, object(), "第十二条第二款")[1][0]["text"], "其他第二款。")
            self.assertEqual(repeated.calls["yuandian", "tools/call"], 2)

            with closing(sqlite3.connect(path)) as database, database:
                database.execute("UPDATE source_snapshots SET fetched_at=0")
            source = repeated.adapter()
            with source.document_sources(path):
                lookup(source, object())
            self.assertEqual(repeated.calls["yuandian", "tools/call"], 3)

            with closing(sqlite3.connect(path)) as database, database:
                database.execute("UPDATE source_snapshots SET payload='[]'")
            source = repeated.adapter()
            with source.document_sources(path):
                lookup(source, object())
            self.assertEqual(repeated.calls["yuandian", "tools/call"], 4)

    def test_quota_exhaustion_stops_provider_for_document_and_new_run_can_recover(self):
        wire = Wire(exhausted=True)
        with patch("evidence_harness.legal.source_queries.QUOTA_PAUSE_SECONDS", 0):
            source, scope = wire.adapter(), object()
            with source.document_sources():
                for provision in ("第十二条", "第十三条", "第十二条第二款", "第十四条"):
                    attempts, records = lookup(source, scope, provision)
                    self.assertEqual([row["status"] for row in attempts], ["RATE_LIMITED", "RATE_LIMITED"])
                    self.assertFalse(records)
            self.assertEqual(wire.calls["yuandian", "tools/call"], 1)
            self.assertEqual(wire.calls["pkulaw", "tools/call"], 1)
            wire.exhausted = False
            source = wire.adapter()
            with source.document_sources():
                self.assertTrue(lookup(source, object())[1])
            self.assertEqual(wire.calls["yuandian", "tools/call"], 2)

    def test_cached_article_without_verified_paragraph_boundary_cannot_prove_paragraph(self):
        wire = Wire(text="第一款原文。第二款原文。")
        source, scope = wire.adapter(), object()
        with source.document_sources():
            self.assertTrue(lookup(source, scope)[1])
            attempts, records = lookup(source, scope, "第十二条第二款")
        self.assertFalse(records)
        self.assertEqual([row["status"] for row in attempts],
                         ["AUTHORITATIVE_DETAIL_REQUIRED", "AUTHORITATIVE_DETAIL_REQUIRED"])

    def test_force_refresh_failure_invalidates_previous_source(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "sources.sqlite"
            source = Wire().adapter()
            with source.document_sources(path):
                self.assertTrue(lookup(source, object())[1])
            source = Wire(exhausted=True).adapter()
            with source.document_sources(path, refresh=True):
                self.assertFalse(lookup(source, object())[1])
            wire = Wire(text="已更新原文。")
            source = wire.adapter()
            with source.document_sources(path):
                self.assertEqual(lookup(source, object())[1][0]["text"], wire.text)
            self.assertEqual(wire.calls["yuandian", "tools/call"], 1)

    def test_historical_paragraph_reuses_selected_whole_article_and_window(self):
        chain, history = pkulaw_history_fixture()
        for row in history["timeline"]:
            row["article_content"] = f"第一款原文。\n{row['gid']}第二款原文。"
        script = Script(("search_law_articles", {"result": []}), ("list_law_versions", chain),
                        ("get_law_article_history", history))
        source = LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=local_token)
        scope = object()
        with source.document_sources():
            event = date(2015, 1, 1)
            paragraph = lookup(source, scope, "第十二条第二款", event)[1][0]
            whole = lookup(source, scope, "第十二条", event)[1][0]
        self.assertEqual(paragraph["text"], "pku-old第二款原文。")
        self.assertEqual(paragraph["effective_from"], "2010-04-01")
        self.assertIn(paragraph["text"], whole["text"])
        self.assertEqual(paragraph["version"], whole["version"])
        self.assertEqual(len([row for _, row in script.calls if row["method"] == "tools/call"]), 3)

    def test_managed_case_candidate_avoids_speculative_second_provider(self):
        record = {"case_number": "(2022)样例2号", "court": "样例法院", "version": "v1",
                  "url": "https://example.invalid/case", "case_id": "yuan-case", "court_reasoning": "合成裁判理由"}
        script = Script(("yuandian_search_judicial_cases", {"items": [record]}),
                        ("yuandian_get_case_detail", {"data": record}))
        source = LegalMCP(connect=script.connect, get_key=local_token)
        with source.document_sources():
            scope = object()
            args = (record["case_number"], record["court"], record["version"], "reasoning")
            attempts, details = source.lookup(scope, "case_from_pkulaw_candidate", args, timeout=30)
            with patch("evidence_harness.legal.source_queries.monotonic", return_value=monotonic() + 61):
                self.assertEqual(source.lookup(scope, "case_from_pkulaw_candidate", args, timeout=30), (attempts, details))
        self.assertEqual(attempts, [{"provider": "yuandian", "status": "LOCATED"}])
        self.assertEqual(details[0]["source_id"], "yuan-case")
        self.assertEqual(len([row for _, row in script.calls if row["method"] == "tools/call"]), 2)

    def test_legacy_snapshot_promotes_to_workspace_without_extending_expiry_or_crossing_credentials(self):
        with TemporaryDirectory() as directory:
            legacy, shared = Path(directory) / "case-a.sqlite", Path(directory) / "workspace.sqlite"
            wire = Wire()
            source = wire.adapter()
            with source.document_sources(legacy):
                original = lookup(source, object())
            with closing(sqlite3.connect(legacy)) as database, database:
                stamp = database.execute("SELECT fetched_at FROM source_snapshots").fetchone()[0]
                database.execute("DROP TABLE source_families")  # 模拟旧版案卷缓存结构。

            wire = Wire(text="供应商新原文。")
            source = wire.adapter()
            with source.document_sources(shared, legacy_path=legacy):
                self.assertEqual(lookup(source, object()), original)
            with closing(sqlite3.connect(shared)) as database:
                self.assertEqual(database.execute("SELECT fetched_at FROM source_snapshots").fetchone()[0], stamp)
            source = wire.adapter()
            with source.document_sources(shared, legacy_path=Path(directory) / "case-b.sqlite"):
                self.assertEqual(lookup(source, object()), original)
            self.assertFalse(wire.calls)
            source = wire.adapter(token="different-account")
            with source.document_sources(shared):
                self.assertEqual(lookup(source, object())[1][0]["text"], wire.text)
            self.assertEqual(wire.calls["yuandian", "tools/call"], 1)

    def test_unique_documented_effective_windows_preserve_versions_across_dates(self):
        revisions = [("2020-01-01", "2024-01-01", "v1"), ("2024-01-01", "2026-06-01", "v2"),
                     ("2026-06-01", None, "v3")]
        dates = [date(2021, 1, 1), date(2022, 1, 1), date(2024, 1, 1), date(2025, 1, 1)]
        before = TimelineWire(revisions)
        source, scope = before.adapter(), object()
        expected = [lookup(source, scope, event=event) for event in dates]
        self.assertEqual(before.calls["yuandian", "tools/call"], 4)
        with TemporaryDirectory() as directory:
            cache = Path(directory) / "workspace.sqlite"
            after = TimelineWire(revisions)
            source, scope = after.adapter(), object()
            with source.document_sources(cache):
                actual = [lookup(source, scope, event=event) for event in dates[:3]]
                self.assertEqual(lookup(source, scope, "第十二条第二款", dates[1])[1][0]["text"], "v1第二款原文。")
            source = after.adapter()
            with source.document_sources(cache):
                actual.append(lookup(source, object(), event=dates[3]))
                self.assertEqual(actual, expected)
                self.assertEqual(after.calls["yuandian", "tools/call"], 2)
                lookup(source, object(), event=date.today() + timedelta(days=2))
            self.assertEqual(after.calls["yuandian", "tools/call"], 3)

    def test_overlapping_or_unknown_windows_require_live_queries(self):
        overlapping = TimelineWire([("2020-01-01", "2024-01-01", "v1"), ("2023-01-01", "2026-01-01", "v2")])
        source, scope = overlapping.adapter(), object()
        with source.document_sources():
            self.assertEqual(lookup(source, scope, event=date(2021, 1, 1))[1][0]["version"], "v1")
            self.assertEqual(lookup(source, scope, event=date(2025, 1, 1))[1][0]["version"], "v2")
            self.assertEqual(lookup(source, scope, event=date(2023, 6, 1))[1][0]["version"], "v2")
        self.assertEqual(overlapping.calls["yuandian", "tools/call"], 3)

        unknown = TimelineWire([(None, None, "v1")])
        def primary_only(name):
            if name != "YUANDIAN_MCP_TOKEN":
                raise HarnessError("MISSING_OR_INVALID_API_KEY")
            return "fixture"
        source = LegalMCP(connect=lambda url, key, deadline: MCPConnection(url, key, deadline, transport=unknown),
                          get_key=primary_only)
        with source.document_sources():
            for event in (date(2021, 1, 1), date(2022, 1, 1)):
                self.assertIsNone(lookup(source, object(), event=event)[1][0]["effective_from"])
        self.assertEqual(unknown.calls["yuandian", "tools/call"], 2)

    def test_event_specific_open_window_does_not_claim_later_version(self):
        wire = TimelineWire([("2020-01-01", None, "v1"), ("2024-01-01", None, "v2")])
        source, scope = wire.adapter(), object()
        with source.document_sources():
            self.assertEqual(lookup(source, scope, event=date(2021, 1, 1))[1][0]["version"], "v1")
            self.assertEqual(lookup(source, scope, event=date(2025, 1, 1))[1][0]["version"], "v2")
        self.assertEqual(wire.calls["yuandian", "tools/call"], 2)

    def test_forced_date_refresh_cannot_reuse_old_window_after_failure(self):
        with TemporaryDirectory() as directory:
            cache = Path(directory) / "workspace.sqlite"
            source = Wire().adapter()
            with source.document_sources(cache):
                lookup(source, object(), event=date(2021, 1, 1))
            source = Wire(exhausted=True).adapter()
            with source.document_sources(cache, refresh=True):
                self.assertFalse(lookup(source, object(), event=date(2022, 1, 1))[1])
            refreshed = Wire(text="再次取得权威原文。")
            source = refreshed.adapter()
            with source.document_sources(cache):
                self.assertEqual(lookup(source, object(), event=date(2022, 1, 1))[1][0]["text"], refreshed.text)
            self.assertEqual(refreshed.calls["yuandian", "tools/call"], 1)

    def test_shared_public_source_still_requires_each_document_egress_authorization(self):
        with TemporaryDirectory() as directory:
            cache = Path(directory) / "workspace.sqlite"
            source = Wire().adapter()
            with source.document_sources(cache):
                self.assertTrue(lookup(source, object())[1])
            wire = Wire()
            source = wire.adapter()
            fixture = service_fixtures.ServiceTests()
            fixture.setUp()
            self.addCleanup(fixture.tearDown)
            review = ReviewServices(fixture.authority, fixture.settings.catalog, {}, source, CaseLegalResults())
            fragment = "《测试条例》第十二条。"
            procedure = {"track": "litigation", "stage": "first_instance"}
            with source.document_sources(cache), patch.object(source, "lookup", wraps=source.lookup) as lookup_call:
                with schedule_references([(fragment, references_in(fragment))], review, monotonic,
                                         monotonic() + 30, None, procedure) as checks:
                    result = checks[0]()
            self.assertEqual(result["items"][0]["verification"]["source_status"], "MCP_EGRESS_NOT_AUTHORIZED")
            lookup_call.assert_not_called()
            self.assertFalse(wire.calls)

    def test_modified_family_index_cannot_link_a_snapshot_to_another_law(self):
        with TemporaryDirectory() as directory:
            cache = Path(directory) / "workspace.sqlite"
            wire = Wire()
            source = wire.adapter()
            with source.document_sources(cache):
                lookup(source, object(), event=date(2021, 1, 1))
                wrong_family = source._statute_key(("其他条例", "第十二条", None, None), source.credential_signature())
            with closing(sqlite3.connect(cache)) as database, database:
                database.execute("UPDATE source_families SET family_key=?", (wrong_family,))
            source = wire.adapter()
            with source.document_sources(cache):
                result = source.lookup(object(), "statute", ("其他条例", "第十二条", None, date(2022, 1, 1)), timeout=30)
            self.assertEqual(result[1][0]["source_id"], "其他条例第十二条")
            self.assertEqual(wire.calls["yuandian", "tools/call"], 2)

    def test_complete_case_detail_reused_between_citations_and_pinned_comparisons(self):
        hit = "ab" * 16
        record = {"case_number": "(2022)样例2号", "court": "样例法院", "version": "v1", "case_id": hit,
                  "url": "https://example.invalid/case", "court_reasoning": "裁判理由。", "judgment_result": "裁判主文。"}
        new_record = record | {"version": "v2", "court_reasoning": "另一版本裁判理由。"}
        script = Script(("yuandian_search_judicial_cases", {"items": [record]}),
                        ("yuandian_get_case_detail", {"data": record}),
                        ("yuandian_search_judicial_cases", {"items": [new_record]}),
                        ("yuandian_get_case_detail", {"data": new_record}))
        source, scope = LegalMCP(connect=script.connect, get_key=local_token), object()
        with source.document_sources():
            first = source.lookup(scope, "case", (record["case_number"], None, None, "disposition"), timeout=30)
            pinned = source.lookup(scope, "case_from_yuandian_hit",
                                   (record["case_number"], record["court"], "v1", "reasoning", hit), timeout=30)
            self.assertEqual(pinned[1][0], first[1][0] | {"locator": "裁判理由"})
            reasoning = source.lookup(scope, "case", (record["case_number"], None, None, "reasoning"), timeout=30)
            self.assertEqual(reasoning, pinned)
            with self.assertRaisesRegex(HarnessError, "MCP_IDENTITY_MISMATCH"):
                source.lookup(scope, "case_from_yuandian_hit",
                              (record["case_number"], record["court"], "v1", "reasoning", "invalid"), timeout=30)
            with self.assertRaisesRegex(HarnessError, "MCP_VERSION_MISMATCH"):
                source.lookup(scope, "case_from_pkulaw_revision",
                              (record["case_number"], record["court"], "v1", "reasoning"), timeout=30)
            self.assertEqual(len([row for _, row in script.calls if row["method"] == "tools/call"]), 2)
            changed = source.lookup(scope, "case", (record["case_number"], record["court"], "v2", "reasoning"), timeout=30)
            self.assertEqual(changed[1][0]["reasoning"]["text"], "另一版本裁判理由。")
            self.assertEqual(len([row for _, row in script.calls if row["method"] == "tools/call"]), 4)

    def test_tool_directory_only_shared_when_complete_and_stable(self):
        for tools_capability, cursor, expected in (({"listChanged": False}, None, 1),
                                                   ({"listChanged": True}, None, 2),
                                                   ({}, "next-page", 2), (None, None, 2)):
            with self.subTest(capability=tools_capability, cursor=cursor):
                calls = Counter()
                def transport(url, headers, payload, deadline, method="POST"):
                    if payload is None or payload["method"] == "notifications/initialized":
                        return None, None
                    calls[payload["method"]] += 1
                    if payload["method"] == "initialize":
                        capabilities = {"tools": tools_capability} if tools_capability is not None else {}
                        return Wire.ok(payload, {"protocolVersion": "2025-03-26", "capabilities": capabilities}), None
                    result = {"tools": [{"name": "get_case_detail", "inputSchema": {"type": "object"}}]}
                    if cursor:
                        result["nextCursor"] = cursor
                    return Wire.ok(payload, result), None
                with MCPConnection("https://example.invalid", "fixture", monotonic() + 30, transport=transport) as connection:
                    one = connection.tools()
                    two = connection.tools()
                    self.assertEqual(one, two)
                self.assertEqual(calls["tools/list"], expected)
