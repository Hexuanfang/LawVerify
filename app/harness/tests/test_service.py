import asyncio
import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import unittest
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from unittest.mock import patch

from evidence_harness.runtime.config import Endpoint, Settings
from evidence_harness.core.contracts import Catalog, Evidence, HarnessError
from evidence_harness.service import HOST, MAX_BODY, VERIFY_PATH, create_app, create_server
from evidence_harness.core.service_contracts import load_authority, reviewed_request
from evidence_harness.verify import Verification


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def fixture(filename):
    return json.loads((EXAMPLES / filename).read_text(encoding="utf-8"))


def call(port, method, path, *, payload=None, token=None, raw=None, headers=None):
    options = dict(headers or {})
    if token is not None:
        options["Authorization"] = f"Bearer {token}"
    if payload is not None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if raw is not None:
        options.setdefault("Content-Type", "application/json")
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request(method, path, body=raw, headers=options)
        response = client.getresponse()
        return response.status, json.loads(response.read())
    finally:
        client.close()


def raw_call(port, headers, body=b"", *, request_line=f"POST {VERIFY_PATH} HTTP/1.1"):
    request = "\r\n".join([request_line, "Host: 127.0.0.1", *headers, "", ""]).encode("ascii")
    with socket.create_connection((HOST, port), timeout=2) as client:
        client.sendall(request + body)
        with closing(http.client.HTTPResponse(client)) as response:
            response.begin()
            return response.status, response.headers, json.loads(response.read())


@contextmanager
def listen(verifier, authority, token, max_concurrent_requests=4, **options):
    app = create_app(verifier, authority, token, max_concurrent_requests, **options)
    server = create_server(app, max_concurrent_requests)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind((HOST, 0))
        port = listener.getsockname()[1]
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 5
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.01)
            if not server.started:
                raise RuntimeError("回环测试服务未启动")
            yield port
        finally:
            server.should_exit = True
            thread.join(5)
            if thread.is_alive():
                raise RuntimeError("回环测试服务未停止")


class Model:
    def __init__(self):
        self.calls = []

    def call(self, stage, payload, timeout):
        self.calls.append(stage)
        if stage != "assess_requirements":
            raise AssertionError("服务的已复核检查项被重新拆解")
        evidence = {item["evidence_id"]: item for item in payload["evidence"]}
        rows = []
        for claim in payload["claims"]:
            allowed = claim["allowed_evidence_ids"]
            refs = []
            support = False
            for candidate in allowed:
                quote = evidence[candidate]["text"]
                relation = "OPPOSE" if "冲正" in quote else "SUPPORT"
                support = support or relation == "SUPPORT"
                refs.append({"evidence_id": candidate, "start": 0, "end": len(quote),
                             "quote": quote, "relation": relation, "reason": "按合成凭证核对。"})
            rows.append({"claim_id": claim["claim_id"], "coverage": "FULL" if support else "NONE",
                         "references": refs, "reviewed_evidence_ids": allowed, "missing": [],
                         "reason": "按给定材料比对。"})
        return {"assessments": rows}


class Retrieval:
    def __init__(self, hits=()):
        self.hits = hits
        self.queries = []

    def search(self, query, timeout):
        self.queries.append(query)
        return self.hits


