import unittest
from datetime import date
from unittest.mock import patch

from evidence_harness.legal.legal_mcp import LegalMCP
from test_legal_mcp import Script, pkulaw_history_fixture
from test_e04_statutes import RAW


class StatuteResourceReuseTests(unittest.TestCase):
    @patch("evidence_harness.legal.legal_mcp._ENABLE_STATUTE_RESOURCE_REUSE", True)
    def test_empty_search_is_not_cached_across_different_version_requests(self):
        chain, history = pkulaw_history_fixture()
        legacy = {"gid": "pku-old", "doc_no": "旧文号", "law_title": "测试条例", "article_number": "12.0",
                  "article_content": RAW, "citation": "https://example.invalid/old"}
        script = Script(("search_law_articles", {"result": []}), ("list_law_versions", chain),
                        ("get_law_article_history", history), ("search_law_articles", {"result": [legacy]}),
                        ("get_law_article_history", history))
        source = LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=lambda _: "same-credential")
        scope = object()
        with source.document_sources():
            first = source.lookup(scope, "statute", ("测试条例", "第十二条", None, date(2021, 5, 31)), timeout=90)
            second = source.lookup(scope, "statute", ("测试条例", "第十二条", "旧文号", date(2021, 5, 31)), timeout=90)
        self.assertEqual(first[0][0]["status"], "LOCATED")
        self.assertEqual(second[0][0]["status"], "LOCATED")
        self.assertEqual(second[1][0]["version"], "旧文号")
        calls = [payload["params"]["name"] for _, payload in script.calls if payload["method"] == "tools/call"]
        self.assertEqual(calls.count("search_law_articles"), 2)

    def test_pinned_and_unpinned_queries_share_verified_identical_search_and_detail(self):
        chain, history = pkulaw_history_fixture()
        history.update(timeline=[], as_of_status="no_row_in_histiao")
        legacy = {"gid": "pku-old", "doc_no": "旧文号", "law_title": "测试条例", "article_number": "12.0",
                  "article_content": RAW, "citation": "https://example.invalid/old"}
        original = {"gid": "pku-old", "law_title": "测试条例", "article_number": "12.0",
                    "article_content": RAW, "implement_date": "2010-04-01",
                    "citation": {"law_title": "测试条例", "article_number": "12.0", "url": "https://example.invalid/law"}}
        search = ("search_law_articles", {"result": [legacy]})
        versions = ("list_law_versions", chain)
        timeline = ("get_law_article_history", history)
        detail = ("get_law_article", original)
        first = ("测试条例", "第十二条", None, date(2021, 5, 31))
        second = ("测试条例", "第十二条", "旧文号", date(2021, 5, 31))

        def run(enabled, rotate=False):
            second_events = (search, versions, timeline, detail) if rotate else ((timeline,) if enabled else (search, timeline, detail))
            script = Script(search, versions, timeline, detail, *second_events)
            token = "first-credential"
            source = LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=lambda _: token)
            scope = object()
            with patch("evidence_harness.legal.legal_mcp._ENABLE_STATUTE_RESOURCE_REUSE", enabled), source.document_sources():
                a = source.lookup(scope, "statute", first, timeout=90)
                if rotate:
                    token = "second-credential"
                b = source.lookup(scope, "statute", second, timeout=90)
            calls = [payload["params"]["name"] for _, payload in script.calls if payload["method"] == "tools/call"]
            self.assertEqual(a[0], [{"provider": "pkulaw", "status": "LOCATED"}])
            self.assertEqual(b[0], a[0])
            self.assertEqual(a[1][0]["source_id"], "pku-old")
            self.assertEqual(b[1][0]["version"], "旧文号")
            return (a, b), calls

        baseline, before = run(False)
        candidate, after = run(True)
        self.assertEqual(baseline, candidate)
        self.assertEqual(before.count("search_law_articles"), 2)
        self.assertEqual(before.count("get_law_article"), 2)
        self.assertEqual(after.count("search_law_articles"), 1)
        self.assertEqual(after.count("get_law_article"), 1)
        self.assertEqual(after.count("get_law_article_history"), 2)
        rotated, calls = run(True, rotate=True)
        self.assertEqual(baseline, rotated)
        self.assertEqual(calls.count("search_law_articles"), 2)
        self.assertEqual(calls.count("get_law_article"), 2)
