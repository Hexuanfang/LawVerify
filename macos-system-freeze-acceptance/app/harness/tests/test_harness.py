import json
import os
import subprocess
import sys
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from evidence_harness.adapters.qwen import Qwen
from evidence_harness.adapters.retrieval import LocalSearch
from evidence_harness.runtime.config import Endpoint, Settings
from evidence_harness.core.contracts import Catalog, HarnessError
from evidence_harness.verify import Verification


ROOT = Path(__file__).resolve().parents[1]
FRAGMENT = "甲于5月10日向乙支付50万元。合同A货款已付清。"
FIRST, SECOND, _ = FRAGMENT.split("。")
NEW_ROW = {"path": "合同对账单.txt", "text": SECOND, "line_start": 2, "line_end": 2}


def span(quote, source, **fields):
    start = source.index(quote)
    return {"quote": quote, "start": start, "end": start + len(quote), **fields}


def split(fragment=FRAGMENT, statements=(FIRST, SECOND)):
    return {"claims": [span(item, fragment, statement=item) for item in statements],
            "excluded_spans": [], "overflow": False}


def cite(evidence, relation="SUPPORT"):
    return span(evidence.text, evidence.text, evidence_id=evidence.evidence_id,
                relation=relation, reason="原文与主张直接相关。")


def assessment(key, reviewed, coverage="NONE", refs=()):
    return {"claim_id": key, "coverage": coverage, "reviewed_evidence_ids": reviewed,
            "references": list(refs), "reason": "按原文核对。", "missing": [] if coverage == "FULL" else ["需要结清材料"]}


