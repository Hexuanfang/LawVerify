import base64
import io
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from threading import Event, Thread
from time import sleep
from unittest.mock import patch

from desktop_backend.account import run_account
from desktop_backend.files import RequestError
from desktop_backend.legal import Legal
from desktop_backend.legal_sources import search_sources, statute_citations
from desktop_backend.materials import MaterialParser, process_material, render_pdf, valid_artifact
from desktop_backend.review import ReviewProgress, Reviews, stage_review
from desktop_backend.workspace import Workspace
from document_review.desktop_parse import artifact, segment


class ReviewProgressTests(unittest.TestCase):
    def test_risk_preview_is_read_only_and_available_alongside_progress(self):
        tracker = ReviewProgress()
        risk = {"documentId": "draft", "documentVersion": "current", "items": [{"quote": "合成原文", "label": "证据缺口待核"}]}
        tracker.update({"kind": "risk_preview", **risk})
        snapshot = tracker.read(0)
        self.assertEqual(snapshot["riskPreview"], risk)
        self.assertEqual(snapshot["events"], [])
        tracker.update({"kind": "phase", "stage": "index_reused", "done": 1, "total": 1})
        self.assertEqual(tracker.read(snapshot["version"])["riskPreview"], risk)

    def test_parallel_batch_progress_is_attributed_to_its_own_batch(self):
        tracker = ReviewProgress()
        tracker.update({"kind": "batch", "number": 1, "batch": 1})
        tracker.update({"kind": "batch", "number": 2, "batch": 2})
        tracker.update({"kind": "progress", "id": None, "stage": "model_initial", "state": "completed", "batch": 1})
        current = tracker.read(0)
        self.assertEqual(current["batch"]["number"], 2)
        self.assertEqual(current["batch"]["stages"], {})
        self.assertEqual(current["events"][-1]["batch"], 1)
        tracker.update({"kind": "progress", "id": None, "stage": "model_initial", "state": "started", "batch": 2})
        self.assertEqual(tracker.read(current["version"])["batch"]["stages"], {"model_initial": "started"})

    def test_activity_cursor_keeps_model_chunks_and_repeated_actions(self):
        tracker = ReviewProgress()
        tracker.update({"kind": "batch", "number": 1})
        tracker.update({"kind": "progress", "id": None, "stage": "recall", "state": "started", "round": 1})
        first = tracker.read(0)
        model = {"kind": "model_output", "id": None, "callId": "call-1", "model": "test-model",
                 "stage": "model_reassess"}
        tracker.update({**model, "state": "streaming", "offset": 0, "text": "模型"})
        tracker.update({**model, "state": "streaming", "offset": 2, "text": "输出"})
        tracker.update({"kind": "progress", "id": None, "stage": "recall", "state": "started", "round": 2})
        second = tracker.read(first["version"])
        self.assertEqual([event["kind"] for event in second["events"]], ["model_output", "model_output", "progress"])
        self.assertEqual([event["text"] for event in second["events"][:2]], ["模型", "输出"])
        self.assertEqual(second["events"][-1]["round"], 2)
        self.assertFalse(second["eventsDropped"])
        self.assertEqual(first["events"][-1]["round"], 1)

    def test_preparation_updates_are_available_before_any_fragment(self):
        tracker = ReviewProgress()
        tracker.collect(io.BytesIO(b'{"kind":"phase","stage":"index_materials","done":1,"total":3}\n'))
        snapshot = tracker.read(0)
        self.assertEqual(snapshot["phase"], {"stage": "index_materials", "done": 1, "total": 3})
        self.assertEqual(snapshot["fragments"], [])
        tracker.collect(io.BytesIO(b'{"kind":"fragment","id":"f1","number":1,"total":1,"bodyIndex":0,"text":"example"}\n'))
        self.assertEqual(tracker.read(snapshot["version"])["phase"]["stage"], "verification")

    def test_reads_only_complete_records_and_returns_an_independent_latest_view(self):
        tracker = ReviewProgress()
        plan = b'{"kind":"fragment","id":"f1","number":1,"total":1,"bodyIndex":2,"text":"inline"}'
        progress = b'{"kind":"progress","id":"f1","stage":"model_split","state":"started"}'
        stream = io.BytesIO(plan + b"\n" + progress)
        tracker.collect(stream)
        first = tracker.read(0)
        self.assertEqual(first["fragments"][0]["stages"], {})
        self.assertIsNone(tracker.read(first["version"]))

        stream = io.BytesIO(progress + b'\n{"kind":"result","id":"f1","status":"REVIEW_REQUIRED","reason":"","error":null}\n')
        tracker.collect(stream)
        result = tracker.read(first["version"])
        self.assertEqual(result["fragments"][0]["stages"], {"model_split": "started"})
        self.assertEqual(result["fragments"][0]["status"], "REVIEW_REQUIRED")
        self.assertEqual(first["fragments"][0]["stages"], {})


