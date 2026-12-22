from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from document_review.claim_batches import BatchDeferred, ClaimBatchCache, PriorBatchUnresolved, execute_batches
from document_review.decomposition_claims import extract_decomposition
from document_review.decomposition_review import review_decomposition
from document_review.paragraph_marker import QwenParagraphMarker
import test_decomposition_review as review_fixture
from test_decomposition_review import FixedReview, FACT_SOURCES


class BatchExecutionTests(unittest.TestCase):
    def test_default_waits_for_original_wave_before_starting_next_batch(self):
        marker = SimpleNamespace(claim_parallelism=2, claim_defer_transient=True)
        release, second, third = Event(), Event(), Event()
        def execute(batch, allowed):
            if batch == 0:
                self.assertTrue(release.wait(3))
            elif batch == 1:
                second.set()
            elif batch == 2:
                third.set()
            return [], [], {"id": batch, "state": "CANDIDATE"}
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(execute_batches, range(3), execute, marker)
            try:
                self.assertTrue(second.wait(3))
                self.assertFalse(third.wait(.08))
            finally:
                release.set()
            result = task.result(timeout=3)
        self.assertEqual([row[2]["id"] for row in result], [0, 1, 2])

    @patch("document_review.claim_batches._ENABLE_BATCH_LOOKAHEAD", True)
    def test_successful_wave_can_use_idle_slot_without_changing_batch_order(self):
        marker = SimpleNamespace(claim_parallelism=2, claim_defer_transient=True)
        third = Event()
        calls = []
        def execute(batch, allowed):
            calls.append((batch, allowed))
            if batch == 0:
                self.assertTrue(third.wait(3), "next wave waited for the entire successful pair")
            if batch == 2:
                third.set()
            return [], [], {"id": batch, "state": "CANDIDATE"}
        output = execute_batches(range(5), execute, marker)
        self.assertEqual([row[2]["id"] for row in output], list(range(5)))
        self.assertEqual(sorted(calls), [(i, True) for i in range(5)])

    @patch("document_review.claim_batches._ENABLE_BATCH_LOOKAHEAD", True)
    def test_lookahead_preserves_original_wave_circuit_decisions(self):
        marker = SimpleNamespace(claim_parallelism=2, claim_defer_transient=True)
        for statuses in (("ok", "failure", "failure", "failure", "ok", "ok"),
                         ("failure", "reused", "failure", "ok", "failure", "failure", "ok"),
                         ("failure", "failure", "ok", "ok"),
                         ("ok", "ok", "failure", "reused", "failure", "reused", "ok")):
            with self.subTest(statuses=statuses):
                expected, failures, opened = [], 0, False
                for start in range(0, len(statuses), 2):
                    for status in statuses[start:start+2]:
                        expected.append(not opened)
                        if not opened and status != "reused":
                            failures = failures + 1 if status == "failure" else 0
                    opened = opened or failures >= 2
                observed = {}
                def execute(index, allowed):
                    observed[index] = allowed
                    sleep(.008 if index % 2 == 0 else .001)
                    if not allowed:
                        return [], [], {"id": index, "reason": "MODEL_CIRCUIT_OPEN"}
                    state = statuses[index]
                    row = {"id": index, "state": "CANDIDATE"} if state == "ok" else {"id": index, "reason": "MODEL_TIMEOUT"}
                    if state == "reused":
                        row["reused_unresolved"] = True
                    return [], [], row
                result = execute_batches(range(len(statuses)), execute, marker)
                self.assertEqual([row[2]["id"] for row in result], list(range(len(statuses))))
                self.assertEqual([observed[i] for i in range(len(statuses))], expected)

    def test_gateway_schema_and_120_second_deadline(self):
        marker = object.__new__(QwenParagraphMarker)
        marker.gateway = True
        captured = []
        def request(payload, *, timeout, enforce_deadline):
            captured.append((payload, timeout, enforce_deadline))
            return b'{"choices":[{"finish_reason":"stop","message":{"content":"{}"}}]}'
        marker.request = request
        batch = [{"id": "b1:0", "region_id": "r1", "allowed_elements": ["E-FACT"], "field_rules": []}]
        marker.extract_claims(batch)
        marker.review_claims(batch)
        for payload, timeout, enforced in captured:
            self.assertEqual(timeout, 120)
            self.assertTrue(enforced)
            schema = payload["response_format"]["json_schema"]["schema"]
            annotation = schema["properties"]["checks"]["items"]["properties"]["annotations"]["items"]
            self.assertEqual(annotation["required"], ["field", "value", "anchor"])
            self.assertEqual(schema["properties"]["checks"]["items"]["properties"]["element_type"]["enum"], ["E-FACT"])
        review_schema = captured[1][0]["response_format"]["json_schema"]["schema"]
        self.assertEqual(review_schema["properties"]["field_observations"]["maxItems"], 0)

    def test_parallelism_order_progress_and_circuit_breaker(self):
        marker = SimpleNamespace(claim_parallelism=2, claim_defer_transient=True)
        active, maximum, invoked, progress = 0, 0, [], []
        lock = Lock()

        def execute(batch, allowed):
            nonlocal active, maximum
            if not allowed:
                return [], [], {"id": batch, "reason": "MODEL_CIRCUIT_OPEN"}
            with lock:
                active += 1
                maximum = max(maximum, active)
                invoked.append(batch)
            sleep(.025 if batch % 2 else .05)
            with lock:
                active -= 1
            return [], [], {"id": batch, "reason": "MODEL_TIMEOUT"}

        results = execute_batches(range(7), execute, marker, progress=lambda *event: progress.append(event), stage="D3")
        self.assertEqual(maximum, 2)
        self.assertEqual(set(invoked), {0, 1})
        self.assertEqual([result[2]["id"] for result in results], list(range(7)))
        self.assertEqual(progress[0], ("D3", 0, 7))
        self.assertEqual(progress[-1], ("D3", 2, 7))
        self.assertEqual(sum(r[2]["reason"] == "MODEL_CIRCUIT_OPEN" for r in results), 5)

    def test_checkpoints_are_validated_and_isolated_by_phase_and_authorization(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        cache = ClaimBatchCache(folder, {"account": "a", "model": "fixed"})
        calls = []
        def invoke():
            calls.append(1)
            return {"value": 1}
        def validate(response):
            if response != {"value": 1}:
                raise ValueError("invalid")
            return response["value"]
        data = {"range": [0, 10]}
        self.assertEqual(cache.evaluate("D3", data, invoke, validate, True), 1)
        resumed = ClaimBatchCache(folder, {"account": "a", "model": "fixed"})
        self.assertEqual(resumed.evaluate("D3", data, invoke, validate, False), 1)
        self.assertEqual(len(calls), 1)
        with self.assertRaises(BatchDeferred):
            resumed.evaluate("D5", data, invoke, validate, False)
        with self.assertRaises(BatchDeferred):
            ClaimBatchCache(folder, {"account": "b", "model": "fixed"}).evaluate("D3", data, invoke, validate, False)
        with self.assertRaises(ValueError):
            resumed.evaluate("D5", data, lambda: {"value": 2}, validate, True)
        with self.assertRaises(BatchDeferred):
            resumed.evaluate("D5", data, invoke, validate, False)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(resumed.evaluate, "D5", data, invoke, validate, True) for _ in range(2)]
            self.assertEqual([f.result() for f in futures], [1, 1])
        self.assertEqual(len(calls), 2)

    def test_completed_checkpoints_replay_business_results_without_model_calls(self):
        fixture = review_fixture.D5ReviewTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        quotes = [f"甲于5月1日实际交付{i}元" for i in range(100, 113)]
        specs = [(q, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES) for q in quotes]
        structure = fixture.structure("事实与理由", *[q + "。" for q in quotes], online=True)
        folder = Path(self.enterContext(TemporaryDirectory()))
        marker = FixedReview(specs)
        marker.claim_batch_cache = ClaimBatchCache(folder, "test")
        marker.claim_parallelism = 2
        marker.claim_defer_transient = True
        marker.claim_batch_items = 4
        first = extract_decomposition(structure, marker)
        expected = review_decomposition(structure, first, marker)
        self.assertTrue(marker.events)
        marker.events.clear()
        progress = []
        replay = extract_decomposition(structure, marker, progress=lambda *event: progress.append(event))
        actual = review_decomposition(structure, replay, marker, progress=lambda *event: progress.append(event))
        self.assertEqual(marker.events, [])
        self.assertEqual(expected, actual)
        self.assertIn(("decomposition_extract", 4, 4), progress)
        self.assertIn(("decomposition_review", 4, 4), progress)

    def test_retry_generation_refreshes_only_unclosed_repairs_and_resumes(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        selected = {"blocks": [{"id": "a"}]}
        closed = {"blocks": [{"id": "b"}]}
        calls = []
        def evaluate(cache, phase, data):
            def invoke():
                calls.append(1)
                return len(calls)
            return cache.evaluate(phase, data, invoke, int, True)
        original = ClaimBatchCache(folder, "test")
        self.assertEqual(evaluate(original, "D3", selected), 1)
        self.assertEqual(evaluate(original, "decomposition_repair_1", selected), 2)
        self.assertEqual(evaluate(original, "decomposition_repair_1", closed), 3)
        retry = ClaimBatchCache(folder, "test", 1, ["a"])
        self.assertEqual(evaluate(retry, "D3", selected), 1)
        self.assertEqual(evaluate(retry, "decomposition_repair_1", closed), 3)
        self.assertEqual(evaluate(retry, "decomposition_repair_1", selected), 4)
        resumed = ClaimBatchCache(folder, "test", 1, ["a"])
        self.assertEqual(evaluate(resumed, "decomposition_repair_1", selected), 4)
        second = ClaimBatchCache(folder, "test", 2, ["b"])
        self.assertEqual(evaluate(second, "decomposition_repair_1", selected), 4)
        self.assertEqual(evaluate(second, "decomposition_repair_1", closed), 5)

    def test_published_prior_checkpoints_revalidate_only_the_identical_payload(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        old, new = root / "old", root / "new"
        old.mkdir(); new.mkdir()
        source = ClaimBatchCache(old, "account-a")
        unchanged = {"blocks": [{"id": "b1:0", "text": "原文"}]}
        changed = {"blocks": [{"id": "b1:0", "text": "修订原文"}]}
        phase = "decomposition_review:rule:prompt"
        self.assertEqual(source.evaluate(phase, unchanged, lambda: 1, int, True), 1)
        target = ClaimBatchCache(new, "account-a", prior_paths=[{"path": str(old), "generation": 0}])
        self.assertEqual(target.evaluate(phase, unchanged, lambda: self.fail("duplicate provider call"), int, False), 1)
        self.assertEqual(target.evaluate(phase, changed, lambda: 2, int, True), 2)
        with self.assertRaises(BatchDeferred):
            ClaimBatchCache(new, "account-b", prior_paths=[{"path": str(old), "generation": 0}]).evaluate(phase, unchanged, lambda: 0, int, False)
        failed_payload = {"blocks": [{"id": "b2:0", "text": "待核"}]}
        target.prior_failures[target.key(phase, failed_payload)] = "MODEL_TIMEOUT"
        with self.assertRaises(PriorBatchUnresolved):
            target.evaluate(phase, failed_payload, lambda: self.fail("unapproved retry"), int, True)
        retry = ClaimBatchCache(new, "account-a", generation=1, retry=True)
        retry.prior_failures = target.prior_failures.copy()
        self.assertEqual(retry.evaluate(phase, failed_payload, lambda: 3, int, True), 3)

    def test_all_transport_failures_are_deferred_without_two_full_repairs(self):
        fixture = review_fixture.D5ReviewTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        quotes = [f"甲于5月1日实际交付{i}元" for i in range(100, 121)]
        structure = fixture.structure("事实与理由", *[q + "。" for q in quotes], online=True)
        class Unavailable(FixedReview):
            claim_parallelism = 2
            claim_defer_transient = True
            claim_batch_items = 4
            def extract_claims(self, batch):
                self.events.append(("extract", batch)); raise TimeoutError()
            def review_claims(self, batch):
                self.events.append(("review", batch)); raise TimeoutError()
        marker = Unavailable([])
        first = extract_decomposition(structure, marker)
        plan = review_decomposition(structure, first, marker)
        self.assertEqual(sum(event == "extract" for event, _ in marker.events), 2)
        self.assertEqual(sum(event == "review" for event, _ in marker.events), 2)
        self.assertFalse(any(event == "repair" for event, _ in marker.events))
        self.assertFalse(plan["review"]["released_check_ids"])
        self.assertTrue(any(row["reason"] == "MODEL_REPAIR_DEFERRED" for row in plan["review"]["unresolved_ranges"]))
