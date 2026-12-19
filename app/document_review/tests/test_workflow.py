import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from shutil import move
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Thread
import unittest
from unittest.mock import patch

from document_review.association import associate, get_json, put_json, source_catalog
from document_review.desktop import prepare
from document_review.paragraph_marker import QwenParagraphMarker
from document_review.review import finish, report_progress, request_review, stream_result
from retrieval.doclingrag.http_search import search_index
from retrieval.doclingrag.index import Evidence, add_evidence, initialize
from retrieval.doclingrag.neural import Encoder
from retrieval.doclingrag.provenance import store_provenance

from test_screening import TOKEN, docx, http_responder, model_reply, paragraph


PAYMENT = "被告向原告支付 28,000 元，流水号 0612-0831。"
RECEIPT = "银行电子回单。交易流水号0612-0831，金额16,000元。"


class DocumentOnlyWorkflowTests(unittest.TestCase):
    def test_desktop_prepare_publishes_an_empty_index_bound_to_the_case(self):
        stage = Path(self.enterContext(TemporaryDirectory())).resolve()
        (stage / "materials").mkdir()
        text = "合成设备 QA-999 已完成仓库入库签收。"
        docx(stage / "document.docx", paragraph(text))
        scope = {"case_id": "document-only", "snapshot_id": "app-1"}
        put_json(stage / "manifest.json", {**scope, "documents": []})
        phases = []
        with patch.object(Encoder, "fingerprint", "test-encoder"), \
                patch("retrieval.doclingrag.neural.bundled_models", return_value={}):
            prepare(stage, "first_instance", None, progress=phases.append)
        self.assertEqual(phases[0]["stage"], "index_vectors")
        self.assertIn("document_read", [event["stage"] for event in phases])
        self.assertEqual(phases[-1]["stage"], "association")
        work = stage / "review"
        built = get_json(work / "build.json")
        self.assertEqual((built["files"], built["fragments"]), (0, 0))
        index_scope, sources = source_catalog(work / "index.sqlite")
        self.assertEqual(built["scope"], index_scope)
        self.assertEqual({key: index_scope[key] for key in scope}, scope)
        self.assertTrue(index_scope["index_generation"])
        self.assertEqual(sources, {})
        found = search_index(work / "index.sqlite", "QA-999 入库签收", 3, {})
        self.assertEqual(found, {"scope": index_scope, "results": []})
        catalog = get_json(work / "associated/case.catalog.json")
        self.assertEqual(catalog["documents"], [])
        self.assertEqual(catalog["initial_evidence"], [])
        (block,) = get_json(work / "associated/connections.json")["blocks"]
        self.assertEqual((block["text"], block["initial_evidence_ids"]), (text, []))


class DocumentWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.corpus = self.root / "证据"
        self.corpus.mkdir()
        self.work = self.root / "运行"
        self.work.mkdir()
        self.document = self.root / "民事起诉状.docx"
        docx(self.document, paragraph("民事起诉状") + paragraph(PAYMENT) + paragraph("综上所述。"))
        material = "银行回单.docx"
        self.index = self.work / "index.sqlite"
        with closing(sqlite3.connect(self.index)) as db, db:
            initialize(db)
            add_evidence(db, [Evidence(material, "#/texts/0", (), RECEIPT)])
            store_provenance(db, {"case_id": "case-1", "snapshot_id": "snapshot-1"},
                             {material: ("receipt-1", "v2", "a" * 64)})
        self.scope, _ = source_catalog(self.index)
        put_json(self.work / "build.json", {"scope": self.scope, "corpus": str(self.corpus)})

    def associate_one(self):
        def model(path, auth, payload):
            self.assertEqual(path, "/v1/chat/completions")
            ids = [item["id"] for item in json.loads(payload["messages"][1]["content"])["paragraphs"]]
            return 200, model_reply(["b2"], [item for item in ids if item != "b2"])

        with http_responder(model) as port:
            marker = QwenParagraphMarker(f"http://127.0.0.1:{port}/v1")
            associate(self.work, self.document, marker, {"track": "litigation", "stage": "first_instance"}, models={})

    def test_versioned_evidence_reaches_harness_and_final_result(self):
        self.associate_one()
        folder = self.work / "associated"
        connections = get_json(folder / "connections.json")
        catalog = get_json(folder / "case.catalog.json")
        authority = get_json(folder / "case.snapshot.json")
        (fragment,) = connections["blocks"]
        self.assertEqual(fragment["text"], PAYMENT)
        (first_evidence,) = catalog["initial_evidence"]
        self.assertEqual(fragment["initial_evidence_ids"], [first_evidence["evidence_id"]])
        self.assertEqual((first_evidence["document_version"], first_evidence["locator"], first_evidence["text"]),
                         ("v2", {"location": {"position": "#/texts/0", "pages": []}}, RECEIPT))
        self.assertEqual(connections["snapshot"]["document_version"], sha256(self.document.read_bytes()).hexdigest())
        self.assertEqual(connections["snapshot"], authority["snapshot"])
        calls = []

        def harness(path, auth, payload):
            calls.append((path, auth, payload))
            return 200, {"schema_version": 2, "snapshot": authority["snapshot"], "run_id": "test-run",
                         "items": [{"fragment_id": "b2", "conclusion": {"status": "REVIEW_REQUIRED"},
                                    "evidence": {"claims": []}, "legal_references": {"items": []}}]}

        with http_responder(harness) as port:
            summary, output, incomplete = finish(self.work, port, TOKEN, 5)
        self.assertFalse(incomplete)
        self.assertEqual(summary["counts"], {"REVIEW_REQUIRED": 1})
        self.assertEqual(calls[0], ("/v2/verify", "Bearer " + TOKEN, {
            "schema_version": 2, "track": "litigation", "stage": "first_instance", "snapshot": authority["snapshot"],
            "items": [{"fragment_id": "b2", "fragment": PAYMENT,
                       "fragment_anchor": {"start": len("民事起诉状\n"), "end": len("民事起诉状\n" + PAYMENT)},
                       "initial_evidence": [{"evidence_id": first_evidence["evidence_id"]}]}],
        }))
        (item,) = get_json(output)["items"]
        self.assertEqual((item["text"], item["position"]["body_index"]), (PAYMENT, 2))

    def test_wrong_harness_snapshot_is_retained_as_incomplete(self):
        self.associate_one()

        def wrong_scope(port, token, timeout, payload):
            return {"schema_version": 2, "snapshot": {**payload["snapshot"], "snapshot_id": "another"}, "items": []}

        summary, output, incomplete = finish(self.work, 8766, TOKEN, 5, transport=wrong_scope)
        self.assertTrue(incomplete)
        self.assertEqual(summary["counts"], {"INCOMPLETE": 1})
        self.assertEqual(get_json(output)["items"][0]["result"]["error"], "HARNESS_SNAPSHOT_MISMATCH")

    def test_confirmation_reuses_checked_candidates_but_rebuilds_authority(self):
        self.associate_one()
        old = self.root / "prior-association"
        move(self.work / "associated", old)
        previous = {"connections": get_json(old / "connections.json"), "selection": get_json(old / "ordinary-selection.json")}
        marker = QwenParagraphMarker("http://127.0.0.1:1/v1")
        with patch.object(marker, "mark", side_effect=AssertionError("重复文书筛选")), \
                patch("document_review.association.retrieve_candidates", side_effect=AssertionError("重复证据关联")):
            associate(self.work, self.document, marker, {"track": "litigation", "stage": "first_instance"},
                      event_date="2026-01-02", models={}, previous_association=previous)
        current = get_json(self.work / "associated/connections.json")
        self.assertEqual(current["event_date"], "2026-01-02")
        self.assertEqual(current["blocks"], previous["connections"]["blocks"])

        move(self.work / "associated", self.root / "confirmed-association")
        previous["connections"]["blocks"][0]["citations"]["evidence"][0]["text"] = "伪造证据"
        with patch.object(marker, "mark", side_effect=AssertionError("同一原文仍可复用筛选")):
            associate(self.work, self.document, marker, {"track": "litigation", "stage": "first_instance"},
                      models={}, previous_association=previous)
        current = get_json(self.work / "associated/connections.json")
        self.assertEqual(current["blocks"][0]["citations"]["evidence"][0]["text"], RECEIPT)

    def test_streamed_progress_arrives_before_the_terminal_receipt(self):
        seen = Event()
        request = []
        receipt = {"run_id": "run-1", "items": []}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                request.append((self.headers["Accept"], self.headers["X-Harness-Model-Output"]))
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b'event: progress\ndata: {"stage":"model_initial"}\n\n')
                self.wfile.flush()
                if seen.wait(2):
                    self.wfile.write(b'event: result\ndata: ' +
                                     json.dumps({"run_id": "run-1", "result": receipt}).encode() + b"\n\n")

            def log_message(self, *_):
                pass

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        frames = []

        def progress(frame):
            frames.append(frame)
            seen.set()

        self.assertEqual(request_review(server.server_port, TOKEN, 5, {}, progress=progress), receipt)
        self.assertEqual(request, [("text/event-stream", "1")])
        self.assertEqual(frames, [{"stage": "model_initial"}])

    def test_model_output_and_action_metrics_project_to_desktop_progress(self):
        events = []
        model = {"stage": "model_output", "state": "streaming", "fragment_id": "f1", "call_id": "a" * 32,
                 "model_id": "qwen", "model_stage": "model_initial", "offset": 0, "text": "模型输出"}
        report_progress(events.append, ["f1"], model)
        report_progress(events.append, ["f1"], {**model, "fragment_id": "other"})
        report_progress(events.append, ["f1"], {**model, "text": "x" * 513})
        report_progress(events.append, ["f1"], {"stage": "recall", "state": "completed", "round": 2,
                                              "new_evidence_count": 3, "duration_ms": 7})
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0], {"kind": "model_output", "id": "f1", "callId": "a" * 32, "model": "qwen",
                                    "stage": "model_initial", "state": "streaming", "offset": 0, "text": "模型输出"})
        self.assertEqual(events[1]["round"], 2)
        self.assertEqual(events[1]["new_evidence_count"], 3)
        self.assertEqual(events[1]["duration_ms"], 7)

    def test_stream_requires_a_matching_terminal_result(self):
        for raw, error in (
            (b': keep-alive\r\n\r\nevent: progress\r\ndata: {}\r\n\r\n', "HARNESS_STREAM_INTERRUPTED"),
            (b'event: result\ndata: {"run_id":"a","result":{"run_id":"b"}}\n\n', "INVALID_HARNESS_RESPONSE"),
            (b'event: error\ndata: {"http_status":503,"error":"SERVER_BUSY"}\n\n', "SERVER_BUSY"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                stream_result(BytesIO(raw), lambda frame: None)

    def test_batches_publish_verified_terminal_statuses_and_retain_partial_results(self):
        self.associate_one()
        file = self.work / "associated" / "connections.json"
        connections = get_json(file)
        block, = connections["blocks"]
        connections["blocks"] = [{**block, "id": f"b{i}"} for i in range(1, 6)]
        file.write_text(json.dumps(connections), encoding="utf-8")
        # 该既有传输测试构造的是旧关联格式，刻意不提供新坐标清单。
        (self.work / "associated" / "coverage-inventory.json").unlink()
        events = []

        def transport(port, token, timeout, payload, *, progress):
            ids = [item["fragment_id"] for item in payload["items"]]
            progress({"stage": "model_initial", "state": "started", "fragment_id": ids[0]})
            if ids == ["b5"]:
                self.assertEqual([event["id"] for event in events if event["kind"] == "result"],
                                 ["b1", "b2", "b3", "b4"])
                raise ValueError("HARNESS_STREAM_INTERRUPTED")
            return {"schema_version": 2, "snapshot": payload["snapshot"], "run_id": "run-1",
                    "items": [{"fragment_id": item, "conclusion": {"status": "ALL_CHECKED_SUPPORTED"}} for item in ids]}

        summary, _, incomplete = finish(self.work, 8766, TOKEN, 5, transport=transport, progress=events.append)
        self.assertEqual(summary["counts"], {"ALL_CHECKED_SUPPORTED": 4, "INCOMPLETE": 1})
        self.assertTrue(incomplete)
        self.assertEqual(events[-1], {"kind": "result", "id": "b5", "status": "INCOMPLETE",
                                      "reason": "", "error": "HARNESS_STREAM_INTERRUPTED"})

    def test_parallel_batches_keep_original_receipt_order_and_distinct_progress(self):
        self.associate_one()
        file = self.work / "associated" / "connections.json"
        connections = get_json(file)
        block, = connections["blocks"]
        connections["blocks"] = [{**block, "id": f"b{i}"} for i in range(1, 9)]
        file.write_text(json.dumps(connections), encoding="utf-8")
        (self.work / "associated/coverage-inventory.json").unlink()
        barrier, second_finished = Barrier(2), Event()
        events = []

        def transport(port, token, timeout, payload, *, progress):
            ids = [item["fragment_id"] for item in payload["items"]]
            barrier.wait(5)
            progress({"stage": "model_initial", "state": "started"})
            if ids[0] == "b1":
                self.assertTrue(second_finished.wait(5))
            return {"schema_version": 2, "snapshot": payload["snapshot"], "run_id": ids[0],
                    "items": [{"fragment_id": item, "conclusion": {"status": "REVIEW_REQUIRED"}} for item in ids]}

        def progress(event):
            events.append(event)
            if event.get("kind") == "result" and event.get("id") == "b8":
                second_finished.set()

        _, output, incomplete = finish(self.work, 0, TOKEN, 5, transport=transport, progress=progress,
                                       document_timeout=20, batch_workers=2)
        self.assertFalse(incomplete)
        result = get_json(output)
        self.assertEqual([item["fragment_id"] for item in result["items"]], [f"b{i}" for i in range(1, 9)])
        self.assertEqual([batch["run_id"] for batch in result["batches"]], ["b1", "b5"])
        self.assertEqual({event["batch"] for event in events if event["kind"] == "progress"}, {1, 2})
        self.assertEqual([event["id"] for event in events if event["kind"] == "result"][:4], ["b5", "b6", "b7", "b8"])
