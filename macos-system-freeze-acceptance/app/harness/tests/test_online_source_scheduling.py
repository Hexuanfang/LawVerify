import unittest
from datetime import date
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

from evidence_harness.legal.legal_references import schedule_references
from evidence_harness.verification.case_legal import CaseLegalResults


DAY = date(2025, 5, 12)
ATTEMPTS = [{"provider": "yuandian", "status": "LOCATED"}]
SOURCE = {"authority_verified": True, "version": "v1", "source_id": "article-v1", "text": "原文。",
          "locator": "第十二条", "_reusable_pinned_revision": "v1"}


class OnlineSourceSchedulingTests(unittest.TestCase):
    def test_default_only_reuses_exact_cached_statute_key(self):
        results = CaseLegalResults()
        unpinned = (("测试条例", "第十二条", None, DAY), (b"same",))
        pinned = (("测试条例", "第十二条", "v1", DAY), (b"same",))
        value = (ATTEMPTS, [SOURCE])
        results.remember_statute_source(unpinned, value)
        self.assertEqual(results.read_statute_source(unpinned), value)
        self.assertIsNone(results.read_statute_source(pinned))

    @patch("evidence_harness.legal.legal_references._ENABLE_PINNED_SOURCE_OVERLAP", True)
    def test_pending_authoritative_source_does_not_block_model_dispatch(self):
        model_started = Event()
        futures, calls = [], []
        class Sources:
            def statute(self, name, provision, revision, event, *, timeout):
                calls.append(revision)
                self_test.assertTrue(model_started.wait(3), "source dispatch waited for pending statute")
                return ATTEMPTS, [SOURCE]
        self_test = self
        def plan(reference, review, event_date, schedule, fragment, procedure):
            futures.append(schedule("statute", "测试条例", "第十二条", reference, DAY))
            return {}
        with patch("evidence_harness.legal.legal_references.plan_reference", side_effect=plan):
            with schedule_references([("事实", [None, "v1"])], SimpleNamespace(legal_sources=Sources()),
                                     monotonic, monotonic() + 10, DAY.isoformat(), {}) as scheduled:
                self.assertEqual(len(scheduled), 1)
                model_started.set()
                self.assertEqual(futures[0].result(), futures[1].result())
        self.assertEqual(calls, [None])

    @patch("evidence_harness.verification.case_legal._ENABLE_CROSS_BATCH_PINNED_REUSE", True)
    def test_cross_batch_pinned_reuse_is_limited_to_verified_same_day_and_credentials(self):
        results = CaseLegalResults()
        key = (("测试条例", "第十二条", None, DAY), (b"same",))
        value = (ATTEMPTS, [SOURCE])
        results.remember_statute_source(key, value)
        pinned = (("测试条例", "第十二条", "v1", DAY), (b"same",))
        self.assertEqual(results.read_statute_source(pinned), value)
        for args, credentials in ((("测试条例", "第十二条", "v2", DAY), (b"same",)),
                                  (("测试条例", "第十二条", "v1", date(2025, 5, 13)), (b"same",)),
                                  (("测试条例", "第十三条", "v1", DAY), (b"same",)),
                                  (pinned[0], (b"another",))):
            self.assertIsNone(results.read_statute_source((args, credentials)))
        invalid_attempts = [{"provider": "pkulaw", "status": "LOCATED"}]
        other = CaseLegalResults()
        other.remember_statute_source(key, (invalid_attempts, [SOURCE]))
        self.assertIsNone(other.read_statute_source(pinned))
        exact = (ATTEMPTS, [SOURCE | {"text": "已明确固定版本的原文。"}])
        results.remember_statute_source(pinned, exact)
        self.assertEqual(results.read_statute_source(pinned), exact)
