import io
import json
import unittest
from concurrent.futures import Future
from dataclasses import replace
from datetime import date
from threading import Barrier
from time import monotonic
from unittest.mock import patch

import test_service as fixtures
from test_verify_direction_case_search import NEGATIVE, POSITIVE, PUBLIC_NUMBER, SearchSource, activate
from test_verify_direction_reasoning import ArgumentFixture
from evidence_harness.adapters.mcp import MCPConnection, _sse
from evidence_harness.core.contracts import HarnessError
from evidence_harness.legal.legal_mcp import LegalMCP, PKULAW_CASE_KEYWORD, URLS
from evidence_harness.legal.legal_references import reusable_article
from evidence_harness.legal.legal_references import references_in, schedule_references
from evidence_harness.verification.case_legal import CaseLegalResults
from evidence_harness.verification.review_services import ReviewServices
from evidence_harness.service import VERIFY_PATH
from evidence_harness.runtime.skill_runtime import skill_handler
from test_e04_statutes import RAW


class Script:
    def __init__(self, *events):
        self.events = iter(events)
        self.calls = []

    def connect(self, endpoint, token, deadline):
        return MCPConnection(endpoint, token, deadline, transport=self.http)

    def http(self, endpoint, headers, payload, deadline, method="POST"):
        if method == "DELETE":
            if "MCP-Session-Id" not in headers:
                raise AssertionError("session not propagated")
            return None, None
        rpc_method = payload["method"]
        self.calls.append((endpoint, payload))
        if rpc_method == "initialize":
            if "MCP-Session-Id" in headers:
                raise AssertionError("session reused across providers")
            value = {"protocolVersion": "2025-03-26"}
        else:
            if headers.get("MCP-Session-Id") != "sample-session" or headers.get("MCP-Protocol-Version") != "2025-03-26":
                raise AssertionError("version/session not propagated")
            if rpc_method == "notifications/initialized":
                return None, None
            expected, body = next(self.events)
            actual = payload["params"].get("name") if rpc_method == "tools/call" else rpc_method
            if expected != actual:
                raise AssertionError((expected, actual))
            if isinstance(body, Exception):
                raise body
            value = body if rpc_method == "tools/list" else {"structuredContent": body}
        return {"jsonrpc": "2.0", "id": payload["id"], "result": value}, "sample-session"


def local_token(name):
    return "test-fixture-token"


def case_search_source(yuan, pku, connect_barrier=None):
    scripts = {URLS["yuandian"]["case"]: Script(("yuandian_semantic_search_cases", yuan)),
               URLS["pkulaw"]["case"]: Script(("search_cases", pku))}
    deadlines = {}

    def connect(endpoint, token, deadline):
        deadlines[endpoint] = deadline
        if connect_barrier is not None:
            connect_barrier.wait(3)
        return scripts[endpoint].connect(endpoint, token, deadline)

    return LegalMCP(connect=connect, get_key=local_token), deadlines


def yuan_only_token(name):
    if name != "YUANDIAN_MCP_TOKEN":
        raise HarnessError("MISSING_OR_INVALID_API_KEY")
    return local_token(name)


def pkulaw_history_fixture():
    law = "测试条例"
    old = {"gid": "pku-old", "version_ref": "2010修正", "issue_date": "2010-02-26",
           "implement_date": "2010-04-01", "superseded_on": "2021-06-01",
           "is_current_anchor": False, "citation": {"law_title": law, "url": "https://example.invalid/old"}}
    new = {"gid": "pku-new", "version_ref": "2020修正", "issue_date": "2020-11-11",
           "implement_date": "2021-06-01", "superseded_on": None,
           "is_current_anchor": True, "citation": {"law_title": law, "url": "https://example.invalid/new"}}
    chain = {"law_title": law, "chain_coverage": "graph", "total_versions": 2,
             "current_version": new, "versions": [old, new]}
    timeline = []
    for row in (new, old):
        timeline.append({"gid": row["gid"], "version_ref": row["version_ref"], "article_number": "12.0",
                         "implement_date": row["implement_date"], "is_current_anchor": row["is_current_anchor"],
                         "citation": {**row["citation"], "article_number": "12.0"},
                         "article_content": RAW if row == old else "本条新版本原文。"})
    return chain, {"law_title": law, "article_number": "12.0", "timeline": timeline}