class ServiceTests(unittest.TestCase):
    def setUp(self):
        catalog = Catalog.load(EXAMPLES / "case.catalog.example.json")
        self.authority = replace(load_authority(EXAMPLES / "case.snapshot.example.json", catalog),
                                 text=fixture("payment.json")["fragment"])
        self.settings = Settings(
            Endpoint("https://example.invalid/chat/completions", "TEST_MODEL", 30), "qwen3.8-flash",
            Endpoint("http://127.0.0.1:8765/search", "TEST_SEARCH", 5), catalog, True, 90,
        )
        self.review_payload = fixture("verify-service.json")
        self.payload = fixture("payment.json") | {"schema_version": 2, "track": "litigation",
                                                  "stage": "first_instance", "snapshot": self.review_payload["snapshot"]}
        self.token = secrets.token_urlsafe(32)
        self.ledger = Evidence("ledger-new", catalog.by_path["合同对账单.txt"], {"page": 1},
                               "甲与乙的合同A已结清。")
        self.reversal = Evidence("reversal", catalog.by_path["银行回单.txt"], {"page": 2},
                                 "甲向乙的本笔银行转账已冲正。")

    def test_reviewed_result_includes_checked_anchor_and_supplement(self):
        model, retrieval = Model(), Retrieval([self.ledger])
        result = Verification(self.settings, model, retrieval)._verify_reviewed(
            reviewed_request(self.review_payload), self.authority)
        self.assertEqual(result["status"], "COMPLETE")
        self.assertEqual(model.calls, ["assess_requirements", "assess_requirements"])
        self.assertEqual(len(retrieval.queries), 1)
        first, second = result["checks"]
        self.assertEqual(first["anchors"][0]["utf16"]["quote"], self.review_payload["checks"][0]["anchors"][0]["quote"])
        self.assertEqual(second["sources"][0]["references"][0]["locator"], {"page": 1})
        self.assertEqual(second["sources"][0]["search_status"], "OK_WITH_NEW")
        self.assertTrue(first["all_necessary_supported"])
        self.assertTrue(second["all_necessary_supported"])

    def test_new_opposing_evidence_updates_previous_reviewed_claim(self):
        verifier = Verification(self.settings, Model(), Retrieval([self.ledger, self.reversal]))
        result = verifier._verify_reviewed(reviewed_request(self.review_payload), self.authority)
        self.assertEqual(result["checks"][0]["sources"][0]["verdict"], "CONFLICT")
        self.assertFalse(result["checks"][0]["all_necessary_supported"])

    def test_invalid_inputs_do_not_reach_model_or_retriever(self):
        model, retrieval = Model(), Retrieval()
        with listen(Verification(self.settings, model, retrieval), self.authority, self.token) as port:
            for absent_or_wrong in (None, "other-token"):
                with self.subTest(credential=bool(absent_or_wrong)):
                    self.assertEqual(call(port, "POST", VERIFY_PATH, token=absent_or_wrong,
                                          payload=self.payload), (401, {"error": "UNAUTHORIZED"}))
            wrong_snapshot = {**self.payload, "snapshot": {**self.payload["snapshot"], "case_id": "other"}}
            self.assertEqual(call(port, "POST", VERIFY_PATH, token=self.token, payload=wrong_snapshot),
                             (409, {"error": "SNAPSHOT_MISMATCH"}))
            unauthorized = {**self.payload, "initial_evidence": [{"evidence_id": "made-up"}]}
            self.assertEqual(call(port, "POST", VERIFY_PATH, token=self.token, payload=unauthorized),
                             (400, {"error": "UNVERIFIED_INITIAL_EVIDENCE"}))
            self.assertEqual(call(port, "POST", VERIFY_PATH, token=self.token,
                                  payload={**self.payload, "track": "arbitration", "stage": "second_instance"}),
                             (400, {"error": "INVALID_PROCEDURE"}))
            self.assertEqual(call(port, "POST", VERIFY_PATH, token=self.token,
                                  payload={**self.payload, "allow_model_transfer": True}),
                             (400, {"error": "INVALID_VERIFY_REQUEST"}))
        self.assertEqual(model.calls, [])
        self.assertEqual(retrieval.queries, [])

    def test_unauthorized_response_does_not_wait_for_request_body(self):
        model, retrieval = Model(), Retrieval()
        with listen(Verification(self.settings, model, retrieval), self.authority, self.token) as port:
            with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as client:
                client.request("POST", VERIFY_PATH, headers={
                    "Content-Type": "application/json", "Content-Length": str(MAX_BODY),
                })
                response = client.getresponse()
                self.assertEqual(response.status, 401)
                self.assertEqual(response.getheader("WWW-Authenticate"), "Bearer")
                self.assertEqual(json.loads(response.read()), {"error": "UNAUTHORIZED"})
            for extra, body in (([], b"body already sent"), (["Expect: 100-continue"], b"")):
                headers = ["Content-Type: application/json", f"Content-Length: {MAX_BODY}", *extra]
                status, reply_headers, result = raw_call(port, headers, body)
                self.assertEqual((status, result), (401, {"error": "UNAUTHORIZED"}))
                self.assertEqual(reply_headers["WWW-Authenticate"], "Bearer")
        self.assertEqual(model.calls, [])
        self.assertEqual(retrieval.queries, [])

    def test_desktop_service_shares_transport_contract_without_documentation(self):
        settings = replace(self.settings, allow_model_transfer=False)
        verifier = Verification(settings, Model(), Retrieval())
        with listen(verifier, self.authority, self.token, desktop=True) as port:
            self.assertEqual(call(port, "GET", "/healthz"), (200, {"status": "ok"}))
            for path in ("/docs", "/openapi.json", "/healthz/", "/healthz?query=1", "/%68ealthz"):
                self.assertEqual(call(port, "GET", path), (404, {"error": "NOT_FOUND"}))
            self.assertEqual(call(port, "PUT", VERIFY_PATH), (405, {"error": "METHOD_NOT_ALLOWED"}))
            self.assertEqual(call(port, "POST", VERIFY_PATH, payload=self.payload),
                             (401, {"error": "UNAUTHORIZED"}))
            self.assertEqual(call(port, "POST", VERIFY_PATH, token=self.token, raw=b"{"),
                             (400, {"error": "INVALID_JSON"}))
            status, result = call(port, "POST", VERIFY_PATH, token=self.token, payload=self.payload)
            self.assertEqual(status, 200)
            self.assertEqual(result["evidence"]["issues"][0]["code"], "MODEL_TRANSFER_NOT_ALLOWED")

    def test_transport_statuses(self):
        with listen(Verification(self.settings, Model(), Retrieval()), self.authority, self.token) as port:
            self.assertEqual(call(port, "GET", "/healthz"), (200, {"status": "ok"}))
            self.assertEqual(call(port, "GET", "/not-a-route"), (404, {"error": "NOT_FOUND"}))
            self.assertEqual(call(port, "PUT", VERIFY_PATH), (405, {"error": "METHOD_NOT_ALLOWED"}))
            old_paths = ("/v1/verify", "/v1/verify-fragment", *(f"/v1/review/{operation}" for operation in
                         ("appeal", "statute", "case-citation", "reasoning", "recalculate", "applicability", "case-comparison")))
            for path in old_paths:
                self.assertEqual(call(port, "POST", path, token=self.token, payload={}), (404, {"error": "NOT_FOUND"}))
            for path in ("/healthz/", "/healthz?query=1", "/%68ealthz"):
                self.assertEqual(call(port, "GET", path), (404, {"error": "NOT_FOUND"}))
            for body in (b"{", b'{"a":NaN}', b'{"schema_version":1,"schema_version":2}'):
                self.assertEqual(call(port, "POST", VERIFY_PATH, token=self.token, raw=body),
                                 (400, {"error": "INVALID_JSON"}))
            self.assertEqual(call(port, "POST", VERIFY_PATH, token=self.token, raw=b"{}",
                                  headers={"Content-Type": "text/plain"}), (415, {"error": "JSON_REQUIRED"}))
            self.assertEqual(call(port, "POST", VERIFY_PATH, token=self.token,
                                  headers={"Content-Length": str(MAX_BODY + 1)}),
                             (413, {"error": "REQUEST_TOO_LARGE"}))

    def test_early_content_type_rejection_drains_body_after_sending_error(self):
        app = create_app(Verification(self.settings, Model(), Retrieval()), self.authority, self.token)
        events = []

        async def receive():
            events.append("receive_body")
            return {"type": "http.request", "body": b"{}", "more_body": False}

        async def send(message):
            events.append(message)

        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                 "scheme": "http", "path": VERIFY_PATH, "raw_path": VERIFY_PATH.encode("ascii"),
                 "query_string": b"", "headers": [(b"authorization", f"Bearer {self.token}".encode("ascii")),
                                                      (b"content-type", b"text/plain"), (b"content-length", b"2")]}
        asyncio.run(app(scope, receive, send))
        self.assertEqual(events[0]["status"], 415)
        self.assertEqual(json.loads(events[1]["body"]), {"error": "JSON_REQUIRED"})
        self.assertEqual(events[1].get("more_body"), True)
        self.assertEqual(events[2], "receive_body")
        self.assertEqual(events[3], {"type": "http.response.body", "body": b""})

    def test_swagger_shows_all_operations_and_uses_existing_bearer_authorization(self):
        verifier = Verification(replace(self.settings, allow_model_transfer=False), Model(), Retrieval())
        profile = fixture("review-profile.example.json")
        authority = load_authority(EXAMPLES / "case.snapshot.example.json", self.settings.catalog)
        with listen(verifier, authority, self.token, review_profile=profile) as port:
            with closing(http.client.HTTPConnection(HOST, port, timeout=5)) as client:
                client.request("GET", "/docs")
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                self.assertIn("connect-src 'self'", response.getheader("Content-Security-Policy"))
                html = response.read().decode()
                self.assertIn('/docs/assets/swagger-ui-bundle.js', html)
                self.assertNotIn('https://', html)

            status, spec = call(port, "GET", "/openapi.json")
            self.assertEqual(status, 200)
            self.assertNotIn(self.token, json.dumps(spec))
            paths = spec["paths"]
            self.assertEqual(set(paths), {VERIFY_PATH, "/healthz"})
            self.assertEqual(spec["components"]["securitySchemes"]["HarnessBearer"]["scheme"], "bearer")
            self.assertNotIn("security", paths["/healthz"]["get"])
            self.assertEqual(paths["/healthz"]["get"]["responses"]["200"]["content"]["application/json"]["example"],
                             {"status": "ok"})

            operation = paths[VERIFY_PATH]["post"]
            self.assertEqual(operation["security"], [{"HarnessBearer": []}])
            response_examples = operation["responses"]["200"]["content"]["application/json"]["examples"]
            self.assertTrue(response_examples["single"]["value"]["conclusion"])
            self.assertTrue(response_examples["batch"]["value"]["items"])
            request_examples = operation["requestBody"]["content"]["application/json"]["examples"]
            payload = request_examples["single"]["value"]
            self.assertEqual(call(port, "POST", VERIFY_PATH, payload=payload), (401, {"error": "UNAUTHORIZED"}))
            actual_status, result = call(port, "POST", VERIFY_PATH, token=self.token, payload=payload)
            self.assertEqual(actual_status, 200, result)
            actual_status, result = call(port, "POST", VERIFY_PATH, token=self.token, payload=request_examples["batch"]["value"])
            self.assertEqual(actual_status, 200, result)
            self.assertEqual(result["summary"]["total"], len(request_examples["batch"]["value"]["items"]))

    def test_raw_http_framing_and_body_timeout_keep_existing_errors(self):
        verifier = Verification(self.settings, Model(), Retrieval())
        with patch("evidence_harness.service.READ_TIMEOUT", 0.2):
            with listen(verifier, self.authority, self.token) as port:
                base = [f"Authorization: Bearer {self.token}", "Content-Type: application/json"]
                cases = [
                    ([], 411, "CONTENT_LENGTH_REQUIRED"),
                    (["Content-Length: abc"], 400, "INVALID_CONTENT_LENGTH"),
                    (["Content-Length: 1", "Content-Length: 2"], 400, "INVALID_CONTENT_LENGTH"),
                    (["Transfer-Encoding: chunked"], 400, "UNSUPPORTED_TRANSFER_ENCODING"),
                    (["Transfer-Encoding: invalid"], 400, "UNSUPPORTED_TRANSFER_ENCODING"),
                    (["Content-Length: 10"], 408, "REQUEST_TIMEOUT"),
                ]
                for headers, expected, error in cases:
                    with self.subTest(error=error, headers=headers):
                        status, reply_headers, result = raw_call(port, base + headers)
                        self.assertEqual((status, result), (expected, {"error": error}))
                        self.assertEqual(reply_headers["Cache-Control"], "no-store")
                status, _, result = raw_call(port, [], request_line="INVALID HTTP REQUEST")
                self.assertEqual((status, result), (400, {"error": "BAD_HTTP_REQUEST"}))
                with socket.create_connection((HOST, port), timeout=2) as client:
                    client.sendall(b"GET /healthz HTTP/1.1\r\n")
                    self.assertEqual(client.recv(1), b"")

    def test_model_disabled_returns_partial_conclusion_for_each_procedure(self):
        settings = replace(self.settings, allow_model_transfer=False)
        with listen(Verification(settings, Model(), Retrieval()), self.authority, self.token) as port:
            for track, stage in (("litigation", "first_instance"), ("litigation", "second_instance"),
                                 ("arbitration", "final_award")):
                procedure = {"track": track, "stage": stage}
                status, result = call(port, "POST", VERIFY_PATH, token=self.token, payload=self.payload | procedure)
                self.assertEqual(status, 200)
                self.assertEqual(result["procedure"], procedure)
                self.assertEqual(result["schema_version"], 2)
                self.assertEqual(result["conclusion"]["status"], "INCOMPLETE")
                self.assertEqual(result["evidence"]["issues"][0]["code"], "MODEL_TRANSFER_NOT_ALLOWED")

    def test_isolated_arbitration_rule_is_available_only_as_procedure_source(self):
        value = fixture("case.snapshot.example.json")
        source = {"evidence_id": "rule", "document_id": "isolated", "document_version": "1",
                  "path": "procedure/rule", "kind": "机构仲裁规则", "text": "合成规则",
                  "locator": {"location": {"position": "第1页", "pages": [1]}}}
        value["procedure_sources"] = [source]
        with TemporaryDirectory() as temp:
            path = Path(temp) / "snapshot.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            authority = load_authority(path, self.settings.catalog)
            self.assertEqual(authority.procedure_sources["rule"].evidence.text, "合成规则")
            self.assertNotIn("rule", self.settings.catalog.initial)
            self.assertNotIn("isolated", authority.materials)
            doc = next(iter(self.settings.catalog.by_path.values()))
            source.update(document_id=doc.document_id, document_version=doc.document_version, path=doc.path)
            path.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(HarnessError, "CATALOG_SCOPE_MISMATCH"):
                load_authority(path, self.settings.catalog)

    def test_startup_refuses_snapshot_material_version_mismatch(self):
        value = fixture("case.snapshot.example.json")
        value["materials"][0]["document_version"] = "stale"
        with TemporaryDirectory() as temp:
            path = Path(temp) / "snapshot.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(HarnessError, "CATALOG_SCOPE_MISMATCH"):
                load_authority(path, self.settings.catalog)

    def test_service_caps_concurrent_verifications_and_keeps_health_available(self):
        started, release = Event(), Event()

        class SplitOnly:
            def call(self, stage, payload, timeout):
                started.set()
                if not release.wait(3):
                    raise AssertionError("测试进程未释放")
                return {"claims": [], "excluded_spans": [], "overflow": False}

        verifier = Verification(self.settings, SplitOnly(), Retrieval())
        with listen(verifier, self.authority, self.token, max_concurrent_requests=1) as port:
            result = []
            thread = Thread(target=lambda: result.append(
                call(port, "POST", VERIFY_PATH, token=self.token, payload=self.payload)
            ), daemon=True)
            thread.start()
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(call(port, "POST", VERIFY_PATH, token=self.token, payload=self.payload),
                                 (503, {"error": "SERVER_BUSY"}))
                self.assertEqual(call(port, "GET", "/healthz"), (200, {"status": "ok"}))
            finally:
                release.set()
                thread.join(5)
            self.assertEqual(result[0][0], 200)

    def test_cli_serves_the_documented_example(self):
        with TemporaryDirectory(prefix="服务 配置 ") as temp:
            directory = Path(temp)
            with socket.socket() as chosen:
                chosen.bind(("127.0.0.1", 0))
                port = chosen.getsockname()[1]
            catalog, snapshot = directory / "case.catalog.json", directory / "snapshot.json"
            catalog.write_bytes((EXAMPLES / "case.catalog.example.json").read_bytes())
            snapshot.write_bytes((EXAMPLES / "case.snapshot.example.json").read_bytes())
            config = directory / "config.toml"
            template = (ROOT / "config.example.toml").read_text(encoding="utf-8")
            config.write_text(template.replace("port = 8766", f"port = {port}")
                              .replace("examples/case.snapshot.example.json", "snapshot.json"), encoding="utf-8")
            env = {**os.environ, "HARNESS_SERVICE_TOKEN": self.token}
            command = [sys.executable, "-m", "evidence_harness", "serve", "--config", str(config)]
            process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.PIPE)
            try:
                deadline = monotonic() + 8
                while monotonic() < deadline:
                    if process.poll() is not None:
                        self.fail(process.stderr.read().decode(errors="replace"))
                    try:
                        if call(port, "GET", "/healthz") == (200, {"status": "ok"}):
                            break
                    except OSError:
                        sleep(0.05)
                else:
                    self.fail("服务进程未就绪")
                status, result = call(port, "POST", VERIFY_PATH, token=self.token, payload=self.payload)
                self.assertEqual(status, 200)
                self.assertEqual(result["conclusion"]["status"], "INCOMPLETE")
                self.assertEqual(result["evidence"]["issues"][0]["code"], "MODEL_TRANSFER_NOT_ALLOWED")
            finally:
                process.terminate()
                _, diagnostics = process.communicate(timeout=5)
            self.assertNotIn(self.token.encode(), diagnostics)
            self.assertNotIn(b"payment-demo", diagnostics)
