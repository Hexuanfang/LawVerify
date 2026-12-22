from dataclasses import replace
from threading import Barrier, Lock
import unittest

from evidence_harness.adapters.retrieval import IndexBinding, LocalSearch
from evidence_harness.verify import Verification
from evidence_harness.service import VERIFY_PATH
import test_batch as batch
import test_reassessment_scope as sample
import test_service as fixtures
import test_verify_direction_facts as facts
from test_harness import span


SECOND_QUERY = "B-420 8000元"
SECOND_QUERY_ALT = "2025年5月12日 8000元 合成乙禾公司"
THIRD_QUERY = "B-420 合成甲星公司 合成乙禾公司 货款"


class Search:
    def __init__(self, responses, simultaneous=()):
        self.responses = responses
        self.simultaneous = set(simultaneous)
        self.barrier = Barrier(len(simultaneous)) if simultaneous else None
        self.lock = Lock()
        self.queries = []

    def search(self, query, timeout):
        with self.lock:
            self.queries.append(query)
        if query in self.simultaneous:
            self.barrier.wait(4)
        return self.responses.get(query, [])


class SeparatePaymentModel:
    def __init__(self):
        self.calls = []

    def call(self, stage, data, timeout):
        self.calls.append((stage, data, timeout))
        if stage == "split":
            return {"claims": [span(quote, data["fragment"], statement=quote)
                               for quote in (sample.FIRST, sample.SECOND)],
                    "excluded_spans": [], "overflow": False}
        evidence = data["evidence"]
        first = facts.grade("c1", evidence, [facts.cite(evidence[0], "SUPPORT"),
                                             facts.cite(evidence[1], "OPPOSE")], "FULL")
        second = (facts.grade("c2", evidence, [facts.cite(evidence[-1], "SUPPORT")], "FULL")
                  if evidence[-1]["document_id"] == "synthetic-bank-supplement"
                  else facts.grade("c2", evidence, [], "NONE"))
        grades = {"c1": first, "c2": second}
        return {"assessments": [grades[row["claim_id"]] for row in data["claims"]]}


