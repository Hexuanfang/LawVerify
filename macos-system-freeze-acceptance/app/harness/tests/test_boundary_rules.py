from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from threading import Thread
import unittest
from unittest.mock import patch

import test_service as fixtures
from evidence_harness.adapters.retrieval import IndexBinding, LocalSearch
from evidence_harness.service import VERIFY_PATH
from evidence_harness.verify import Verification
from test_batch import BatchModel
from test_harness import FIRST, Scripted, assessment, cite, split
from test_unified import FakeMCP


@contextmanager
def search_fixture(settings, binding, response):
    requests = []
    token = "synthetic-search-test-token"

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/search" or self.headers.get("Authorization") != f"Bearer {token}":
                self.send_error(401)
                return
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            data = json.dumps(response, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = replace(settings.retrieval, url=f"http://127.0.0.1:{server.server_port}/search")
        try:
            with patch.dict(os.environ, {endpoint.key_env: token}):
                yield LocalSearch(replace(settings, retrieval=endpoint), binding=binding), requests
        finally:
            server.shutdown()
            thread.join(5)


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ServiceTests()
        self.fixture.setUp()
        self.snapshot = self.fixture.authority.snapshot
        self.scope = {"case_id": self.snapshot.case_id, "snapshot_id": self.snapshot.snapshot_id,
                      "index_generation": "current-index"}
        doc = self.fixture.settings.catalog.by_path["合同对账单.txt"]
        self.row = {"case_id": self.snapshot.case_id, "document_id": doc.document_id,
                    "document_version": doc.document_version, "path": doc.path, "text": FIRST,
                    "line_start": 2, "line_end": 2}

    def invoke(self, payload, model, retrieval, *, authority=None, **options):
        verifier = Verification(self.fixture.settings, model, retrieval)
        with fixtures.listen(verifier, authority or self.fixture.authority, self.fixture.token, **options) as port:
            return fixtures.call(port, "POST", VERIFY_PATH, payload=payload, token=self.fixture.token)

    def test_br01_rejects_stale_fragment_and_snapshot_before_tools(self):
        model, search, mcp = Scripted(), fixtures.Retrieval(), FakeMCP()
        payload = self.fixture.payload | {"fragment": FIRST + "。《测试条例》第十二条。"}
        code, result = self.invoke(payload, model, search, legal_sources=mcp)
        self.assertEqual((code, result["error"]), (400, "FRAGMENT_NOT_IN_SNAPSHOT"))
        payload = self.fixture.payload | {"snapshot": {**self.fixture.payload["snapshot"], "parse_version": "stale"}}
        code, result = self.invoke(payload, model, search, legal_sources=mcp)
        self.assertEqual((code, result["error"]), (409, "SNAPSHOT_MISMATCH"))
        payload = self.fixture.payload | {"initial_evidence": [{"evidence_id": "foreign-evidence"}]}
        code, result = self.invoke(payload, model, search, legal_sources=mcp)
        self.assertEqual((code, result["error"]), (400, "UNVERIFIED_INITIAL_EVIDENCE"))
        self.assertEqual((model.calls, search.queries, mcp.calls), ([], [], []))

    def test_br01_batch_rejects_ambiguous_or_old_items_without_blocking_valid_item(self):
        authority = replace(self.fixture.authority, text=FIRST + "。重复原句。重复原句。")
        items = [{"fragment_id": "repeated", "fragment": "重复原句", "initial_evidence": []},
                 {"fragment_id": "stale", "fragment": "旧稿内容", "initial_evidence": []},
                 {"fragment_id": "current", "fragment": FIRST, "initial_evidence": [{"evidence_id": "receipt-1"}]}]
        root_keys = ("schema_version", "snapshot", "track", "stage")
        payload = {key: self.fixture.payload[key] for key in root_keys} | {"items": items}
        model = BatchModel()
        code, result = self.invoke(payload, model, fixtures.Retrieval(), authority=authority)
        self.assertEqual(code, 200)
        self.assertEqual([item.get("error") for item in result["items"]],
                         ["AMBIGUOUS_SNAPSHOT_FRAGMENT", "FRAGMENT_NOT_IN_SNAPSHOT", None])
        self.assertEqual(result["items"][2]["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")
        self.assertEqual([item["fragment_id"] for item in model.calls[0][1]["items"]], ["b3"])

    def test_br01_same_path_old_index_or_material_and_cross_case_fail_closed(self):
        variants = (
            ({"scope": {**self.scope, "index_generation": "old-index"}, "results": [self.row]}, "INDEX_PROVENANCE_MISMATCH"),
            ({"scope": self.scope, "results": [self.row | {"document_version": "stale"}]}, "SEARCH_DOCUMENT_VERSION_MISMATCH"),
            ({"scope": self.scope, "results": [self.row, self.row | {"case_id": "another-case"}]}, "SEARCH_CASE_SCOPE_MISMATCH"),
            ({"results": []}, "UNVERIFIED_INDEX_PROVENANCE"),
        )
        for response, error in variants:
            with self.subTest(error=error):
                model = Scripted(split(FIRST, (FIRST,)))
                payload = self.fixture.payload | {"fragment": FIRST, "initial_evidence": []}
                with search_fixture(self.fixture.settings, IndexBinding(**self.scope), response) as (retrieval, requests):
                    code, result = self.invoke(payload, model, retrieval)
                self.assertEqual(len(requests), 1)
                self.assertEqual(code, 200)
                self.assertEqual(result["conclusion"]["status"], "INCOMPLETE")
                self.assertEqual(result["evidence"]["issues"][0]["code"], error)
                self.assertEqual(result["evidence"]["claims"][0]["references"], [])
                self.assertEqual([call[0] for call in model.calls], ["split"])

    def test_br01_current_index_provenance_allows_supplement_and_reassessment(self):
        evidence = self.fixture.settings.catalog.retrieved(self.row)
        model = Scripted(split(FIRST, (FIRST,)), {"assessments": [assessment("c1", [evidence.evidence_id], "FULL", [cite(evidence)])]})
        response = {"scope": self.scope, "results": [self.row]}
        payload = self.fixture.payload | {"fragment": FIRST, "initial_evidence": []}
        with search_fixture(self.fixture.settings, IndexBinding(**self.scope), response) as (retrieval, requests):
            code, result = self.invoke(payload, model, retrieval)
        self.assertEqual(len(requests), 1)
        self.assertEqual(code, 200)
        self.assertEqual(result["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")
        self.assertEqual(result["evidence"]["claims"][0]["references"][0]["document_version"], self.row["document_version"])
        self.assertEqual([call[0] for call in model.calls], ["split", "assess"])
        self.assertTrue(all(timeout <= 30 for _, _, timeout in model.calls))

    def test_br01_unconfigured_index_does_not_run_a_search(self):
        model = Scripted(split(FIRST, (FIRST,)))
        binding = IndexBinding(self.snapshot.case_id, self.snapshot.snapshot_id, None)
        payload = self.fixture.payload | {"fragment": FIRST, "initial_evidence": []}
        with search_fixture(self.fixture.settings, binding, {"results": []}) as (retrieval, requests):
            code, result = self.invoke(payload, model, retrieval)
        self.assertEqual(code, 200)
        self.assertEqual(requests, [])
        self.assertEqual(result["evidence"]["issues"][0]["code"], "INDEX_PROVENANCE_REQUIRED")

    def test_br01_rejects_older_snapshot_without_affecting_later_request(self):
        current = self.fixture.payload | {"fragment": FIRST, "initial_evidence": []}
        stale = current | {"snapshot": current["snapshot"] | {"document_version": "old"}}
        model = Scripted(split(FIRST, (FIRST,)), split(FIRST, (FIRST,)))
        verifier = Verification(self.fixture.settings, model, fixtures.Retrieval())
        with fixtures.listen(verifier, self.fixture.authority, self.fixture.token) as port:
            for request, expected_status in ((current, 200), (stale, 409), (current, 200)):
                status, payload = fixtures.call(port, "POST", VERIFY_PATH, payload=request, token=self.fixture.token)
                self.assertEqual(status, expected_status)
                if status == 200:
                    self.assertEqual(payload["snapshot"], current["snapshot"])
                else:
                    self.assertEqual(payload["error"], "SNAPSHOT_MISMATCH")
        self.assertEqual([call[0] for call in model.calls], ["split", "split"])

    def test_br02_model_and_mcp_permissions_are_independent(self):
        text = f"{FIRST}。《测试条例》第十二条；（2024）京01民终123号；（2024）京01民终124号。"
        authority = replace(self.fixture.authority, text=text)
        payload = self.fixture.payload | {"fragment": text, "event_date": "2019-06-01"}
        receipt = self.fixture.settings.catalog.initial["receipt-1"]
        profile = {"legal_egress": {"statutes": True, "external_case_numbers": ["（2024）京01民终123号"]}}

        original = self.fixture.settings
        self.fixture.settings = replace(original, allow_model_transfer=False)
        model, mcp = Scripted(), FakeMCP()
        code, result = self.invoke(payload, model, fixtures.Retrieval(), authority=authority, legal_sources=mcp,
                                   review_profile=profile)
        self.assertEqual(code, 200)
        self.assertEqual(model.calls, [])
        self.assertCountEqual(mcp.calls, [("statute", "测试条例", "第十二条", None, date(2019, 6, 1)),
                                          ("case", "(2024)京01民终123号", None, None, None)])
        self.assertEqual(result["legal_references"]["items"][2]["verification"]["source_status"], "MCP_EGRESS_NOT_AUTHORIZED")

        self.fixture.settings = original
        model = Scripted(split(text, (FIRST,)), {"assessments": [assessment("c1", [receipt.evidence_id], "FULL", [cite(receipt)])]})
        mcp = FakeMCP()
        code, result = self.invoke(payload, model, fixtures.Retrieval(), authority=authority, legal_sources=mcp)
        self.assertEqual(code, 200)
        self.assertEqual(mcp.calls, [])
        self.assertEqual([call[0] for call in model.calls], ["split", "assess"])
        self.assertEqual(result["evidence"]["claims"][0]["verdict"], "SUPPORTED")
        self.assertEqual({row["verification"]["source_status"] for row in result["legal_references"]["items"]},
                         {"MCP_EGRESS_NOT_AUTHORIZED"})

    def test_br02_known_local_case_takes_priority_even_if_public_lookup_is_permitted(self):
        text = "（2024）京01民终123号；指导案例第123号。"
        authority = replace(self.fixture.authority, text=text)
        payload = self.fixture.payload | {"fragment": text}
        self.fixture.settings = replace(self.fixture.settings, allow_model_transfer=False)
        profile = {"case_file_citations": {"（2024）京01民终123号": "receipt-1"},
                   "legal_egress": {"guiding_cases": True, "external_case_numbers": ["(2024)京01民终123号"]}}
        mcp = FakeMCP()
        code, result = self.invoke(payload, Scripted(), fixtures.Retrieval(), authority=authority, legal_sources=mcp,
                                   review_profile=profile)
        self.assertEqual(code, 200)
        self.assertEqual(mcp.calls, [("search_cases", "指导案例第123号")])
        self.assertEqual(result["legal_references"]["items"][0]["verification"]["source_type"], "CASE_FILE")

    def test_br03_confirmed_opposition_and_mcp_timeout_are_both_visible(self):
        class TimeoutMCP(FakeMCP):
            def statute(self, name, provision, version, event, *, timeout):
                return [{"provider": "yuandian", "status": "TIMEOUT"}], []

        text = f"{FIRST}。《测试条例》第十二条。"
        authority = replace(self.fixture.authority, text=text)
        evidence = self.fixture.settings.catalog.initial["receipt-1"]
        initial = {"assessments": [assessment("c1", [evidence.evidence_id], "NONE", [cite(evidence, "OPPOSE")])]}
        model = Scripted(split(text, (FIRST,)), initial)
        payload = self.fixture.payload | {"fragment": text}
        code, response = self.invoke(payload, model, fixtures.Retrieval(), authority=authority, legal_sources=TimeoutMCP(),
                                     review_profile={"legal_egress": {"statutes": True}})
        self.assertEqual(code, 200)
        self.assertEqual(response["conclusion"]["status"], "INCOMPLETE")
        self.assertEqual(response["conclusion"]["claim_counts"], {"CONTRADICTED": 1})
        self.assertEqual(response["evidence"]["claims"][0]["references"][0]["relation"], "OPPOSE")
        self.assertEqual(response["legal_references"]["issues"], [{"code": "TIMEOUT", "citation_id": "legal-1"}])
        self.assertEqual(response["legal_references"]["items"][0]["verification"]["source_status"], "TIMEOUT")

    def test_br03_source_only_and_same_sentence_link_show_actual_coverage(self):
        text = f"{FIRST}，《测试条例》第十二条。"
        authority = replace(self.fixture.authority, text=text)
        evidence = self.fixture.settings.catalog.initial["receipt-1"]
        initial = {"assessments": [assessment("c1", [evidence.evidence_id], "FULL", [cite(evidence)])]}
        code, result = self.invoke(self.fixture.payload | {"fragment": text}, Scripted(split(text, (FIRST,)), initial),
                                   fixtures.Retrieval(), authority=authority, legal_sources=FakeMCP(),
                                   review_profile={"legal_egress": {"statutes": True}})
        self.assertEqual(code, 200)
        entry, = result["legal_references"]["items"]
        self.assertEqual(entry["link_basis"], "SAME_SENTENCE")
        self.assertEqual(entry["verification"]["citation"]["status"], "SOURCE_LOCATED")
        self.assertEqual(entry["verification"]["temporal_status"], "EVENT_DATE_UNKNOWN")
        self.assertEqual(result["legal_references"]["issues"], [])
