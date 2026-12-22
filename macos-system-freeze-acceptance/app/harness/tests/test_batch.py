import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from importlib import import_module
from threading import Barrier, Lock
from types import SimpleNamespace

import test_service as fixtures
from evidence_harness.adapters.qwen import Qwen
from evidence_harness.service import VERIFY_PATH
from evidence_harness.verify import Verification
from test_harness import FIRST, SECOND, span
from test_unified import FakeMCP, PUBLIC_LEGAL, RAW


LAW = f'《测试条例》第十二条规定：“{RAW}”。'


def assessment(evidence, source=None):
    return {"reviewed_evidence_ids": [item["evidence_id"] for item in evidence],
            "coverage": "FULL" if source else "NONE", "missing": [] if source else ["补查银行回单"],
            "reason": "核对合成银行回单。", "references": [
                {"span_id": source["spans"][0]["span_id"], "relation": "SUPPORT", "reason": "同一笔付款。"}
            ] if source else []}


class BatchModel:
    def __init__(self, first_barrier=None, cross_citation=False):
        self.calls = []
        self.lock = Lock()
        self.first_barrier = first_barrier
        self.cross_citation = cross_citation

    def call(self, stage, payload, timeout):
        with self.lock:
            self.calls.append((stage, payload))
        items = payload["items"]
        if stage == "batch_initial" and self.first_barrier:
            self.first_barrier.wait(4)
        rows = []
        for index, item in enumerate(items):
            evidence = item["evidence"]
            row = {"fragment_id": item["fragment_id"]}
            if stage == "batch_initial":
                text = item["fragment"]
                fact = FIRST if text.startswith(FIRST) else SECOND
                source = evidence[0] if fact == FIRST else None
                grade = assessment(evidence, source)
                if self.cross_citation and index == 0:
                    grade["references"][0]["span_id"] = "b2e1s1"
                row.update(claims=[span(fact, text, statement=f"主张在二审程序中，认定或陈述{fact}",
                                        assessment=grade)], overflow=False,
                           excluded_spans=[span(LAW, text, reason="法律引证")] if LAW in text else [])
            elif stage == "batch_reassess":
                row["assessments"] = [{**assessment(evidence, evidence[-1]), "claim_id": claim["claim_id"]}
                                      for claim in item["claims"]]
            else:
                raise AssertionError(stage)
            rows.append(row)
        return {"items": rows}