class MultiRoundSupplementTests(unittest.TestCase):
    def setUp(self):
        self.case = sample.ReassessmentScopeTests()
        self.case.setUp()
        self.settings = replace(self.case.fixture.settings, catalog=self.case.catalog)
        self.new = self.case.catalog.retrieved({"path": "supplement-bank.docx", "text": "银行回单：" + sample.SECOND,
                                               "line_start": 1, "line_end": 1})

    def invoke(self, model, search, *, payload=None, authority=None, settings=None):
        verifier = Verification(settings or self.settings, model, search)
        with fixtures.listen(verifier, authority or self.case.authority, self.case.fixture.token) as port:
            status, response = fixtures.call(port, "POST", VERIFY_PATH, token=self.case.fixture.token,
                                             payload=payload or self.case.request)
        self.assertEqual(status, 200, response)
        return response

    def assert_proofs(self, response, expected):
        first, second = response["evidence"]["claims"]
        self.assertEqual([ref["relation"] for ref in first["references"]], ["SUPPORT", "OPPOSE"])
        self.assertEqual(first["verdict"], "CONFLICT")
        self.assertEqual(second["verdict"], expected)
        return second

    def test_s1_02_second_round_paths_overlap_and_third_round_can_find_receipt(self):
        for hit in (SECOND_QUERY_ALT, THIRD_QUERY):
            for combined in (True, False):
                with self.subTest(hit=hit, combined=combined):
                    model = sample.PaymentModel() if combined else SeparatePaymentModel()
                    search = Search({hit: [self.new]}, simultaneous=(SECOND_QUERY, SECOND_QUERY_ALT))
                    response = self.invoke(model, search)
                    second = self.assert_proofs(response, "SUPPORTED")
                    self.assertEqual(second["references"][0]["evidence_id"], self.new.evidence_id)
                    self.assertIn(sample.SECOND, search.queries)
                    self.assertEqual(search.queries.count(SECOND_QUERY_ALT), 1)
                    self.assertEqual(THIRD_QUERY in search.queries, hit == THIRD_QUERY)
                    stages = [call[0] for call in model.calls]
                    self.assertEqual(stages, ["batch_initial", "batch_reassess"] if combined
                                     else ["split", "assess", "assess"])
                    reassessed = model.calls[-1][1]["claims"]
                    self.assertEqual([row["claim_id"] for row in reassessed], ["c2"])
                    if not combined:
                        self.assertTrue(all(0 < call[2] <= 30 for call in model.calls))

    def test_s1_02_prior_support_and_opposition_survive_duplicate_or_no_new_evidence(self):
        initial = next(iter(self.case.catalog.initial.values()))
        model = sample.PaymentModel()
        search = Search({query: [initial] for query in (sample.SECOND, SECOND_QUERY, SECOND_QUERY_ALT, THIRD_QUERY)})
        response = self.invoke(model, search)
        second = self.assert_proofs(response, "NOT_FOUND")
        self.assertEqual(second["search_status"], "OK_NO_NEW")
        self.assertIn(THIRD_QUERY, search.queries)
        self.assertEqual([call[0] for call in model.calls], ["batch_initial"])

    def test_s1_02_full_initial_proof_starts_no_local_search(self):
        class Combined(batch.BatchModel):
            supports_combined_evidence = True

        authority = replace(self.case.authority, text=batch.FIRST)
        payload = self.case.request | {"fragment": batch.FIRST, "initial_evidence": [self.case.request["initial_evidence"][0]]}
        ident = payload["initial_evidence"][0]["evidence_id"]
        proof = replace(self.settings.catalog.initial[ident], text=batch.FIRST)
        settings = replace(self.settings, catalog=replace(self.settings.catalog, initial=self.settings.catalog.initial | {ident: proof}))
        model, search = Combined(), Search({})
        response = self.invoke(model, search, payload=payload, authority=authority, settings=settings)
        self.assertEqual(response["evidence"]["claims"][0]["verdict"], "SUPPORTED")
        self.assertEqual(search.queries, [])
        self.assertEqual([call[0] for call in model.calls], ["batch_initial"])

    def test_s1_02_batch_groups_reassessment_and_reuses_queries(self):
        class ClonePaymentModel(sample.PaymentModel):
            def call(self, stage, data, timeout):
                self.payload = data
                rows = []
                for item in data["items"]:
                    rows.extend(super().call(stage, data | {"items": [item]}, timeout)["items"])
                return {"items": rows}

        model, search = ClonePaymentModel(), Search({THIRD_QUERY: [self.new]})
        fragment = self.case.request["fragment"]
        seed = {"fragment": fragment, "initial_evidence": self.case.request["initial_evidence"]}
        payload = {k: v for k, v in self.case.request.items() if k not in seed}
        payload["items"] = [seed | {"fragment_id": key} for key in ("one", "two")]
        response = self.invoke(model, search, payload=payload)
        self.assertEqual(search.queries.count(sample.SECOND), 1)
        self.assertEqual(search.queries.count(THIRD_QUERY), 1)
        self.assertEqual(len(model.payload["items"]), 2)
        for item in response["items"]:
            self.assert_proofs(item, "SUPPORTED")

    def test_s1_02_structured_fetch_uses_new_in_scope_proof_only(self):
        case = facts.FactsTests()
        case.setUp()
        doc = case.fixture.settings.catalog.by_path["银行回单.txt"]
        head = {"path": doc.path, "line_start": 20, "line_end": 21}
        correct = case.fixture.settings.catalog.retrieved(head | {"text": "交易编号：B-420\n实付8000元"})
        wrong = case.fixture.settings.catalog.retrieved(head | {"text": "交易编号：A-110\n实付8000元"})
        search = Search({sample.SECOND: [wrong], SECOND_QUERY: [wrong], THIRD_QUERY: [correct]})
        model = fixtures.Model()
        result, _ = case.structured(sample.SECOND, {}, fields={"evidence_fields": {"交易编号": "B-420"}},
                                    model=model, search=search)
        self.assertEqual(result["verdict"], "SUPPORTED")
        self.assertEqual(result["evaluated_evidence_ids"], [correct.evidence_id])
        self.assertEqual(model.calls, ["assess_requirements"])

    def test_s1_02_rejects_old_generation_other_case_and_material_version(self):
        binding = IndexBinding(self.case.authority.snapshot.case_id, self.case.authority.snapshot.snapshot_id, "gen-v2")
        scope = {"case_id": binding.case_id, "snapshot_id": binding.snapshot_id, "index_generation": binding.index_generation}
        doc = self.new.document
        row = {"case_id": binding.case_id, "path": doc.path, "document_id": doc.document_id,
               "document_version": doc.document_version, "text": self.new.text, "line_start": 1, "line_end": 1}
        cases = [
            (scope | {"index_generation": "gen-v1"}, row, "INDEX_PROVENANCE_MISMATCH"),
            (scope, row | {"case_id": "another"}, "SEARCH_CASE_SCOPE_MISMATCH"),
            (scope, row | {"document_version": "stale"}, "SEARCH_DOCUMENT_VERSION_MISMATCH"),
        ]
        for provenance, item, reason in cases:
            with self.subTest(reason=reason):
                def transport(*args, **kwargs):
                    return {"scope": provenance, "results": [item]}
                model = sample.PaymentModel()
                response = self.invoke(model, LocalSearch(self.settings, transport=transport, binding=binding))
                self.assert_proofs(response, "INDETERMINATE")
                self.assertEqual(response["conclusion"]["status"], "INCOMPLETE")
                self.assertIn(reason, [issue["code"] for issue in response["evidence"]["issues"]])
                self.assertEqual([call[0] for call in model.calls], ["batch_initial"])
