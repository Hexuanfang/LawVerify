import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from evidence_harness.core.contracts import HarnessError
from evidence_harness.legal.legal_mcp import LegalMCP
from evidence_harness.legal.source_queries import SourceQueries


class SourceQueryTests(unittest.TestCase):
    def setUp(self):
        self.queries = SourceQueries()

    def lookup(self, key, run, *, remaining=2, share_pending=True, cacheable=bool):
        return self.queries.fetch(key, run, remaining=remaining, share_pending=share_pending, cacheable=cacheable)

    def test_concurrent_waiter_has_own_deadline_and_cannot_cancel_leader(self):
        started, release = Event(), Event()

        def leader():
            started.set()
            self.assertTrue(release.wait(2))
            return [{"version": "v1"}]

        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.lookup, "same", leader)
            try:
                self.assertTrue(started.wait(2))
                with self.assertRaisesRegex(HarnessError, "RUN_DEADLINE"):
                    self.lookup("same", lambda: self.fail("不应重复查询"), remaining=0.03)
            finally:
                release.set()
            self.assertEqual(pending.result(), [{"version": "v1"}])
        result = self.lookup("same", lambda: self.fail("应读取缓存"))
        result[0]["version"] = "changed"
        self.assertEqual(self.lookup("same", lambda: self.fail("应读取缓存")), [{"version": "v1"}])

    def test_non_cacheable_failure_and_expired_or_different_keys_read_again(self):
        with patch("evidence_harness.legal.source_queries.monotonic", return_value=0) as clock:
            self.assertEqual(self.lookup("one", lambda: []), [])
            self.assertEqual(self.lookup("one", lambda: [1]), [1])
            clock.return_value = 60
            self.assertEqual(self.lookup("one", lambda: [2]), [2])
            self.assertEqual(self.lookup("two", lambda: [3]), [3])

    def test_short_budget_calls_run_without_waiting_for_other_queries(self):
        self.assertEqual(self.lookup("same", lambda: [1], share_pending=False), [1])
        self.assertEqual(self.lookup("same", lambda: [2]), [2])

    def test_legal_mcp_separates_credentials_scopes_and_query_arguments(self):
        credentials = {"YUANDIAN_MCP_TOKEN": "a", "PKULAW_MCP_TOKEN": "b"}
        sources = LegalMCP(get_key=credentials.__getitem__)
        first, second = object(), object()
        located = ([{"provider": "yuandian", "status": "LOCATED"}],
                   [{"version": "v1", "effective_from": "2020-01-01", "effective_until": "2022-01-01",
                     "end_unknown": False}])
        args = ("测试条例", "第一条", "v1", None)
        with patch.object(sources, "statute", return_value=located) as upstream:
            for scope in (first, first, second):
                self.assertEqual(sources.lookup(scope, "statute", args, timeout=90), located)
            self.assertEqual(upstream.call_count, 2)
            sources.lookup(first, "statute", args[:2] + ("v2", None), timeout=90)
            credentials["YUANDIAN_MCP_TOKEN"] = "rotated"
            sources.lookup(first, "statute", args, timeout=90)
            self.assertEqual(upstream.call_count, 4)
