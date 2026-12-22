from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from PIL import Image
import pypdfium2 as pdfium

from parsing.adapter.document_ocr import parse_document, image_chunk, _suppress_duplicate_margins
from parsing.adapter.hybrid_regions import FULL_PAGE, Block


def layout(index, label, content, width=100, height=200):
    return {"index": index, "label": label, "content": content, "bbox_2d": [10, 20, 90, 100],
            "width": width, "height": height}


class DocumentOCRTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_two_pdf_pages_use_one_request_and_preserve_table_geometry(self):
        from retrieval.doclingrag.parsing.evidence import extract_conversion

        source = self.root / "sample.pdf"
        with pdfium.PdfDocument.new() as pdf:
            for _ in range(2):
                pdf.new_page(100, 200).close()
            pdf.save(source)
        calls = []
        table = ('<table><tr><td>日期</td><td>姓名</td><td>金额</td></tr>'
                 '<tr><td rowspan="2">2025-04-08</td><td>甲某</td><td>100</td></tr>'
                 '<tr><td>乙某</td><td>200</td></tr></table>')

        class Client:
            def request_document(self, crop, *, expected_pages, source_sha256, authorized):
                calls.append((crop.page, expected_pages, crop.mime, authorized))
                return {"request_id": "r1", "status": "success", "response": {
                    "data_info": {"num_pages": 2, "pages": [{"width": 100, "height": 200}] * 2},
                    "layout_details": [[layout(0, "text", "第一份材料")], [layout(0, "table", table)]]}}

        events = []
        result, pending, regions, _ = parse_document(source, sha256(source.read_bytes()).hexdigest(), Client(),
                                                     progress=lambda *event: events.append(event))
        self.assertEqual(calls, [(1, 2, "application/pdf", True)])
        self.assertEqual(events, [(0, 2, "regions"), (2, 2, "regions")])
        self.assertEqual(pending, [])
        self.assertEqual(regions["requests"][0]["page_count"], 2)
        self.assertEqual(result.document.texts[0].prov[0].page_no, 1)
        table_doc = result.document.tables[0]
        self.assertEqual(table_doc.prov[0].page_no, 2)
        self.assertEqual(table_doc.prov[0].bbox.as_tuple(), (10., 20., 90., 100.))
        rows = list(extract_conversion(result, source, source.name, structured=True))
        evidence, record = next((e, r) for e, r in rows if "乙某" in e.text)
        self.assertIn("2025-04-08", evidence.text)
        self.assertTrue(any(c.label == "金额" and evidence.text[c.start:c.end] == "200" for c in record.cells))

    def test_mismatched_response_pages_are_retained_as_pending(self):
        source = self.root / "scan.pdf"
        with pdfium.PdfDocument.new() as pdf:
            pdf.new_page(100, 200).close()
            pdf.new_page(100, 200).close()
            pdf.save(source)

        class Client:
            def request_document(self, *_args, **_kwargs):
                return {"request_id": "r2", "status": "success", "response": {
                    "data_info": {"num_pages": 1, "pages": [{"width": 100, "height": 200}]},
                    "layout_details": [[layout(0, "text", "不应错配")]]}}

        conversion, pending, _, result = parse_document(source, sha256(source.read_bytes()).hexdigest(), Client())
        self.assertEqual(sorted(conversion.document.pages), [1, 2])
        self.assertEqual([row["page"] for row in pending], [1, 2])
        self.assertEqual(conversion.document.texts, [])
        self.assertEqual(result["status"], "needs_review")

    def test_exif_orientation_is_normalized(self):
        image = self.root / "rotated.jpg"
        raster = Image.new("RGB", (80, 40), "white")
        exif = raster.getexif()
        exif[274] = 6
        raster.save(image, exif=exif)
        chunk = image_chunk(image)
        self.assertEqual((chunk.width, chunk.height), (40, 80))
        self.assertEqual(chunk.bbox, FULL_PAGE)

    def test_missing_header_is_recovered_with_one_batched_request(self):
        from PIL import ImageDraw
        source = self.root / "edge.png"
        image = Image.new("RGB", (400, 800), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((50, 35, 250, 50), fill="black")
        draw.rectangle((50, 225, 250, 250), fill="black")
        draw.rectangle((50, 740, 250, 755), fill="black")
        image.save(source)
        calls = []

        class Client:
            def request_document(self, chunk, *, expected_pages, **_):
                calls.append(expected_pages)
                if len(calls) == 1:
                    return {"request_id": "first", "status": "success", "response": {
                        "data_info": {"num_pages": 1, "pages": [{"width": 400, "height": 800}]},
                        "layout_details": [[{"index": 0, "label": "text", "bbox_2d": [45, 220, 255, 255],
                                             "width": 400, "height": 800, "content": "正文"}]]}}
                # 从补识批次原件获取实际裁剪页尺寸，模拟服务的像素框，覆盖两处缺失。
                with pdfium.PdfDocument(chunk.data) as pdf:
                    sizes = [pdf.get_page_size(i) for i in range(len(pdf))]
                pages, details = [], []
                for (w, h), value in zip(sizes, ("标题", "落款日期"), strict=True):
                    w, h = round(w), round(h)
                    pages.append({"width": w, "height": h})
                    details.append([{"index": 0, "label": "text", "bbox_2d": [10, h*.4, w-10, h*.6],
                                     "width": w, "height": h, "content": value}])
                return {"request_id": "edge", "status": "success", "response": {
                    "data_info": {"num_pages": 2, "pages": pages}, "layout_details": details}}

        result, pending, _, _ = parse_document(source, sha256(source.read_bytes()).hexdigest(), Client())
        self.assertEqual(calls, [1, 2])
        self.assertEqual(pending, [])
        self.assertEqual([item.text for item in result.document.texts], ["标题", "正文", "落款日期"])

    def test_repeat_headers_removed_but_unique_margin_fields_retained(self):
        pages = {
            1: [Block(1, (.1, .02, .9, .07), "1", "text", "合同  第1页", 0),
                Block(1, (.1, .2, .9, .8), "2", "text", "正文甲", 1)],
            2: [Block(2, (.1, .02, .9, .07), "3", "text", "合同  第2页", 0),
                Block(2, (.1, .2, .9, .8), "4", "text", "正文乙", 1),
                Block(2, (.1, .9, .9, .95), "5", "text", "签章日期：2025-04-08", 2)],
        }
        removed = _suppress_duplicate_margins(pages)
        self.assertEqual([row["text"] for row in removed], ["合同  第2页"])
        self.assertEqual([block.text for block in pages[2]], ["正文乙", "签章日期：2025-04-08"])

    def test_chat_avatar_placeholder_keeps_message_and_quote_relationships(self):
        from PIL import ImageDraw
        from retrieval.doclingrag.parsing.evidence import extract_conversion

        source = self.root / "chat.png"
        image = Image.new("RGB", (400, 800), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((12, 160, 45, 199), fill="red")
        draw.rectangle((355, 320, 388, 359), fill="blue")
        image.save(source)
        rows = [([155, 50, 245, 65], "09:10"), ([55, 145, 90, 160], "甲某"),
                ([18, 168, 39, 190], "甲"), ([58, 170, 250, 195], "请付款100元"),
                ([360, 330, 382, 349], "X"), ([156, 328, 345, 350], "已支付100元"),
                ([158, 365, 340, 385], "引用：请付款100元"),
                ([158, 400, 340, 420], "转账100元")]
        calls = []

        class Client:
            def request_document(self, _chunk, *, expected_pages, **_kwargs):
                calls.append(expected_pages)
                return {"request_id": "chat", "status": "success", "response": {
                    "data_info": {"num_pages": 1, "pages": [{"width": 400, "height": 800}]},
                    "layout_details": [[{"index": i, "label": "text", "bbox_2d": bbox, "content": text,
                                         "width": 400, "height": 800} for i, (bbox, text) in enumerate(rows)]]}}

        conversion, pending, _regions, audit = parse_document(source, sha256(source.read_bytes()).hexdigest(), Client())
        self.assertEqual(calls, [1])
        self.assertEqual(pending, [])
        self.assertEqual(len(audit["avatar_replacements"]), 2)
        self.assertEqual(audit["markdown"].count("[头像]"), 2)
        self.assertIn("X", [block["text"] for block in audit["raw_blocks"]])
        self.assertNotIn("X", [block["text"] for block in audit["blocks"]])
        evidence = list(extract_conversion(conversion, source, source.name, structured=True))
        self.assertEqual([item.text for item, _ in evidence].count("[头像]"), 2)
        records = {item.text: record.key for item, record in evidence}
        self.assertEqual(records["甲某"], records["请付款100元"])
        self.assertEqual(records["已支付100元"], records["引用：请付款100元"])
        self.assertEqual(records["已支付100元"], records["转账100元"])
        self.assertNotEqual(records["请付款100元"], records["已支付100元"])
