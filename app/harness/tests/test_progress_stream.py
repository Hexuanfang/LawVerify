import asyncio
import http.client
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from importlib import import_module
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from threading import Barrier, Event, Lock, Thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

from evidence_harness.core.contracts import HarnessError
from evidence_harness.adapters.qwen import Qwen
from evidence_harness.adapters.http import read_model_stream
from evidence_harness.api.progress import ProgressStream
from evidence_harness.runtime.model_execution import RunContext
from evidence_harness.service import VERIFY_PATH
from evidence_harness.verify import Verification
import test_batch as batch
import test_reassessment_scope as sample
import test_service as fixtures
from test_harness import span

queries_for = import_module(
    "evidence_harness.skills.harness-verify-evidence.scripts.supplement_search"
).queries_for


@contextmanager
def stream(port, token, request, *, model_output=False):
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "text/event-stream"}
        if model_output:
            headers["X-Harness-Model-Output"] = "1"
        client.request("POST", VERIFY_PATH, body=json.dumps(request).encode("utf-8"), headers=headers)
        with client.getresponse() as response:
            yield response
    finally:
        client.close()


def frames(response):
    while line := response.readline():
        if line.startswith(b":"):
            continue
        event = line.decode("ascii").strip().removeprefix("event: ")
        data = json.loads(response.readline().removeprefix(b"data: "))
        if response.readline() != b"\n":
            raise AssertionError("SSE 事件缺少空行")
        yield event, data


def without_run_ids(value):
    if isinstance(value, list):
        return [without_run_ids(item) for item in value]
    if isinstance(value, dict):
        return {key: without_run_ids(item) for key, item in value.items() if key != "run_id"}
    return value


