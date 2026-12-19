import hashlib
import json
import os
import subprocess
import sys
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
from xml.sax.saxutils import escape
from zipfile import ZipFile

from document_review.docx import read_document
from document_review.paragraph_marker import QwenParagraphMarker, read_marked_ids
from document_review.review_plan import original_check


TOKEN = "local-document-evidence-test-token"
PAYMENT = "被告于 2026 年 6 月 12 日单笔支付货款人民币 28,000 元（流水号 0612-0831），尚欠货款人民币 86,000 元。"
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


class ParallelScreeningTests(unittest.TestCase):
    def test_gateway_batches_overlap_and_preserve_all_marks(self):
        marker = object.__new__(QwenParagraphMarker)
        marker.gateway = True
        progress = []
        marker.progress = lambda done,total: progress.append((done,total))
        barrier = Barrier(2)
        def classify(batch):
            barrier.wait(timeout=5)
            return {row["id"] for row in batch}
        marker.classify = classify
        blocks = [{"id": f"b{n}", "text": f"合成事实 {n}", "kind": "paragraph", "limitations": [], "segments": [{}]}
                  for n in range(24)]
        selection = marker.mark({"blocks":blocks})
        self.assertEqual(selection["blocks"], blocks)
        self.assertEqual(progress, [(0,24),(12,24),(24,24)])


def paragraph(text):
    return f"<w:p><w:r><w:t>{escape(text)}</w:t></w:r></w:p>"



def docx(path, body):
    with ZipFile(path, "w") as package:
        package.writestr("word/document.xml", f'<w:document xmlns:w="{WORD}"><w:body>{body}</w:body></w:document>')



@contextmanager
def http_responder(handler):
    class SearchHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            status, result = handler(self.path, self.headers.get("Authorization"), payload)
            body = json.dumps(result).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), SearchHandler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()



def model_reply(marked, skipped):
    return {"choices": [{"message": {"content": json.dumps({"needs_review": marked, "skipped": skipped})},
                         "finish_reason": "stop"}]}



class DocumentScreeningTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.document = self.root / "民事起诉状.docx"

    def test_payment_query_keeps_complete_original_text(self):
        docx(self.document, paragraph("2025年5月12日，合成甲星公司向合成乙禾公司支付B-420设备货款8000元。"))
        (block,) = read_document(self.document)["blocks"]
        check = original_check(block)
        self.assertEqual(check["query"], block["text"])
        self.assertIn("B-420", check["query"])
        self.assertIn("8000", check["query"])

    def test_inline_heading_numbering_table_and_partial_coverage(self):
        table = ("<w:tbl><w:tr><w:trPr><w:tblHeader/></w:trPr>"
                 f"<w:tc>{paragraph('编号')}</w:tc><w:tc>{paragraph('材料名')}</w:tc></w:tr>"
                 f"<w:tr><w:tc>{paragraph('02')}</w:tc><w:tc>{paragraph('银行回单')}</w:tc></w:tr>"
                 f"<w:tr><w:tc><w:tcPr><w:gridSpan w:val='2'/></w:tcPr>{paragraph('归属不明')}</w:tc></w:tr></w:tbl>")
        list_item = ("<w:p><w:pPr><w:numPr><w:ilvl w:val='1'/><w:numId w:val='3'/></w:numPr></w:pPr>"
                     "<w:r><w:t>判令支付尾款</w:t></w:r></w:p>")
        revise = "<w:p><w:ins><w:r><w:t>修订中</w:t></w:r></w:ins><w:r><w:t>原内容</w:t></w:r></w:p>"
        docx(self.document, paragraph("民事起诉状") + "<w:p/>" + paragraph("诉讼请求") + list_item
             + paragraph("事实与理由：📄 " + PAYMENT) + revise + paragraph("证据目录") + table)
        report = read_document(self.document)
        self.assertEqual(report, read_document(self.document))
        self.assertEqual(report["sha256"], hashlib.sha256(self.document.read_bytes()).hexdigest())
        self.assertEqual([item["kind"] for item in report["blocks"]],
                         ["heading", "heading", "request", "fact", "fact", "heading", "table_header", "exhibit", "exhibit"])
        self.assertEqual(report["blocks"][2]["list"], {"id": "3", "level": "1"})
        fact = report["blocks"][3]
        self.assertEqual(fact["segments"][0]["body_index"], 5)
        check = original_check(fact)
        self.assertEqual(check["query"], fact["text"])
        self.assertIn("0612-0831", check["query"])
        self.assertIn("28,000", check["query"])
        self.assertIn("尚欠货款人民币 86,000 元。", check["query"])
        self.assertEqual(fact["text"][check["start"]:check["end"]], check["quote"])
        self.assertTrue(report["blocks"][4]["limitations"])
        row = report["blocks"][-2]
        self.assertEqual(row["table_headers"][0]["row"], 1)
        self.assertEqual([(item["row"], item["cell"]) for item in row["segments"]], [(2, 1), (2, 2)])
        self.assertEqual(original_check(row)["query"], row["text"])
        self.assertTrue(report["blocks"][-1]["limitations"])
        self.assertEqual(len(report["limitations"]), 2)


    def test_reference_sentence_and_conditions_remain_searchable(self):
        docx(self.document, paragraph("事实与理由：答辩人于 2026 年 6 月 12 日支付 16,000 元。相应交易流水号为 0612-0831。")
             + paragraph("即便认定已签收；被告亦未收到对账单。"))
        first, second = read_document(self.document)["blocks"]
        payment = original_check(first)
        self.assertIn("相应交易流水号", payment["quote"])
        self.assertIn("16,000", payment["query"])
        self.assertEqual(payment["query"], first["text"])
        conditional = original_check(second)
        self.assertEqual(conditional["status"], "pending")
        self.assertEqual(conditional["query"], second["text"])


    def test_mark_only_cli_outputs_marked_original_paragraphs_in_order(self):
        law = "依据《中华人民共和国民法典》第五百零九条提出请求。"
        docx(self.document, paragraph("民事起诉状") + paragraph("事实与理由：情况如下。")
             + paragraph(PAYMENT) + paragraph(law)
             + f"<w:tbl><w:tr><w:tc>{paragraph('附件中的表格行')}</w:tc></w:tr></w:tbl>"
             + '<w:p><w:ins><w:r><w:t>含修订的内容</w:t></w:r></w:ins></w:p>')
        calls = []

        def model(path, auth, payload):
            calls.append((path, auth, payload))
            return 200, model_reply(["b4", "b3"], ["b2"])

        with http_responder(model) as port:
            environment = dict(os.environ, LAWVERIFY_DESKTOP_GATEWAY="1", LAWVERIFY_CLOUD_URL=f"http://127.0.0.1:{port}",
                               LAWVERIFY_CLOUD_TOKEN=TOKEN, LOCAL_SEARCH_TOKEN="", PYTHONIOENCODING="ascii")
            process = subprocess.run([sys.executable, "-B", "-m", "document_review", "screen",
                                      str(self.document)], env=environment, capture_output=True, encoding="utf-8", check=True)
        report = json.loads(process.stdout)
        (path, auth, payload), = calls
        self.assertEqual((path, auth, payload["model"]), ("/api/ai/chat/completions", f"Bearer {TOKEN}", "qwen3.8-flash"))
        self.assertEqual(json.loads(payload["messages"][1]["content"]), {"paragraphs": [
            {"id": "b2", "text": "事实与理由：情况如下。"}, {"id": "b3", "text": PAYMENT}, {"id": "b4", "text": law},
        ]})
        self.assertEqual(report, {
            "schema_version": 1,
            "document": {"name": self.document.name, "sha256": hashlib.sha256(self.document.read_bytes()).hexdigest()},
            "model": "qwen3.8-flash",
            "summary": {"parsed_blocks": 5, "examined_paragraphs": 3, "marked_paragraphs": 2, "skipped_paragraphs": 1},
            "paragraphs": [
                {"id": "b3", "text": PAYMENT, "position": {"part": "word/document.xml", "body_index": 3,
                                                            "start": 0, "end": len(PAYMENT)}},
                {"id": "b4", "text": law, "position": {"part": "word/document.xml", "body_index": 4,
                                                         "start": 0, "end": len(law)}},
            ],
            "limitations": [{"reason": "含未判读的修订", "part": "word/document.xml", "body_index": 6,
                             "row": None, "cell": None, "cell_paragraph": None}],
        })


    def test_screen_cli_distinguishes_empty_selection_and_gateway_failure(self):
        docx(self.document, paragraph("综上所述。"))

        def model(_, auth, payload):
            if auth == f"Bearer {TOKEN}":
                return 503, {}
            return 200, model_reply([], ["b1"])

        with http_responder(model) as port:
            command = [sys.executable, "-B", "-X", "utf8", "-m", "document_review", "screen",
                       str(self.document)]
            environment = dict(os.environ, LAWVERIFY_DESKTOP_GATEWAY="1", LAWVERIFY_CLOUD_URL=f"http://127.0.0.1:{port}",
                               LAWVERIFY_CLOUD_TOKEN="success-token")
            success = subprocess.run(command, env=environment, capture_output=True, encoding="utf-8", check=True)
            failure = subprocess.run(command, env={**environment, "LAWVERIFY_CLOUD_TOKEN": TOKEN},
                                     capture_output=True, encoding="utf-8")
        empty = json.loads(success.stdout)
        self.assertEqual(empty["paragraphs"], [])
        self.assertEqual(empty["summary"], {"parsed_blocks": 1, "examined_paragraphs": 1,
                                           "marked_paragraphs": 0, "skipped_paragraphs": 1})
        self.assertEqual(failure.returncode, 2)
        self.assertEqual(failure.stdout, "")
        self.assertIn("HTTP 503", failure.stderr)


    def test_invalid_model_marks_do_not_become_an_empty_result(self):
        for marked, skipped in ((["b1"], []), (["b1"], ["b1"]), (["b1"], ["unknown"])):
            with self.subTest(marked=marked, skipped=skipped):
                with self.assertRaisesRegex(ValueError, "完整且唯一"):
                    read_marked_ids(json.dumps(model_reply(marked, skipped)), {"b1", "b2"})
        self.assertEqual(read_marked_ids(json.dumps(model_reply([], ["b1", "b2"])), {"b1", "b2"}), [])
        for base_url in ("", "https://example.com/v1", "http://127.0.0.1@another.invalid/v1"):
            with self.subTest(base_url=base_url):
                with self.assertRaisesRegex(ValueError, "网关"):
                    QwenParagraphMarker(base_url)

