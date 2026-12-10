import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

from PIL import Image
from pypdfium2 import PdfDocument, PdfMatrix
from pypdfium2 import raw as pdfium

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT / "document-parser"))

from parsing import Parser
from textualization.orientation import DirectionRuntime
from textualization.core import detect
from chat import analyze_chat


class TextualizationWorkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parser = Parser(Path(os.environ["LAWVERIFY_TEXTUALIZATION_MODELS"]), threads=2)
        cls.fixtures = Path(os.environ["PARSER_TEST_SAMPLES"])
        cls.scratch = PROJECT / ".work"
        cls.scratch.mkdir(exist_ok=True)

    def test_chat_and_word_keep_lawverify_structure(self):
        chat = self.parser.parse(self.fixtures / "group.png", "chat")
        self.assertEqual(len(chat["chat"]["messages"]), 6)
        self.assertEqual(unicodedata.normalize("NFKC", chat["chat"]["title"]), "借款核对群(4)")
        self.assertFalse(chat["reviewRequired"], chat["warnings"])
        word = self.parser.parse(self.fixtures / "mixed.docx")
        self.assertIn('colspan="2"', word["html"])
        self.assertRegex(word["text"].replace("\n", " "), r"图片前.*123456\.78.*图片后")

    def test_pdf_and_empty_review_follow_artifact_contract(self):
        pdf = self.parser.parse(self.fixtures / "text.pdf")
        self.assertEqual(pdf["pages"], 1)
        self.assertEqual(pdf["blocks"][0]["coordinateSpace"], "normalized")
        self.assertIn("123456.78", pdf["text"])
        with tempfile.TemporaryDirectory(dir=self.scratch) as directory:
            empty_file = Path(directory) / "empty.txt"
            empty_file.touch()
            self.assertTrue(self.parser.parse(empty_file)["reviewRequired"])

    def test_text_and_legacy_formats_keep_content(self):
        with tempfile.TemporaryDirectory(dir=self.scratch) as directory:
            source = Path(directory) / "evidence.csv"
            source.write_text("证据,金额\n回单,8000", encoding="utf-16", newline="\n")
            self.assertEqual(self.parser.parse(source)["text"], "证据,金额\n回单,8000")
        word = self.parser.parse(self.fixtures / "wps-prefix.doc")
        self.assertEqual(word["text"], "附件一：证据目录。")

    def test_mixed_pdf_keeps_native_text_on_image_covered_page(self):
        with tempfile.TemporaryDirectory(dir=self.scratch) as directory:
            source = Path(directory) / "mixed-full-image.pdf"
            with PdfDocument(self.fixtures / "same-page.pdf") as pdf:
                page = pdf[0]
                image = next(page.get_objects(filter=[pdfium.FPDF_PAGEOBJ_IMAGE]))
                image.set_matrix(PdfMatrix().scale(*page.get_size()))
                page.gen_content()
                page.close()
                pdf.save(source)
            with patch.object(self.parser.engine, "ocr", return_value=0):
                result = self.parser.parse(source)
            self.assertIn("Native text on image page", result["text"])

    def test_format_detection_accepts_prefixed_pdf_and_bigtiff(self):
        with tempfile.TemporaryDirectory(dir=self.scratch) as directory:
            root = Path(directory)
            pdf = root / "prefixed.pdf"
            pdf.write_bytes(b"\n" + (self.fixtures / "text.pdf").read_bytes())
            self.assertIn("123456.78", self.parser.parse(pdf)["text"])
            tiff = root / "bigtiff.tiff"
            Image.new("RGB", (32, 32)).save(tiff, big_tiff=True)
            self.assertEqual(tiff.read_bytes()[:4], b"II+\x00")
            self.assertEqual(detect(tiff), "image")

    def test_engine_propagates_memory_exhaustion_to_worker(self):
        with patch.object(self.parser.engine, "pdf", side_effect=MemoryError):
            with self.assertRaises(MemoryError):
                self.parser.parse(self.fixtures / "text.pdf")

    def test_engine_propagates_configured_timeout_to_worker(self):
        parser = Parser(Path(os.environ["LAWVERIFY_TEXTUALIZATION_MODELS"]), threads=1, timeout=0)
        with self.assertRaises(TimeoutError):
            parser.parse(self.fixtures / "text.pdf")

    def test_orientation_never_allocates_a_scaled_full_length_image(self):
        class TallImage:
            size = (16, 200_000)

            def resize(self, size, *args, **kwargs):
                if size != (224, 224):
                    raise ValueError("方向识别应直接生成 224×224 的中心采样")
                return Image.new("RGB", size)

        direction = DirectionRuntime.__new__(DirectionRuntime)
        direction.backend = "onnxruntime"
        direction.fallback_reason = None
        direction.run = lambda sample: [[1, 0, 0, 0]]
        image = TallImage()
        self.assertEqual(direction.predict(image)["correction_clockwise"], 0)
        self.assertIsNone(analyze_chat(image, "long.png", lambda tile: []))

    def test_existing_worker_protocol_can_select_textualization(self):
        with tempfile.TemporaryDirectory(dir=self.scratch) as directory:
            output = Path(directory) / "result.json"
            job = {"action": "parse", "inputPath": str(self.fixtures / "mixed.pdf"), "outputPath": str(output)}
            requests = [{**job, "id": 1, "pdfWhole": "auto"}, {**job, "id": 2, "pdfRange": [1, 1]}]
            result = subprocess.run(
                [sys.executable, "-B", "-u", str(PROJECT / "document-parser/worker.py")],
                input="".join(json.dumps(request) + "\n" for request in requests), encoding="utf-8",
                capture_output=True, timeout=60,
                env={**os.environ, "LAWVERIFY_PARSER_ROOT": directory,
                     "LAWVERIFY_PARSER_THREADS": "2",
                     "LAWVERIFY_PARSER_MEMORY_MB": "3072", "LAWVERIFY_PARSER_DISK_BACKED": "1"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            ready, info, completed = map(json.loads, result.stdout.splitlines())
            self.assertEqual(ready["version"], "textualization-0.4.0")
            self.assertEqual(info["result"], {"pdfPages": 3, "engineVersion": ready["version"], "pdfSegmentPages": 4})
            self.assertEqual(completed["result"]["outputPath"], str(output))
            artifact = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(artifact["pages"], 1)
            self.assertIn("123456.78", artifact["text"])


if __name__ == "__main__":
    unittest.main()
