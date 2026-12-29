from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from unittest import TestCase
from unittest.mock import patch

from PIL import Image, ImageDraw

from parsing.adapter import cache
from parsing.adapter.glm_ocr import Crop, write_json
from parsing.adapter.hybrid_regions import FULL_PAGE


class CacheTests(TestCase):
    def test_desktop_scan_uses_advertised_capacity_and_legacy_limit(self):
        from io import BytesIO
        client = cache._DocumentClient(self.root, self.digest, [], "test-credential")
        with patch.dict(os.environ, {"LAWVERIFY_DESKTOP_GATEWAY": "1", "LAWVERIFY_CLOUD_URL": "https://gateway.invalid"}), \
                patch("urllib.request.build_opener") as opener:
            for capacity, expected in ((None, 3), (2, 2), (6, 4), (True, 3)):
                opener.return_value.open.return_value = BytesIO(json.dumps(
                    {"maxConcurrentRequestsPerActor": capacity}).encode())
                self.assertEqual(client.scan_workers, expected)
            opener.return_value.open.side_effect = TimeoutError
            self.assertEqual(client.scan_workers, 3)

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"LOCAL_EVIDENCE_OCR_CACHE_DIR": str(self.root / "cache"),
                                                 "ZAI_API_KEY": "test-credential"}))
        self.source = self.root / "source.png"
        image = Image.new("RGB", (256, 256), "white")
        ImageDraw.Draw(image).rectangle((30, 30, 200, 60), fill="black")
        image.save(self.source)
        self.digest = cache.digest_file(self.source)
        self.calls = []
        recorded = self.calls

        class Client:
            def __init__(self, key, directory, **_):
                self.directory = directory

            def request_document(self, crop, *, expected_pages, source_sha256, authorized):
                recorded.append(crop.page)
                sleep(.15)
                receipt = {"request_id": "test-request", "status": "unknown", "source_sha256": source_sha256,
                           "page": crop.page, "page_count": expected_pages, "bbox": crop.bbox, "crop_sha256": sha256(crop.data).hexdigest(),
                           "cost_usd": None, "seconds": 1}
                write_json(self.directory / "test-request.json", receipt)
                return receipt

        self.enterContext(patch.object(cache, "GlmOcr", Client))

    def parse(self, name, *, path=None, **options):
        return cache.parse_cached_visual(path or self.source, self.digest,
                                        self.root / name, **options)

    def test_concurrent_hit_and_corrupt_result_recover_from_receipt(self):
        renamed = self.root / "renamed.png"
        renamed.write_bytes(self.source.read_bytes())
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(self.parse, "first")
            second = executor.submit(self.parse, "second", path=renamed)
            results = [first.result(), second.result()]
        self.assertEqual(self.calls, [1])
        self.assertEqual(sorted(row.audit["cache_hit"] for row in results), [False, True])
        self.assertEqual(results[0].status, results[1].status)
        self.assertEqual(results[0].pending, results[1].pending)
        self.assertEqual(results[0].status, "needs_review")
        for name in ("first", "second"):
            self.assertEqual(json.loads((self.root / name / "pending-regions.json").read_text(encoding="utf-8")),
                             results[0].pending)
        self.assertEqual(sum(row.audit["new_usage"]["sdk_attempts"] for row in results), 1)
        self.assertEqual(json.loads((self.root / "first/result.json").read_text(encoding="utf-8")),
                         json.loads((self.root / "second/result.json").read_text(encoding="utf-8")))
        entry = Path(results[0].audit["receipt_directory"]).parent / "entry.json"
        entry.write_text("broken", encoding="utf-8")
        recovered = self.parse("recovered")
        self.assertFalse(recovered.audit["cache_hit"])
        self.assertEqual(recovered.audit["new_usage"]["sdk_attempts"], 0)
        self.assertEqual(recovered.audit["reused_regions"], 1)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(recovered.pending, results[0].pending)

    def test_desktop_cache_without_temporary_audit_files(self):
        first = cache.parse_cached_visual(self.source, self.digest, None)
        second = cache.parse_cached_visual(self.source, self.digest, None)
        self.assertTrue(second.audit["cache_hit"])
        self.assertEqual(first.regions, second.regions)
        self.assertEqual(self.calls, [1])
        self.assertEqual({p.name for p in self.root.iterdir()}, {"cache", "source.png"})

    def test_concurrent_identical_chunk_uses_one_inflight_receipt(self):
        directory = self.root / "requests"
        directory.mkdir()
        client = cache._DocumentClient(directory, self.digest, [], "test-credential")
        crop = Crop(1, FULL_PAGE, b"same authorized chunk", "application/pdf", 100, 200)
        with ThreadPoolExecutor(max_workers=6) as executor:
            futures = [executor.submit(client.request_document, crop, expected_pages=1,
                                       source_sha256=self.digest, authorized=True) for _ in range(6)]
            results = [future.result() for future in futures]
        self.assertEqual(self.calls, [1])
        self.assertEqual(len(client.records), 1)
        self.assertEqual(client.reused, 5)
        self.assertTrue(all(result == results[0] for result in results))

    def test_missing_credential_can_recover_and_unapproved_requests_reuse_only(self):
        with patch.dict(os.environ, {"ZAI_API_KEY": ""}):
            with self.assertRaisesRegex(ValueError, "登录"):
                self.parse("missing")
        with self.assertRaisesRegex(ValueError, "授权"):
            self.parse("unapproved", cloud=False)
        restored = self.parse("restored")
        self.assertEqual(restored.regions["requests"][0]["status"], "unknown")
        self.assertEqual(len(self.calls), 1)
        offline = self.parse("offline", cloud=False)
        self.assertEqual(offline.regions["requests"][0]["status"], "unknown")
        self.assertEqual(offline.audit["cache_key"], restored.audit["cache_key"])
        self.assertTrue(self.parse("offline-again", cloud=False).audit["cache_hit"])
        self.assertEqual(len(self.calls), 1)

    def test_preflight_rejection_allows_later_authorized_parse(self):
        blocked = {"request_id": None, "status": "not_sent", "seconds": 0, "cost_usd": None}
        with patch.object(cache.GlmOcr, "request_document", return_value=blocked):
            initial = self.parse("blocked")
        self.assertEqual(initial.audit["new_usage"]["sdk_attempts"], 0)
        self.assertTrue(self.parse("offline", cloud=False).audit["cache_hit"])
        recovered = self.parse("retry")
        self.assertFalse(recovered.audit["cache_hit"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(recovered.regions["requests"][0]["status"], "unknown")
        self.assertTrue(self.parse("again").audit["cache_hit"])
        self.assertEqual(len(self.calls), 1)

    def test_interrupted_submitted_receipt_is_not_resent(self):
        initial = self.parse("initial")
        directory = Path(initial.audit["receipt_directory"])
        (directory.parent / "entry.json").unlink()
        path = directory / "test-request.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record["status"] = "submitted"
        record.pop("cost_usd")
        record.pop("seconds")
        write_json(path, record)
        recovered = self.parse("interrupted")
        self.assertEqual(recovered.regions["requests"][0]["status"], "unknown")
        self.assertEqual(recovered.audit["new_usage"]["sdk_attempts"], 0)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"], "submitted")

    def test_only_matching_refunded_gateway_receipts_can_be_retried(self):
        from uuid import uuid4
        from desktop_backend.task_audit import TaskAudit
        from document_review.task_flow import bind

        audit = TaskAudit(self.root / "task-audit-v1.sqlite", "retry", "candidate")
        nonce = uuid4()
        receipt = {"request_id": "hybrid-" + nonce.hex, "gateway_request_id": str(nonce), "status": "submitted"}
        with patch("desktop_backend.task_cost.ocr_charges", return_value={str(nonce): "refunded"}):
            self.assertEqual(cache._gateway_charges(), {})
            with bind(audit.flow()):
                charges = cache._gateway_charges()
                self.assertEqual(cache._refunded_regions([receipt], charges), {receipt["request_id"]})
                for state in ("refund_pending", "completed", "unknown"):
                    expected = {receipt["request_id"]} if state == "refund_pending" else set()
                    self.assertEqual(cache._refunded_regions([receipt], {str(nonce): state}), expected)
                for change in ({"status": "success"}, {"gateway_request_id": str(uuid4())},
                               {"request_id": "hybrid-" + uuid4().hex}):
                    self.assertEqual(cache._refunded_regions([{**receipt, **change}], charges), set())

    def test_new_parser_recovers_only_matching_paid_receipts(self):
        from uuid import uuid4

        initial = self.parse("initial")
        old = Path(initial.audit["receipt_directory"])
        nonce = uuid4()
        name = "hybrid-" + nonce.hex
        record = json.loads((old / "test-request.json").read_text("utf8"))
        record.update(request_id=name, gateway_request_id=str(nonce), status="submitted")
        write_json(old / (name + ".json"), record)
        with patch.dict(os.environ, {"LAWVERIFY_DESKTOP_GATEWAY": "1", "LAWVERIFY_CLOUD_TOKEN": "test"}), \
                patch.object(cache, "_parser_fingerprint", return_value="new-parser"), \
                patch.object(cache, "_gateway_charges", return_value={str(nonce): "completed"}):
            result = self.parse("upgraded")
            self.assertFalse(result.audit["cache_hit"])
            self.assertEqual(result.audit["new_usage"]["sdk_attempts"], 0)
            self.assertEqual(result.regions["requests"][0]["status"], "unknown")
            self.assertEqual(len(self.calls), 1)
            self.assertEqual(self.parse("restart").audit["all_usage"]["request_ids"], [name])

    def test_changed_source_version_profile_and_missing_receipt(self):
        first = self.parse("initial")
        normal = cache.cache_profile(self.source, self.digest, threads=4, cloud=True, supplement=False)
        self.assertNotEqual(normal, cache.cache_profile(self.source, self.digest, threads=4, cloud=True, supplement=True))
        self.assertEqual(normal, cache.cache_profile(self.source, self.digest, threads=8, cloud=False, supplement=False))
        with patch.object(cache, "_parser_fingerprint", return_value="new-parser"):
            self.assertNotEqual(normal, cache.cache_profile(self.source, self.digest, threads=4, cloud=True, supplement=False))
        receipt = Path(first.audit["receipt_directory"]) / "test-request.json"
        receipt.unlink()
        with self.assertRaisesRegex(ValueError, "回执缺失"):
            self.parse("missing-receipt")
        self.assertEqual(len(self.calls), 1)
        self.source.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "哈希"):
            self.parse("changed")