class ReviewPublicationTests(unittest.TestCase):
    def test_p0_b05_omitted_material_and_late_revision(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        revision = 1
        workspace = SimpleNamespace(staging=folder, lock=nullcontext,
                                    latest=lambda _: {"revision": revision, "snapshot": {"documents": [{"id": "draft"}]}})
        reviews = Reviews(workspace)
        self.addCleanup(reviews.close)
        digest = "a" * 64
        scope = {"case_id": "case-1", "snapshot_id": "app-1", "index_generation": "gen"}
        manifest = {"case_id": "case-1", "snapshot_id": "app-1"}
        result = {"scope": scope, "document": {"sha256": digest}, "coverage": {"status": "COMPLETE", "limitations": []}}
        request = {"caseId": "case-1", "revision": 1, "review": {"documentId": "draft", "hash": digest, "stage": "first_instance"}}
        job = {"cancelled": Event(), "step": 0, "progress": ReviewProgress()}

        def restore(_workspace, _request, folder, _cancelled, *, audit=None):
            associated = folder / "review" / "associated"
            associated.mkdir(parents=True)
            (associated / "connections.json").write_text(json.dumps({"blocks": []}), encoding="utf-8")
            return manifest, ["缺失材料"], []

        with patch("desktop_backend.review.preparation.restore", side_effect=restore), \
                patch("desktop_backend.review.python_module", return_value=json.dumps(result).encode("utf-8")):
            output = reviews.run(request, job)
            self.assertEqual(output["coverage"]["status"], "PARTIAL")
            self.assertEqual(output["coverage"]["limitations"], [{"reason": "MATERIAL_NOT_INCLUDED", "material": "缺失材料"}])
            revision = 2
            with self.assertRaisesRegex(RequestError, "案卷已更新"):
                reviews.run(request, job)

    def test_p0_b04_recovery_only_uses_current_incomplete_checkpoint(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        workspace = SimpleNamespace(staging=root, lock=nullcontext,
                                    latest=lambda _: {"revision": 1, "snapshot": {"documents": [{"id": "draft"}]}})
        reviews = Reviews(workspace)
        self.addCleanup(reviews.close)
        digest = "b" * 64
        scope = {"case_id": "case-2", "snapshot_id": "app-1", "index_generation": "gen"}
        manifest = {"case_id": "case-2", "snapshot_id": "app-1"}
        snapshot = {"case_id": "case-2", "snapshot_id": "app-1"}
        receipt = {"scope": scope, "snapshot": snapshot, "document": {"sha256": digest}, "summary": {"complete": False},
                   "coverage": {"status": "PARTIAL", "limitations": []}}
        request = {"caseId": "case-2", "revision": 1, "review": {"documentId": "draft", "hash": digest, "stage": "first_instance"}}
        job = {"cancelled": Event(), "step": 0, "progress": ReviewProgress()}

        def restore(_workspace, _request, folder, _cancelled, *, audit=None):
            associated = folder / "review" / "associated"
            associated.mkdir(parents=True)
            (associated / "connections.json").write_text(json.dumps({"scope": scope, "snapshot": snapshot,
                "sha256": digest, "blocks": []}), encoding="utf-8")
            return manifest, [], []

        def process(python, cwd, module, command, folder, *args, **options):
            self.assertEqual(command, "finish")
            (folder / "review" / ".verification-partial.json").write_text(json.dumps(receipt), encoding="utf-8")
            raise RequestError("模拟任务中止")

        with patch("desktop_backend.review.preparation.restore", side_effect=restore), \
                patch("desktop_backend.review.python_module", side_effect=process):
            output = reviews.run(request, job)
            self.assertFalse(output["summary"]["complete"])
            self.assertEqual(output["initial_candidates"], {})
            receipt["summary"]["complete"] = True
            with self.assertRaisesRegex(RequestError, "检查点与当前案卷不符"):
                reviews.run(request, job)


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.staging = self.root / "staging"
        self.staging.mkdir()
        self.workspace = Workspace(self.root / "workspace-v1", self.staging)

    def test_workspace_threads_queue_before_file_lock_and_release_on_error(self):
        from desktop_backend.workspace import exclusive_lock

        waiting = Event()

        def acquire():
            waiting.set()
            with self.workspace.lock():
                return self.workspace.cases()

        with patch("desktop_backend.workspace.exclusive_lock", wraps=exclusive_lock) as file_lock:
            with ThreadPoolExecutor(max_workers=1) as pool:
                with self.assertRaisesRegex(ValueError, "interrupted"):
                    with self.workspace.lock():
                        pending = pool.submit(acquire)
                        self.assertTrue(waiting.wait(2))
                        self.assertFalse(pending.done())
                        file_lock.assert_called_once_with(self.workspace.root / ".workspace-lock")
                        raise ValueError("interrupted")
                self.assertEqual(pending.result(timeout=2), [])
                self.assertEqual(file_lock.call_count, 2)

    def test_corrupted_snapshot_cannot_replace_another_case_or_pass_as_a_retry(self):
        self.save("first", 0, "First")
        self.save("second", 0, "Second")
        path = self.workspace.root / "cases/first/1.json"
        original = path.read_bytes()
        for change in ({"revision": True}, {"digest": "0" * 64}, {"snapshot": {"name": "changed"}}):
            with self.subTest(change=change):
                record = json.loads(original)
                if "snapshot" in change:
                    record["snapshot"].update(change["snapshot"])
                else:
                    record.update(change)
                path.write_text(json.dumps(record), encoding="utf8")
                with self.assertRaises(RequestError):
                    self.workspace.latest("first")
                with self.assertRaises(RequestError):
                    self.save("first", 0, "First")
                self.assertEqual(self.workspace.latest("second")["snapshot"]["name"], "Second")
        path.write_bytes(original)
        self.assertEqual(self.save("first", 0, "First"), 1)

    def test_invalid_material_identity_and_corrupt_new_blob_do_not_publish_a_revision(self):
        self.save("case", 0, "Case")
        source = self.staging / "input-1.bin"
        source.write_bytes(b"")
        request = {"op": "storeWorkspaceBlob", "file": source.name, "caseId": "case"}
        with self.assertRaises(RequestError):
            self.workspace.handle(request)
        source.write_bytes(b"evidence")
        digest = self.workspace.handle(request)
        material = {"id": "m1", "file": {"hash": digest}}
        snapshot = self.workspace.latest("case")["snapshot"]
        for rows in ([material, material], [material | {"id": None}], [material | {"parseRevision": -1}]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.workspace.handle({"op": "saveDocumentProjection", "caseId": "case", "revision": 1,
                                       "snapshot": snapshot | {"materials": rows}})
        (self.workspace.root / "blobs" / digest).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.save("case", 1, "Case", digest)
        self.assertEqual(self.workspace.latest("case")["revision"], 1)

    def test_approval_draft_survives_workspace_restart_without_changing_review_revision(self):
        case_id = "case-approval"
        (self.staging / "input-1.bin").write_bytes(b"synthetic document")
        digest = self.workspace.handle({"op": "storeWorkspaceBlob", "file": "input-1.bin", "caseId": case_id})
        context = {"confirmed": True, "claimConfirmationPending": True, "sourceKey": "source", "confirmedAt": "first"}
        snapshot = {"id": case_id, "name": "Approval restart case", "schemaVersion": 1, "materials": [],
                    "documents": [{"id": "doc-1", "file": {"hash": digest, "name": "trial.docx"}, "items": [], "reviewContext": context}]}
        revision = self.workspace.handle({"op": "saveDocumentProjection", "caseId": case_id, "revision": 0, "snapshot": snapshot})
        fields = {"caseId": case_id, "documentId": "doc-1"}
        draft = {"identity": json.dumps([case_id, "doc-1", digest, "source", "first", {"planDigest": "plan"}]),
                 "entries": {"b1.1": {"binding": "anchor", "decision": "approved", "choice": {}}}, "lastSelected": "b2.1"}
        self.assertTrue(self.workspace.handle({"op": "saveClaimApprovalDraft", **fields, "draft": draft}))
        reopened = Workspace(self.workspace.root, self.staging)
        self.assertEqual(reopened.handle({"op": "loadClaimApprovalDraft", **fields}), draft)
        self.assertEqual(reopened.latest(case_id)["revision"], revision)
        context["confirmedAt"] = "second"
        reopened.handle({"op": "saveDocumentProjection", "caseId": case_id, "revision": revision, "snapshot": snapshot})
        self.assertIsNone(reopened.handle({"op": "loadClaimApprovalDraft", **fields}))
        with self.assertRaisesRegex(RequestError, "与当前方案不一致"):
            reopened.handle({"op": "saveClaimApprovalDraft", **fields, "draft": draft})

    def test_review_excludes_duplicate_draft_and_original_but_preserves_evidence(self):
        case_id = "case-1"
        files = []
        for index, text in enumerate((b"original draft", b"current draft", b"independent evidence"), 1):
            name = f"input-{index}.bin"
            (self.staging / name).write_bytes(text)
            digest = self.workspace.handle({"op": "storeWorkspaceBlob", "file": name, "caseId": case_id})
            files.append({"hash": digest, "name": f"material-{index}.docx"})
        original, current, evidence = files
        snapshot = {"id": case_id, "name": "Synthetic case", "schemaVersion": 1,
                    "documents": [{"id": "doc-1", "file": original, "workingFile": current, "items": []}],
                    "materials": [{"id": f"material-{index}", "name": file["name"], "file": file}
                                  for index, file in enumerate(files, 1)]}
        revision = self.workspace.handle({"op": "saveDocumentProjection", "caseId": case_id,
                                          "revision": 0, "snapshot": snapshot})
        stage = self.root / "review"
        stage.mkdir()
        manifest, omitted = stage_review(self.workspace, stage, case_id, revision,
                                          {"documentId": "doc-1", "hash": current["hash"]}, Event())
        self.assertEqual((stage / "document.docx").read_bytes(), b"current draft")
        self.assertEqual([row["sha256"] for row in manifest["documents"]], [evidence["hash"]])
        self.assertEqual(omitted, [])
        self.assertEqual((stage / "materials" / manifest["documents"][0]["path"]).read_bytes(), b"independent evidence")
        self.assertEqual(self.workspace.latest(case_id)["snapshot"], snapshot)

    def save(self, case_id, revision, name, digest=None):
        materials = [{"file": {"hash": digest}}] if digest else []
        return self.workspace.handle({"op": "saveDocumentProjection", "caseId": case_id, "revision": revision,
                                     "snapshot": {"id": case_id, "name": name, "schemaVersion": 1,
                                                  "materials": materials, "documents": []}})

    def test_deletion_is_blocked_while_another_window_is_running_a_case_task(self):
        self.save("active", 0, "Active")
        request = {"op": "deleteWorkspaceCase", "caseId": "active", "revision": 1}
        other = Workspace(self.workspace.root, self.staging)
        with other.task_lock("active"):
            with self.assertRaisesRegex(RequestError, "正在运行"):
                self.workspace.handle(request)
            self.assertEqual(self.workspace.latest("active")["revision"], 1)
        self.assertTrue(self.workspace.handle(request))
        self.assertIsNone(self.workspace.latest("active"))

    def test_cache_cleanup_with_noncanonical_workspace_parent(self):
        alias = self.workspace.root / "cases" / ".."
        workspace = Workspace(alias, self.staging)
        folder = self.workspace.root / "ocr-v3-cache" / "aa" / ("a" * 64)
        requests = folder / "requests"
        requests.mkdir(parents=True)
        (requests / "request.json").write_text(json.dumps({"source_sha256": "b" * 64}))
        workspace.remove_ocr_cache({"b" * 64})
        self.assertFalse(folder.exists())

    @unittest.skipIf(os.name == "nt", "POSIX symlink fixture")
    def test_cache_cleanup_rejects_linked_cache(self):
        outside = self.staging / "unrelated"
        outside.mkdir()
        (self.workspace.root / "ocr-v3-cache").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.workspace.remove_ocr_cache({"b" * 64})
        self.assertTrue(outside.is_dir())

    def test_reads_old_go_snapshot_and_supports_retry_and_shared_blob_deletion(self):
        folder = self.workspace.root / "cases" / "old"
        folder.mkdir()
        data = b'{"id":"old","name":"Old","schemaVersion":1,"materials":[],"documents":[]}'
        original = b'{"revision":1,"digest":"' + sha256(data).hexdigest().encode() + b'","snapshot":' + data + b"}"
        (folder / "1.json").write_bytes(original)
        self.assertEqual(self.workspace.latest("old")["snapshot"]["name"], "Old")
        self.assertEqual(self.save("old", 0, "Old"), 1)
        self.assertEqual((folder / "1.json").read_bytes(), original)

        (self.staging / "input-1.bin").write_bytes(b"shared")
        digest = self.workspace.handle({"op": "storeWorkspaceBlob", "caseId": "old", "file": "input-1.bin"})
        self.assertEqual(self.save("old", 1, "Old", digest), 2)
        self.assertEqual(self.save("other", 0, "Other", digest), 1)
        cache = self.workspace.root / "ocr-v3-cache"
        profile = {"source_sha256": digest}
        key = sha256(json.dumps(profile, separators=(",", ":")).encode()).hexdigest()
        entry = cache / key[:2] / key
        entry.mkdir(parents=True)
        (entry / "entry.json").write_text(json.dumps({"payload": {"profile": profile}}))
        interrupted = cache / "aa" / ("a" * 64) / "requests"
        interrupted.mkdir(parents=True)
        (interrupted / "request.json").write_text(json.dumps(profile))
        unrelated = cache / "bb" / ("b" * 64) / "requests"
        unrelated.mkdir(parents=True)
        (unrelated / "request.json").write_text(json.dumps({"source_sha256": "c" * 64}))
        with self.assertRaisesRegex(RequestError, "VERSION_CONFLICT"):
            self.workspace.handle({"op": "deleteWorkspaceCase", "caseId": "old", "revision": 1})
        self.assertTrue(self.workspace.handle({"op": "deleteWorkspaceCase", "caseId": "old", "revision": 2}))
        reopened = Workspace(self.workspace.root, self.staging)
        self.assertEqual(reopened.blob(digest), b"shared")
        self.assertTrue(entry.is_dir() and interrupted.is_dir())
        self.assertEqual(reopened.handle({"op": "listWorkspaceCases"}), ["other"])
        self.assertTrue(reopened.handle({"op": "stageWorkspaceBlob", "file": "input-2.bin", "hash": digest}))
        self.assertEqual((self.staging / "input-2.bin").read_bytes(), b"shared")
        self.assertTrue(reopened.handle({"op": "deleteWorkspaceCase", "caseId": "other", "revision": 1}))
        self.assertFalse(entry.exists() or interrupted.exists())
        self.assertTrue(unrelated.is_dir())
        with self.assertRaises(FileNotFoundError):
            reopened.blob(digest)
        with self.assertRaisesRegex(RequestError, "VERSION_CONFLICT"):
            self.save("old", 0, "Old")

    def test_same_name_and_concurrent_versions_have_one_winner(self):
        def save(request):
            try:
                return self.save(*request)
            except RequestError as error:
                return str(error)

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(save, [("first", 0, "same"), ("second", 0, "same")]))
            self.assertCountEqual(results, [1, "DUPLICATE_CASE_NAME"])
            case_id, = self.workspace.cases()
            results = list(executor.map(save, [(case_id, 1, "new A"), (case_id, 1, "new B")]))
            self.assertCountEqual(results, [2, "VERSION_CONFLICT"])


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        requests = self.requests
        self.finished = []
        finished = self.finished

        class Mock(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append((self.path, self.headers.get("Authorization"), None))
                data = {"pointsBalance": -12} if self.path == "/api/account/entitlements" else {"user": {"name": "mock"}}
                self.send_json({"success": True, "data": data})

            def do_POST(self):
                if self.path.startswith("/api/ai/reviews/"):
                    review_id = self.path.split("/")[-2]
                    finished.append(review_id)
                    self.send_json({"reviewId": review_id, "refunded": [], "running": 0})
                    return
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, self.headers.get("Authorization"), body))
                if self.path.startswith("/api/account/"):
                    self.send_json({"success": True})
                    return
                method = body["method"]
                assert self.headers["X-Ai-Request-Id"]
                if method == "initialize":
                    self.send_json({"jsonrpc": "2.0", "id": body["id"], "result": {}}, session=True)
                elif method == "notifications/initialized":
                    assert self.headers["Mcp-Session-Id"] == "local-session"
                    self.send_response(202)
                    self.end_headers()
                else:
                    assert self.headers["Mcp-Session-Id"] == "local-session"
                    name = body["params"]["name"]
                    row = {"article_id": "article-1", "regulation_name": "中华人民共和国民法典",
                           "article_number": "第五百零九条", "regulation_id": "v1", "content": "<p>样例条文。</p>"}
                    data = {"data": [row]} if name.endswith("_detail") else {"results": [row]}
                    response = {"jsonrpc": "2.0", "id": body["id"], "result": {"structuredContent": {"success": True, **data}}}
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(b"data: " + json.dumps(response).encode() + b"\r\n\r\n")

            def send_json(self, value, *, session=False):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                if session:
                    self.send_header("Mcp-Session-Id", "local-session")
                self.end_headers()
                self.wfile.write(json.dumps(value).encode())

            def log_message(self, *_):
                pass

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Mock))
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        self.enterContext(patch.dict(os.environ, {"LAWVERIFY_ACCOUNT_URL": origin, "LAWVERIFY_CLOUD_URL": origin,
                                                 "LAWVERIFY_CLOUD_TOKEN": "mock-token", "LAWVERIFY_MCP_PRIMARY": "yuandian",
                                                 "LAWVERIFY_MCP_PROVIDERS": "all"}))

    def test_account_forwarding(self):
        reply = run_account(io.BytesIO(b'{"action":"profile","token":"mock-account"}'))
        self.assertEqual(reply["status"], 200)
        self.assertEqual(self.requests[-1], ("/api/account/profile", "Bearer mock-account", None))
        run_account(io.BytesIO(b'{"action":"login","body":{"email":"sample@example.invalid"}}'))
        self.assertEqual(self.requests[-1][2], {"email": "sample@example.invalid"})

    def test_account_entitlements_forwarding(self):
        reply = run_account(io.BytesIO(b'{"action":"entitlements","token":"mock-account"}'))
        self.assertEqual(reply["status"], 200)
        self.assertEqual(reply["envelope"]["data"]["pointsBalance"], -12)
        self.assertEqual(self.requests[-1], ("/api/account/entitlements", "Bearer mock-account", None))

    def test_pkulaw_only_never_falls_back_to_yuandian(self):
        with patch.dict(os.environ, {"LAWVERIFY_MCP_PROVIDERS": "pkulaw"}):
            service = Legal()
        self.addCleanup(service.close)
        chunks = [{"id": 1, "start": 1, "end": 1, "text": "根据《民法典》第５０９条。"}]
        job = service.handle("startLegalSearch", {"chunks": chunks})["jobId"]
        for _ in range(100):
            result = service.handle("readLegalJob", {"jobId": job})
            if result["done"]:
                break
            sleep(0.01)
        self.assertTrue(result["done"])
        self.assertEqual([path for path, _, _ in self.requests], ["/api/ai/mcp/pkulaw"] * 3)
        self.assertEqual(self.requests[-1][2]["params"]["name"], "search_law_articles")
        with self.assertRaisesRegex(RequestError, "只启用北大法宝"):
            service.rpc("yuandian_get_case_detail", "yuandian", "tools/call")
        self.assertEqual(len(self.requests), 3)

    def test_legal_search_detail_session_and_deduplication(self):
        service = Legal()
        self.addCleanup(service.close)
        chunks = [{"id": number, "start": number, "end": number, "text": "根据《民法典》第５０９条。"} for number in (1,2)]
        def finish(op, request):
            job = service.handle(op, request)["jobId"]
            for _ in range(100):
                result = service.handle("readLegalJob", {"jobId": job})
                if result["done"]:
                    return result
                sleep(0.01)
            self.fail("gateway did not finish")

        search = finish("startLegalSearch", {"chunks": chunks})
        self.assertEqual(search["message"], "")
        hits = [row for row in search["updates"] if row["state"] == "ready"]
        self.assertEqual(len(hits), 2)
        detail = finish("startLegalDetail", {"source": hits[0]["sources"][0]})
        self.assertEqual(detail["detail"]["text"], "样例条文。")
        self.assertEqual(len(set(self.finished)), 2)
        self.assertEqual([body["method"] for _, _, body in self.requests],
                         ["initialize", "notifications/initialized", "tools/call", "tools/call"])
        self.assertEqual(statute_citations("《民法典》第五百零九条第一款、第510条")[-1]["key"], "《中华人民共和国民法典》第510条")

    def test_case_legal_jobs_require_current_permission_and_matching_identity(self):
        from harness.evidence_harness.legal.legal_egress import LegalEgress

        folder = Path(self.enterContext(TemporaryDirectory()))
        (folder / "stage").mkdir()
        workspace = Workspace(folder / "workspace", folder / "stage")
        snapshot = {"schemaVersion": 1, "id": "case-1", "name": "法源测试", "materials": [],
                    "documents": [{"id": "draft", "items": [], "reviewContext": {
                        "confirmed": True, "legal": {"statutes": False, "guidingCases": False}}}]}
        save = {"op": "saveDocumentProjection", "caseId": "case-1", "snapshot": snapshot}
        workspace.handle(save)
        service = Legal(workspace)
        self.addCleanup(service.close)
        binding = ("case-1", 1, "draft")
        chunks = [{"id": 1, "start": 1, "end": 1, "text": "《民法典》第509条。（2024）京01民终123号"}]
        with self.assertRaisesRegex(RequestError, "未授权"):
            service.handle("startLegalSearch", {"chunks": chunks}, binding=binding)
        self.assertEqual(self.requests, [])
        snapshot["documents"][0]["reviewContext"]["legal"]["statutes"] = True
        workspace.handle(save | {"revision": 1})
        binding = ("case-1", 2, "draft")
        with patch.object(service, "permissions", return_value=LegalEgress(True, False, frozenset())):
            job = service.handle("startLegalSearch", {"chunks": chunks}, binding=binding)
            service.jobs[job["jobId"]]["future"].result(timeout=5)
            for operation in ("readLegalJob", "cancelLegalJob"):
                with self.assertRaisesRegex(RequestError, "不符"):
                    service.handle(operation, job, binding=("other", 2, "draft"))
            result = service.handle("readLegalJob", job, binding=binding)
            self.assertEqual([row["kind"] for row in result["updates"]], ["statute", "statute"])
            self.assertEqual([body["method"] for _, _, body in self.requests],
                             ["initialize", "notifications/initialized", "tools/call"])
            with self.assertRaisesRegex(RequestError, "查询结果"):
                service.handle("startLegalDetail", {"source": {"kind": "case", "id": "unknown"}}, binding=binding)
        snapshot["documents"][0]["reviewContext"]["legal"]["statutes"] = False
        workspace.handle(save | {"revision": 2})
        with self.assertRaisesRegex(RequestError, "案卷已更新"):
            service.handle("readLegalJob", job, binding=binding)
        self.assertTrue(service.handle("cancelLegalJob", job, binding=binding))

    def test_numbered_statutes_keep_original_references_and_filter_provider_rows(self):
        citations = statute_citations("依据《民法典》第九百六十八、969条及第９７２条第一款和第九百七十二条第（二）项，"
                                      "结合《生态环境法典》第一千二百四十二条。《刑法》第133条之一。")
        self.assertEqual([item["article"] for item in citations], ["第九百六十八条", "第969条", "第972条", "第一千二百四十二条", "第133条之一"])
        self.assertEqual(citations[2]["references"], ["第９７２条第一款", "第九百七十二条第（二）项"])
        rows = {"result": [{"gid": "wrong", "law_title": "中华人民共和国民法典", "article_label": "第969条", "article_content": "财产"},
                           {"gid": "right", "law_title": "民法典", "article_label": "第972条", "article_content": "分担"}]}
        sources = search_sources(rows, ("search_law_articles", {"query_text": "《民法典》第九百七十二条", "size": 3}), "statute")
        self.assertEqual([source["id"] for source in sources], ["pkulaw:right:第972条"])


