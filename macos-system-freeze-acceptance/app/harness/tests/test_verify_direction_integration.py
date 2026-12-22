from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from threading import Barrier, Lock, local
import unittest

import test_service as fixtures
import test_verify_direction_case_comparison as comparison
from evidence_harness.adapters.qwen import Qwen
from evidence_harness.core.contracts import Evidence, HarnessError
from evidence_harness.service import VERIFY_PATH
from evidence_harness.core.service_contracts import load_authority
from evidence_harness.verify import Verification
from test_batch import assessment
from test_harness import span
from test_verify_direction_case_search import activate
from test_verify_direction_context import base, http
from test_verify_direction_reasoning import ArgumentFixture


class ComponentClock:
    def __init__(self):
        self.local = local()

    def __call__(self):
        return getattr(self.local, "value", 0)

    def advance(self, seconds):
        self.local.value = self() + seconds


class DirectionIntegrationTests(unittest.TestCase):
    def test_d08_1_preserves_four_directions_and_independent_mcp_failure(self):
        scenario = ArgumentFixture()
        activate(scenario.profile)
        law_anchor = "《取源超时条例》第十一条"
        extended = scenario.fragment + "\n法律引证：" + law_anchor
        authority = replace(scenario.authority, text=scenario.authority.text.replace(scenario.fragment, extended))
        config = scenario.profile["direction_review"]
        config["issues"]["issue"]["citation_anchors"] = [law_anchor]
        checks = config["checks"]
        checks["c2"]["requirements"].append({"requirement_id": "opposition", "purpose": "核对合成反证",
                                              "kinds": ["银行回单"], "evidence_id": "reversed"})
        bank = scenario.settings.catalog.by_path["银行回单.txt"]
        reversal = Evidence("reversed", bank, {"page": 9}, "同一标的回款已冲正。")
        catalog = replace(scenario.settings.catalog, initial=scenario.settings.catalog.initial | {"reversed": reversal})
        scenario.profile["comparisons"]["issue"].update(legal_question=comparison.QUESTION, facts=["f1"])
        number = comparison.NUMBERS[0]
        scenario.profile["case_annotations"] = {number: {"issues": {"issue": comparison.annotation(
            "adverse", "合成法院")}}}

        class Source(comparison.DetailedSource):
            def statute(self, name, provision, version, event, *, timeout):
                if name == "取源超时条例":
                    return [{"provider": "pkulaw", "status": "TIMEOUT"}], []
                return super().statute(name, provision, version, event, timeout=timeout)

        first = scenario.payload | {"fragment": extended}
        common = base(scenario.fixture)
        row = {"fragment_id": "verified", **{key: first[key] for key in ("fragment", "initial_evidence", "review_check_ids")}}
        for payload in (first, common | {"items": [row]}):
            with self.subTest(batch="items" in payload):
                source = Source([], [number], {number: comparison.record(number, "合成法院")})
                status, result = http(scenario.fixture, authority, payload, scenario.profile,
                                      settings=replace(scenario.settings, catalog=catalog), legal_sources=source)
                self.assertEqual(status, 200)
                if "items" in result:
                    result = result["items"][0]
                self.assertEqual(result["conclusion"]["status"], "INCOMPLETE")
                self.assertEqual(result["legal_references"]["issues"][0]["code"], "TIMEOUT")
                review = result["review"]
                self.assertEqual(set(review["coverage"]), {"facts", "statutes", "reasoning", "cases"})
                self.assertEqual(review["coverage"]["statutes"]["status"], "INCOMPLETE")
                self.assertEqual(review["coverage"]["facts"]["status"], "REVIEW_REQUIRED")
                for check in review["checks"]:
                    for anchor in check["anchors"]:
                        loc = anchor["fragment"]
                        self.assertEqual(extended[loc["start"]:loc["end"]], loc["quote"])
                issue = review["issues"][0]
                self.assertEqual(issue["citation_ids"], ["legal-1"])
                self.assertIn("ELEMENT_FACTS_REQUIRED", issue["reasoning"]["reasons"])
                self.assertEqual(issue["case_comparison"]["relations"][0]["direction"], "adverse")

    def test_d08_2_retains_legacy_result_when_expansion_is_unselected(self):
        scenario = ArgumentFixture()
        activate(scenario.profile)
        model = fixtures.Model()
        wrong = {"fragment_id": "stale", "fragment": "当前快照中没有的版本", "initial_evidence": [],
                 "review_check_ids": ["c1"]}
        legal_only = {"fragment_id": "ordinary", "fragment": scenario.fragment, "initial_evidence": []}
        source = comparison.DetailedSource([], [], {})
        settings = replace(scenario.settings, allow_model_transfer=False)
        for profile in ({}, scenario.profile):
            with self.subTest(configured=bool(profile)):
                code, result = http(scenario.fixture, scenario.authority,
                                    base(scenario.fixture, items=[wrong, legal_only]), profile,
                                    settings=settings, model=model, legal_sources=source)
                self.assertEqual(code, 200)
                first, second = result["items"]
                self.assertEqual((first["fragment_id"], first["error"]), ("stale", "FRAGMENT_NOT_IN_SNAPSHOT"))
                self.assertEqual(second["conclusion"]["status"], "INCOMPLETE")
                self.assertNotIn("review", second)
        self.assertEqual(source.queries, [])
        self.assertEqual(model.calls, [])

    def test_d08_3_eight_fragments_two_batches_qwen_retry_uses_shared_deadline(self):
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        bank = fixture.settings.catalog.by_path["银行回单.txt"]
        fragments = [f"第{i}笔合同实际收到{i}元。" for i in range(1, 9)]
        initial = {f"cap-{i}": Evidence(f"cap-{i}", bank, {"page": i}, text)
                   for i, text in enumerate(fragments, 1)}
        authority = replace(fixture.authority, text="\n".join(fragments))
        settings = replace(fixture.settings, model=replace(fixture.settings.model, timeout=99),
                           catalog=replace(fixture.settings.catalog, initial=initial))
        items = [{"fragment_id": f"item{i}", "fragment": text, "initial_evidence": [{"evidence_id": f"cap-{i}"}]}
                 for i, text in enumerate(fragments, 1)]
        clock, barrier, lock = ComponentClock(), Barrier(2, timeout=4), Lock()
        budgets, initial_calls = [], set()

        def transport(_endpoint, body, timeout):
            self.assertFalse(body["enable_thinking"])
            model_items = json.loads(body["messages"][-1]["content"])["items"]
            first = model_items[0]["fragment"]
            with lock:
                repeated = first in initial_calls
                initial_calls.add(first)
                budgets.append((first, timeout))
            if not repeated and len(model_items) == 4:
                barrier.wait()
                if first == fragments[0]:
                    clock.advance(82)
                    raise HarnessError("TIMEOUT", retryable=True)
            out = []
            for item in model_items:
                evidence = item["evidence"]
                out.append({"fragment_id": item["fragment_id"], "excluded_spans": [], "overflow": False,
                            "claims": [span(item["fragment"], item["fragment"], statement=item["fragment"],
                                            assessment=assessment(evidence, evidence[0]))]})
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"items": out})}}]}

        verifier = Verification(settings, Qwen(settings, transport=transport), fixtures.Retrieval(), clock=clock)

        def invoke(port, subset):
            return fixtures.call(port, "POST", VERIFY_PATH, payload=base(fixture, items=subset), token=fixture.token)

        with fixtures.listen(verifier, authority, fixture.token) as port, ThreadPoolExecutor(2) as workers:
            results = [future.result(timeout=5) for future in
                       [workers.submit(invoke, port, items[:4]), workers.submit(invoke, port, items[4:])]]
        for status, value in results:
            self.assertEqual(status, 200)
            self.assertEqual(value["summary"]["counts"], {"ALL_CHECKED_SUPPORTED": 4})
        self.assertEqual(sorted(timeout for _, timeout in budgets), [8, 8, 30, 30])

    def test_d08_4_swagger_examples_match_the_reviewed_fixture(self):
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        profile = fixtures.fixture("verify-direction-profile.example.json")
        request = fixtures.fixture("verify-direction-request.json")
        authority = load_authority(fixtures.EXAMPLES / "case.snapshot.example.json", fixture.settings.catalog)
        verifier = Verification(fixture.settings, fixtures.Model(), fixtures.Retrieval())
        with fixtures.listen(verifier, authority, fixture.token, review_profile=profile) as port:
            status, spec = fixtures.call(port, "GET", "/openapi.json")
            self.assertEqual(status, 200)
            operation = spec["paths"][VERIFY_PATH]["post"]
            examples = operation["requestBody"]["content"]["application/json"]["examples"]
            self.assertEqual(examples["structured_review"]["value"], request)
            status, actual = fixtures.call(port, "POST", VERIFY_PATH, token=fixture.token, payload=request)
            sample = operation["responses"]["200"]["content"]["application/json"]["examples"]["structured_review"]["value"]
            self.assertEqual(status, 200)
        # FastAPI 生成 OpenAPI 时会省略示例中的空值，HTTP 正文仍保留完整字段。
        def without_nulls(value):
            if isinstance(value, dict):
                return {key: without_nulls(item) for key, item in value.items() if item is not None}
            if isinstance(value, list):
                return [without_nulls(item) for item in value]
            return value

        self.assertEqual(without_nulls(actual["review"]), without_nulls(sample["review"]))
        self.assertEqual(actual["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")
