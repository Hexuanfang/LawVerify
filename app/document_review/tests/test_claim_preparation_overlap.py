import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import sleep
from unittest.mock import patch

from document_review.claim_batches import ClaimBatchCache
from document_review.claim_preparation import independent_overlap_allowed, prepare_independent_claims
from document_review.decomposition_claims import extract_decomposition
from document_review.decomposition_review import review_decomposition
import test_decomposition_review as review_fixture
from test_decomposition_review import FixedReview, FACT_SOURCES


class DelayedMarker(FixedReview):
    gateway = True
    claim_parallelism = 2
    claim_batch_items = 6
    claim_batch_characters = 450
    claim_defer_transient = True

    def __init__(self, specifications, **kwargs):
        super().__init__(specifications, **kwargs)
        self.lock = Lock()
        self.active = self.peak = 0
        self.starts = []

    def invoke(self, method, batch):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.starts.append(method.__name__)
        try:
            sleep(.025)
            return method(batch)
        finally:
            with self.lock:
                self.active -= 1

    def extract_claims(self, batch):
        return self.invoke(super().extract_claims, batch)

    def review_claims(self, batch):
        return self.invoke(super().review_claims, batch)


class IndependentPreparationTests(unittest.TestCase):
    def test_shared_slots_preserve_requests_output_checkpoints_and_progress_order(self):
        fixture = review_fixture.D5ReviewTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        quotes = [f"甲于5月1日实际交付{i}元" for i in range(100, 113)]
        specifications = [(quote, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES) for quote in quotes]
        structure = fixture.structure("事实与理由", *[quote + "。" for quote in quotes], online=True)
        root = Path(self.enterContext(TemporaryDirectory()))
        baseline = DelayedMarker(specifications)
        candidate = DelayedMarker(specifications)
        candidate.claim_preparation_parallelism = 3
        for label, marker in (("baseline", baseline), ("candidate", candidate)):
            folder = root / label
            folder.mkdir()
            marker.claim_batch_cache = ClaimBatchCache(folder, {"identity": "same"})
        expected = review_decomposition(structure, extract_decomposition(structure, baseline), baseline)
        progress = []
        with patch("document_review.claim_preparation._ENABLE_INDEPENDENT_CLAIM_OVERLAP", False):
            self.assertFalse(independent_overlap_allowed(structure, candidate))
        with patch("document_review.claim_preparation._ENABLE_INDEPENDENT_CLAIM_OVERLAP", True):
            self.assertTrue(independent_overlap_allowed(structure, candidate))
            actual = prepare_independent_claims(structure, candidate, progress=lambda *event: progress.append(event))
        self.assertEqual(actual, expected)
        self.assertEqual(sorted(map(repr, candidate.events)), sorted(map(repr, baseline.events)))
        self.assertEqual(candidate.peak, 3)
        self.assertEqual(set(candidate.starts[:2]), {"extract_claims", "review_claims"})
        stages = [event[0] for event in progress]
        first_review = stages.index("decomposition_review")
        self.assertNotIn("decomposition_extract", stages[first_review:])
        self.assertNotIn("decomposition_normalize", stages[first_review:])
        candidate.events.clear()
        self.assertEqual(prepare_independent_claims(structure, candidate), expected)
        self.assertEqual(candidate.events, [])

    def test_independent_transport_failure_preserves_original_unresolved_and_repair_behavior(self):
        fixture = review_fixture.D5ReviewTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        quotes = [f"甲于5月1日实际交付{i}元" for i in range(100, 113)]
        specifications = [(quote, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES) for quote in quotes]
        structure = fixture.structure("事实与理由", *[quote + "。" for quote in quotes], online=True)
        baseline = DelayedMarker(specifications, failed_review=True)
        candidate = DelayedMarker(specifications, failed_review=True)
        expected = review_decomposition(structure, extract_decomposition(structure, baseline), baseline)
        actual = prepare_independent_claims(structure, candidate)
        self.assertEqual(actual, expected)
        self.assertEqual(sorted(map(repr, candidate.events)), sorted(map(repr, baseline.events)))
        self.assertLessEqual(candidate.peak, 2)