class PreviewTests(unittest.TestCase):
    def test_renders_local_pdf_and_rejects_invalid_page(self):
        source = next((Path(__file__).resolve().parents[2] / "retrieval/example/corpus").rglob("*接机记录原件.pdf"))
        result = render_pdf(source.read_bytes(), 1)
        self.assertEqual(result["count"], 1)
        self.assertTrue(base64.b64decode(result["image"]).startswith(b"\xff\xd8"))
        with self.assertRaisesRegex(RequestError,"页码"):
            render_pdf(source.read_bytes(), 2)


class MaterialTests(unittest.TestCase):
    def test_parse_result_checks_exact_types_and_page_coverage(self):
        from document_review.desktop_parse import artifact, segment

        metadata = {"sourceSha256": "a" * 64, "parseRevision": 1}
        part = segment(1, "正文", {"page": 1, "boxes": [[0, 0, 1, 1]]})
        result = artifact([part], metadata["sourceSha256"], 1) | metadata
        self.assertTrue(valid_artifact(result, metadata))
        for change in ({"id": 1}, {"sequence": True}, {"locator": None}, {"locator": {"page": 1.0}},
                       {"locator": {"page": 1, "boxes": [[False, 0, 1, 1]]}}, {"text": "a" * 500001}):
            with self.subTest(change=change):
                self.assertFalse(valid_artifact(result | {"segments": [part | change]}, metadata))
        self.assertFalse(valid_artifact(result | {"parseRevision": True}, metadata))
        self.assertFalse(valid_artifact(result | {"coverage": {"pageCount": 1, "gaps": [{"page": 1, "reason": "缺失"}]}}, metadata))

    def test_resident_parser_reuses_process_and_recovers_from_invalid_file(self):
        staging = Path(self.enterContext(TemporaryDirectory()))
        parser = MaterialParser()
        self.addCleanup(parser.close)
        for number in (1, 2):
            (staging / f"input-{number}.txt").write_text(f"合成材料 {number}", encoding="utf-8")
        def parse(name):
            return process_material(staging, {"op":"parse", "file":name, "materialId":"material", "parseRevision":1},
                                    "task", Event(), lambda *_: None, parser=parser)
        first = parse("input-1.txt")
        process = parser.process
        second = parse("input-2.txt")
        self.assertIs(parser.process, process)
        self.assertNotEqual(first["sourceSha256"], second["sourceSha256"])
        (staging / "input-3.bad").write_bytes(b"unsupported")
        with self.assertRaisesRegex(RequestError, "不支持此文件格式"):
            parse("input-3.bad")
        self.assertIsNone(parser.process)
        (staging / "input-4.txt").write_bytes(b"private\xff")
        with self.assertRaisesRegex(RequestError, "UTF-8") as caught:
            parse("input-4.txt")
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(parse("input-2.txt")["segments"], second["segments"])

    def test_private_parser_errors_do_not_enter_case(self):
        from desktop_backend.parse_worker import parse_error_message
        from pypdfium2 import PdfiumError, raw
        self.assertIn("需要密码", parse_error_message(PdfiumError("private", err_code=raw.FPDF_ERR_PASSWORD)))
        for error in (ValueError("DOCX 缺少正文部件 private"), OSError("/private/path"), ImportError("private")):
            self.assertNotIn("private", parse_error_message(error))

    def test_text_import_uses_current_backend_and_keeps_source_lines(self):
        staging = Path(self.enterContext(TemporaryDirectory()))
        data = "\ufeff第一行\r\n \r\n 第三行 ".encode("utf-8")
        (staging / "input-1.txt").write_bytes(data)
        request = {"op": "parse", "file": "input-1.txt", "materialId": "material-1", "parseRevision": 2}
        events = []
        result = process_material(staging, request, "task-1", Event(), lambda *event: events.append(event))
        self.assertEqual(events, [(0, 0, "local"), (0, 0, "finalize")])
        self.assertFalse((staging / "input-1.txt.progress.jsonl").exists())
        self.assertEqual(result["sourceSha256"], sha256(data).hexdigest())
        self.assertEqual(result["parseRevision"], 2)
        self.assertEqual([(item["text"], item["locator"]) for item in result["segments"]],
                         [("第一行", {"paragraph": 1}), ("第三行", {"paragraph": 3})])
        self.assertFalse(result["requiresManualInput"])
        self.assertEqual(result["unparsedRegions"], [])

    def test_unparsed_region_on_readable_page_is_nonblocking_marker(self):
        digest = "a" * 64
        metadata = {"sourceSha256": digest}
        region = {"id": "unreadable-1", "status": "unable_to_parse", "text": None,
                  "requiresManualInput": True, "reason": "识别结果冲突",
                  "locator": {"page": 1, "boxes": [[0.1, 0.2, 0.3, 0.4]]}}
        result = artifact([segment(1, "可读内容", {"page": 1})], digest, 1, unparsed_regions=[region])
        self.assertTrue(valid_artifact(result, metadata))
        self.assertEqual(result["status"], "ready")
        self.assertTrue(result["requiresManualInput"])
        self.assertEqual(result["unparsedRegions"], [region])
        self.assertEqual([row["text"] for row in result["segments"]], ["可读内容"])
        for invalid in ({"text": "猜测文字"}, {"requiresManualInput": False},
                        {"locator": {"page": 2}}, {"locator": {"page": 1, "boxes": [[0, 0, 2, 1]]}}):
            with self.subTest(invalid=invalid):
                self.assertFalse(valid_artifact({**result, "unparsedRegions": [{**region, **invalid}]}, metadata))
        self.assertFalse(valid_artifact({**result, "requiresManualInput": False}, metadata))
        self.assertTrue(valid_artifact({key: value for key, value in result.items()
                                        if key not in {"unparsedRegions", "requiresManualInput"}}, metadata))