class Scripted:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def next_response(self):
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response

    def call(self, stage, payload, timeout):
        self.calls.append((stage, payload, timeout))
        return self.next_response()

    def search(self, query, timeout):
        self.calls.append((query, timeout))
        return self.next_response()


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.catalog = Catalog.load(ROOT / "examples/case.catalog.example.json")
        self.first = self.catalog.initial["receipt-1"]
        self.new = self.catalog.retrieved(NEW_ROW)
        self.settings = Settings(
            Endpoint("https://example.invalid/chat/completions", "TEST_MODEL_KEY", 30), "qwen3.8-flash",
            Endpoint("http://127.0.0.1:8765/search", "TEST_SEARCH_TOKEN", 5),
            self.catalog, True, 90,
        )

    def run_verify(self, model, search, fragment=FRAGMENT, evidence=None, clock=None):
        if evidence is None:
            evidence = [{"evidence_id": self.first.evidence_id}]
        args = (clock,) if clock is not None else ()
        return Verification(self.settings, model, search, *args).verify({
            "schema_version": 1, "fragment": fragment, "initial_evidence": evidence,
        })

    def first_round(self):
        return {"assessments": [
            assessment("c1", [self.first.evidence_id], "FULL", [cite(self.first)]),
            assessment("c2", [self.first.evidence_id]),
        ]}

    def test_initial_hit_skips_retrieval(self):
        model = Scripted(split(FIRST, (FIRST,)), {"assessments": [self.first_round()["assessments"][0]]})
        search = Scripted()
        result = self.run_verify(model, search, FIRST)
        self.assertEqual(result["summary"]["status"], "ALL_SUPPORTED")
        self.assertEqual(search.calls, [])
        self.assertEqual(result["claims"][0]["references"][0]["quote"], self.first.text)

    def test_new_evidence_is_used_and_only_missing_claim_is_searched(self):
        ids = [self.first.evidence_id, self.new.evidence_id]
        model = Scripted(split(), self.first_round(), {"assessments": [
            assessment("c1", ids, "FULL", [cite(self.first)]),
            assessment("c2", ids, "FULL", [cite(self.new)]),
        ]})
        search = Scripted([self.new])
        result = self.run_verify(model, search)
        self.assertEqual(result["summary"]["status"], "ALL_SUPPORTED")
        self.assertEqual(len(search.calls), 1)
        self.assertIn(SECOND, search.calls[0][0])
        self.assertNotIn(FIRST, search.calls[0][0])
        self.assertEqual(result["claims"][1]["search_status"], "OK_WITH_NEW")

    def test_empty_and_duplicate_search_results_end_after_one_round(self):
        for results in ([], [self.first]):
            with self.subTest(results=results):
                model, search = Scripted(split(), self.first_round()), Scripted(results)
                result = self.run_verify(model, search)
                self.assertEqual(result["run_status"], "COMPLETE")
                self.assertEqual(result["claims"][1]["verdict"], "NOT_FOUND")
                self.assertEqual(result["claims"][1]["search_status"], "OK_NO_NEW")
                self.assertEqual(len(search.calls), 1)
                self.assertEqual(len(model.calls), 2)

    def test_search_failure_keeps_first_round_and_has_bounded_retry(self):
        model = Scripted(split(), self.first_round())
        search = Scripted(HarnessError("TIMEOUT", retryable=True), HarnessError("TIMEOUT", retryable=True))
        result = self.run_verify(model, search)
        self.assertEqual(result["run_status"], "INCOMPLETE")
        self.assertEqual(result["claims"][0]["verdict"], "SUPPORTED")
        self.assertEqual(result["claims"][1]["verdict"], "INDETERMINATE")
        self.assertEqual(result["claims"][1]["search_status"], "ERROR")
        self.assertEqual(len(search.calls), 2)

    def test_new_hit_can_raise_conflict_on_previously_supported_claim(self):
        ids = [self.first.evidence_id, self.new.evidence_id]
        model = Scripted(split(), self.first_round(), {"assessments": [
            assessment("c1", ids, "FULL", [cite(self.first), cite(self.new, "OPPOSE")]),
            assessment("c2", ids, "FULL", [cite(self.new)]),
        ]})
        result = self.run_verify(model, Scripted([self.new]))
        self.assertEqual(result["summary"]["status"], "REVIEW_REQUIRED")
        self.assertEqual(result["claims"][0]["verdict"], "CONFLICT")
        self.assertEqual({ref["relation"] for ref in result["claims"][0]["references"]}, {"SUPPORT", "OPPOSE"})

    def test_omitting_prior_opposition_preserves_original_judgment(self):
        model = Scripted(split(FIRST, (FIRST,)), {"assessments": [
            assessment("c1", [self.first.evidence_id], "NONE", [cite(self.first, "OPPOSE")]),
        ]}, {"assessments": [
            assessment("c1", [self.first.evidence_id, self.new.evidence_id], "FULL", [cite(self.new)]),
        ]})
        result = self.run_verify(model, Scripted([self.new]), FIRST)
        self.assertEqual(result["run_status"], "INCOMPLETE")
        self.assertEqual(result["claims"][0]["verdict"], "CONTRADICTED")
        self.assertEqual(result["issues"][-1]["code"], "PRIOR_OPPOSITION_OMITTED")

    def test_missing_or_forged_model_references_cannot_be_reported_as_supported(self):
        forged = {**cite(self.first), "evidence_id": "made-up"}
        model = Scripted(split(FIRST, (FIRST,)), {"assessments": [
            assessment("c1", [self.first.evidence_id], "FULL", [forged]),
        ]})
        result = self.run_verify(model, Scripted([]), FIRST)
        self.assertEqual(result["run_status"], "INCOMPLETE")
        self.assertEqual(result["claims"][0]["references"], [])
        self.assertEqual(result["issues"][0]["code"], "INVALID_EVIDENCE_REFERENCE")

    def test_unicode_span_recomputed_and_original_text_preserved(self):
        fragment = "𠮷甲付款。\r\n乙收款。"
        response = split(fragment, ("𠮷甲付款", "乙收款"))
        response["claims"][1]["start"] += 1
        model = Scripted(response)
        result = self.run_verify(model, Scripted([], []), fragment, evidence=[])
        expected = fragment.index("乙收款")
        self.assertEqual(result["claims"][1]["start"], expected)
        self.assertEqual(result["claims"][1]["verdict"], "NOT_FOUND")

    def test_no_facts_and_split_gap_are_distinct(self):
        fragment = "请求法院判令。"
        model = Scripted({"claims": [], "excluded_spans": [span(fragment, fragment, reason="请求")],
                          "overflow": False})
        only_request = self.run_verify(model, Scripted(), fragment, evidence=[])
        self.assertEqual(only_request["summary"]["status"], "NO_CLAIMS")
        model = Scripted({"claims": [], "excluded_spans": [], "overflow": False})
        missing = self.run_verify(model, Scripted(), FIRST, evidence=[])
        self.assertEqual(missing["run_status"], "INCOMPLETE")
        self.assertEqual(missing["unprocessed_spans"][0]["quote"], FIRST)

    def test_tampered_initial_evidence_never_reaches_model(self):
        model = Scripted()
        evidence = [{**self.first.public(), "text": "伪造证据"}]
        result = self.run_verify(model, Scripted(), FIRST, evidence=evidence)
        self.assertEqual(result["run_status"], "INVALID_INPUT")
        self.assertEqual(model.calls, [])

    def test_run_deadline_cannot_start_another_query(self):
        now = [0]

        class SlowSearch(Scripted):
            def search(self, query, timeout):
                self.calls.append((query, timeout))
                now[0] = 91
                return []

        search = SlowSearch()
        result = self.run_verify(Scripted(split()), search, evidence=[], clock=lambda: now[0])
        self.assertEqual(len(search.calls), 1)
        self.assertEqual(result["run_status"], "INCOMPLETE")
        self.assertEqual([claim["search_status"] for claim in result["claims"]], ["ERROR", "NOT_RUN"])

    def test_successful_empty_query_and_failed_query_have_distinct_results(self):
        result = self.run_verify(
            Scripted(split()), Scripted([], HarnessError("HTTP_401")), evidence=[],
        )
        self.assertEqual(result["run_status"], "INCOMPLETE")
        self.assertEqual([claim["verdict"] for claim in result["claims"]], ["NOT_FOUND", "INDETERMINATE"])
        self.assertEqual([claim["search_status"] for claim in result["claims"]], ["OK_NO_NEW", "ERROR"])

    def test_model_config_accepts_base_and_full_endpoint(self):
        prefix = "https://example.invalid/compatible-mode/v1"
        template = (ROOT / "config.example.toml").read_text(encoding="utf-8")
        catalog = (ROOT / "examples/case.catalog.example.json").read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.toml"
            config.with_name("case.catalog.json").write_bytes(catalog)
            for url in (prefix, prefix + "/chat/completions"):
                with self.subTest(url=url):
                    config.write_text(
                        template.replace('base_url = ""', f'base_url = "{url}"')
                        .replace('name = "qwen3.8-flash"', 'name = "synthetic-model"'),
                        encoding="utf-8",
                    )
                    settings = Settings.load(config)
                    self.assertEqual(settings.model.url, prefix + "/chat/completions")
                    self.assertEqual(settings.model_id, "synthetic-model")

    def test_model_payload_uses_config_and_strict_json_schema(self):
        def transport(endpoint, body, timeout):
            self.assertEqual(endpoint.url, self.settings.model.url)
            self.assertEqual(body["model"], "qwen3.8-flash")
            self.assertFalse(body["stream"])
            self.assertTrue(body["response_format"]["json_schema"]["strict"])
            self.assertNotIn("tools", body)
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(split())}}]}

        self.assertEqual(Qwen(self.settings, transport).call("split", {"fragment": FRAGMENT}, 30), split())

    def test_assessment_schema_requires_every_evidence_id_even_when_uncited(self):
        evidence_ids = [self.first.evidence_id, self.new.evidence_id]

        def transport(endpoint, body, timeout):
            schema = body["response_format"]["json_schema"]["schema"]
            reviewed = schema["properties"]["assessments"]["items"]["properties"]["reviewed_evidence_ids"]
            self.assertEqual(reviewed, {
                "type": "array", "minItems": 2, "maxItems": 2,
                "prefixItems": [{"type": "string", "const": evidence_id} for evidence_id in evidence_ids],
            })
            result = {"assessments": [assessment("c1", evidence_ids, "FULL", [cite(self.first)])]}
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(result)}}]}

        result = Qwen(self.settings, transport).call("assess", {"evidence": [
            {"evidence_id": self.first.evidence_id}, {"evidence_id": self.new.evidence_id},
        ]}, 30)
        row = result["assessments"][0]
        self.assertEqual(row["reviewed_evidence_ids"], evidence_ids)
        self.assertEqual([item["evidence_id"] for item in row["references"]], [self.first.evidence_id])

    def test_local_http_contract_and_document_scope(self):
        posted = []
        response_rows = [[NEW_ROW], [{**NEW_ROW, "path": "其他案卷.txt"}]]

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                posted.append((self.path, self.headers["Authorization"], body))
                payload = json.dumps({"results": response_rows.pop(0)}, ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            endpoint = Endpoint(f"http://127.0.0.1:{server.server_port}/search", "TEST_SEARCH_TOKEN", 5)
            settings = Settings(self.settings.model, self.settings.model_id, endpoint, self.catalog, True, 90)
            try:
                with patch.dict(os.environ, {"TEST_SEARCH_TOKEN": "synthetic-token-only-for-test"}):
                    self.assertEqual(LocalSearch(settings).search("付款", 5), [self.new])
                    with self.assertRaisesRegex(HarnessError, "UNAUTHORIZED_SEARCH_RESULT"):
                        LocalSearch(settings).search("付款", 5)
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(posted[0], ("/search", "Bearer synthetic-token-only-for-test",
                                     {"query": "付款", "top_k": 3}))

    def test_cli_unicode_paths_and_closed_default(self):
        with tempfile.TemporaryDirectory(prefix="核验 空格 ") as directory:
            config, request = [Path(directory) / name for name in ("配置.toml", "输入.json")]
            catalog = config.with_name("case.catalog.json")
            catalog.write_bytes((ROOT / "examples/case.catalog.example.json").read_bytes())
            config.write_bytes((ROOT / "config.example.toml").read_bytes())
            request.write_bytes((ROOT / "examples/payment.json").read_bytes())
            process = subprocess.run(
                [sys.executable, "-m", "evidence_harness", "verify", "--config", str(config), "--input", str(request)],
                cwd=ROOT, capture_output=True, timeout=10,
            )
        self.assertEqual(process.returncode, 1)
        self.assertEqual(json.loads(process.stdout.decode("utf-8"))["issues"][0]["code"],
                         "MODEL_TRANSFER_NOT_ALLOWED")
