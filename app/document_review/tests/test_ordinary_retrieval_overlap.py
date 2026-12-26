import shutil
import unittest
from threading import Event
from unittest.mock import patch

from document_review.association import associate, attach_evidence, get_json, put_json
from document_review.desktop import LocalParagraphMarker
from document_review.task_flow import DocumentFlow, bind
import test_decomposition_association as fixture_module
from test_claim_preparation_overlap import DelayedMarker
from test_decomposition_review import FACT_SOURCES


class OrdinaryRetrievalOverlapTests(unittest.TestCase):
    def test_actual_association_matches_serial_path_and_overlaps_independent_model_stage(self):
        fixture = fixture_module.D6AssociationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        quotes = [f"甲于5月1日实际交付{i}元" for i in range(100, 113)]
        specs = [(quote, "E-FACT", "AFFIRM", "ASSERTED", FACT_SOURCES) for quote in quotes]
        fixtures = [("凭证.pdf", "receipt", "。".join(quotes) + "。")]
        fixture.case("民事起诉状", [quote + "。" for quote in quotes], fixtures, specs)
        _, index, scope, _, _, _, _ = fixture.info
        original = index.parent
        other = fixture.root / "candidate"
        other.mkdir()
        shutil.copy2(index, other / "index.sqlite")
        corpus = fixture.root / "materials"
        corpus.mkdir()
        for directory in (original, other):
            put_json(directory / "build.json", {"scope": scope, "corpus": str(corpus)})
        ordinary_started, cloud_started, screening_started = Event(), Event(), Event()

        class Marker(DelayedMarker):
            def mark(self, report):
                return LocalParagraphMarker().mark(report)

        class CandidateMarker(Marker):
            claim_parallel_screening = True

            def mark(self, report):
                screening_started.set()
                if not cloud_started.wait(3):
                    raise AssertionError("paragraph screening did not overlap extraction")
                return super().mark(report)

            def extract_claims(self, batch):
                cloud_started.set()
                if not screening_started.wait(3):
                    raise AssertionError("extraction did not overlap paragraph screening")
                if not ordinary_started.wait(3):
                    raise AssertionError("ordinary retrieval did not overlap extraction")
                return super().extract_claims(batch)

        def overlap_attach(*args, **kwargs):
            ordinary_started.set()
            if not cloud_started.wait(3):
                raise AssertionError("ordinary retrieval did not overlap the independent model phase")
            return attach_evidence(*args, **kwargs)

        procedure = {"track": "litigation", "stage": "first_instance"}
        context = {"confirmed_type": "民事起诉状", "model_transfer_allowed": True, "persist_reviewed": True}
        baseline = Marker(specs)
        candidate = CandidateMarker(specs)
        progress = []
        document = original / "draft.docx"
        with (patch("document_review.association._ENABLE_ORDINARY_RETRIEVAL_OVERLAP", False),
              patch("document_review.claim_preparation._ENABLE_INDEPENDENT_CLAIM_OVERLAP", False)):
            associate(original, document, baseline, procedure, models={}, decomposition_context=context)
        trace = []
        flow = DocumentFlow("test-complex", observer=lambda event, parents: trace.append((event, parents)))
        with (bind(flow), patch("document_review.association._ENABLE_ORDINARY_RETRIEVAL_OVERLAP", True),
              patch("document_review.claim_preparation._ENABLE_INDEPENDENT_CLAIM_OVERLAP", True),
              patch("document_review.association.attach_evidence", side_effect=overlap_attach)):
            associate(other, document, candidate, procedure, models={}, decomposition_context=context,
                      progress=lambda *event: progress.append(event))
        stages = {event.action: event.task_id for event, _ in trace if event.state == "started"}
        parents = {event.action: deps for event, deps in trace if event.state == "started"}
        self.assertTrue({"D0", "D1", "D2", "D3", "D4", "D5", "D5.audit", "D6", "F2.coverage",
                         "F2.structure", "F3.normalize", "F5.retrieve", "F7.prepare", "F9.release"} <= stages.keys())
        self.assertIn(stages["D2"], parents["F2.structure"])
        self.assertIn(stages["D4"], parents["F3.normalize"])
        self.assertEqual({parent for event, deps in trace if event.action == "F9.release" for parent in deps},
                         {stages["D5"], stages["D6"]})
        self.assertIn(stages["D6.candidates"], parents["D6"])
        self.assertEqual({parent for event, deps in trace if event.action == "F7.prepare" for parent in deps},
                         {stages["D3"], stages["D5.audit"]})
        for name in ("case.catalog.json", "case.snapshot.json", "connections.json", "decomposition-plan.json",
                     "decomposition-reviewed.json", "coverage-inventory.json", "review-plan.json", "ordinary-selection.json"):
            self.assertEqual(get_json(original / "associated" / name), get_json(other / "associated" / name), name)
        self.assertEqual(sorted(map(repr, baseline.events)), sorted(map(repr, candidate.events)))
        self.assertEqual(candidate.peak, 2)
        stages = [stage for stage, _, _ in progress]
        self.assertLess(stages.index("paragraph_screening"), stages.index("decomposition_extract"))
        self.assertLess(stages.index("decomposition_review"), stages.index("recall_candidates"))
