import unittest
from dataclasses import replace
from threading import Barrier, Event

import test_service as fixtures
from evidence_harness.core.contracts import HarnessError
from evidence_harness.verification.review_services import ReviewServices
from evidence_harness.service import VERIFY_PATH
from evidence_harness.verification.unified import verify_document
from test_e04_statutes import RAW, detail
from test_e05_case_citation import fixture_cases
from test_harness import FIRST, SECOND, Scripted, assessment, cite, span


CASE_NUMBER = "(2024)京01民终123号"
PUBLIC_LEGAL = {"legal_egress": {"statutes": True, "guiding_cases": True,
                                "external_case_numbers": [CASE_NUMBER, "(2024)京01民终124号"]}}
DOCUMENT = (f"{FIRST}，并引用《测试条例》第十二条规定：“{RAW}”。"
            f"{SECOND}，并引用（2024）京01民终123号裁判主文：“驳回甲的请求。”。")


class FakeMCP:
    def __init__(self):
        self.calls = []

    def statute(self, name, provision, version, event, *, timeout):
        self.calls.append(("statute", name, provision, version, event))
        record = detail("sample-old", effective_from="2010-01-01", effective_until="2021-01-01",
                        provider="pkulaw", source_id="example-statute")
        return [{"provider": "pkulaw", "status": "LOCATED"}], [record]

    def case(self, number, court, version, part, *, timeout):
        self.calls.append(("case", number, court, version, part))
        sample = fixture_cases()["records"]["样例-2020-100"]
        return [{"provider": "yuandian", "status": "LOCATED"}], [
            sample | {"case_number": number, "provider": "yuandian", "source_id": "example-case"},
        ]

    def search_cases(self, query, *, timeout):
        self.calls.append(("search_cases", query))
        return [{"provider": "yuandian", "status": "LOCATED"}], [
            {"case_number": CASE_NUMBER, "status": "CANDIDATE_ONLY", "provider": "yuandian"},
        ]


def combined_fixture(fixture, *, supplement=True):
    payload = fixture.payload | {"fragment": DOCUMENT, "event_date": "2019-06-01", "stage": "second_instance"}
    initial = fixture.settings.catalog.initial["receipt-1"]
    added = fixture.ledger
    second_offset = DOCUMENT.index(SECOND)
    split = {"claims": [span(FIRST, DOCUMENT, statement=FIRST),
                        span(SECOND, DOCUMENT, statement=f"主张在二审程序中，认定或陈述{SECOND}")],
             "excluded_spans": [
                 {"start": len(FIRST), "end": second_offset, "quote": DOCUMENT[len(FIRST):second_offset], "reason": "引证文字"},
                 {"start": second_offset + len(SECOND), "end": len(DOCUMENT),
                  "quote": DOCUMENT[second_offset + len(SECOND):], "reason": "引证文字"},
             ], "overflow": False}
    known = [initial.evidence_id, added.evidence_id]
    model = Scripted(split, {"assessments": [
        assessment("c1", known[:1], "FULL", [cite(initial)]), assessment("c2", known[:1]),
    ]}, {"assessments": [assessment("c1", known, "FULL", [cite(initial)]), assessment("c2", known, "FULL", [cite(added)])]})
    search = fixtures.Retrieval([added] if supplement else [])
    return payload, model, search


class UnifiedTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ServiceTests()
        self.fixture.setUp()
        self.mcp = FakeMCP()

    def verify(self, payload, *, model=None, search=None, settings=None, profile=None):
        fixture = self.fixture
        settings = settings or replace(fixture.settings, allow_model_transfer=False)
        verifier = fixtures.Verification(settings, model or fixtures.Model(), search or fixtures.Retrieval())
        authority = replace(fixture.authority, text=payload["fragment"])
        review = ReviewServices(authority, settings.catalog, profile=PUBLIC_LEGAL | (profile or {}), legal_sources=self.mcp)
        return verify_document(verifier, authority, review, payload)

    def test_legal_only_plan_keeps_unchecked_facts_pending(self):
        payload = self.fixture.payload | {"fragment": DOCUMENT, "event_date": "2019-06-01", "stage": "second_instance"}
        model = fixtures.Model()
        result = self.verify(payload, model=model, profile={"review_categories": ["legal"]})
        self.assertEqual(model.calls, [])
        self.assertEqual(result["conclusion"]["status"], "INCOMPLETE")
        self.assertEqual(result["evidence"]["claims"], [])
        self.assertTrue(result["evidence"]["unprocessed_spans"])
        self.assertEqual(len(result["legal_references"]["items"]), 2)

    def test_combines_model_supplement_and_linked_legal_sources_over_http(self):
        fixture = self.fixture
        request, model, search = combined_fixture(fixture)
        verifier = fixtures.Verification(fixture.settings, model, search)
        authority = replace(fixture.authority, text=DOCUMENT)
        with fixtures.listen(verifier, authority, fixture.token, legal_sources=self.mcp, review_profile=PUBLIC_LEGAL) as port:
            code, response = fixtures.call(port, "POST", VERIFY_PATH, payload=request, token=fixture.token)
        self.assertEqual(code, 200)
        self.assertEqual(response["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")
        self.assertEqual([call[0] for call in model.calls], ["split", "assess", "assess"])
        for _, payload, _ in model.calls:
            self.assertEqual(payload["procedure"], {"track": "litigation", "stage": "second_instance"})
        self.assertEqual(search.queries, [SECOND])
        first, second = response["evidence"]["claims"]
        self.assertEqual(second["search_status"], "OK_WITH_NEW")
        self.assertEqual([first["references"][0]["evidence_id"], second["references"][0]["evidence_id"]],
                         ["receipt-1", "ledger-new"])
        statute, case = response["legal_references"]["items"]
        self.assertEqual(statute["claim_ids"], [first["claim_id"]])
        self.assertEqual(case["claim_ids"], [second["claim_id"]])
        self.assertEqual(statute["verification"]["temporal_status"], "WITHIN_DOCUMENTED_WINDOW")
        self.assertEqual(case["verification"]["citation"]["status"], "VERIFIED_QUOTE")
        for item in (statute, case):
            anchor = item["anchor"]
            self.assertEqual(request["fragment"][anchor["start"]:anchor["end"]], anchor["quote"])
        calls = {call[0]: call[1:] for call in self.mcp.calls}
        self.assertEqual(calls["statute"][:3], ("测试条例", "第十二条", None))
        self.assertEqual(calls["case"], (CASE_NUMBER, None, None, "disposition"))

    def test_statute_and_case_queries_can_overlap_without_reordering_citations(self):
        overlap = Barrier(2, timeout=2)

        class ParallelMCP(FakeMCP):
            def statute(self, *args, **kwargs):
                overlap.wait()
                return super().statute(*args, **kwargs)

            def case(self, *args, **kwargs):
                overlap.wait()
                return super().case(*args, **kwargs)

        self.mcp = ParallelMCP()
        fragment = "《测试条例》第十二条；（2024）京01民终123号。"
        result = self.verify(self.fixture.payload | {"fragment": fragment})
        self.assertEqual([(row["citation_id"], row["kind"], row["status"])
                          for row in result["legal_references"]["items"]],
                         [("legal-1", "statute", "SOURCE_LINKED"), ("legal-2", "case", "SOURCE_LINKED")])

    def test_reports_not_found_when_supplement_returns_no_evidence(self):
        fixture = self.fixture
        request, model, search = combined_fixture(fixture, supplement=False)
        response = self.verify(request, model=model, search=search, settings=fixture.settings)
        self.assertEqual(response["conclusion"]["status"], "REVIEW_REQUIRED")
        self.assertEqual(response["evidence"]["claims"][1]["verdict"], "NOT_FOUND")
        self.assertEqual(len(search.queries), 1)

    def test_long_supplement_query_stays_within_local_search_limit(self):
        fragment = "设备货款" * 150
        payload = self.fixture.payload | {"fragment": fragment, "initial_evidence": []}
        model = Scripted({"claims": [span(fragment, fragment, statement="核对付款记录")],
                          "excluded_spans": [], "overflow": False})
        search = fixtures.Retrieval()
        response = self.verify(payload, model=model, search=search, settings=self.fixture.settings)
        self.assertEqual(search.queries, [fragment[:512]])
        self.assertEqual(response["evidence"]["claims"][0]["verdict"], "NOT_FOUND")

    def test_legal_lookup_overlaps_evidence_analysis_and_links_after_both(self):
        facts_started = Event()
        legal_started = Event()

        class OverlapMCP(FakeMCP):
            def statute(self, *args, **kwargs):
                if not facts_started.wait(2):
                    raise AssertionError("事实核验未与法源查询重叠")
                legal_started.set()
                return super().statute(*args, **kwargs)

        class OverlapModel:
            def call(self, stage, data, timeout):
                if stage == "split":
                    facts_started.set()
                    if not legal_started.wait(2):
                        raise AssertionError("法源查询未与事实核验重叠")
                return scripted.call(stage, data, timeout)

        fixture = self.fixture
        request, scripted, search = combined_fixture(fixture)
        self.mcp = OverlapMCP()
        response = self.verify(request, model=OverlapModel(), search=search, settings=fixture.settings)
        self.assertEqual(response["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")
        self.assertEqual(response["legal_references"]["items"][0]["claim_ids"], ["c1"])
        self.assertEqual(response["legal_references"]["items"][1]["claim_ids"], ["c2"])

    def test_deduplicates_lookups_and_keeps_public_candidates_distinct(self):
        payload = self.fixture.payload | {"fragment": "援引《测试条例》第十二条、《测试条例》第十二条及指导案例第123号。另见《测试条例》。"}
        response = self.verify(payload)
        self.assertEqual(response["conclusion"]["status"], "INCOMPLETE")
        items = response["legal_references"]["items"]
        self.assertEqual(items[2]["verification"]["source_status"], "CANDIDATES_FOUND")
        self.assertEqual(items[3]["verification"]["source_status"], "PROVISION_REQUIRED")
        self.assertEqual([item["verification"]["citation"]["status"] for item in items[:2]], ["SOURCE_LOCATED"] * 2)
        self.assertCountEqual([call[0] for call in self.mcp.calls], ["statute", "search_cases"])

    def test_budget_failure_keeps_later_independent_results_and_private_case_stays_local(self):
        class FailedStatute(FakeMCP):
            def statute(self, name, provision, version, event, *, timeout):
                raise HarnessError("MCP_TIMEOUT")

        self.mcp = FailedStatute()
        payload = self.fixture.payload | {"fragment": "《测试条例》第十二条；（2024）京01民终123号；（2024）京01民终124号。"}
        response = self.verify(payload, profile={"case_file_citations": {"（2024）京01民终123号": "receipt-1"}})
        first, second, third = response["legal_references"]["items"]
        self.assertEqual(first["verification"]["error"], "MCP_TIMEOUT")
        self.assertEqual(second["verification"]["source_type"], "CASE_FILE")
        self.assertEqual(third["verification"]["citation"]["status"], "SOURCE_LOCATED")
        self.assertEqual(self.mcp.calls, [("case", "(2024)京01民终124号", None, None, None)])

    def test_bounds_public_queries_and_does_not_query_for_rejected_inputs(self):
        fragment = "，".join(f"《测试条例》第{idx}条" for idx in range(1, 8))
        fragment += "；（2024）京01民终123号；（2024）京01民终124号；《测试条例》第8条、第9条、第10条、第11条。"
        payload = self.fixture.payload | {"fragment": fragment}
        with self.assertRaisesRegex(HarnessError, "UNVERIFIED_INITIAL_EVIDENCE"):
            self.verify(payload | {"initial_evidence": [{"evidence_id": "untrusted"}]})
        self.assertEqual(self.mcp.calls, [])
        result = self.verify(payload)
        self.assertEqual(len(self.mcp.calls), 8)
        self.assertEqual(len(result["legal_references"]["items"]), 12)
        self.assertEqual(result["legal_references"]["issues"][0]["code"], "LEGAL_REFERENCE_LIMIT")
        self.assertEqual(result["legal_references"]["issues"][1],
                         {"code": "LEGAL_QUERY_LIMIT", "citation_id": "legal-9"})
        self.assertIn(("case", CASE_NUMBER, None, None, None), self.mcp.calls)
        self.assertFalse(any(call[0] == "case" and "124号" in call[1] for call in self.mcp.calls))