class BatchTests(unittest.TestCase):
    def test_model_groups_isolate_high_anchor_and_claim_load(self):
        groups = import_module("evidence_harness.skills.harness-verify-evidence.scripts.batch_evidence").model_groups
        payload = {"evidence": [{"spans": [{}] * 28}]}
        heavy = [SimpleNamespace(fragment="第一项合同事实，第二项付款事实，第三项履行事实。", model_input=lambda _: payload)
                 for _ in range(4)]
        self.assertEqual([len(group) for group in groups(heavy, initial=True)], [2, 2])
        self.assertEqual([item for group in groups(heavy, initial=True) for item in group], heavy)

    def setUp(self):
        self.fixture = fixtures.ServiceTests()
        self.fixture.setUp()
        self.shared = {key: self.fixture.payload[key] for key in ("schema_version", "track", "stage", "snapshot")}
        self.first = {"fragment_id": "first", "fragment": FIRST + LAW, "initial_evidence": [{"evidence_id": "receipt-1"}]}
        self.second = {"fragment_id": "second", "fragment": SECOND + LAW, "initial_evidence": []}
        self.authority = replace(self.fixture.authority, text="\n".join((self.first["fragment"], self.second["fragment"])))

    def invoke(self, items, *, model=None, retrieval=None, mcp=None):
        model = model if model is not None else BatchModel()
        retrieval = retrieval if retrieval is not None else fixtures.Retrieval([self.fixture.ledger])
        mcp = mcp if mcp is not None else FakeMCP()
        verifier = Verification(self.fixture.settings, model, retrieval)
        with fixtures.listen(verifier, self.authority, self.fixture.token, legal_sources=mcp, review_profile=PUBLIC_LEGAL) as port:
            return fixtures.call(port, "POST", VERIFY_PATH, token=self.fixture.token, payload=self.shared | {"items": items})

    def test_batch_uses_two_calls_only_reassesses_supplemented_item_and_shares_legal_lookup(self):
        model, retrieval, mcp = BatchModel(), fixtures.Retrieval([self.fixture.ledger]), FakeMCP()
        rejected = self.first | {"fragment_id": "rejected", "initial_evidence": [{"evidence_id": "not-authorized"}]}
        status, answer = self.invoke([self.second, rejected, self.first], model=model, retrieval=retrieval, mcp=mcp)
        self.assertEqual(status, 200)
        self.assertEqual([call[0] for call in model.calls], ["batch_initial", "batch_reassess"])
        self.assertEqual([len(call[1]["items"]) for call in model.calls], [2, 1])
        self.assertEqual(model.calls[1][1]["items"][0]["fragment_id"], "b1")
        self.assertEqual(retrieval.queries, [SECOND])
        self.assertEqual(len(mcp.calls), 1)
        self.assertEqual(answer["summary"]["counts"], {"INVALID_INPUT": 1, "ALL_CHECKED_SUPPORTED": 2})
        self.assertEqual([item["fragment_id"] for item in answer["items"]], ["second", "rejected", "first"])
        second, bad, first = answer["items"]
        self.assertEqual(bad["error"], "UNVERIFIED_INITIAL_EVIDENCE")
        self.assertEqual(first["evidence"]["claims"][0]["references"][0]["evidence_id"], "receipt-1")
        self.assertEqual(second["evidence"]["claims"][0]["references"][0]["evidence_id"], "ledger-new")
        excerpt = second["evidence"]["claims"][0]["references"][0]
        self.assertEqual(excerpt["quote"], self.fixture.ledger.text[excerpt["start"]:excerpt["end"]])
        self.assertEqual(second["evidence"]["claims"][0]["search_status"], "OK_WITH_NEW")

    def test_single_request_reuses_qwen_batch_calls_and_preserves_single_output(self):
        model = BatchModel()
        timeouts = []

        def transport(endpoint, body, timeout):
            name = body["response_format"]["json_schema"]["name"]
            payload = json.loads(body["messages"][-1]["content"])
            self.assertFalse(body["enable_thinking"])
            timeouts.append(timeout)
            result = model.call(name.removeprefix("evidence_"), payload, timeout)
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}]}

        settings = self.fixture.settings
        lookup = fixtures.Retrieval([self.fixture.ledger])
        verifier = Verification(settings, Qwen(settings, transport=transport), lookup)
        with fixtures.listen(verifier, self.authority, self.fixture.token, legal_sources=FakeMCP(),
                             review_profile=PUBLIC_LEGAL) as port:
            for fragment, stages in ((FIRST + LAW, ["batch_initial"]),
                                     (SECOND + LAW, ["batch_initial", "batch_reassess"])):
                with self.subTest(fragment=fragment):
                    model.calls.clear()
                    lookup.queries.clear()
                    request = self.shared | {"fragment": fragment, "initial_evidence": [{"evidence_id": "receipt-1"}]}
                    status, response = fixtures.call(port, "POST", VERIFY_PATH, payload=request, token=self.fixture.token)
                    self.assertEqual(status, 200)
                    self.assertNotIn("items", response)
                    self.assertEqual(response["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")
                    self.assertEqual([name for name, _ in model.calls], stages)
                    claim, = response["evidence"]["claims"]
                    if fragment.startswith(SECOND):
                        self.assertEqual(lookup.queries, [SECOND])
                        self.assertEqual(claim["search_status"], "OK_WITH_NEW")
                        self.assertEqual(claim["references"][0]["evidence_id"], "ledger-new")
                        self.assertEqual(len(model.calls[-1][1]["items"][0]["evidence"]), 2)
                    else:
                        self.assertFalse(lookup.queries)
                        self.assertEqual(claim["references"][0]["evidence_id"], "receipt-1")
        self.assertTrue(all(0 < timeout <= 30 for timeout in timeouts))

    def test_cross_item_citation_fails_only_the_affected_fragment(self):
        item = self.first | {"fragment_id": "independent"}
        class PersistentCrossCitation(BatchModel):
            def call(self, stage, payload, timeout):
                value = super().call(stage, payload, timeout)
                if stage == "batch_reassess":
                    value["items"][0]["assessments"][0]["references"][0]["span_id"] = "b2e1s1"
                return value

        status, answer = self.invoke([self.first, item], model=PersistentCrossCitation(cross_citation=True), retrieval=fixtures.Retrieval())
        self.assertEqual(status, 200)
        affected, independent = answer["items"]
        self.assertEqual(affected["conclusion"]["status"], "INCOMPLETE")
        self.assertEqual(affected["evidence"]["issues"][0]["code"], "INVALID_EVIDENCE_REFERENCE")
        self.assertFalse(affected["evidence"]["claims"][0]["references"])
        self.assertEqual(independent["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")

    def test_cross_item_citation_repair_only_uses_own_item(self):
        item = self.first | {"fragment_id": "independent"}
        class RepairableCrossCitation(BatchModel):
            def call(self, stage, payload, timeout):
                if stage == "batch_reassess":
                    self.cross_citation = False
                return super().call(stage, payload, timeout)

        status, answer = self.invoke([self.first, item], model=RepairableCrossCitation(cross_citation=True), retrieval=fixtures.Retrieval())
        self.assertEqual(status, 200)
        self.assertEqual(answer["summary"]["counts"], {"ALL_CHECKED_SUPPORTED": 2})
        for row in answer["items"]:
            self.assertEqual(row["evidence"]["claims"][0]["references"][0]["evidence_id"], "receipt-1")

    def test_failed_initial_assessment_repairs_only_existing_claim(self):
        class FirstAssessmentFails(BatchModel):
            def call(self, stage, payload, timeout):
                result = super().call(stage, payload, timeout)
                if len(self.calls) == 1:
                    result["items"][0]["claims"][0]["assessment"]["reviewed_evidence_ids"] = []
                return result

        model = FirstAssessmentFails()
        second = self.first | {"fragment_id": "independent"}
        code, result = self.invoke([self.first, second], model=model, retrieval=fixtures.Retrieval())
        self.assertEqual(code, 200)
        self.assertEqual([stage for stage, _ in model.calls], ["batch_initial", "batch_reassess"])
        repair, = model.calls[-1][1]["items"]
        self.assertEqual(repair["fragment_id"], "b1")
        self.assertEqual([claim["claim_id"] for claim in repair["claims"]], ["c1"])
        self.assertEqual(result["summary"]["counts"], {"ALL_CHECKED_SUPPORTED": 2})

    def test_laws_and_cases_overlap_across_batch_items(self):
        overlap = Barrier(2, timeout=2)

        class ParallelMCP(FakeMCP):
            def statute(self, *args, **kwargs):
                overlap.wait()
                return super().statute(*args, **kwargs)

            def case(self, *args, **kwargs):
                overlap.wait()
                return super().case(*args, **kwargs)

        case = "参照（2024）京01民终123号。"
        duplicate = "另附（2024）京01民终123号。"
        self.fixture.settings = replace(self.fixture.settings, allow_model_transfer=False)
        self.authority = replace(self.authority, text=f"{LAW}\n{case}\n{duplicate}")
        items = [{"fragment_id": str(index), "fragment": fragment, "initial_evidence": []}
                 for index, fragment in enumerate((LAW, case, duplicate))]
        mcp = ParallelMCP()
        status, response = self.invoke(items, mcp=mcp)
        self.assertEqual(status, 200)
        self.assertEqual([item["fragment_id"] for item in response["items"]], ["0", "1", "2"])
        self.assertEqual([item["legal_references"]["items"][0]["status"] for item in response["items"]],
                         ["SOURCE_LINKED"] * 3)
        self.assertCountEqual([call[0] for call in mcp.calls], ["statute", "case"])

    def test_span_ids_restore_original_location_without_using_model_quote_text(self):
        class ChooseLaterSpan(BatchModel):
            def call(self, stage, payload, timeout):
                result = super().call(stage, payload, timeout)
                if stage == "batch_reassess":
                    references = result["items"][0]["assessments"][0]["references"]
                    refs = payload["items"][0]["evidence"][-1]["spans"]
                    references[0].update(span_id=refs[-1]["span_id"], quote="模型自由文本", start=0, end=1)
                return result

        text = "合成银行回单。\n" + SECOND
        ledger = replace(self.fixture.ledger, text=text)
        code, body = self.invoke([self.second], model=ChooseLaterSpan(), retrieval=fixtures.Retrieval([ledger]))
        self.assertEqual(code, 200)
        anchor = body["items"][0]["evidence"]["claims"][0]["references"][0]
        self.assertEqual(anchor["quote"].strip(), SECOND)
        self.assertEqual(anchor["quote"], text[anchor["start"]:anchor["end"]])
        self.assertGreater(anchor["start"], 1)

    def test_envelope_rejects_duplicates_and_more_than_four_items_before_model(self):
        model = BatchModel()
        for invalid in ([], [self.first, self.first], [self.first | {"fragment_id": str(n)} for n in range(5)]):
            self.assertEqual(self.invoke(invalid, model=model), (400, {"error": "INVALID_BATCH_ITEMS"}))
        self.assertEqual(model.calls, [])

    def test_batch_repairs_only_fragment_with_an_unverifiable_initial_anchor(self):
        class FirstAnchorFails(BatchModel):
            def call(self, stage, payload, timeout):
                value = super().call(stage, payload, timeout)
                if len(self.calls) == 1:
                    value["items"][0]["claims"][0]["quote"] = "not a span in the submitted document"
                return value

        model = FirstAnchorFails()
        second = self.first | {"fragment_id": "accepted-without-repair"}
        status, body = self.invoke([self.first, second], model=model, retrieval=fixtures.Retrieval())
        self.assertEqual(status, 200)
        self.assertEqual(body["summary"]["counts"], {"ALL_CHECKED_SUPPORTED": 2})
        self.assertEqual([[item["fragment_id"] for item in payload["items"]] for _, payload in model.calls],
                         [["b1", "b2"], ["b1"]])

    def test_two_concurrent_batches_each_use_one_model_call_when_supported(self):
        fixture = self.fixture
        model = BatchModel(first_barrier=Barrier(2))
        verifier = Verification(fixture.settings, model, fixtures.Retrieval())
        with fixtures.listen(verifier, self.authority, fixture.token, max_concurrent_requests=2, legal_sources=FakeMCP(),
                             review_profile=PUBLIC_LEGAL) as port:
            def send(batch):
                items = [self.first | {"fragment_id": f"{batch}-{index}"} for index in range(1, 5)]
                return fixtures.call(port, "POST", VERIFY_PATH, token=fixture.token, payload=self.shared | {"items": items})

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(send, ("a", "b")))
        self.assertEqual(len(model.calls), 2)
        self.assertTrue(all(stage == "batch_initial" and len(payload["items"]) == 4 for stage, payload in model.calls))
        self.assertTrue(all(status == 200 and body["summary"]["counts"] == {"ALL_CHECKED_SUPPORTED": 4}
                            for status, body in results))
