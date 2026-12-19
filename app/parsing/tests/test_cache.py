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
from parsing.adapter.glm_ocr import write_json


class CacheTests(TestCase):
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
        self.conversions = []
        recorded = self.calls

        class Client:
            def __init__(self, key, directory):
                self.directory = directory

            def request(self, crop, *, source_sha256, authorized):
                recorded.append(crop.page)
                receipt = {"request_id": "test-request", "status": "unknown", "source_sha256": source_sha256,
                           "page": crop.page, "bbox": crop.bbox, "crop_sha256": sha256(crop.data).hexdigest(),
                           "cost_usd": None, "seconds": 1}
                write_json(self.directory / "test-request.json", receipt)
                return receipt

        self.enterContext(patch.object(cache, "GlmOcr", Client))

    def convert(self):
        from docling.datamodel.document import ConversionAssets
        from docling.datamodel.base_models import ConversionStatus
        from docling_core.types.doc import DoclingDocument, Size

        self.conversions.append(1)
        sleep(.15)
        document = DoclingDocument(name="source")
        document.add_page(1, Size(width=256, height=256))
        return ConversionAssets(status=ConversionStatus.SUCCESS, document=document)

    def parse(self, name, *, path=None, **options):
        return cache.parse_cached_visual(path or self.source, self.digest, self.convert,
                                        self.root / name, **options)

    def test_concurrent_hit_and_corrupt_result_recover_from_receipt(self):
        renamed = self.root / "renamed.png"
        renamed.write_bytes(self.source.read_bytes())
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(self.parse, "first")
            second = executor.submit(self.parse, "second", path=renamed)
            results = [first.result(), second.result()]
        self.assertEqual(len(self.conversions), 1)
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

    def test_missing_credential_can_recover_and_local_mode_is_isolated(self):
        with patch.dict(os.environ, {"ZAI_API_KEY": ""}):
            missing = self.parse("missing")
        self.assertEqual(missing.regions["requests"][0]["status"], "missing_api_key")
        self.assertFalse(missing.audit["cache_hit"])
        restored = self.parse("restored")
        self.assertEqual(restored.regions["requests"][0]["status"], "unknown")
        self.assertEqual(len(self.calls), 1)
        offline = self.parse("offline", cloud=False)
        self.assertEqual(offline.regions["requests"][0]["status"], "cloud_disabled")
        self.assertNotEqual(offline.audit["cache_key"], restored.audit["cache_key"])
        self.assertTrue(self.parse("offline-again", cloud=False).audit["cache_hit"])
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

    def test_changed_source_version_profile_and_missing_receipt(self):
        first = self.parse("initial")
        normal = cache.cache_profile(self.source, self.digest, threads=4, cloud=True, supplement=False)
        for profile in ({"threads": 8, "cloud": True, "supplement": False},
                        {"threads": 4, "cloud": True, "supplement": True},
                        {"threads": 4, "cloud": False, "supplement": False}):
            self.assertNotEqual(normal, cache.cache_profile(self.source, self.digest, **profile))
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