class MCPTests(unittest.TestCase):
    def test_topic_discovery_keeps_provider_text_separate_from_verified_citations(self):
        script = Script(("search_law_articles", {"results": [
            {"law_title": "示例规则", "article_label": "第一条", "gid": "l1",
             "article_content": "<p>合成法条原文</p>", "url": "https://example.org/law?gid=l1&private=discard"},
            {"law_title": "无原文规则", "article_label": "第二条", "gid": "l2"}]}),
            ("search_cases", {"ordinary_cases": [{"case_number": "合成案号", "gid": "c1",
                                                   "courthouse_name": "示例法院", "referee_result": "合成裁判摘要"}]}))
        source = LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=local_token)
        source.order = ("pkulaw",)
        _, (law,) = source.search_statutes("减损义务")
        self.assertEqual(law["text"], "合成法条原文")
        self.assertEqual(law["status"], "CANDIDATE_ONLY")
        self.assertEqual(law["url"], "https://example.org/law?gid=l1")
        _, (case,) = source.search_cases("减损义务 予以支持", include_excerpt=True)
        self.assertEqual(case["excerpt"], "合成裁判摘要")
        self.assertEqual(case["status"], "CANDIDATE_ONLY")

    def test_desktop_case_timeout_respects_remaining_run_budget(self):
        with patch.dict("os.environ", {"LAWVERIFY_DESKTOP_GATEWAY": "1", "LAWVERIFY_MCP_PROVIDERS": "pkulaw"}):
            source = LegalMCP()
            with patch.object(source, "_attempt", return_value=("NOT_FOUND", [])) as attempt:
                source.search_cases("合成检索词", timeout=90)
                self.assertGreater(attempt.call_args.args[2] - monotonic(), 40)
                source.case(PUBLIC_NUMBER, timeout=5)
                self.assertLessEqual(attempt.call_args.args[2] - monotonic(), 5)
                source.statute("合成规定", "第一条", timeout=90)
                self.assertLessEqual(attempt.call_args.args[2] - monotonic(), 18)
            self.assertEqual(LegalMCP({"timeout_seconds": 8}).case_timeout, 8)

    def test_version_list_is_shared_but_articles_and_dates_keep_separate_history(self):
        chain, history = pkulaw_history_fixture()
        thirteenth = {**history, "article_number": "13.0", "timeline": [
            {**row, "article_number": "13.0", "article_content": "第十三条独立原文。",
             "citation": {**row["citation"], "article_number": "13.0"}}
            for row in history["timeline"]]}
        ordinary = ("search_law_articles", {"result": []})
        versions = ("list_law_versions", chain)
        script = Script(ordinary, versions, ("get_law_article_history", history),
                        ordinary, ("get_law_article_history", thirteenth),
                        ordinary, versions, ("get_law_article_history", thirteenth),
                        ordinary, versions, ("get_law_article_history", thirteenth))
        token = "first-credential"
        source = LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=lambda _: token)
        scope, other_scope = object(), object()
        first = ("测试条例", "第十二条", None, date(2021, 5, 31))
        second = ("测试条例", "第十三条", None, date(2021, 6, 1))
        preceding = source.lookup(scope, "statute", first, timeout=90)[1][0]
        current = source.lookup(scope, "statute", second, timeout=90)[1][0]
        self.assertEqual((preceding["version"], preceding["effective_from"], preceding["effective_until"]),
                         ("pku-old", "2010-04-01", "2021-06-01"))
        self.assertEqual((current["version"], current["text"], current["effective_from"], current["effective_until"]),
                         ("pku-new", "第十三条独立原文。", "2021-06-01", None))
        token = "rotated-credential"
        self.assertEqual(source.lookup(scope, "statute", second, timeout=90)[1][0], current)
        following = (*second[:3], date(2021, 6, 2))
        self.assertEqual(source.lookup(other_scope, "statute", following, timeout=90)[1][0], current)
        tools = [payload["params"] for _, payload in script.calls if payload["method"] == "tools/call"]
        self.assertEqual(sum(row["name"] == "list_law_versions" for row in tools), 3)
        dates = [row["arguments"] for row in tools if row["name"] == "get_law_article_history"]
        self.assertEqual([(args["article_number"], args["as_of"]) for args in dates],
                         [("12", "2021-05-31"), ("13", "2021-06-01"), ("13", "2021-06-01"), ("13", "2021-06-02")])

    def test_case_detail_shares_only_complete_matching_versions(self):
        hit = "ab" * 16
        number, court = "(2024)川01民终1号", "合成法院"
        detail = {"case_id": hit, "case_number": number, "court": court, "version": "v1",
                  "reasoning_text": "理由原文。", "judgment_result": "主文原文。",
                  "url": f"https://ydzk.chineselaw.com/ydzk/caseDetail/case/{hit}"}
        incomplete = {key: value for key, value in detail.items() if key != "reasoning_text"}
        changed = detail | {"version": "v2", "reasoning_text": "新版本理由原文。"}
        script = Script(*[("yuandian_get_case_detail", {"data": row}) for row in (incomplete, detail, changed)])
        source = LegalMCP(connect=script.connect, get_key=yuan_only_token)
        scope = object()

        def read(part, version):
            operation = "case_from_yuandian_hit"
            _, records = source.lookup(scope, operation, (number, court, version, part, hit), timeout=90)
            return records[0]

        self.assertEqual(read("disposition", None)["disposition"]["text"], "主文原文。")
        self.assertEqual(read("reasoning", "v1")["reasoning"]["text"], "理由原文。")
        self.assertEqual(read("disposition", "v1")["locator"], "裁判主文")
        self.assertEqual(read("reasoning", "v2")["reasoning"]["text"], "新版本理由原文。")
        calls = [payload for _, payload in script.calls if payload["method"] == "tools/call"]
        self.assertEqual(len(calls), 3)

    def test_yuandian_case_search_hit_uses_published_detail_and_checks_identity(self):
        hit = "ab" * 16
        number = "(2024)川01民终1号"
        court = "成都市中级人民法院"
        detail = {"case_id": hit, "case_number": number, "court_name": court,
                  "court_reasoning": "本院认为，转账凭证与案涉款项对应。",
                  "judgment_result": "驳回上诉，维持原判。\n本判决为终审判决。",
                  "url": f"https://ydzk.chineselaw.com/ydzk/caseDetail/case/{hit}"}
        for metadata, expected in [(detail, "LOCATED"), (detail | {"case_number": "wrong"}, "SOURCE_UNAVAILABLE")]:
            with self.subTest(expected=expected):
                script = Script(("yuandian_get_case_detail", {"data": metadata}))
                adapter = LegalMCP(connect=script.connect, get_key=yuan_only_token)
                attempts, records = adapter.case_from_yuandian_hit(number, court, hit, "reasoning", hit)
                self.assertEqual(attempts[0], {"provider": "yuandian", "status": expected})
                calls = [row["params"] for _, row in script.calls if row["method"] == "tools/call"]
                self.assertEqual(calls, [{"name": "yuandian_get_case_detail", "arguments": {"case_id": hit}}])
                self.assertEqual(bool(records), expected == "LOCATED")

    def test_lawverify_endpoints_keep_pkulaw_case_and_law_separate(self):
        source = LegalMCP({"yuandian_law_url": "https://open.chineselaw.com/mcp",
                           "yuandian_case_url": "https://open.chineselaw.com/mcp",
                           "pkulaw_case_url": "https://apim-gateway.pkulaw.com/mcp-case-search-service"})
        self.assertEqual(source.urls["yuandian", "law"], source.urls["yuandian", "case"])
        self.assertNotEqual(source.urls["pkulaw", "law"], source.urls["pkulaw", "case"])
        with self.assertRaisesRegex(HarnessError, "INVALID_LEGAL_MCP_ENDPOINT"):
            LegalMCP({"yuandian_law_url": "https://example.invalid/mcp"})

    def context(self, source):
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        return ReviewServices(fixture.authority, fixture.settings.catalog, legal_sources=source)

    def invoke(self, context, operation, request):
        skill = {"statute": "harness-verify-statute-citation",
                 "case-citation": "harness-verify-case-citation"}[operation]
        return skill_handler(skill, "citation")(context, request)

    def pkulaw_statute(self, script, **overrides):
        inputs = {"law_id": "act", "name": "测试条例", "provision": "第十二条", "mode": "quote", "text": RAW}
        source = LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=local_token)
        return self.invoke(self.context(source), "statute", {**inputs, **overrides})

    def test_whole_article_can_locate_second_paragraph_only_with_returned_boundaries(self):
        row = {"gid": "pku-current", "doc_no": "测试文号", "law_title": "测试条例", "article_number": "12",
               "article_content": "第十二条 第一款原文。\n第二款原文。", "citation": "https://example.invalid/law",
               "validity_status": "现行有效"}
        script = Script(("search_law_articles", {"result": [row]}))
        result = self.pkulaw_statute(script, provision="第十二条第二款", text="第二款原文。")
        self.assertEqual(result["source_status"], "LOCATED")
        self.assertEqual(result["source"]["locator"], "第十二条第二款")
        self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")

    def test_managed_cold_laws_overlap_and_same_law_keeps_order(self):
        source = LegalMCP(get_key=local_token)
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        context = ReviewServices(fixture.authority, fixture.settings.catalog,
                                 {"legal_egress": {"statutes": True, "guiding_cases": False, "external_case_numbers": []}},
                                 source, CaseLegalResults())
        barrier = Barrier(2, timeout=3)
        calls = []

        def lookup(scope, operation, args, *, timeout):
            calls.append(args[:2])
            if args[1] == "第一条":
                barrier.wait()
            return [{"provider": "yuandian", "status": "NOT_FOUND"}], []

        fragment = "《甲条例》第一条、第二条。《乙条例》第一条。"
        procedure = {"track": "litigation", "stage": "first_instance"}
        with source.document_sources(), patch.object(source, "lookup", side_effect=lookup):
            with schedule_references([(fragment, references_in(fragment))], context, monotonic,
                                     monotonic() + 10, None, procedure) as checks:
                result = checks[0]()
        self.assertEqual(len(result["items"]), 3)
        self.assertCountEqual(calls[:2], [("甲条例", "第一条"), ("乙条例", "第一条")])
        self.assertEqual(calls[2], ("甲条例", "第二条"))

    def test_f8_denies_revoked_egress_before_cache_or_dispatch(self):
        from evidence_harness.runtime.skill_runtime import invoke_skill, skill_run
        from evidence_harness.legal.legal_references import resolve_citation_source

        source = LegalMCP(get_key=local_token)
        cache = CaseLegalResults()
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        profile = {"legal_egress": {"statutes": True}}
        granted = ReviewServices(fixture.authority, fixture.settings.catalog, profile, source, cache)
        denied = ReviewServices(fixture.authority, fixture.settings.catalog, {}, source, cache)
        args = ("合成条例", "第一条", None, None)
        result = ([{"provider": "yuandian", "status": "LOCATED"}],
                  [{"locator": "第一条", "version": "v1", "source_id": "fixture",
                    "authority_verified": True, "text": "合成条文"}])

        @skill_run
        def check():
            with patch.object(source, "lookup", return_value=result) as lookup:
                for _ in range(2):
                    self.assertEqual(invoke_skill("F8", "resolve", granted, "statute", args, 1), result)
                self.assertEqual(lookup.call_count, 1)
                for query in (args, ("合成条例", "第二条", None, None)):
                    with self.assertRaisesRegex(HarnessError, "MCP_EGRESS_NOT_AUTHORIZED"):
                        invoke_skill("F8", "resolve", denied, "statute", query, 1)
                task = Future()
                task.set_result(result)
                with self.assertRaisesRegex(HarnessError, "MCP_EGRESS_NOT_AUTHORIZED"):
                    resolve_citation_source(denied, "statute", args, task)
                self.assertEqual(lookup.call_count, 1)

        check()

    def test_f8_requires_approved_issue_queries_and_annotated_case_version(self):
        from evidence_harness.runtime.skill_runtime import invoke_skill
        source = LegalMCP(get_key=local_token)
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        number = "(2022)样例2号"
        annotation = {"court": "样例法院", "version": "v1"}
        profile = {"legal_egress": {"issue_case_search": ["issue"]},
                   "comparisons": {"issue": {"public_queries": {"supporting": "合成公开检索"}}},
                   "case_annotations": {number: {"issues": {"issue": annotation}}}}
        context = ReviewServices(fixture.authority, fixture.settings.catalog, profile, source, CaseLegalResults())
        case = (number, "样例法院", "v1", "reasoning")
        with patch.object(source, "lookup", return_value=([], [])) as lookup:
            invoke_skill("F8", "resolve", context, "search_cases", ("合成公开检索",), 10, issue_id="issue")
            invoke_skill("F8", "resolve", context, "case", case, 10, issue_id="issue")
            for operation, args, issue in (("search_cases", ("未批准检索",), "issue"),
                                           ("search_cases", ("合成公开检索",), "other"),
                                           ("case", case, None),
                                           ("case", case[:2] + ("v2", "reasoning"), "issue"),
                                           ("case_from_pkulaw_candidate", case, "other")):
                with self.assertRaisesRegex(HarnessError, "MCP_EGRESS_NOT_AUTHORIZED"):
                    invoke_skill("F8", "resolve", context, operation, args, 10, issue_id=issue)
            self.assertEqual(lookup.call_count, 2)

    def test_same_authorized_document_reuses_exact_located_statute_after_provider_failure(self):
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        source = LegalMCP(get_key=local_token)
        result = ([{"provider": "yuandian", "status": "RATE_LIMITED"}, {"provider": "pkulaw", "status": "LOCATED"}],
                  [{"provider": "pkulaw", "source_id": "pku-12", "version": "v1", "authority": "北大法宝",
                    "authority_verified": True, "url": "https://example.invalid/law", "locator": "第十二条",
                    "detail_kind": "FULL_TEXT", "text": "条文原文。", "current": True, "end_unknown": True}])
        context = ReviewServices(fixture.authority, fixture.settings.catalog,
                                 {"legal_egress": {"statutes": True, "guiding_cases": False, "external_case_numbers": []}},
                                 source, CaseLegalResults())
        fragment = "《测试条例》第十二条。"
        procedure = {"track": "litigation", "stage": "first_instance"}
        with patch.object(source, "lookup", return_value=result) as lookup:
            with schedule_references([(fragment, references_in(fragment))], context, monotonic, monotonic() + 10, None, procedure) as first:
                initial = first[0]()
            with schedule_references([(fragment, references_in(fragment))], context, monotonic, monotonic() + 10, None, procedure) as second:
                repeated = second[0]()
            self.assertEqual(initial, repeated)
            self.assertEqual(initial["items"][0]["verification"]["source_status"], "LOCATED")
            self.assertEqual(lookup.call_count, 1)

    def test_pkulaw_history_joins_version_gid_and_resolves_date_boundaries(self):
        chain, history = pkulaw_history_fixture()
        cases = (
            ("2010-03-31", "pku-old", "2010-04-01", "2021-06-01", "OUTSIDE_DOCUMENTED_WINDOW"),
            ("2010-04-01", "pku-old", "2010-04-01", "2021-06-01", "WITHIN_DOCUMENTED_WINDOW"),
            ("2021-05-31", "pku-old", "2010-04-01", "2021-06-01", "WITHIN_DOCUMENTED_WINDOW"),
            ("2021-06-01", "pku-new", "2021-06-01", None, "WITHIN_DOCUMENTED_WINDOW"),
            ("2021-06-01", "pku-old", "2010-04-01", "2021-06-01", "OUTSIDE_DOCUMENTED_WINDOW"),
        )
        for index, (day, gid, start, end, status) in enumerate(cases):
            with self.subTest(day=day, gid=gid):
                baseline = HarnessError("MCP_RPC_ERROR") if index == 0 else {"result": []}
                script = Script(("search_law_articles", baseline), ("list_law_versions", chain),
                                ("get_law_article_history", history))
                pinned = {"version": gid} if index in (0, 4) else {}
                quote = "本条新版本原文。" if gid == "pku-new" else RAW
                result = self.pkulaw_statute(script, event_date=day, text=quote, **pinned)
                self.assertEqual(result["source"]["version"], gid)
                self.assertEqual((result["source"]["effective_from"], result["source"]["effective_until"]),
                                 (start, end))
                self.assertEqual(result["temporal_status"], status)
                self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")
                endpoint, last_call = script.calls[-1]
                self.assertEqual(endpoint, "https://apim-gateway.pkulaw.com/pkulaw-statute-history/mcp")
                self.assertEqual(last_call["params"]["arguments"], {
                    "law_title": "测试条例", "article_number": "12", "as_of": "2010修正" if pinned else day,
                })

    def test_pkulaw_history_cache_reuses_verified_window_until_expiry(self):
        chain, history = pkulaw_history_fixture()
        ordinary = ("search_law_articles", {"result": []})
        supplement = (("list_law_versions", chain), ("get_law_article_history", history))
        script = Script(ordinary, *supplement, ordinary, ordinary, *supplement)
        context = self.context(LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=local_token))
        request = {"law_id": "act", "name": "测试条例", "provision": "第十二条",
                   "mode": "quote", "text": RAW, "event_date": "2021-05-31"}
        first = self.invoke(context, "statute", request)
        warm = self.invoke(context, "statute", request | {"text": "供应商已经明确确认全部付款。"})
        self.assertEqual(first["source"], warm["source"])
        self.assertEqual(first["temporal_status"], warm["temporal_status"])
        self.assertEqual(first["citation"]["status"], "VERIFIED_QUOTE")
        self.assertNotEqual(warm["citation"]["status"], "VERIFIED_QUOTE")
        with patch("evidence_harness.legal.legal_mcp.monotonic", side_effect=lambda: monotonic() + 61):
            expired = self.invoke(context, "statute", request)
        self.assertEqual(expired, first)
        tools = [payload["params"]["name"] for _, payload in script.calls if payload["method"] == "tools/call"]
        self.assertEqual(tools, [ordinary[0], *[event[0] for event in supplement], ordinary[0],
                                 ordinary[0], *[event[0] for event in supplement]])

    def test_pkulaw_history_cache_refreshes_after_changes_to_date_version_access_or_candidates(self):
        chain, history = pkulaw_history_fixture()
        ordinary = ("search_law_articles", {"result": []})
        legacy = {"gid": "pku-old", "doc_no": "旧文号", "law_title": "测试条例", "article_number": "12.0",
                  "article_content": RAW, "citation": "https://example.invalid/old"}
        supplement = (("list_law_versions", chain), ("get_law_article_history", history))
        events = (ordinary, *supplement) * 4 + (("search_law_articles", {"result": [legacy]}), *supplement)
        script = Script(*events)
        token = "test-original-key"
        source = LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=lambda _: token)
        context = self.context(source)
        request = {"law_id": "act", "name": "测试条例", "provision": "第十二条",
                   "mode": "quote", "text": RAW, "event_date": "2021-05-31"}
        self.assertEqual(self.invoke(context, "statute", request)["source"]["version"], "pku-old")
        next_day = request | {"event_date": "2021-06-01", "text": "本条新版本原文。"}
        self.assertEqual(self.invoke(context, "statute", next_day)["source"]["version"], "pku-new")
        pinned = self.invoke(context, "statute", next_day | {"version": "pku-old", "text": RAW})
        self.assertEqual(pinned["temporal_status"], "OUTSIDE_DOCUMENTED_WINDOW")
        token = "test-renewed-key"
        self.assertEqual(self.invoke(context, "statute", request)["source"]["version"], "pku-old")
        self.assertEqual(self.invoke(context, "statute", request)["source"]["version"], "旧文号")
        tools = [payload["params"]["name"] for _, payload in script.calls if payload["method"] == "tools/call"]
        self.assertEqual(tools.count("get_law_article_history"), 5)

    def test_pkulaw_history_cache_retries_unknown_window_and_keeps_live_access_denied(self):
        chain, history = pkulaw_history_fixture()
        ordinary = ("search_law_articles", {"result": []})
        script = Script(ordinary, ("list_law_versions", {**chain, "chain_coverage": "catalog"}),
                        ("get_law_article_history", history),
                        ("yuandian_get_legal_article_detail", {"data": []}),
                        ("yuandian_search_legal_articles", {"data": []}),
                        ordinary, ("list_law_versions", chain), ("get_law_article_history", history),
                        ("search_law_articles", HarnessError("MCP_ACCESS_DENIED")),
                        ("list_law_versions", HarnessError("MCP_ACCESS_DENIED")),
                        ("yuandian_get_legal_article_detail", {"data": []}),
                        ("yuandian_search_legal_articles", {"data": []}))
        context = self.context(LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=local_token))
        request = {"law_id": "act", "name": "测试条例", "provision": "第十二条",
                   "mode": "quote", "text": RAW, "event_date": "2021-05-31", "version": "pku-old"}
        first = self.invoke(context, "statute", request)
        self.assertEqual(first["temporal_status"], "HISTORICAL_WINDOW_UNKNOWN")
        second = self.invoke(context, "statute", request)
        self.assertEqual(second["source"]["effective_until"], "2021-06-01")
        denied = self.invoke(context, "statute", request)
        self.assertEqual(denied["providers"][0]["status"], "ACCESS_DENIED")
        self.assertNotIn("source", denied)

    def test_pkulaw_history_uses_same_document_id_and_explicit_repeal(self):
        chain, history = pkulaw_history_fixture()
        old = {**chain["versions"][0], "superseded_on": None}
        chain.update(versions=[old], total_versions=1, current_version=old,
                     repealed_by={"relation": "repealed_by", "gid": "repealing-statute",
                                  "law_title": "另一部法规", "since": "2021-01-01"})
        history["timeline"] = [history["timeline"][-1]]
        legacy = {"gid": "pku-old", "doc_no": "旧文号", "law_title": "测试条例", "article_number": "12.0",
                  "article_content": RAW, "citation": "https://example.invalid/old"}
        for requested in ("旧文号", "2010修正"):
            with self.subTest(version=requested):
                script = Script(("search_law_articles", {"result": [legacy]}), ("list_law_versions", chain),
                                ("get_law_article_history", history))
                result = self.pkulaw_statute(script, version=requested, event_date="2021-01-01")
                self.assertEqual(result["source"]["version"], requested)
                self.assertEqual(result["source"]["source_id"], "pku-old")
                self.assertEqual(result["source"]["effective_until"], "2021-01-01")
                self.assertEqual(result["temporal_status"], "OUTSIDE_DOCUMENTED_WINDOW")

    def test_pkulaw_exact_original_fills_missing_historical_snapshot(self):
        chain, history = pkulaw_history_fixture()
        history.update(timeline=[], as_of_status="no_row_in_histiao")
        old = history["law_title"]
        original = {"gid": "pku-old", "law_title": old, "article_number": "12.0",
                    "article_content": RAW, "implement_date": "2010-04-01",
                    "citation": {"law_title": old, "article_number": "12.0", "url": "https://example.invalid/law"}}
        for day, version, status in (("2010-04-01", None, "WITHIN_DOCUMENTED_WINDOW"),
                                     ("2021-06-01", "pku-old", "OUTSIDE_DOCUMENTED_WINDOW")):
            with self.subTest(day=day, version=version):
                script = Script(("search_law_articles", {"result": []}), ("list_law_versions", chain),
                                ("get_law_article_history", history), ("get_law_article", original))
                request = {"event_date": day}
                if version:
                    request["version"] = version
                result = self.pkulaw_statute(script, **request)
                self.assertEqual(result["source"]["effective_from"], "2010-04-01")
                self.assertEqual(result["source"]["effective_until"], "2021-06-01")
                self.assertEqual(result["source"]["source_id"], "pku-old")
                self.assertEqual(result["temporal_status"], status)
                self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")
                self.assertEqual(script.calls[-1][0], "https://apim-gateway.pkulaw.com/mcp-fatiao")

    def test_pkulaw_exact_original_cannot_fill_a_different_version_or_date(self):
        chain, history = pkulaw_history_fixture()
        history.update(timeline=[], as_of_status="no_row_in_histiao")
        original = {"gid": "pku-old", "law_title": "测试条例", "article_number": "12.0",
                    "article_content": RAW, "implement_date": "2010-04-01",
                    "citation": {"law_title": "测试条例", "article_number": "12.0",
                                 "url": "https://example.invalid/law"}}
        for mismatch in ({"gid": "pku-new"}, {"implement_date": "2010-04-02"}, {"article_number": "11.0"}):
            with self.subTest(mismatch=mismatch):
                script = Script(("search_law_articles", {"result": []}), ("list_law_versions", chain),
                                ("get_law_article_history", history), ("get_law_article", {**original, **mismatch}),
                                ("yuandian_get_legal_article_detail", {"data": []}))
                result = self.pkulaw_statute(script, event_date="2021-05-31")
                self.assertNotEqual(result["source_status"], "LOCATED")

    def test_pkulaw_history_renumbered_article_requires_the_exact_historical_number(self):
        chain, history = pkulaw_history_fixture()
        exact = history["timeline"][-1]
        shifted = {**exact, "article_number": "11.0", "citation": {**exact["citation"], "article_number": "11.0"}}
        history["timeline"][-1] = shifted
        history["as_of_version"] = shifted
        history["cited_as_of_alternate"] = {"article_number": "13.0", "as_of_version": exact}
        script = Script(("search_law_articles", {"result": []}), ("list_law_versions", chain),
                        ("get_law_article_history", history))
        result = self.pkulaw_statute(script, event_date="2021-05-31")
        self.assertEqual(result["source"]["source_id"], "pku-old")
        self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")
        exact["covers_article_numbers"] = ["11.0", "12.0"]
        script = Script(("search_law_articles", {"result": []}), ("list_law_versions", chain),
                        ("get_law_article_history", history), ("yuandian_get_legal_article_detail", {"data": []}))
        self.assertNotEqual(self.pkulaw_statute(script, event_date="2021-05-31")["source_status"], "LOCATED")

    def test_pkulaw_history_failure_preserves_original_without_certifying_dates(self):
        legacy = {"gid": "pku-old", "law_title": "测试条例", "article_number": "12.0",
                  "article_content": RAW, "implementation_date": "2010-04-01", "timeliness": "已被修改",
                  "citation": "https://example.invalid/old"}
        chain, history = pkulaw_history_fixture()
        for events in ((("list_law_versions", HarnessError("MCP_RPC_ERROR")),),
                       (("list_law_versions", {**chain, "chain_coverage": "catalog"}),
                        ("get_law_article_history", history)),
                       (("list_law_versions", chain),
                        ("get_law_article_history", {**history, "timeline": [
                            {**history["timeline"][-1], "implement_date": "2010-04-02"},
                        ]}))):
            with self.subTest(events=events):
                script = Script(("search_law_articles", {"result": [legacy]}), *events,
                                ("yuandian_get_legal_article_detail", {"data": []}))
                result = self.pkulaw_statute(script, event_date="2021-05-31")
                self.assertEqual(result["source"]["version"], "pku-old")
                self.assertIsNone(result["source"]["effective_until"])
                self.assertEqual(result["temporal_status"], "HISTORICAL_WINDOW_UNKNOWN")
                self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")

    def test_verified_pkulaw_history_resolves_yuandian_unknown_window(self):
        yuan = {"regulation_name": "测试条例", "article_number": "12", "article_id": "yd-a",
                "regulation_id": "yd-v", "content": RAW, "effective_date": "2010-04-01",
                "url": "https://example.invalid/yuan"}
        chain, history = pkulaw_history_fixture()
        script = Script(("yuandian_get_legal_article_detail", {"data": yuan}),
                        ("search_law_articles", {"result": []}), ("list_law_versions", chain),
                        ("get_law_article_history", history))
        source = LegalMCP(connect=script.connect, get_key=local_token)
        result = self.invoke(self.context(source), "statute", {"law_id": "act", "name": "测试条例",
                              "provision": "12", "mode": "quote", "text": RAW, "event_date": "2021-05-31"})
        self.assertEqual(result["source"]["provider"], "pkulaw")
        self.assertEqual([row["provider"] for row in result["providers"]], ["yuandian", "pkulaw"])

    def test_pkulaw_history_http_replay_for_inserted_article(self):
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        chain, history = pkulaw_history_fixture()
        history["article_number"] = "17.1"
        for row in history["timeline"]:
            row["article_number"] = "17.1"
            row["citation"]["article_number"] = "17.1"
        script = Script(("search_law_articles", {"result": []}), ("list_law_versions", chain),
                        ("get_law_article_history", history))
        source = LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=local_token)
        verifier = fixtures.Verification(replace(fixture.settings, allow_model_transfer=False), fixtures.Model(), fixtures.Retrieval())
        request = fixture.payload | {"fragment": f"《测试条例》第十七条之一规定：“{RAW}”", "event_date": "2021-05-31"}
        authority = replace(fixture.authority, text=request["fragment"])
        with fixtures.listen(verifier, authority, fixture.token, legal_sources=source,
                             review_profile={"legal_egress": {"statutes": True}}) as port:
            status, body = fixtures.call(port, "POST", VERIFY_PATH, payload=request, token=fixture.token)
        self.assertEqual(status, 200)
        verification = body["legal_references"]["items"][0]["verification"]
        self.assertEqual(verification["source"]["effective_until"], "2021-06-01")
        self.assertEqual(verification["citation"]["status"], "VERIFIED_QUOTE")
        self.assertEqual(script.calls[-1][1]["params"]["arguments"]["article_number"], "17.1")

    def test_pkulaw_current_article_can_supply_missing_date_only_for_identical_text_and_version(self):
        search = {"gid": "pku-new", "doc_no": "现行文号", "law_title": "测试条例", "article_number": "12.0",
                  "article_content": RAW, "citation": "https://example.invalid/law"}
        current = {**search, "implement_date": "2021年6月1日", "timeliness": "现行有效"}
        for change in ({}, {"gid": "other"}, {"article_content": "另一个版本"}, {"doc_no": "旧文号"},
                       {"implementation_date": "2021-06-02"}, {"timeliness": "已废止"}):
            with self.subTest(change=change):
                script = Script(("search_law_articles", {"result": [search]}),
                                ("list_law_versions", HarnessError("MCP_RPC_ERROR")),
                                ("get_law_article", {**current, **change}),
                                ("yuandian_get_legal_article_detail", {"data": []}))
                result = self.pkulaw_statute(script, event_date="2025-03-01")
                self.assertEqual(result["temporal_status"], "HISTORICAL_WINDOW_UNKNOWN" if change else "WITHIN_DOCUMENTED_WINDOW")
                self.assertEqual(result["source"]["effective_from"], None if change else "2021-06-01")

    def test_pkulaw_existing_current_quote_skips_history(self):
        row = {"gid": "pku-new", "doc_no": "现行文号", "law_title": "测试条例", "article_number": "12.0",
               "article_content": RAW, "implementation_date": "2021-06-01", "timeliness": "现行有效",
               "citation": "https://example.invalid/law"}
        script = Script(("search_law_articles", {"result": [row]}))
        result = self.pkulaw_statute(script)
        self.assertEqual(result["source"]["version"], "现行文号")
        self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")
        self.assertEqual([req["params"]["name"] for _, req in script.calls if req["method"] == "tools/call"],
                         ["search_law_articles"])

    def test_pkulaw_history_does_not_certify_missing_or_unmatched_text(self):
        chain, history = pkulaw_history_fixture()
        old = history["timeline"][-1]
        for modified in ({**old, "gid": "pku-unrelated"},
                         {**old, "text_unavailable": True, "article_content": ""},
                         {**old, "citation": {**old["citation"], "article_number": "11.0"}}):
            with self.subTest(variant=modified):
                script = Script(("search_law_articles", {"result": []}), ("list_law_versions", chain),
                                ("get_law_article_history", {**history, "timeline": [modified]}),
                                ("yuandian_get_legal_article_detail", {"data": []}))
                self.assertNotEqual(self.pkulaw_statute(script, event_date="2021-05-31")["source_status"], "LOCATED")

    def test_statute_uses_exact_yuandian_detail_with_reference_date(self):
        row = {"regulation_name": "测试条例", "article_number": "第十二条", "article_id": "yd-a",
               "regulation_id": "v1", "url": "https://example.invalid/law?gid=original&token=omit-me"}
        script = Script(("yuandian_get_legal_article_detail", {"data": {**row, "content": f"<p>{RAW}</p>",
                                                                      "effective_date": "2020-01-01"}}))
        ctx = self.context(LegalMCP(connect=script.connect, get_key=yuan_only_token))
        result = self.invoke(ctx, "statute", {"law_id": "act", "name": "测试条例", "provision": "12", "text": RAW,
                                              "mode": "quote", "event_date": "2022-01-01"})
        self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")
        self.assertEqual(result["source"]["provider"], "yuandian")
        self.assertEqual(result["source"]["source_id"], "yd-a")
        self.assertEqual(result["source"]["url"], "https://example.invalid/law?gid=original")
        self.assertEqual(result["temporal_status"], "HISTORICAL_WINDOW_UNKNOWN")
        payloads = [body["params"]["arguments"] for _, body in script.calls if body["method"] == "tools/call"]
        self.assertEqual(payloads, [{"regulation_name": "测试条例", "article_number": "12",
                                    "reference_date": "2022-01-01"}])

    def test_yuandian_requested_version_refetches_original_by_id(self):
        row = {"regulation_name": "测试条例", "article_number": "第十二条", "article_id": "yd-a",
               "regulation_id": "v1", "url": "https://example.invalid/law", "content": "检索摘要"}
        script = Script(("yuandian_get_legal_article_detail", {"data": {**row, "regulation_id": "v2"}}),
                        ("yuandian_search_legal_articles", {"results": [row]}),
                        ("yuandian_get_legal_article_detail", {"data": {**row, "content": RAW}}))
        ctx = self.context(LegalMCP(connect=script.connect, get_key=local_token))
        result = self.invoke(ctx, "statute", {"law_id": "act", "name": "测试条例", "provision": "12",
                                              "text": RAW, "mode": "quote", "version": "v1"})
        self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")
        self.assertEqual(script.calls[-1][1]["params"]["arguments"], {"article_id": "yd-a"})

    def test_yuandian_historical_dates_are_bound_to_the_exact_version(self):
        old = {"regulation_name": "测试条例（2010修正）", "article_number": "第十二条", "article_id": "old-a",
               "regulation_id": "old-v", "url": "https://example.invalid/law", "content": RAW,
               "effective_date": "2010-04-01", "validity_status": "已被修改"}
        dates = {**old, "regulation_name": "测试条例", "effective_date": 20100401, "end": 20210601}
        neighboring = {**dates, "article_id": "neighbor", "end": 20200601}
        responses = {"results": {"law_article_list": [neighboring, dates]}}
        for event, expected in (("2010-03-31", "OUTSIDE_DOCUMENTED_WINDOW"),
                                ("2010-04-01", "WITHIN_DOCUMENTED_WINDOW"),
                                ("2021-05-31", "WITHIN_DOCUMENTED_WINDOW"),
                                ("2021-06-01", "OUTSIDE_DOCUMENTED_WINDOW")):
            with self.subTest(event=event):
                script = Script(("yuandian_get_legal_article_detail", {"data": old}),
                                ("yuandian_semantic_search_legal_articles", responses))
                ctx = self.context(LegalMCP(connect=script.connect, get_key=local_token))
                result = self.invoke(ctx, "statute", {"law_id": "act", "name": "测试条例", "provision": "12",
                                                      "mode": "quote", "text": RAW, "version": "old-v",
                                                      "event_date": event})
                self.assertEqual(result["temporal_status"], expected)
                self.assertEqual(result["source"]["version"], "old-v")
                self.assertEqual(result["source"]["effective_from"], "2010-04-01")
                self.assertEqual(result["source"]["effective_until"], "2021-06-01")
                self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")
                self.assertEqual(script.calls[-1][1]["params"]["arguments"]["query"],
                                 f"《测试条例》第十二条 {RAW[:36]}")

    def test_yuandian_revision_title_does_not_override_explicit_title_or_trial(self):
        row = {"article_number": "第十二条", "article_id": "act-a", "regulation_id": "v1",
               "url": "https://example.invalid/law", "content": RAW}
        for request_name, response_name in (("测试条例（2020修正）", "测试条例（2010修正）"),
                                            ("测试条例", "测试条例（试行）")):
            with self.subTest(request_name=request_name, response_name=response_name):
                script = Script(("yuandian_get_legal_article_detail", {"data": {**row, "regulation_name": response_name}}),
                                ("search_law_articles", {"result": []}))
                ctx = self.context(LegalMCP(connect=script.connect, get_key=local_token))
                result = self.invoke(ctx, "statute", {"law_id": "act", "name": request_name, "provision": "12",
                                                      "mode": "quote", "text": RAW})
                self.assertEqual(result["source_status"], "NOT_FOUND")

    def test_yuandian_keeps_original_when_history_lookup_cannot_prove_dates(self):
        old = {"regulation_name": "测试条例", "article_number": "第十二条", "article_id": "old-a",
               "regulation_id": "old-v", "url": "https://example.invalid/law", "content": RAW,
               "effective_date": "2010-04-01", "validity_status": "失效"}
        dates = {**old, "effective_date": 20100401, "end": 20210601}
        for extra in ([{**dates, "regulation_id": "wrong-v"}],
                      [dates, {**dates, "end": 20210602}],
                      [{**dates, "effective_date": 20100402}],
                      [{**dates, "end": 99999999}],
                      HarnessError("MCP_TIMEOUT")):
            with self.subTest(extra=extra):
                body = {"results": {"law_article_list": extra}} if isinstance(extra, list) else extra
                script = Script(("yuandian_get_legal_article_detail", {"data": old}),
                                ("yuandian_semantic_search_legal_articles", body))
                ctx = self.context(LegalMCP(connect=script.connect, get_key=yuan_only_token))
                result = self.invoke(ctx, "statute", {"law_id": "act", "name": "测试条例", "provision": "12",
                                                      "mode": "quote", "text": RAW, "event_date": "2020-01-01"})
                self.assertEqual(result["temporal_status"], "HISTORICAL_WINDOW_UNKNOWN")
                self.assertIsNone(result["source"]["effective_until"])
                self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")

    def test_statute_falls_back_to_pkulaw_exact_original(self):
        script = Script(("yuandian_get_legal_article_detail", HarnessError("MCP_TIMEOUT")), (
            "search_law_articles", {"result": [
                {"law_title": "测试条例", "article_label": "第十一条", "gid": "wrong", "article_content": RAW},
                {"law_title": "测试条例", "article_number": "12.0", "gid": "pk-a", "doc_no": "v2",
                 "article_content": RAW, "citation": "https://example.invalid/law", "implementation_date": "2021-01-01"},
            ],
        }), ("list_law_versions", HarnessError("MCP_RPC_ERROR")))
        ctx = self.context(LegalMCP(connect=script.connect, get_key=local_token))
        result = self.invoke(ctx, "statute", {"law_id": "act", "name": "测试条例", "provision": "12", "text": RAW,
                                              "mode": "quote", "version": "v2"})
        self.assertEqual(result["source"]["provider"], "pkulaw")
        self.assertEqual(result["providers"], [{"provider": "yuandian", "status": "TIMEOUT"},
                                                {"provider": "pkulaw", "status": "LOCATED"}])

    def test_yuandian_case_returns_original_disposition_from_detail(self):
        row = {"case_id": "yd-case", "case_number": "样例案号", "court": "样例法院", "version": "v1",
               "url": "https://example.invalid/case"}
        statute = Script(("yuandian_search_judicial_cases", {"results": [row]}),
                         ("yuandian_get_case_detail", {"data": {**row, "full_text": "本院认为依据不足。判决如下：驳回请求。"}}))
        result = self.invoke(self.context(LegalMCP(connect=statute.connect, get_key=local_token)), "case-citation",
                             {"case_number": "样例案号", "court": "样例法院", "mode": "quote", "part": "disposition",
                              "text": "驳回请求。"})
        self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")
        self.assertEqual(result["source"]["provider"], "yuandian")
        self.assertEqual(result["comparability"], "NOT_ASSESSED")

    def test_pkulaw_advertised_case_detail_and_search_summary_boundary(self):
        raw = {"gid": "pk-c", "case_number": "样例案号", "courthouse_name": "样例法院",
               "url": "https://example.invalid/case", "content": "驳回请求。"}
        request = {"case_number": "样例案号", "mode": "quote", "part": "disposition", "text": "驳回请求。"}
        cases = {"items": [raw]}
        script = Script(("search_cases_by_keyword", cases), ("tools/list", {"tools": []}),
                        ("yuandian_search_judicial_cases", {"results": []}))
        provider = LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=local_token)
        self.assertEqual(self.invoke(self.context(provider), "case-citation", request)["source_status"],
                         "AUTHORITATIVE_DETAIL_REQUIRED")
        tool = {"name": "get_case_detail", "inputSchema": {"properties": {"gid": {}}, "required": ["gid"]}}
        script = Script(("search_cases_by_keyword", cases), ("tools/list", {"tools": [tool]}),
                        ("get_case_detail", {"result": {**raw, "disposition_text": "驳回请求。"}}))
        provider = LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=local_token)
        result = self.invoke(self.context(provider), "case-citation", request)
        self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")
        self.assertEqual(result["source"]["provider"], "pkulaw")

    def test_pkulaw_exact_case_requires_an_untruncated_original_section(self):
        raw = {"gid": "pk-c", "case_number": "(2022)样例2号", "court": "样例法院",
               "citation": {"url": "https://example.invalid/case"}, "judgment_result": "驳回请求。"}
        wrong = {**raw, "gid": "pk-other", "case_number": "(2022)样例3号"}
        request = {"case_number": "（2022）样例2号", "court": "样例法院",
                   "mode": "quote", "part": "disposition", "text": "驳回请求。"}
        script = Script(("search_cases_by_keyword", {"items": [wrong, raw]}))
        provider = LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=local_token)
        result = self.invoke(self.context(provider), "case-citation", request)
        self.assertEqual(result["citation"]["status"], "VERIFIED_QUOTE")
        self.assertEqual(result["source"]["source_id"], "pk-c")
        address, call = script.calls[-1]
        self.assertEqual(address, "https://apim-gateway.pkulaw.com/mcp-case")
        self.assertEqual(call["params"]["arguments"]["case_number"], "(2022)样例2号")
        script = Script(("search_cases_by_keyword", {"items": [{**raw, "truncation_note": "裁判结果已截断"}]}),
                        ("tools/list", {"tools": []}), ("yuandian_search_judicial_cases", {"results": []}))
        provider = LegalMCP({"primary": "pkulaw"}, connect=script.connect, get_key=local_token)
        result = self.invoke(self.context(provider), "case-citation", request)
        self.assertEqual(result["source_status"], "AUTHORITATIVE_DETAIL_REQUIRED")

    def test_parallel_case_detail_keeps_primary_priority_and_validated_fallback(self):
        case = {"case_number": "(2022)样例2号", "court": "样例法院", "version": "v1",
                "url": "https://example.invalid/case"}
        yuan = case | {"case_id": "yuan-case", "court_reasoning": "合成裁判理由"}
        pku = case | {"gid": "pku-case", "reasoning_text": "合成裁判理由"}
        for located, expected in ((True, ["LOCATED"]), (False, ["NOT_FOUND", "LOCATED"])):
            with self.subTest(primary_located=located):
                script = Script(("yuandian_search_judicial_cases", {"items": [yuan] if located else []}),
                                ("yuandian_get_case_detail", {"data": yuan}))
                fallback = Script(("search_cases_by_keyword", {"items": [pku]}))
                barrier = Barrier(2)

                def connect(endpoint, token, deadline):
                    barrier.wait(3)
                    selected = fallback if endpoint == PKULAW_CASE_KEYWORD else script
                    return selected.connect(endpoint, token, deadline)

                adapter = LegalMCP(connect=connect, get_key=local_token)
                attempts, details = adapter.case_from_pkulaw_candidate(case["case_number"], case["court"],
                                                                       case["version"], "reasoning")
                self.assertEqual([row["status"] for row in attempts], expected)
                self.assertEqual(details[0]["source_id"], "yuan-case" if located else "pku-case")

    def test_pinned_pkulaw_revision_finishes_or_falls_back_within_one_deadline(self):
        revision = "ab" * 26
        case = {"case_number": "(2022)样例2号", "court": "样例法院", "version": revision,
                "url": "https://example.invalid/case"}
        pku = case | {"gid": revision, "reasoning_text": "合成裁判理由"}
        yuan = case | {"case_id": "yuan-case", "court_reasoning": "合成裁判理由"}
        for scenario, expected in (("located", "LOCATED"), ("timeout", "TIMEOUT"),
                                   ("unavailable", "SOURCE_UNAVAILABLE"), ("wrong_version", "VERSION_NOT_AVAILABLE")):
            with self.subTest(scenario=scenario):
                row = pku if scenario != "wrong_version" else pku | {"version": "other"}
                first = Script(("search_cases_by_keyword", {"items": [row]}))
                fallback = Script(("yuandian_search_judicial_cases", {"items": [yuan]}),
                                  ("yuandian_get_case_detail", {"data": yuan}))
                calls = []

                def connect(endpoint, token, deadline):
                    calls.append((endpoint, deadline))
                    if endpoint != PKULAW_CASE_KEYWORD:
                        return fallback.connect(endpoint, token, deadline)
                    if scenario in {"timeout", "unavailable"}:
                        raise HarnessError("MCP_TIMEOUT" if scenario == "timeout" else "MCP_UNAVAILABLE")
                    return first.connect(endpoint, token, deadline)

                adapter = LegalMCP(connect=connect, get_key=local_token)
                attempts, details = adapter.case_from_pkulaw_revision(case["case_number"], case["court"], revision,
                                                                      "reasoning", timeout=12)
                self.assertEqual(attempts[0], {"provider": "pkulaw", "status": expected})
                self.assertEqual(calls[0][0], PKULAW_CASE_KEYWORD)
                self.assertEqual(details[0]["version"], revision)
                if scenario == "located":
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(details[0]["provider"], "pkulaw")
                else:
                    self.assertEqual(attempts[1], {"provider": "yuandian", "status": "LOCATED"})
                    self.assertEqual(len(calls), 2)
                    self.assertAlmostEqual(calls[1][1] - calls[0][1], 6, places=2)
                    self.assertEqual(details[0]["provider"], "yuandian")

    def test_reuse_requires_live_primary_unique_current_revision_on_the_same_day(self):
        day = date(2025, 5, 12)
        article = {"regulation_name": "测试条例", "article_number": "第十二条", "article_id": "article-v1",
                   "regulation_id": "v1", "url": "https://example.invalid/law", "content": RAW,
                   "effective_date": "2021-01-01", "validity_status": "现行有效"}
        script = Script(("yuandian_get_legal_article_detail", {"data": article}))
        adapter = LegalMCP(connect=script.connect, get_key=yuan_only_token)
        attempts, records = adapter.statute("测试条例", "12", None, day)
        source = Future()
        source.set_result((attempts, records))
        index = {("statute", ("测试条例", "12", None, day)): source}
        self.assertIs(reusable_article(index, ("测试条例", "12", "v1", day)), source)
        for args in (("测试条例", "12", "v1", date(2025, 5, 13)), ("测试条例", "12", "v2", day),
                     ("测试条例", "11", "v1", day), ("测试条例", "12", None, day)):
            self.assertIsNone(reusable_article(index, args))

        for invalid_attempts, invalid_records in (
            (attempts, [records[0], records[0]]),
            (attempts, [records[0] | {"_reusable_pinned_revision": None}]),
            ([{"provider": "pkulaw", "status": "LOCATED"}], records),
        ):
            invalid = Future()
            invalid.set_result((invalid_attempts, invalid_records))
            self.assertIsNone(reusable_article({next(iter(index)): invalid}, ("测试条例", "12", "v1", day)))

    def test_live_comparison_queries_only_reviewed_public_terms_in_both_directions(self):
        fixture = ArgumentFixture()
        activate(fixture.profile)
        hit = {"case_number": PUBLIC_NUMBER, "courthouse_name": "合成法院"}
        routes = {
            URLS["yuandian"]["case"]: Script(*[("yuandian_semantic_search_cases", {"results": []})] * 2),
            URLS["pkulaw"]["case"]: Script(*[("search_cases", {"ordinary_cases": [hit]})] * 2),
        }
        adapter = LegalMCP(connect=lambda url, token, deadline: routes[url].connect(url, token, deadline),
                           get_key=local_token)

        class Source(SearchSource):
            def search_cases(self, query, *, timeout):
                return adapter.search_cases(query, timeout=timeout)

        status, output = fixture.result(source=Source())
        self.assertEqual(status, 200)
        comparison = output["review"]["issues"][0]["case_comparison"]
        self.assertEqual(comparison["search_status"], "DETAIL_COMPARISON_REQUIRED")
        self.assertEqual(comparison["relations"], [])
        self.assertEqual(list(comparison["directions"]), ["supporting", "adverse"])
        for row in comparison["directions"].values():
            self.assertEqual(row["candidates"][0]["status"], "CANDIDATE_ONLY")
        for route in routes.values():
            used = [row["params"]["arguments"] for _, row in route.calls if row["method"] == "tools/call"]
            self.assertCountEqual([args.get("text", args.get("query")) for args in used], [POSITIVE, NEGATIVE])

    def test_case_leads_read_nested_results_and_skip_blank_or_repeated_numbers(self):
        yuan = {"case_number": "（2021）样例1号", "court_name": "样例法院"}
        pku = {"case_number": "（2022）样例2号", "courthouse_name": "另一法院"}
        source, deadlines = case_search_source({"success": True, "results": {"document": [yuan]}},
                                               {"authoritative_cases": [{"case_number": ""}] * 10,
                                                "ordinary_cases": [pku, {**pku, "case_number": "(2022)样例2号"}]},
                                               Barrier(2))
        attempts, leads = source.search_cases("公开检索词", timeout=12)
        self.assertEqual(attempts, [{"provider": "yuandian", "status": "LOCATED"},
                                    {"provider": "pkulaw", "status": "LOCATED"}])
        self.assertAlmostEqual(deadlines[URLS["pkulaw"]["case"]] - deadlines[URLS["yuandian"]["case"]], 6)
        self.assertEqual([(row["provider"], row["case_number"], row["status"]) for row in leads],
                         [("yuandian", yuan["case_number"], "CANDIDATE_ONLY"),
                          ("pkulaw", pku["case_number"], "CANDIDATE_ONLY")])

    def test_provider_reported_failure_is_not_an_empty_success(self):
        source, _ = case_search_source({"success": False, "results": []}, {"ordinary_cases": []})
        attempts, leads = source.search_cases("公开检索词")
        self.assertEqual([entry["status"] for entry in attempts], ["SOURCE_UNAVAILABLE", "NOT_FOUND"])
        self.assertEqual(leads, [])

    def test_sse_ignores_progress_and_unrelated_ids(self):
        data = io.BytesIO(b": ping\n\ndata: {\"jsonrpc\":\"2.0\",\"id\":9}\n\n"
                          b"data: {\"jsonrpc\":\"2.0\",\ndata: \"id\":2,\"result\":{}}\n\n")
        self.assertEqual(_sse(data, 2, monotonic() + 5), {"jsonrpc": "2.0", "id": 2, "result": {}})