class ProgressStreamTests(unittest.TestCase):
    def setUp(self):
        self.case = batch.BatchTests()
        self.case.setUp()
        self.fixture = self.case.fixture
        self.single = self.case.shared | {key: self.case.first[key] for key in ("fragment", "initial_evidence")}

    def listen(self, model, search=None, **options):
        verifier = Verification(self.fixture.settings, model, search or fixtures.Retrieval([self.fixture.ledger]))
        return fixtures.listen(verifier, self.case.authority, self.fixture.token,
                               legal_sources=batch.FakeMCP(), review_profile=batch.PUBLIC_LEGAL, **options)

    def assert_terminal(self, events, terminal="result"):
        self.assertEqual(events[0][1]["stage"], "accepted")
        self.assertEqual([event for event, _ in events if event != "progress"], [terminal])
        self.assertEqual(events[-1][0], terminal)
        self.assertEqual([row["seq"] for _, row in events], list(range(1, len(events) + 1)))
        self.assertEqual(len({row["run_id"] for _, row in events}), 1)
        elapsed = [row["elapsed_ms"] for _, row in events]
        self.assertEqual(elapsed, sorted(elapsed))
        if terminal == "result":
            self.assertEqual(events[-1][1]["run_id"], events[-1][1]["result"]["run_id"])
            return events[-1][1]["result"]
        return events[-1][1]

    def test_ops_01_progress_arrives_before_model_completion(self):
        entered, release = Event(), Event()

        class Waiting(batch.BatchModel):
            supports_combined_evidence = True

            def call(self, stage, data, timeout):
                entered.set()
                if not release.wait(4):
                    raise AssertionError("首判未收到测试继续信号")
                return super().call(stage, data, timeout)

        model = Waiting()
        with self.listen(model) as port:
            with stream(port, self.fixture.token, self.single) as response:
                self.assertEqual(response.status, 200)
                self.assertTrue(response.getheader("Content-Type").startswith("text/event-stream"))
                self.assertEqual(response.getheader("X-Accel-Buffering"), "no")
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                try:
                    iterator = frames(response)
                    seen = [next(iterator)]
                    while seen[-1][1].get("stage") != "model_initial":
                        seen.append(next(iterator))
                    self.assertEqual(seen[-1][1]["state"], "started")
                    self.assertTrue(entered.wait(2))
                    self.assertEqual(model.calls, [])
                finally:
                    release.set()
                seen.extend(iterator)
            status, plain = fixtures.call(port, "POST", VERIFY_PATH, token=self.fixture.token, payload=self.single)
        self.assertEqual(status, 200)
        self.assertEqual(without_run_ids(self.assert_terminal(seen)), without_run_ids(plain))
        self.assertEqual([stage for stage, _ in model.calls], ["batch_initial", "batch_initial"])
        self.assertNotIn(self.single["fragment"], json.dumps(seen[:-1], ensure_ascii=False))

    def test_ops_01_batch_wrong_fragment_and_json_contract(self):
        old = self.case.second | {"fragment_id": "old", "fragment": "旧版未授权片段"}
        items = [old, self.case.first, self.case.second, self.case.first | {"fragment_id": "copy"}]
        request = self.case.shared | {"items": items}
        with self.listen(batch.BatchModel()) as port:
            with stream(port, self.fixture.token, request) as response:
                events = list(frames(response))
            status, plain = fixtures.call(port, "POST", VERIFY_PATH, token=self.fixture.token, payload=request)
            _, schema = fixtures.call(port, "GET", "/openapi.json")
            _, no_stream = fixtures.call(port, "POST", VERIFY_PATH, token=self.fixture.token, payload=request,
                                         headers={"Accept": "text/event-stream;q=0, application/json"})
        self.assertEqual(status, 200)
        self.assertEqual(without_run_ids(no_stream), without_run_ids(plain))
        result = self.assert_terminal(events)
        self.assertEqual(without_run_ids(result), without_run_ids(plain))
        self.assertEqual(result["items"][0]["conclusion"]["status"], "INVALID_INPUT")
        self.assertIn("old", {row["fragment_id"] for event, row in events
                              if event == "progress" and row["state"] == "invalid"})
        self.assertEqual([row["round"] for event, row in events if event == "progress" and
                          row["stage"] == "recall" and row["state"] == "started"], [1])
        response_types = schema["paths"][VERIFY_PATH]["post"]["responses"]["200"]["content"]
        self.assertEqual(set(response_types), {"application/json", "text/event-stream"})

    def test_model_content_is_streamed_before_verified_result_only_when_requested(self):
        release, requests, outputs = Event(), [], []
        model = batch.BatchModel()

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(payload["stream"])
                stage = payload["response_format"]["json_schema"]["name"].removeprefix("evidence_")
                data = json.loads(payload["messages"][-1]["content"])
                content = json.dumps(model.call(stage, data, 30), ensure_ascii=False)
                self.send_response(200)
                if payload["stream"]:
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    outputs.append(content)

                    def send(delta, finish=None):
                        frame = {"choices": [{"delta": delta, "finish_reason": finish}]}
                        self.wfile.write(("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8"))
                        self.wfile.flush()

                    send({"content": content[:8], "reasoning_content": "不得显示的内部内容"})
                    if not release.wait(4):
                        return
                    send({"content": content[8:]})
                    send({}, "stop")
                    self.wfile.write(b"data: [DONE]\n\n")
                else:
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}).encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        settings = replace(self.fixture.settings, model=replace(self.fixture.settings.model,
                           url=f"http://127.0.0.1:{server.server_port}/chat/completions", key_env="TEST_STREAM_KEY"))
        verifier = Verification(settings, Qwen(settings), fixtures.Retrieval([self.fixture.ledger]))
        try:
            with patch.dict(os.environ, {"TEST_STREAM_KEY": "synthetic-token"}), fixtures.listen(
                    verifier, self.case.authority, self.fixture.token, legal_sources=batch.FakeMCP(),
                    review_profile=batch.PUBLIC_LEGAL) as port:
                with stream(port, self.fixture.token, self.single, model_output=True) as response:
                    iterator = frames(response)
                    seen = []
                    try:
                        for event, row in iterator:
                            seen.append((event, row))
                            if row.get("stage") == "model_output" and row.get("state") == "streaming":
                                self.assertEqual(row["text"], outputs[0][:8])
                                self.assertEqual(row["offset"], 0)
                                break
                        self.assertEqual(seen[-1][1].get("state"), "streaming")
                    finally:
                        release.set()
                    seen.extend(iterator)
                with stream(port, self.fixture.token, self.single) as response:
                    plain = list(frames(response))
            model_frames = [row for _, row in seen if row.get("stage") == "model_output"]
            self.assertEqual("".join(row.get("text", "") for row in model_frames), "".join(outputs))
            self.assertEqual(model_frames[-1]["state"], "completed")
            self.assertEqual(model_frames[-1]["offset"], len(outputs[-1]))
            self.assertNotIn("不得显示的内部内容", json.dumps(model_frames, ensure_ascii=False))
            self.assertFalse(any(row.get("stage") == "model_output" for _, row in plain))
            self.assertEqual(without_run_ids(self.assert_terminal(seen)), without_run_ids(self.assert_terminal(plain)))
            self.assertEqual(requests, [True, False])
        finally:
            release.set()
            server.shutdown()
            server.server_close()
            thread.join(5)

    def test_incomplete_model_stream_keeps_partial_content_but_cannot_return_result(self):
        outputs = []
        frame = {"choices": [{"delta": {"content": "未完成"}, "finish_reason": "stop"}]}
        wire = ("data: " + json.dumps(frame, ensure_ascii=False) + "\r\n\r\n").encode("utf-8")
        with self.assertRaisesRegex(HarnessError, "MODEL_OUTPUT_INCOMPLETE"):
            read_model_stream(BytesIO(wire), outputs.append)
        self.assertEqual(outputs, ["未完成"])

    def test_stream_framing_does_not_consume_the_model_content_limit(self):
        def wire(parts):
            rows = [{"choices": [{"delta": {"content": text}, "finish_reason": None}]} for text in parts]
            rows.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
            return BytesIO(b"".join(b"data: " + json.dumps(row).encode() + b"\n\n" for row in rows) + b"data: [DONE]\n\n")

        with patch("evidence_harness.adapters.http.MAX_RESPONSE_BYTES", 200):
            outputs = []
            response = read_model_stream(wire(["a" * 60] * 3), outputs.append)
            self.assertEqual(response["choices"][0]["message"]["content"], "a" * 180)
            self.assertEqual("".join(outputs), "a" * 180)
            with self.assertRaisesRegex(HarnessError, "RESPONSE_TOO_LARGE"):
                read_model_stream(wire(["a" * 80] * 3), lambda _text: None)

    def test_retry_model_output_is_separate_and_late_chunks_are_ignored(self):
        callbacks, events = [], []

        class Retrying:
            def call(self, *_args):
                raise AssertionError("请求了非流式模型")

            def call_stream(self, stage, data, timeout, emit):
                callbacks.append(emit)
                if len(callbacks) == 1:
                    emit("首次")
                    raise HarnessError("NETWORK_ERROR", retryable=True)
                emit("第二次")
                return {"ok": True}

        model = Retrying()
        run = RunContext(Verification(self.fixture.settings, model, fixtures.Retrieval()), None)
        run.progress = SimpleNamespace(include_model_output=True,
                                       emit=lambda stage, state, **metrics: events.append({"stage": stage, "state": state, **metrics}))
        self.assertEqual(run.model_call("batch_initial", {"items": []}), {"ok": True})
        callbacks[0]("迟到")
        callbacks[1]("迟到")
        output = [row for row in events if row["stage"] == "model_output"]
        self.assertEqual([row["state"] for row in output], ["started", "streaming", "failed", "started", "streaming", "completed"])
        self.assertNotEqual(output[0]["call_id"], output[3]["call_id"])
        self.assertEqual([row.get("text") for row in output if row["state"] == "streaming"], ["首次", "第二次"])

    def test_timeout_retry_requires_remaining_model_budget(self):
        for total in (35, 37):
            with self.subTest(total=total):
                now = 0.0
                budgets = []
                settings = replace(self.fixture.settings, timeout=total)
                run = RunContext(Verification(settings, fixtures.Model(), fixtures.Retrieval(), clock=lambda: now), None)

                def operation(budget):
                    nonlocal now
                    budgets.append(budget)
                    if len(budgets) == 1:
                        now += budget
                        raise HarnessError("TIMEOUT", retryable=True)
                    return {"ok": True}

                if total == 35:
                    with self.assertRaisesRegex(HarnessError, "TIMEOUT"):
                        run.call(operation, 30, model=True)
                    self.assertEqual(budgets, [30])
                else:
                    self.assertEqual(run.call(operation, 30, model=True), {"ok": True})
                    self.assertEqual(budgets, [30, 7])

    def test_opted_in_stream_reports_bounded_queue_loss(self):
        async def collect():
            progress = ProgressStream(include_model_output=True)
            progress._begin("test-run")
            for number in range(129):
                progress._put({"stage": "recall", "state": "completed", "round": number})
            task = SimpleNamespace(result=lambda: SimpleNamespace(status_code=200, body=b'{"run_id":"test-run"}'))
            progress.finish(task)
            return [json.loads(frame.splitlines()[1].removeprefix(b"data: ")) async for frame in progress.frames(task)]

        events = asyncio.run(collect())
        self.assertEqual(events[1]["stage"], "stream_gap")
        self.assertEqual(events[1]["dropped_count"], 2)
        self.assertEqual(events[-1]["result"]["run_id"], "test-run")

    def test_ops_01_errors_before_stream_and_single_terminal_error(self):
        request = self.single | {"snapshot": self.single["snapshot"] | {"snapshot_id": "other-snapshot"}}
        model = batch.BatchModel()
        model.supports_combined_evidence = True
        with self.listen(model) as port:
            for token, data, status, error in (
                ("wrong", self.single, 401, "UNAUTHORIZED"),
                (self.fixture.token, request, 409, "SNAPSHOT_MISMATCH"),
                (self.fixture.token, self.case.shared | {"items": []}, 400, "INVALID_BATCH_ITEMS"),
            ):
                with self.subTest(error=error), stream(port, token, data) as response:
                    self.assertEqual(response.status, status)
                    self.assertTrue(response.getheader("Content-Type").startswith("application/json"))
                    self.assertEqual(json.loads(response.read()), {"error": error})
            with patch("evidence_harness.verification.unified.fragment_result", side_effect=ValueError("sensitive fixture")):
                with stream(port, self.fixture.token, self.single) as response:
                    error = self.assert_terminal(list(frames(response)), "error")
        self.assertEqual(error["http_status"], 500)
        self.assertEqual(error["error"], "INVALID_RESPONSE")
        self.assertNotIn("sensitive fixture", error.values())

    def test_ops_01_disconnect_keeps_slot_until_worker_finishes(self):
        entered, release, finished = Event(), Event(), Event()

        class Waiting(batch.BatchModel):
            supports_combined_evidence = True

            def call(self, stage, data, timeout):
                entered.set()
                if not release.wait(4):
                    raise AssertionError("测试未释放模型")
                try:
                    return super().call(stage, data, timeout)
                finally:
                    finished.set()

        with self.listen(Waiting(), max_concurrent_requests=1) as port:
            try:
                with stream(port, self.fixture.token, self.single) as response:
                    self.assertEqual(next(frames(response))[1]["stage"], "accepted")
                    self.assertTrue(entered.wait(2))
                with stream(port, self.fixture.token, self.single) as response:
                    self.assertEqual(response.status, 503)
                    self.assertEqual(json.loads(response.read()), {"error": "SERVER_BUSY"})
            finally:
                release.set()
            self.assertTrue(finished.wait(2))
            deadline = monotonic() + 3
            while monotonic() < deadline:
                status, _ = fixtures.call(port, "POST", VERIFY_PATH, token=self.fixture.token, payload=self.single)
                if status == 200:
                    break
                self.assertEqual(status, 503)
                sleep(0.02)
            self.assertEqual(status, 200)

    def test_ops_02_two_four_item_batches_cover_zero_to_three_rounds(self):
        case = sample.ReassessmentScopeTests()
        case.setUp()
        token = case.fixture.token
        settings = replace(case.fixture.settings, catalog=case.catalog,
                           model=replace(case.fixture.settings.model, timeout=40))
        barrier = Barrier(2, timeout=4)
        lock = Lock()
        timeouts = []
        quotes = [sample.FIRST] + [sample.SECOND.replace("B-420", f"B-42{index}").replace("5月12日", f"5月{12 + index}日")
                                   .replace("8000元", f"{8000 + 10 * index}元")
                                   for index in range(1, 4)]
        hits = {}
        for index, quote in enumerate(quotes[1:]):
            receipt = case.catalog.retrieved({"path": "supplement-bank.docx", "text": "银行回单：" + quote,
                                              "line_start": index + 1, "line_end": index + 1})
            hits[queries_for(quote, quote, index)[-1]] = [receipt]

        class Model:
            def call(self, stage, data, timeout):
                with lock:
                    timeouts.append(timeout)
                if stage == "batch_initial":
                    barrier.wait()
                rows = []
                for item in data["items"]:
                    evidence = item["evidence"]
                    row = {"fragment_id": item["fragment_id"]}
                    if stage == "batch_initial":
                        quote = item["fragment"]
                        grade = batch.assessment(evidence, evidence[0] if evidence else None)
                        row.update(claims=[span(quote, quote, statement=quote, assessment=grade)],
                                   excluded_spans=[], overflow=False)
                    else:
                        row["assessments"] = [batch.assessment(evidence, evidence[-1]) | {"claim_id": "c1"}]
                    rows.append(row)
                return {"items": rows}

        class Search:
            def search(self, query, timeout):
                return hits.get(query, [])

        verifier = Verification(settings, Model(), Search())
        authority = replace(case.authority, text="\n".join(quotes))
        shared = {key: self.case.shared[key] for key in ("schema_version", "stage", "track")}
        with fixtures.listen(verifier, authority, token, max_concurrent_requests=2) as port:
            def send(batch_id):
                items = [{"fragment_id": f"{batch_id}-{i}", "fragment": quote, "initial_evidence":
                          [case.request["initial_evidence"][0]] if i == 0 else []}
                         for i, quote in enumerate(quotes)]
                with stream(port, token, shared | {"items": items}) as response:
                    return batch_id, list(frames(response))
            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(send, ("a", "b")))
        self.assertEqual(len(timeouts), 8)
        self.assertTrue(all(0 < timeout <= 30 for timeout in timeouts))
        for batch_id, events in outcomes:
            result = self.assert_terminal(events)
            for index, item in enumerate(result["items"]):
                got = [row["round"] for event, row in events if event == "progress" and
                       row["stage"] == "recall" and row["state"] == "started"
                       and row["fragment_id"] == f"{batch_id}-{index}"]
                self.assertEqual(got, list(range(1, index + 1)))
                self.assertEqual(item["evidence"]["claims"][0]["verdict"], "SUPPORTED")

    def test_ops_02_model_timeout_budget_and_partial_mcp_failure(self):
        budget_seen, search_seen = [], []
        now = 100.0
        legal_only = {"fragment_id": "mcp-down", "fragment": "参照（2024）京01民终123号裁判。",
                      "initial_evidence": []}
        first, second = self.case.first, self.case.second
        authority = replace(self.case.authority, text=self.case.authority.text + "\n" + legal_only["fragment"])

        class MCPFailsCases(batch.FakeMCP):
            def case(self, *args, **kwargs):
                super().case(*args, **kwargs)
                raise HarnessError("MCP_TIMEOUT")

        class Timed(batch.BatchModel):
            def call(self, stage, data, timeout):
                nonlocal now
                budget_seen.append(timeout)
                if stage == "batch_reassess":
                    raise HarnessError("TIMEOUT")
                now += 1.75
                ordinary = [item for item in data["items"] if item["fragment"] != legal_only["fragment"]]
                result = super().call(stage, data | {"items": ordinary}, timeout)
                for item in data["items"]:
                    if item["fragment"] == legal_only["fragment"]:
                        result["items"].append({"fragment_id": item["fragment_id"], "claims": [], "overflow": False,
                                                "excluded_spans": [span(item["fragment"], item["fragment"],
                                                                        reason="法源引证")]})
                return result

        ledger = self.fixture.ledger

        class DeadlineSearch:
            def search(self, query, timeout):
                search_seen.append(timeout)
                return [ledger]
        settings = replace(self.fixture.settings, timeout=2.0)
        verifier = Verification(settings, Timed(), DeadlineSearch(), clock=lambda: now)
        mcp = MCPFailsCases()
        with fixtures.listen(verifier, authority, self.fixture.token,
                             legal_sources=mcp, review_profile=batch.PUBLIC_LEGAL) as port:
            with stream(port, self.fixture.token, self.case.shared | {"items": [first, second, legal_only]}) as response:
                events = list(frames(response))
        answer = self.assert_terminal(events)
        self.assertEqual([item["conclusion"]["status"] for item in answer["items"]],
                         ["ALL_CHECKED_SUPPORTED", "INCOMPLETE", "INCOMPLETE"])
        self.assertEqual(budget_seen, [2.0, 0.25])
        self.assertEqual(search_seen, [0.25])
        self.assertEqual(answer["items"][1]["evidence"]["issues"][0]["code"], "TIMEOUT")
        self.assertEqual(answer["items"][2]["legal_references"]["issues"][0]["code"], "MCP_TIMEOUT")
        self.assertIn("model_reassess", [row["stage"] for event, row in events
                                         if event == "progress" and row["state"] == "failed"])
